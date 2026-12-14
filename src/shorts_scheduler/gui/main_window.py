"""Main window with the tabs."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QAction, QDesktopServices
from PySide6.QtWidgets import QHBoxLayout, QLabel, QMainWindow, QMessageBox, QTabWidget, QVBoxLayout, QWidget

from .. import config
from ..db import Database
from . import theme
from .accounts_tab import AccountsTab
from .common import confirm
from .history_tab import HistoryTab
from .plan_tab import PlanTab
from .videos_tab import VideosTab

GOOGLE_SETUP_HELP = """<h3>Google Cloud setup (one time)</h3>
<ol>
<li>Open <a href="https://console.cloud.google.com/">console.cloud.google.com</a> and create a project.</li>
<li><b>APIs &amp; Services &gt; Library</b>: enable <b>YouTube Data API v3</b>.</li>
<li><b>Google Auth Platform / OAuth consent screen</b>: type <b>External</b>, fill in the app name and your
    e-mail. Under <b>Data access</b> add the scopes <code>youtube.upload</code> and <code>youtube.readonly</code>.</li>
<li>Under <b>Audience</b> publish the app (<i>In production</i>). In <i>Testing</i> mode the sign-in of every
    channel expires after 7 days.</li>
<li><b>Clients &gt; Create client</b>: type <b>Desktop app</b>. Download the JSON and select it in the
    Channels tab.</li>
<li>YouTube treats videos uploaded through the API by an unverified project as <b>private and locks the
    scheduled publication</b>. Apply for the
    <a href="https://support.google.com/youtube/contact/yt_api_form">API compliance audit</a> for your project.</li>
</ol>
<h4>Videos from Google Drive (optional)</h4>
<ol>
<li>Enable the <b>Google Drive API</b> and add the scope <code>drive.readonly</code>.</li>
<li>In the Videos tab choose "Google Drive links", paste links to files and/or folders and click
    <b>Load links</b>. Access is read-only: nothing on Drive is changed or deleted.</li>
</ol>
<p>Use only channels that you own or manage. Dry run mode needs no credentials at all.</p>
"""


def _display_path(path: Path) -> str:
    home = Path.home()
    try:
        return "~/" + path.relative_to(home).as_posix()
    except ValueError:
        return str(path)


class MainWindow(QMainWindow):
    def __init__(self, db: Database, demo: bool = False):
        super().__init__()
        self.db = db
        self.demo = demo
        self.setWindowTitle(f"{config.APP_NAME} - YouTube Shorts" + (" (demo)" if demo else ""))
        self.resize(1250, 800)

        self.accounts_tab = AccountsTab(db, demo)
        self.videos_tab = VideosTab(db, demo)
        self.plan_tab = PlanTab(db, demo)
        self.history_tab = HistoryTab(db, demo)

        self.tabs = QTabWidget()
        self.tabs.addTab(self.accounts_tab, "1. Channels")
        self.tabs.addTab(self.videos_tab, "2. Videos")
        self.tabs.addTab(self.plan_tab, "3. Plan and upload")
        self.tabs.addTab(self.history_tab, "History")
        self.tabs.currentChanged.connect(self._on_tab_changed)

        brand = QLabel(f"<span style='color:{theme.ACCENT}'>&#9654;</span> {config.APP_NAME}")
        brand.setStyleSheet("font-size: 17pt; font-weight: 700;")
        subtitle = theme.muted(QLabel("spread short videos across your own YouTube channels"))
        self.stats = theme.muted(QLabel(""))
        header = QHBoxLayout()
        header.setContentsMargins(16, 12, 16, 4)
        header.addWidget(brand)
        header.addSpacing(10)
        header.addWidget(subtitle)
        header.addStretch()
        header.addWidget(self.stats)

        central = QWidget()
        cv = QVBoxLayout(central)
        cv.setContentsMargins(0, 0, 0, 0)
        cv.setSpacing(0)
        cv.addLayout(header)
        cv.addWidget(self.tabs, 1)
        self.setCentralWidget(central)
        self._update_stats()

        self.plan_tab.log_message.connect(self.history_tab.append_log)
        self.plan_tab.upload_state_changed.connect(self._on_upload_state)
        self.plan_tab.log_message.connect(lambda *_: self._update_stats())

        self._build_menu()
        self.statusBar().showMessage(
            "Demo mode: fictional channels, no network access"
            if demo
            else f"Data directory: {_display_path(config.paths().data_dir)}"
        )

    def _build_menu(self) -> None:
        file_menu = self.menuBar().addMenu("File")
        act_secret = QAction("Select client_secret.json...", self)
        act_secret.triggered.connect(self.accounts_tab.pick_client_secret)
        act_secret.setEnabled(not self.demo)
        act_data = QAction("Open data directory", self)
        act_data.triggered.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(config.paths().data_dir))))
        act_quit = QAction("Quit", self)
        act_quit.triggered.connect(self.close)
        file_menu.addAction(act_secret)
        file_menu.addAction(act_data)
        file_menu.addSeparator()
        file_menu.addAction(act_quit)

        help_menu = self.menuBar().addMenu("Help")
        act_help = QAction("Google Cloud setup", self)
        act_help.triggered.connect(self.show_setup_help)
        help_menu.addAction(act_help)

    def show_setup_help(self) -> None:
        box = QMessageBox(self)
        box.setWindowTitle("Google Cloud setup")
        box.setTextFormat(Qt.TextFormat.RichText)
        box.setText(GOOGLE_SETUP_HELP)
        box.exec()

    def _update_stats(self) -> None:
        settings = self.db.get_settings()
        channels = len(self.db.list_accounts(enabled_only=True))
        pending = len(self.db.pending_videos())
        self.stats.setText(
            f"Channels: <b>{channels}</b>  |  To upload: <b>{pending}</b>  |  "
            f"Uploaded today: <b>{self.db.quota_today()}</b> / {settings['daily_limit']}"
        )

    def _on_tab_changed(self, index: int) -> None:
        self.videos_tab.flush()
        widget = self.tabs.widget(index)
        if widget is self.plan_tab and not widget.is_uploading():
            widget.recompute()
        elif hasattr(widget, "refresh"):
            widget.refresh()
        self._update_stats()

    def _on_upload_state(self, running: bool) -> None:
        # While uploading, the channel settings and the video list are locked.
        self.tabs.setTabEnabled(self.tabs.indexOf(self.accounts_tab), not running)
        self.tabs.setTabEnabled(self.tabs.indexOf(self.videos_tab), not running)
        self._update_stats()

    def closeEvent(self, event) -> None:
        self.videos_tab.flush()
        if self.plan_tab.is_uploading():
            if not confirm(
                self,
                "An upload is running. Stop it and quit?\n\n"
                "The video that is being uploaded right now will not be published.",
            ):
                event.ignore()
                return
            self.plan_tab.stop_and_wait()
        if (self.accounts_tab.is_busy() or self.videos_tab.is_busy()) and not confirm(
            self, "A browser sign-in is still running. Quit anyway?"
        ):
            event.ignore()
            return
        event.accept()
