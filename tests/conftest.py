import os

# Must be set before Qt is imported anywhere (headless CI, no display).
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402

from shorts_scheduler import config  # noqa: E402


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    """Every test gets its own data directory and a fixed time zone (the tests are written for Warsaw: DST etc.)."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("SHORTS_SCHEDULER_HOME", str(home))
    monkeypatch.setattr(config, "LOCAL_TZ", "Europe/Warsaw")
    return home
