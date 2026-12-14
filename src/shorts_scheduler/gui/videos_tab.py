"""Videos tab: source (local folder or Google Drive), title / description settings, list of videos."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QRadioButton,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

from .. import auth, config, drive, metadata, scanner
from ..db import Database
from ..models import STATUS_LABELS, Video
from . import theme
from .common import (
    BackgroundTask,
    confirm,
    confirm_remove,
    debounce,
    delete_shortcut,
    item,
    selected_ids,
    short,
    warn,
)


def _info_text(v: Video) -> tuple[str, str]:
    parts = []
    if v.duration is not None:
        parts.append(f"{int(v.duration) // 60}:{int(v.duration) % 60:02d}")
    if v.width and v.height:
        parts.append(f"{v.width}x{v.height}")
    warnings = scanner.warnings_for(v.duration, v.width, v.height)
    text = " | ".join(parts) or "-"
    if warnings:
        text = "! " + text
    return text, "\n".join(warnings)


class VideosTab(QWidget):
    videos_changed = Signal()
    COL_FILE, COL_INFO, COL_STATUS, COL_TITLE, COL_DESC = range(5)

    def __init__(self, db: Database, demo: bool = False, parent=None):
        super().__init__(parent)
        self.db = db
        self.demo = demo
        self._loading = False
        self._current_video_id: int | None = None
        self._drive_task: BackgroundTask | None = None
        self._scan_after_login = False
        self._settings_timer = debounce(self, 400, self._save_settings)
        self._video_timer = debounce(self, 400, self._save_video_text)

        # --- source ---
        self.src_local = QRadioButton("Folder on this computer")
        self.src_drive = QRadioButton("Google Drive links")
        group = QButtonGroup(self)
        group.addButton(self.src_local)
        group.addButton(self.src_drive)
        self.src_local.toggled.connect(self._on_source_changed)

        self.folder_edit = QLineEdit()
        self.folder_edit.setReadOnly(True)
        self.folder_edit.setPlaceholderText("Choose the folder with your short videos")
        btn_folder = QPushButton("Browse...")
        btn_folder.clicked.connect(self.pick_folder)
        self.local_row = QWidget()
        lr = QHBoxLayout(self.local_row)
        lr.setContentsMargins(0, 0, 0, 0)
        lr.addWidget(self.folder_edit, 1)
        lr.addWidget(btn_folder)

        self.drive_links = QPlainTextEdit()
        self.drive_links.setPlaceholderText(
            "Paste links to videos (.../file/d/...) or folders (.../folders/...), one per line."
        )
        self.drive_links.setFixedHeight(70)
        self.drive_links.textChanged.connect(self._update_links_count)
        self.links_count = QLabel("")
        self.drive_status = QLabel("")
        self.btn_drive_login = QPushButton("Sign in to Google Drive")
        self.btn_drive_login.clicked.connect(self.drive_login)
        self.btn_load_links = QPushButton("Load links")
        self.btn_load_links.clicked.connect(self.load_drive_links)
        self.drive_row = QWidget()
        dr = QVBoxLayout(self.drive_row)
        dr.setContentsMargins(0, 0, 0, 0)
        dr.addWidget(self.drive_links)
        drow = QHBoxLayout()
        drow.addWidget(self.drive_status)
        drow.addWidget(self.links_count)
        drow.addStretch()
        drow.addWidget(self.btn_drive_login)
        drow.addWidget(self.btn_load_links)
        dr.addLayout(drow)

        self.btn_scan = QPushButton("Scan")
        self.btn_scan.setObjectName("primary")
        self.btn_scan.clicked.connect(self.scan)
        self.status_label = QLabel("")
        theme.muted(self.status_label)

        source_box = QGroupBox("Source")
        sv = QVBoxLayout(source_box)
        srow = QHBoxLayout()
        srow.addWidget(self.src_local)
        srow.addWidget(self.src_drive)
        srow.addStretch()
        srow.addWidget(self.btn_scan)
        sv.addLayout(srow)
        sv.addWidget(self.local_row)
        sv.addWidget(self.drive_row)
        sv.addWidget(self.status_label)

        # --- text settings ---
        self.title_shared = QRadioButton("Shared title")
        self.title_per = QRadioButton("Own title per video")
        self.desc_shared = QRadioButton("Shared description")
        self.desc_per = QRadioButton("Own description per video")
        for a, b in ((self.title_shared, self.title_per), (self.desc_shared, self.desc_per)):
            g = QButtonGroup(self)
            g.addButton(a)
            g.addButton(b)
            a.toggled.connect(self._settings_changed)
        self.shared_title = QLineEdit()
        self.shared_title.setPlaceholderText("{file} = file name, {channel} = channel title")
        self.shared_title.textChanged.connect(self._settings_changed)
        self.shared_desc = QPlainTextEdit()
        self.shared_desc.setFixedHeight(60)
        self.shared_desc.textChanged.connect(self._settings_changed)
        self.tags = QLineEdit()
        self.tags.setPlaceholderText("comma separated")
        self.tags.textChanged.connect(self._settings_changed)
        self.category = QComboBox()
        for cid, name in config.CATEGORIES.items():
            self.category.addItem(name, cid)
        self.category.currentIndexChanged.connect(self._settings_changed)
        self.add_shorts = QCheckBox("Add #Shorts to the description")
        self.add_shorts.toggled.connect(self._settings_changed)
        self.kids = QCheckBox("Made for kids")
        self.kids.toggled.connect(self._settings_changed)

        text_box = QGroupBox("Title and description")
        form = QFormLayout(text_box)
        form.addRow(self.title_shared, self.shared_title)
        form.addRow(self.title_per, QLabel(""))
        form.addRow(self.desc_shared, self.shared_desc)
        form.addRow(self.desc_per, QLabel(""))
        form.addRow("Tags", self.tags)
        form.addRow("Category", self.category)
        checks = QHBoxLayout()
        checks.addWidget(self.add_shorts)
        checks.addWidget(self.kids)
        checks.addStretch()
        form.addRow("", checks)

        # --- per-video editor ---
        self.editor_box = QGroupBox("Selected video")
        ev = QVBoxLayout(self.editor_box)
        self.edit_title = QLineEdit()
        self.edit_title.textChanged.connect(self._video_text_changed)
        self.edit_desc = QPlainTextEdit()
        self.edit_desc.setFixedHeight(80)
        self.edit_desc.textChanged.connect(self._video_text_changed)
        self.editor_hint = theme.muted(QLabel(""))
        self.editor_hint.setWordWrap(True)
        ev.addWidget(QLabel("Title"))
        ev.addWidget(self.edit_title)
        ev.addWidget(QLabel("Description"))
        ev.addWidget(self.edit_desc)
        ev.addWidget(self.editor_hint)
        self.editor_box.setEnabled(False)

        right = QVBoxLayout()
        right.addWidget(text_box)
        right.addWidget(self.editor_box)
        right.addStretch()

        # --- table ---
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["File", "Length / size", "Status", "Title", "Description"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        theme.style_table(self.table)
        h = self.table.horizontalHeader()
        h.setSectionResizeMode(self.COL_TITLE, QHeaderView.ResizeMode.Stretch)
        h.setSectionResizeMode(self.COL_DESC, QHeaderView.ResizeMode.Stretch)
        for c in (self.COL_FILE, self.COL_INFO, self.COL_STATUS):
            h.setSectionResizeMode(c, QHeaderView.ResizeMode.ResizeToContents)
        self.table.itemSelectionChanged.connect(self._on_select)
        delete_shortcut(self.table, self.remove_selected)

        self.btn_remove = QPushButton("Remove selected from list")
        self.btn_remove.setObjectName("danger")
        self.btn_remove.clicked.connect(self.remove_selected)
        self.btn_restore = QPushButton("Restore removed")
        self.btn_restore.clicked.connect(self.restore_removed)
        buttons = QHBoxLayout()
        buttons.addWidget(self.btn_remove)
        buttons.addWidget(self.btn_restore)
        buttons.addStretch()

        left = QVBoxLayout()
        left.addWidget(source_box)
        left.addWidget(self.table, 1)
        left.addLayout(buttons)

        layout = QHBoxLayout(self)
        layout.addLayout(left, 3)
        layout.addLayout(right, 2)

        self._load_settings()
        self.refresh()

    # ---------- settings ----------

    def _load_settings(self) -> None:
        self._loading = True
        s = self.db.get_settings()
        self.folder_edit.setText(s["folder"])
        (self.src_drive if s["source"] == "drive" else self.src_local).setChecked(True)
        self.drive_links.setPlainText(s["drive_links"])
        self._update_source_ui()
        (self.title_per if s["title_mode"] == "per_video" else self.title_shared).setChecked(True)
        (self.desc_per if s["desc_mode"] == "per_video" else self.desc_shared).setChecked(True)
        self.shared_title.setText(s["shared_title"])
        self.shared_desc.setPlainText(s["shared_desc"])
        self.tags.setText(s["tags"])
        self.category.setCurrentIndex(max(self.category.findData(s["category_id"]), 0))
        self.add_shorts.setChecked(s["add_shorts_tag"] == "1")
        self.kids.setChecked(s["made_for_kids"] == "1")
        self._loading = False
        self._update_mode_ui()

    def _settings_changed(self, *_) -> None:
        if self._loading:
            return
        self._update_mode_ui()
        self._settings_timer.start()

    def _save_settings(self) -> None:
        values = {
            "title_mode": "per_video" if self.title_per.isChecked() else "shared",
            "desc_mode": "per_video" if self.desc_per.isChecked() else "shared",
            "shared_title": self.shared_title.text(),
            "shared_desc": self.shared_desc.toPlainText(),
            "tags": self.tags.text(),
            "category_id": self.category.currentData(),
            "add_shorts_tag": "1" if self.add_shorts.isChecked() else "0",
            "made_for_kids": "1" if self.kids.isChecked() else "0",
        }
        for k, v in values.items():
            self.db.set_setting(k, v)
        self._update_rows_text()

    def flush(self) -> None:
        """Saves pending edits (called before switching to another tab)."""
        if self._settings_timer.isActive():
            self._settings_timer.stop()
            self._save_settings()
        if self._video_timer.isActive():
            self._video_timer.stop()
            self._save_video_text()

    def _update_mode_ui(self) -> None:
        self.shared_title.setEnabled(self.title_shared.isChecked())
        self.shared_desc.setEnabled(self.desc_shared.isChecked())
        self.edit_title.setEnabled(self.title_per.isChecked())
        self.edit_desc.setEnabled(self.desc_per.isChecked())
        shared = [
            name
            for name, radio in (("title", self.title_shared), ("description", self.desc_shared))
            if radio.isChecked()
        ]
        self.editor_hint.setText(
            f'The shared {" and ".join(shared)} is edited on the left. To edit it here, choose "Own ... per video".'
            if shared
            else ""
        )

    # ---------- source: folder ----------

    def _on_source_changed(self, *_) -> None:
        if self._loading:
            return
        self.db.set_setting("source", "drive" if self.src_drive.isChecked() else "local")
        self._update_source_ui()
        self.status_label.setText("Source changed: click Scan to load the videos.")

    def _update_source_ui(self) -> None:
        drive_mode = self.src_drive.isChecked()
        self.local_row.setVisible(not drive_mode)
        self.drive_row.setVisible(drive_mode)
        if drive.has_token():
            email = self.db.get_settings()["drive_email"] or "signed in"
            self.drive_status.setText(f"Drive account: <b>{email}</b> (read-only)")
            self.btn_drive_login.setText("Change Drive account")
        else:
            self.drive_status.setText(f"Drive account: <span style='color:{theme.ERROR_HEX}'>not signed in</span>")
            self.btn_drive_login.setText("Sign in to Google Drive")
        self._update_links_count()

    def _update_links_count(self) -> None:
        n = len(drive.parse_ids(self.drive_links.toPlainText()))
        self.links_count.setText(f"Links found: <b>{n}</b>")

    def pick_folder(self) -> None:
        start = self.folder_edit.text() or str(Path.home())
        folder = QFileDialog.getExistingDirectory(self, "Folder with short videos", start)
        if not folder:
            return
        self.db.set_setting("folder", folder)
        self.folder_edit.setText(folder)
        self.scan()

    # ---------- source: Google Drive ----------

    def drive_login(self) -> None:
        if self._drive_task:
            return
        if not auth.has_client_secret():
            warn(self, "Select client_secret.json first (Channels tab).")
            return
        self.btn_drive_login.setEnabled(False)
        self.status_label.setText(
            f"Sign in to Google Drive in the browser (waiting up to {config.OAUTH_TIMEOUT // 60} min)..."
        )
        self._drive_task = BackgroundTask(drive.login, self)
        self._drive_task.succeeded.connect(self._on_drive_login_ok)
        self._drive_task.failed.connect(self._on_drive_login_failed)
        self._drive_task.finished.connect(self._on_drive_login_finished)
        self._drive_task.start()

    def _on_drive_login_ok(self, email: str) -> None:
        self.db.set_setting("drive_email", email)
        self.db.add_event("OK", f"Signed in to Google Drive: {email}")
        self.status_label.setText(f"Signed in to Google Drive: {email}")
        self._update_source_ui()
        if self._scan_after_login:
            self._scan_after_login = False
            QTimer.singleShot(0, self.scan)

    def _on_drive_login_failed(self, message: str) -> None:
        self._scan_after_login = False
        self.status_label.setText("")
        self.db.add_event("ERROR", f"Google Drive sign-in failed: {message}")
        warn(self, f"Could not sign in to Google Drive.\n\n{message}")

    def _on_drive_login_finished(self) -> None:
        self.btn_drive_login.setEnabled(True)
        self._drive_task = None

    def _drive_service(self):
        """A Drive client, or None (a sign-in was started or an error was shown)."""
        if not drive.has_token():
            self._scan_after_login = True
            self.drive_login()
            return None
        try:
            return drive.load_service()
        except auth.ReauthRequired:
            warn(self, "The Google Drive sign-in expired: sign in again.")
            self._scan_after_login = True
            self.drive_login()
        except Exception as e:
            warn(self, f"Cannot connect to Google Drive: {e}")
        return None

    def load_drive_links(self) -> None:
        text = self.drive_links.toPlainText()
        if not drive.parse_ids(text):
            warn(
                self,
                "No Google Drive link found.\n\nPaste links to videos (.../file/d/...) or folders "
                "(.../folders/...), e.g. from Share > Copy link.",
            )
            return
        self.db.set_setting("drive_links", text)
        self.scan()

    # ---------- scan ----------

    def scan(self) -> None:
        self.flush()
        if self.src_drive.isChecked():
            self.db.set_setting("drive_links", self.drive_links.toPlainText())
        s = self.db.get_settings()
        resolved = None
        if s["source"] == "drive":
            ids = drive.parse_ids(s["drive_links"])
            if not ids:
                warn(self, 'Paste links to Google Drive videos or folders and click "Load links".')
                return
            service = self._drive_service()
            if service is None:
                return
            where = f"Google Drive ({len(ids)} links)"

            def run():
                nonlocal resolved
                resolved = drive.resolve(service, ids)
                return scanner.scan_drive(self.db, resolved.files)
        else:
            folder = s["folder"]
            if not folder or not Path(folder).is_dir():
                warn(self, "Choose an existing folder with videos first.")
                return
            where = folder

            def run():
                return scanner.scan_folder(self.db, Path(folder))

        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            result = run()
        except Exception as e:
            QApplication.restoreOverrideCursor()
            warn(self, f"Scan error ({where}):\n\n{e}")
            return
        QApplication.restoreOverrideCursor()

        total = len(self.db.pending_videos())
        msg = f"Scan: {total} videos to publish (new: {result.added}, dropped from list: {result.removed})."
        if result.already_published:
            msg += f" Skipped (already uploaded): {len(result.already_published)}."
        if result.skipped_removed:
            msg += f" Skipped (removed by you): {result.skipped_removed}."
        self.db.add_event("INFO", f"{msg} Source: {where}")
        self.status_label.setText(msg)
        extra = []
        if result.already_published and (s["source"] != "drive" or (resolved and not resolved.folders)):
            extra.append(
                f"These videos are already on YouTube; the same file is never uploaded twice "
                f"(skipped {len(result.already_published)}):\n- " + "\n- ".join(result.already_published)
            )
        if result.duplicates:
            extra.append(
                "The same video appears several times in the source (copies skipped):\n- "
                + "\n- ".join(result.duplicates)
            )
        if resolved and resolved.problems:
            extra.append("These links could not be used:\n- " + "\n- ".join(resolved.problems))
        if extra:
            warn(self, "\n\n".join(extra))
        self.refresh()
        self.videos_changed.emit()

    def is_busy(self) -> bool:
        return self._drive_task is not None

    # ---------- table ----------

    def refresh(self) -> None:
        settings = self.db.get_settings()
        selected = self._current_video_id
        removed = self.db.removed_count()
        self.btn_restore.setText(f"Restore removed ({removed})")
        self.btn_restore.setEnabled(removed > 0)
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        for v in self.db.pending_videos():
            r = self.table.rowCount()
            self.table.insertRow(r)
            self.table.setItem(r, self.COL_FILE, item(v.label, v.id, "Google Drive" if v.drive_id else v.path))
            text, tip = _info_text(v)
            self.table.setItem(r, self.COL_INFO, item(text, tooltip=tip))
            status = item(STATUS_LABELS.get(v.status, v.status), tooltip=v.error or "")
            if v.error:
                status.setForeground(theme.ERROR)
            self.table.setItem(r, self.COL_STATUS, status)
            self._fill_text_cells(r, v, settings)
            if v.id == selected:
                self.table.selectRow(r)
        self.table.blockSignals(False)
        self._on_select()

    def _fill_text_cells(self, row: int, v: Video, settings: dict) -> None:
        meta = metadata.resolve(v, settings)
        problems = metadata.validate(meta)
        title = item(meta.title or "(no title)", tooltip="\n".join(problems))
        if problems:
            title.setForeground(theme.ERROR)
        self.table.setItem(row, self.COL_TITLE, title)
        self.table.setItem(row, self.COL_DESC, item(short(meta.description), tooltip=meta.description))

    def _update_rows_text(self) -> None:
        settings = self.db.get_settings()
        for r in range(self.table.rowCount()):
            video = self.db.get_video(self.table.item(r, self.COL_FILE).data(Qt.ItemDataRole.UserRole))
            if video:
                self._fill_text_cells(r, video, settings)

    def _on_select(self) -> None:
        if self._video_timer.isActive():
            self._video_timer.stop()
            self._save_video_text()
        rows = self.table.selectionModel().selectedRows()
        video = None
        if len(rows) == 1:  # the editor is inactive with several rows selected
            video = self.db.get_video(self.table.item(rows[0].row(), self.COL_FILE).data(Qt.ItemDataRole.UserRole))
        self._current_video_id = video.id if video else None
        self.editor_box.setEnabled(video is not None)
        self._loading = True
        self.edit_title.setText(video.title if video else "")
        self.edit_desc.setPlainText(video.description if video else "")
        self._loading = False
        if video:
            self.editor_box.setTitle(f"Selected video: {video.filename}")
        elif len(rows) > 1:
            self.editor_box.setTitle(f"{len(rows)} videos selected (select one to edit its text)")
        else:
            self.editor_box.setTitle("Selected video")
        self._update_mode_ui()

    def remove_selected(self) -> None:
        ids = selected_ids(self.table, self.COL_FILE)
        if not ids or not confirm_remove(self, len(ids)):
            return
        self._current_video_id = None
        self.db.remove_videos(ids)
        self.db.add_event("INFO", f"Removed {len(ids)} videos from the list.")
        self.status_label.setText(
            f'Removed {len(ids)} videos. If they were already split, use "Recompute times" in the Plan tab.'
        )
        self.refresh()
        self.videos_changed.emit()

    def restore_removed(self) -> None:
        count = self.db.removed_count()
        if not count:
            return
        if not confirm(
            self,
            f"Restore {count} removed videos to the list?\n\n"
            "Videos that are no longer in the source disappear on the next scan.",
        ):
            return
        self.db.restore_removed()
        self.db.add_event("INFO", f"Restored {count} videos.")
        self.refresh()
        self.videos_changed.emit()

    def _video_text_changed(self, *_) -> None:
        if not self._loading:
            self._video_timer.start()

    def _save_video_text(self) -> None:
        if self._current_video_id is None:
            return
        self.db.set_video_text(self._current_video_id, self.edit_title.text(), self.edit_desc.toPlainText())
        self._update_rows_text()
