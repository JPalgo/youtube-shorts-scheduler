"""Small GUI helpers."""

from __future__ import annotations

from PySide6.QtCore import Qt, QThread, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QMessageBox, QTableWidget, QTableWidgetItem, QWidget

from .. import config


def friendly_error(e: Exception) -> str:
    """A readable message for the typical Google sign-in problems."""
    name = type(e).__name__
    if name == "WSGITimeoutError":
        return "Sign-in was not completed in time. Please try again."
    if name == "AccessDeniedError":
        return (
            'Google denied access. If the app is in "Testing" mode, add this Google account as a test '
            "user or publish the consent screen."
        )
    if "Scope has changed" in str(e):
        return "Not all permissions were granted on the Google consent screen. Try again and tick all of them."
    if "accessNotConfigured" in str(e) or "has not been used in project" in str(e):
        return (
            "This API is not enabled in your Google Cloud project. Enable it under "
            "APIs & Services > Library and retry in a few minutes.\n\n" + str(e)
        )
    return f"{name}: {e}"


class BackgroundTask(QThread):
    """Runs a blocking function (e.g. browser sign-in) off the GUI thread."""

    succeeded = Signal(object)
    failed = Signal(str)

    def __init__(self, fn, parent=None):
        super().__init__(parent)
        self._fn = fn

    def run(self) -> None:
        try:
            self.succeeded.emit(self._fn())
        except Exception as e:
            self.failed.emit(friendly_error(e))


def info(parent: QWidget, text: str, title: str = config.APP_NAME) -> None:
    QMessageBox.information(parent, title, text)


def warn(parent: QWidget, text: str, title: str = config.APP_NAME) -> None:
    QMessageBox.warning(parent, title, text)


def confirm(parent: QWidget, text: str, title: str = config.APP_NAME) -> bool:
    return QMessageBox.question(parent, title, text) == QMessageBox.StandardButton.Yes


def item(text: str, data=None, tooltip: str = "") -> QTableWidgetItem:
    """A read-only table cell."""
    it = QTableWidgetItem(text)
    it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
    if data is not None:
        it.setData(Qt.ItemDataRole.UserRole, data)
    if tooltip:
        it.setToolTip(tooltip)
    return it


def selected_ids(table: QTableWidget, column: int) -> list[int]:
    """Ids (UserRole of the given column) of the selected rows."""
    rows = sorted({i.row() for i in table.selectionModel().selectedRows()})
    return [table.item(r, column).data(Qt.ItemDataRole.UserRole) for r in rows if table.item(r, column)]


def delete_shortcut(table: QTableWidget, callback) -> None:
    """The Delete key in the table calls `callback`."""
    shortcut = QShortcut(QKeySequence(QKeySequence.StandardKey.Delete), table)
    shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
    shortcut.activated.connect(callback)


def confirm_remove(parent: QWidget, count: int) -> bool:
    return confirm(
        parent,
        f"Remove {count} video(s) from the list?\n\n"
        "The files are NOT deleted (neither locally nor on Google Drive). Removed videos "
        'do not come back on the next scan; use "Restore removed" in the Videos tab '
        "to bring them back.",
    )


def debounce(parent: QWidget, ms: int, callback) -> QTimer:
    """A timer that calls `callback` only `ms` after the last start()."""
    timer = QTimer(parent)
    timer.setSingleShot(True)
    timer.setInterval(ms)
    timer.timeout.connect(callback)
    return timer


def short(text: str, n: int = 60) -> str:
    text = " ".join(text.split())
    return text if len(text) <= n else text[: n - 1] + "..."
