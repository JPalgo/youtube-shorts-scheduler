"""Headless smoke tests of the Qt GUI (QT_QPA_PLATFORM=offscreen, set in conftest.py)."""

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402

from shorts_scheduler import config  # noqa: E402
from shorts_scheduler.gui import plan_tab, theme  # noqa: E402
from shorts_scheduler.gui.app import create_window  # noqa: E402


@pytest.fixture
def window(qapp_instance):
    config.paths().ensure()
    window, db = create_window(demo=True)
    yield window
    db.close()


@pytest.fixture(scope="module")
def qapp_instance():
    app = QApplication.instance() or QApplication([])
    theme.apply(app)
    return app


def test_demo_window_shows_seeded_data(window):
    assert window.accounts_tab.table.rowCount() == 4
    assert window.plan_tab.table.rowCount() == 14
    assert "14" in window.stats.text()
    # every video of the demo plan has a channel and a publish time
    for row in range(window.plan_tab.table.rowCount()):
        assert window.plan_tab.table.item(row, plan_tab.PlanTab.COL_TIME).text() not in ("", "-")


def test_all_tabs_refresh_without_errors(window):
    for index in range(window.tabs.count()):
        window.tabs.setCurrentIndex(index)
    assert window.tabs.count() == 4


def test_dry_run_from_the_gui(window, monkeypatch, qapp_instance):
    plan = window.plan_tab
    monkeypatch.setattr(plan_tab, "confirm", lambda *a, **k: True)
    monkeypatch.setattr(plan_tab, "info", lambda *a, **k: None)
    plan.dry_run.setChecked(True)
    plan.send()
    assert plan.worker is not None
    assert plan.worker.wait(20000)
    qapp_instance.processEvents()
    assert plan.worker is None
    assert len(window.db.pending_videos()) == 14  # a dry run changes nothing
    assert window.db.quota_today() == 0


def test_simulated_upload_in_demo_mode(window, monkeypatch, qapp_instance):
    plan = window.plan_tab
    monkeypatch.setattr(plan_tab, "confirm", lambda *a, **k: True)
    monkeypatch.setattr(plan_tab, "info", lambda *a, **k: None)
    plan.dry_run.setChecked(False)
    plan.send()
    assert plan.worker.wait(60000)
    qapp_instance.processEvents()
    assert len(window.db.pending_videos()) == 0
    assert len(window.db.scheduled_videos()) == 14
