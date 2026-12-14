from shorts_scheduler import cli
from shorts_scheduler.db import Database
from shorts_scheduler.demo import DEMO_CHANNELS, seed


def test_seed_creates_channels_and_videos(tmp_path):
    db = Database(tmp_path / "t.db")
    seed(db, tmp_path / "home", videos=9)
    assert len(db.list_accounts()) == len(DEMO_CHANNELS)
    assert len(db.pending_videos()) == 9


def test_headless_demo_runs_end_to_end(capsys):
    assert cli.run_demo(videos=8) == 0
    out = capsys.readouterr().out
    assert "[DRY RUN]" in out
    assert "Done: 8 of 8 scheduled, 0 pending." in out
