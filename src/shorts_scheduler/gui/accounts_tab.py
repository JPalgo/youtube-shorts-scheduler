"""Channels tab: OAuth client file, signed-in channels, publishing hours per channel."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QTime, QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QListWidget,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTimeEdit,
    QVBoxLayout,
    QWidget,
)

from .. import auth, config, youtube_api
from ..db import Database
from . import theme
from .common import BackgroundTask, confirm, info, item, warn


def _sign_in() -> tuple[str, str, str]:
    """Browser sign-in. Returns (channel id, channel title, token file)."""
    creds = auth.run_oauth_flow()
    service = youtube_api.build_service(creds)
    try:
        channel_id, title = youtube_api.get_channel(service)
    finally:
        service.close()
    path = auth.token_path(channel_id)
    auth.save_credentials(creds, path)
    return channel_id, title, str(path)


class AccountsTab(QWidget):
    accounts_changed = Signal()
    COL_NAME, COL_STATUS, COL_SLOTS, COL_ENABLED = range(4)

    def __init__(self, db: Database, demo: bool = False, parent=None):
        super().__init__(parent)
        self.db = db
        self.demo = demo
        self._auth_thread: BackgroundTask | None = None
        self._reauth_channel: str | None = None

        # --- client_secret.json banner ---
        self.secret_box = QGroupBox("First: the Google OAuth client file")
        sb = QHBoxLayout(self.secret_box)
        sb.addWidget(
            QLabel(
                'No client_secret.json found. Create an OAuth client of type "Desktop app" in Google Cloud '
                "(see Help > Google Cloud setup) and select the downloaded file."
            ),
            1,
        )
        btn_secret = QPushButton("Select client_secret.json...")
        btn_secret.clicked.connect(self.pick_client_secret)
        sb.addWidget(btn_secret)

        # --- channel list ---
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Channel", "Status", "Publishing hours", "Active"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        theme.style_table(self.table)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(self.COL_NAME, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(self.COL_SLOTS, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(self.COL_STATUS, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(self.COL_ENABLED, QHeaderView.ResizeMode.ResizeToContents)
        self.table.itemSelectionChanged.connect(self._on_select)
        self.table.itemChanged.connect(self._on_item_changed)

        self.btn_add = QPushButton("Add channel")
        self.btn_add.setObjectName("primary")
        self.btn_add.clicked.connect(self.add_account)
        self.btn_reauth = QPushButton("Sign in again")
        self.btn_reauth.clicked.connect(self.reauth_account)
        self.btn_delete = QPushButton("Remove channel")
        self.btn_delete.setObjectName("danger")
        self.btn_delete.clicked.connect(self.delete_account)
        if demo:
            for button in (self.btn_add, self.btn_reauth):
                button.setEnabled(False)
                button.setToolTip("Demo mode uses fictional channels and never contacts Google.")
        self.auth_status = QLabel("")
        self.auth_status.setWordWrap(True)
        self.auth_status.setStyleSheet(f"color: {theme.WARN_HEX};")

        buttons = QHBoxLayout()
        for b in (self.btn_add, self.btn_reauth, self.btn_delete):
            buttons.addWidget(b)
        buttons.addStretch()

        left = QVBoxLayout()
        left.addWidget(self.secret_box)
        left.addWidget(self.table)
        left.addLayout(buttons)
        left.addWidget(self.auth_status)

        # --- hours ---
        self.slots_box = QGroupBox("Publishing hours")
        right = QVBoxLayout(self.slots_box)
        self.slot_label = QLabel("Select a channel from the list.")
        self.slot_label.setWordWrap(True)
        self.slot_list = QListWidget()
        self.time_edit = QTimeEdit(QTime(12, 0))
        self.time_edit.setDisplayFormat("HH:mm")
        btn_add_slot = QPushButton("Add hour")
        btn_add_slot.clicked.connect(self.add_slot)
        btn_del_slot = QPushButton("Remove selected")
        btn_del_slot.clicked.connect(self.remove_slot)
        btn_copy = QPushButton("Copy these hours to all channels")
        btn_copy.clicked.connect(self.copy_slots_to_all)
        hint = QLabel(
            "A channel's videos take these hours first. There is no per-day cap: extra videos get random "
            "times of the same day between the first and the last hour (at least 10 minutes apart). "
            f"A narrow window is never widened. Times are in {config.LOCAL_TZ} "
            "(set SHORTS_SCHEDULER_TZ to change it)."
        )
        hint.setWordWrap(True)
        theme.muted(hint)

        row = QHBoxLayout()
        row.addWidget(self.time_edit)
        row.addWidget(btn_add_slot)
        right.addWidget(self.slot_label)
        right.addWidget(self.slot_list)
        right.addLayout(row)
        right.addWidget(btn_del_slot)
        right.addWidget(btn_copy)
        right.addWidget(hint)
        self.slots_box.setEnabled(False)

        layout = QHBoxLayout(self)
        layout.addLayout(left, 3)
        layout.addWidget(self.slots_box, 2)

        self.refresh()

    # ---------- data ----------

    def refresh(self) -> None:
        self.secret_box.setVisible(not self.demo and not auth.has_client_secret())
        selected = self._selected_id()
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        for acc in self.db.list_accounts():
            r = self.table.rowCount()
            self.table.insertRow(r)
            self.table.setItem(r, self.COL_NAME, item(acc.channel_title, acc.id, acc.channel_id))
            if acc.needs_reauth:
                status = item("Sign in again")
                status.setForeground(theme.ERROR)
            elif not acc.enabled:
                status = item("Disabled")
            else:
                status = item("OK")
                status.setForeground(theme.OK)
            self.table.setItem(r, self.COL_STATUS, status)
            slots = item(", ".join(acc.slots) if acc.slots else "none: set hours on the right")
            if not acc.slots:
                slots.setForeground(theme.ERROR)
            self.table.setItem(r, self.COL_SLOTS, slots)
            enabled = QTableWidgetItem()
            enabled.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            enabled.setCheckState(Qt.CheckState.Checked if acc.enabled else Qt.CheckState.Unchecked)
            self.table.setItem(r, self.COL_ENABLED, enabled)
            if acc.id == selected:
                self.table.selectRow(r)
        self.table.blockSignals(False)
        self._on_select()

    def _selected_id(self) -> int | None:
        rows = self.table.selectionModel().selectedRows() if self.table.selectionModel() else []
        if not rows:
            return None
        cell = self.table.item(rows[0].row(), self.COL_NAME)
        return cell.data(Qt.ItemDataRole.UserRole) if cell else None

    def _select_account(self, account_id: int) -> None:
        for r in range(self.table.rowCount()):
            if self.table.item(r, self.COL_NAME).data(Qt.ItemDataRole.UserRole) == account_id:
                self.table.selectRow(r)

    def _on_select(self) -> None:
        account_id = self._selected_id()
        acc = self.db.get_account(account_id) if account_id else None
        self.slots_box.setEnabled(acc is not None)
        self.slot_list.clear()
        if acc is None:
            self.slot_label.setText("Select a channel from the list.")
            return
        self.slot_label.setText(f"Channel: <b>{acc.channel_title}</b>")
        self.slot_list.addItems(acc.slots)

    def _on_item_changed(self, it: QTableWidgetItem) -> None:
        if it.column() != self.COL_ENABLED:
            return
        account_id = self.table.item(it.row(), self.COL_NAME).data(Qt.ItemDataRole.UserRole)
        self.db.set_account_enabled(account_id, it.checkState() == Qt.CheckState.Checked)
        # Rebuilding a table inside its own signal is fragile: defer it.
        QTimer.singleShot(0, self.refresh)
        self.accounts_changed.emit()

    # ---------- hours ----------

    def _save_slots(self, slots: list[str]) -> None:
        account_id = self._selected_id()
        if account_id is None:
            return
        self.db.set_account_slots(account_id, slots)
        self.refresh()
        self.accounts_changed.emit()

    def _current_slots(self) -> list[str]:
        return [self.slot_list.item(i).text() for i in range(self.slot_list.count())]

    def add_slot(self) -> None:
        self._save_slots(self._current_slots() + [self.time_edit.time().toString("HH:mm")])

    def remove_slot(self) -> None:
        selected = {i.text() for i in self.slot_list.selectedItems()}
        if selected:
            self._save_slots([s for s in self._current_slots() if s not in selected])

    def copy_slots_to_all(self) -> None:
        slots = self._current_slots()
        if not slots:
            warn(self, "This channel has no hours yet.")
            return
        if not confirm(self, f"Set the hours {', '.join(slots)} on all channels?"):
            return
        for acc in self.db.list_accounts():
            self.db.set_account_slots(acc.id, slots)
        self.refresh()
        self.accounts_changed.emit()

    # ---------- channels ----------

    def pick_client_secret(self) -> bool:
        path, _ = QFileDialog.getOpenFileName(self, "Select client_secret.json", "", "JSON (*.json)")
        if not path:
            return False
        try:
            auth.install_client_secret(Path(path))
        except ValueError as e:
            warn(self, str(e))
            return False
        self.db.add_event("INFO", "client_secret.json saved.")
        self.refresh()
        return True

    def _start_auth(self) -> None:
        if not auth.has_client_secret() and not self.pick_client_secret():
            return
        self.btn_add.setEnabled(False)
        self.btn_reauth.setEnabled(False)
        self.table.setEnabled(False)
        self.auth_status.setText(
            f"Sign in in the browser and pick a channel (waiting up to {config.OAUTH_TIMEOUT // 60} min)..."
        )
        self._auth_thread = BackgroundTask(_sign_in, self)
        self._auth_thread.succeeded.connect(self._on_auth_ok)
        self._auth_thread.failed.connect(self._on_auth_failed)
        self._auth_thread.finished.connect(self._on_auth_finished)
        self._auth_thread.start()

    def add_account(self) -> None:
        self._reauth_channel = None
        self._start_auth()

    def reauth_account(self) -> None:
        account_id = self._selected_id()
        if account_id is None:
            warn(self, "Select the channel that should sign in again.")
            return
        acc = self.db.get_account(account_id)
        self._reauth_channel = acc.channel_id
        info(self, f'A browser window opens. Sign in and pick the channel "{acc.channel_title}".')
        self._start_auth()

    def _on_auth_ok(self, result: tuple[str, str, str]) -> None:
        channel_id, title, token_file = result
        account_id = self.db.upsert_account(channel_id, title, token_file)
        self.db.add_event("OK", f"Signed in to channel {title} ({channel_id}).")
        self.refresh()
        self._select_account(account_id)
        self.accounts_changed.emit()
        if self._reauth_channel and self._reauth_channel != channel_id:
            warn(
                self,
                f'You signed in to a different channel ("{title}"), which was added as a new one. '
                "The old channel still needs to sign in again.",
            )
        elif self._reauth_channel:
            info(self, f'Channel "{title}" signed in again.')
        else:
            info(self, f'Channel "{title}" added. Set its publishing hours on the right.')

    def _on_auth_failed(self, message: str) -> None:
        self.db.add_event("ERROR", f"Sign-in failed: {message}")
        warn(self, f"Could not add the channel.\n\n{message}")

    def _on_auth_finished(self) -> None:
        self.btn_add.setEnabled(not self.demo)
        self.btn_reauth.setEnabled(not self.demo)
        self.auth_status.setText("")
        self._auth_thread = None
        self.table.setEnabled(True)
        self.refresh()

    def delete_account(self) -> None:
        account_id = self._selected_id()
        if account_id is None:
            warn(self, "Select the channel to remove.")
            return
        acc = self.db.get_account(account_id)
        if not confirm(
            self,
            f'Remove channel "{acc.channel_title}" from the app?\n\n'
            "Its videos that were not uploaded yet go back to the pool. "
            "Videos already uploaded to YouTube are not affected.",
        ):
            return
        Path(acc.token_file).unlink(missing_ok=True)
        self.db.delete_account(account_id)
        self.db.add_event("INFO", f"Removed channel {acc.channel_title}.")
        self.refresh()
        self.accounts_changed.emit()

    def is_busy(self) -> bool:
        return self._auth_thread is not None
