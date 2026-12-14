"""GUI entry point."""

from __future__ import annotations

import sys

from PySide6.QtWidgets import QApplication, QMessageBox

from .. import config
from ..db import Database
from . import theme
from .main_window import MainWindow


def create_window(demo: bool = False) -> tuple[MainWindow, Database]:
    """Builds the main window (and seeds fictional data in demo mode)."""
    config.paths().ensure()
    db = Database(config.paths().db_path)
    if demo:
        from ..demo import seed
        from ..planning import distribute_and_schedule

        seed(db, config.paths().data_dir)
        distribute_and_schedule(db, _tomorrow())
    return MainWindow(db, demo), db


def _tomorrow():
    from datetime import date, timedelta

    return date.today() + timedelta(days=1)


def main(demo: bool = False) -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName(config.APP_NAME)
    theme.apply(app)

    window, db = create_window(demo)
    stuck = db.reset_stuck_uploads()
    window.show()
    if stuck:
        QMessageBox.warning(
            window,
            config.APP_NAME,
            f"{stuck} video(s) were being uploaded when the application was closed.\n\n"
            "Check YouTube Studio before uploading them again; they are marked as Failed in the Plan tab.",
        )
    code = app.exec()
    db.close()
    return code
