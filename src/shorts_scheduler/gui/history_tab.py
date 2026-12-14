"""History tab: uploaded videos and the event log."""

from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

from .. import scheduler
from ..db import Database
from . import theme
from .common import item


class HistoryTab(QWidget):
    COL_CHANNEL, COL_TITLE, COL_PUBLISH, COL_UPLOADED, COL_LINK = range(5)

    def __init__(self, db: Database, demo: bool = False, parent=None):
        super().__init__(parent)
        self.db = db
        self.demo = demo

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["Channel", "Title", "Publishes", "Uploaded", "Link"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        theme.style_table(self.table)
        h = self.table.horizontalHeader()
        h.setSectionResizeMode(self.COL_TITLE, QHeaderView.ResizeMode.Stretch)
        for c in (self.COL_CHANNEL, self.COL_PUBLISH, self.COL_UPLOADED, self.COL_LINK):
            h.setSectionResizeMode(c, QHeaderView.ResizeMode.ResizeToContents)
        self.table.cellDoubleClicked.connect(lambda r, _c: self._open(r, studio=False))

        btn_open = QPushButton("Open on YouTube")
        btn_open.clicked.connect(lambda: self._open_selected(studio=False))
        btn_studio = QPushButton("Open in YouTube Studio")
        btn_studio.clicked.connect(lambda: self._open_selected(studio=True))
        if demo:
            btn_open.setEnabled(False)
            btn_studio.setEnabled(False)
        buttons = QHBoxLayout()
        buttons.addWidget(QLabel("Uploaded videos (double-click opens the video):"))
        buttons.addStretch()
        buttons.addWidget(btn_open)
        buttons.addWidget(btn_studio)

        top = QWidget()
        tv = QVBoxLayout(top)
        tv.setContentsMargins(0, 0, 0, 0)
        tv.addLayout(buttons)
        tv.addWidget(self.table)

        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(3000)
        bottom = QWidget()
        bv = QVBoxLayout(bottom)
        bv.setContentsMargins(0, 0, 0, 0)
        bv.addWidget(QLabel("Log:"))
        bv.addWidget(self.log_view)

        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.addWidget(top)
        splitter.addWidget(bottom)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)

        layout = QVBoxLayout(self)
        layout.addWidget(splitter)
        self.refresh()

    def refresh(self) -> None:
        accounts = {a.id: a.channel_title for a in self.db.list_accounts()}
        self.table.setRowCount(0)
        for v in self.db.scheduled_videos():
            r = self.table.rowCount()
            self.table.insertRow(r)
            self.table.setItem(r, self.COL_CHANNEL, item(accounts.get(v.account_id, "(removed channel)")))
            self.table.setItem(r, self.COL_TITLE, item(v.title, v.youtube_id, v.path))
            self.table.setItem(r, self.COL_PUBLISH, item(scheduler.format_local(v.publish_at)))
            self.table.setItem(r, self.COL_UPLOADED, item(scheduler.format_local(v.uploaded_at)))
            self.table.setItem(r, self.COL_LINK, item(f"https://youtu.be/{v.youtube_id}"))

        self.log_view.clear()
        for e in self.db.list_events():
            self.log_view.appendPlainText(f"{e['ts']}  [{e['level']}]  {e['message']}")

    def append_log(self, level: str, message: str) -> None:
        # The entry is already in the database (the pipeline wrote it): this only shows it live.
        self.log_view.appendPlainText(f"{datetime.now():%Y-%m-%d %H:%M:%S}  [{level}]  {message}")

    def _open(self, row: int, studio: bool) -> None:
        youtube_id = self.table.item(row, self.COL_TITLE).data(Qt.ItemDataRole.UserRole)
        url = f"https://studio.youtube.com/video/{youtube_id}/edit" if studio else f"https://youtu.be/{youtube_id}"
        QDesktopServices.openUrl(QUrl(url))

    def _open_selected(self, studio: bool) -> None:
        rows = self.table.selectionModel().selectedRows()
        if rows:
            self._open(rows[0].row(), studio)
