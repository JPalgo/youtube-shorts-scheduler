"""Plan tab: split videos across channels, publish times, start the upload."""

from __future__ import annotations

from collections import Counter
from datetime import date

from PySide6.QtCore import QDate, QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

from .. import auth, distributor, metadata, planning, scheduler
from ..db import Database
from ..models import STATUS_LABELS
from ..scheduler import ScheduleError
from ..uploaders import FakeUploaderProvider, YouTubeUploaderProvider
from . import theme
from .common import confirm, confirm_remove, delete_shortcut, info, item, selected_ids, warn
from .worker import UploadWorker


class PlanTab(QWidget):
    upload_state_changed = Signal(bool)
    log_message = Signal(str, str)
    COL_FILE, COL_TITLE, COL_ACCOUNT, COL_TIME, COL_STATUS = range(5)

    def __init__(self, db: Database, demo: bool = False, parent=None):
        super().__init__(parent)
        self.db = db
        self.demo = demo
        self.worker: UploadWorker | None = None
        self._last_done = 0
        self._rows: dict[int, int] = {}  # video_id -> table row
        self._active: dict[int, str] = {}  # video_id -> "Uploading... 45%" (videos in progress)
        self._names: dict[int, str] = {}  # video_id -> name for the "In progress" label
        settings = db.get_settings()

        # --- top ---
        self.start_date = QDateEdit()
        self.start_date.setCalendarPopup(True)
        self.start_date.setDisplayFormat("yyyy-MM-dd")
        self.start_date.setMinimumDate(QDate.currentDate())
        saved = QDate.fromString(settings["start_date"], "yyyy-MM-dd")
        self.start_date.setDate(saved if saved.isValid() and saved >= QDate.currentDate() else QDate.currentDate())
        self.start_date.dateChanged.connect(lambda d: self.db.set_setting("start_date", d.toString("yyyy-MM-dd")))
        self.btn_distribute = QPushButton("Split randomly")
        self.btn_distribute.clicked.connect(self.distribute)
        self.btn_recompute = QPushButton("Recompute times")
        self.btn_recompute.setToolTip("After changing channel hours, the start date, or moving a video by hand.")
        self.btn_recompute.clicked.connect(lambda: self.recompute())
        self.btn_remove = QPushButton("Remove selected from list")
        self.btn_remove.setObjectName("danger")
        self.btn_remove.setToolTip("Select videos (Ctrl/Shift + click) and drop them from the plan. Delete works too.")
        self.btn_remove.clicked.connect(self.remove_selected)
        top = QHBoxLayout()
        top.addWidget(QLabel("Publish from:"))
        top.addWidget(self.start_date)
        top.addWidget(self.btn_distribute)
        top.addWidget(self.btn_recompute)
        top.addStretch()
        top.addWidget(self.btn_remove)
        self.summary = QLabel("")
        self.summary.setWordWrap(True)

        # --- table ---
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["File", "Title", "Channel", "Publishes", "Status"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        theme.style_table(self.table)
        h = self.table.horizontalHeader()
        h.setSectionResizeMode(self.COL_FILE, QHeaderView.ResizeMode.ResizeToContents)
        h.setSectionResizeMode(self.COL_TITLE, QHeaderView.ResizeMode.Stretch)
        h.setSectionResizeMode(self.COL_ACCOUNT, QHeaderView.ResizeMode.ResizeToContents)
        h.setSectionResizeMode(self.COL_TIME, QHeaderView.ResizeMode.ResizeToContents)
        h.setSectionResizeMode(self.COL_STATUS, QHeaderView.ResizeMode.Stretch)
        delete_shortcut(self.table, self.remove_selected)

        # --- bottom ---
        self.dry_run = QCheckBox("Dry run (fake uploader, nothing is sent or changed)")
        self.dry_run.setChecked(settings["dry_run"] == "1")
        self.dry_run.toggled.connect(lambda on: self.db.set_setting("dry_run", "1" if on else "0"))
        self.limit = QSpinBox()
        self.limit.setRange(0, 100000)
        self.limit.setValue(int(settings["daily_limit"] or 0))
        self.limit.setToolTip(
            "How many uploads per day your Google Cloud project allows (see Google Cloud Console > Quotas)."
        )
        self.limit.valueChanged.connect(self._on_limit_changed)
        self.parallel = QSpinBox()
        self.parallel.setRange(1, 10)
        self.parallel.setValue(int(settings["parallel"] or 1))
        self.parallel.setToolTip("How many channels upload at the same time (always one video per channel).")
        self.parallel.valueChanged.connect(lambda v: self.db.set_setting("parallel", str(v)))
        self.quota_label = QLabel("")
        self.btn_send = QPushButton("Upload all")
        self.btn_send.setObjectName("primary")
        self.btn_send.setMinimumHeight(36)
        self.btn_send.clicked.connect(self.send)
        self.btn_stop = QPushButton("Stop")
        self.btn_stop.setEnabled(False)
        self.btn_stop.clicked.connect(self.stop)

        bottom = QHBoxLayout()
        bottom.addWidget(self.dry_run)
        bottom.addSpacing(20)
        bottom.addWidget(QLabel("Channels at once:"))
        bottom.addWidget(self.parallel)
        bottom.addSpacing(20)
        bottom.addWidget(QLabel("Uploads per day:"))
        bottom.addWidget(self.limit)
        bottom.addWidget(self.quota_label)
        bottom.addStretch()
        bottom.addWidget(self.btn_stop)
        bottom.addWidget(self.btn_send)

        self.current_label = QLabel("")
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.overall_label = QLabel("")
        prog = QHBoxLayout()
        prog.addWidget(self.current_label, 2)
        prog.addWidget(self.progress, 2)
        prog.addWidget(self.overall_label)

        layout = QVBoxLayout(self)
        layout.addLayout(top)
        layout.addWidget(self.summary)
        layout.addWidget(self.table, 1)
        layout.addLayout(bottom)
        layout.addLayout(prog)

        self.refresh()

    # ---------- view ----------

    def _start(self) -> date:
        return self.start_date.date().toPython()

    def _on_limit_changed(self, value: int) -> None:
        self.db.set_setting("daily_limit", str(value))
        self._update_quota_label()

    def _update_quota_label(self) -> None:
        self.quota_label.setText(
            f"Today: {self.db.quota_today()} / {self.limit.value()} (resets at midnight Pacific time)"
        )

    def refresh(self) -> None:
        self.start_date.setMinimumDate(QDate.currentDate())
        settings = self.db.get_settings()
        accounts = self.db.list_accounts()
        by_id = {a.id: a for a in accounts}
        assignable = [a for a in accounts if a.enabled and not a.needs_reauth]
        videos = sorted(self.db.plan_videos(), key=lambda v: (v.publish_at is None, v.publish_at or "", v.filename))

        running = self.worker is not None
        self.table.setRowCount(0)
        self._rows = {}
        for v in videos:
            r = self.table.rowCount()
            self.table.insertRow(r)
            self._rows[v.id] = r
            acc = by_id.get(v.account_id)
            meta = metadata.resolve(v, settings, acc.channel_title if acc else None)
            self.table.setItem(r, self.COL_FILE, item(v.label, v.id, "Google Drive" if v.drive_id else v.path))
            self.table.setItem(r, self.COL_TITLE, item(meta.title, tooltip=meta.description))

            combo = QComboBox()
            combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
            combo.setMinimumWidth(150)
            combo.addItem("- none -", None)
            for a in assignable:
                combo.addItem(a.channel_title, a.id)
            if acc and acc not in assignable:
                combo.addItem(f"{acc.channel_title} (inactive)", acc.id)
            combo.setCurrentIndex(combo.findData(v.account_id) if v.account_id else 0)
            combo.setEnabled(not running)
            combo.currentIndexChanged.connect(
                lambda _i, vid=v.id, c=combo: self._on_account_changed(vid, c.currentData())
            )
            self.table.setCellWidget(r, self.COL_ACCOUNT, combo)

            when = scheduler.format_local(v.publish_at)
            self.table.setItem(r, self.COL_TIME, item(when or "-"))
            if v.id in self._active:
                status = item(self._active[v.id])
                status.setForeground(theme.ACTIVE)
            else:
                status_text = STATUS_LABELS.get(v.status, v.status)
                if v.error:
                    status_text += f": {v.error}"
                status = item(status_text, tooltip=v.error or "")
                if v.error:
                    status.setForeground(theme.ERROR)
            self.table.setItem(r, self.COL_STATUS, status)

        self._update_summary(videos, by_id)
        self._update_quota_label()

    def _update_summary(self, videos, by_id) -> None:
        if not videos:
            self.summary.setText("No videos to publish: choose a source and scan it in the Videos tab.")
            return
        counts = Counter(v.account_id for v in videos if v.account_id)
        unassigned = sum(1 for v in videos if not v.account_id)
        times = sorted(v.publish_at for v in videos if v.publish_at)
        parts = [f"<b>{len(videos)}</b> videos"]
        if counts:
            split = distributor.summarize(sorted(counts.values(), reverse=True))
            parts.append(f"<b>{len(counts)}</b> channels (split: {split})")
        if unassigned:
            parts.append(f"<span style='color:{theme.ERROR_HEX}'>without a channel: {unassigned}</span>")
        if times:
            parts.append(
                f"publishing from {scheduler.format_local(times[0])} to {scheduler.format_local(times[-1])} "
                f"({scheduler.local_tz().key})"
            )
        random_count = sum(
            1
            for v in videos
            if v.publish_at
            and (acc := by_id.get(v.account_id))
            and scheduler.format_local(v.publish_at)[-5:] not in acc.slots
        )
        if random_count:
            parts.append(f"random times (beyond the set hours): <b>{random_count}</b>")
        self.summary.setText(" | ".join(parts))

    # ---------- split and times ----------

    def distribute(self) -> None:
        videos = self.db.pending_videos()
        if not videos:
            info(self, "No videos: choose a source and scan it in the Videos tab.")
            return
        accounts = self.db.list_accounts(enabled_only=True)
        if not accounts:
            warn(self, "No active channels. Add a channel in the Channels tab.")
            return
        no_slots = [a.channel_title for a in accounts if not a.slots]
        if no_slots:
            warn(
                self,
                "These channels have no publishing hours:\n- "
                + "\n- ".join(no_slots)
                + "\n\nSet hours in the Channels tab or disable these channels.",
            )
            return
        if any(v.account_id for v in videos) and not confirm(
            self, "The videos are already split. Split them all again (randomly)?"
        ):
            return
        try:
            msg = planning.distribute_and_schedule(self.db, self._start())
        except ScheduleError as e:
            warn(self, str(e))
            return
        self.db.add_event("INFO", msg)
        self.refresh()

    def recompute(self) -> bool:
        try:
            planning.recompute(self.db, self._start())
        except ScheduleError as e:
            warn(self, str(e))
            return False
        self.refresh()
        return True

    def _on_account_changed(self, video_id: int, account_id: int | None) -> None:
        self.db.assign_video(video_id, account_id)
        # Rebuilding the table destroys the combo that just emitted the signal: defer it.
        QTimer.singleShot(0, self.recompute)

    def remove_selected(self) -> None:
        if self.worker:
            return
        ids = selected_ids(self.table, self.COL_FILE)
        if not ids or not confirm_remove(self, len(ids)):
            return
        self.db.remove_videos(ids)
        self.db.add_event("INFO", f"Removed {len(ids)} videos from the list.")
        self.recompute()  # the remaining videos take the freed hours

    # ---------- upload ----------

    def send(self) -> None:
        if self.worker:
            return
        videos = self.db.pending_videos()
        if not any(v.account_id for v in videos):
            info(self, 'Nothing to upload. Click "Split randomly" first.')
            return
        dry = self.dry_run.isChecked()
        if not dry and not self.demo and not auth.has_client_secret():
            warn(
                self,
                "client_secret.json is missing: select it in the Channels tab, "
                'or tick "Dry run" to try the app without credentials.',
            )
            return
        if not self.recompute():
            return
        videos = self.db.pending_videos()
        ready = [v for v in videos if v.account_id and v.publish_at]

        accounts = {a.id: a for a in self.db.list_accounts()}
        counts = Counter(v.account_id for v in ready)
        lines = "\n".join(
            f"- {name}: {n}"
            for name, n in sorted((accounts[a].channel_title, n) for a, n in counts.items() if a in accounts)
        )
        times = sorted(v.publish_at for v in ready)
        mode = "[DRY RUN] " if dry else ("[DEMO: simulated upload] " if self.demo else "")
        msg = (
            f"{mode}Upload {len(ready)} videos?\n\n{lines}\n\n"
            f"First publication: {scheduler.format_local(times[0])}\n"
            f"Last publication: {scheduler.format_local(times[-1])}"
        )
        unassigned = len(videos) - len(ready)
        if unassigned:
            msg += f"\n\n{unassigned} videos without a channel will be skipped."
        if not dry and not self.demo:
            msg += "\n\nThe videos are uploaded as scheduled and YouTube publishes them at the set times."
        if not confirm(self, msg):
            return

        self._last_done = 0
        self._active = {}
        self.progress.setValue(0)
        provider = FakeUploaderProvider(delay=0.6) if self.demo else YouTubeUploaderProvider()
        self.worker = UploadWorker(self.db, provider, dry, self)
        self.worker.log.connect(self.log_message)
        self.worker.phase.connect(self._on_phase)
        self.worker.progress.connect(self._on_progress)
        self.worker.video_finished.connect(self._on_video_finished)
        self.worker.overall.connect(self._on_overall)
        self.worker.finished.connect(self._on_worker_finished)
        self._set_running(True)
        self.worker.start()

    def _set_running(self, running: bool) -> None:
        for w in (
            self.btn_send,
            self.btn_distribute,
            self.btn_recompute,
            self.btn_remove,
            self.start_date,
            self.dry_run,
            self.limit,
            self.parallel,
        ):
            w.setEnabled(not running)
        for r in range(self.table.rowCount()):
            combo = self.table.cellWidget(r, self.COL_ACCOUNT)
            if combo:
                combo.setEnabled(not running)
        self.btn_stop.setEnabled(running)
        self.upload_state_changed.emit(running)

    # Progress: every running video shows its phase in the Status column, the bottom bar shows overall progress.

    def _set_row_status(self, video_id: int) -> None:
        row = self._rows.get(video_id)
        if row is not None and video_id in self._active:
            cell = item(self._active[video_id])
            cell.setForeground(theme.ACTIVE)
            self.table.setItem(row, self.COL_STATUS, cell)

    def _update_current_label(self) -> None:
        if not self._active:
            self.current_label.setText("")
            return
        names = [self._names.get(vid, f"#{vid}") for vid in self._active]
        self.current_label.setText(f"In progress ({len(names)}): " + ", ".join(names))

    def _on_phase(self, video_id: int, phase: str) -> None:
        if video_id not in self._names:
            v = self.db.get_video(video_id)
            self._names[video_id] = v.label if v else f"#{video_id}"
        self._active[video_id] = f"{phase}... 0%"
        self._set_row_status(video_id)
        self._update_current_label()

    def _on_progress(self, video_id: int, p: float) -> None:
        if video_id not in self._active:
            # A dry run reports progress without a phase event.
            v = self.db.get_video(video_id)
            self._names.setdefault(video_id, v.label if v else f"#{video_id}")
            self._active[video_id] = "Uploading... 0%"
        phase = self._active[video_id].split("...")[0]
        text = f"{phase}... {int(p * 100)}%"
        if text != self._active[video_id]:
            self._active[video_id] = text
            self._set_row_status(video_id)
            self._update_current_label()

    def _on_video_finished(self, video_id: int, _ok: bool) -> None:
        self._active.pop(video_id, None)
        self.refresh()  # an uploaded video leaves the list, a failed one shows its reason
        self._update_current_label()

    def _on_overall(self, done: int, total: int) -> None:
        self._last_done = done
        self.overall_label.setText(f"Done: {done} / {total}")
        self.progress.setValue(int(done * 100 / total) if total else 0)

    def _on_worker_finished(self) -> None:
        self.worker = None
        self._active = {}
        self._set_running(False)
        self.current_label.setText("Finished.")
        self.refresh()
        errors = sum(1 for v in self.db.pending_videos() if v.error)
        text = f"Finished. {'Checked' if self.dry_run.isChecked() else 'Uploaded'}: {self._last_done}."
        if errors:
            text += f"\nProblems: {errors}. See the Status column and the History tab."
        info(self, text)

    def stop(self) -> None:
        if self.worker:
            self.worker.request_stop()
            self.btn_stop.setEnabled(False)
            self.current_label.setText("Stopping...")

    def is_uploading(self) -> bool:
        return self.worker is not None

    def stop_and_wait(self) -> None:
        if self.worker:
            self.worker.request_stop()
            self.worker.wait(30000)
