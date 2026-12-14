import random
from datetime import UTC, date, datetime

import pytest

from shorts_scheduler import planning, scheduler
from shorts_scheduler.db import Database
from shorts_scheduler.models import STATUS_FAILED, STATUS_PLANNED

NOW = datetime(2026, 10, 14, 8, 0, tzinfo=UTC)
START = date(2026, 10, 15)


def make(tmp_path, channels=3, videos=10):
    db = Database(tmp_path / "t.db")
    for c in range(channels):
        acc = db.upsert_account(f"UC{c}", f"Channel {c}", f"t{c}.json")
        db.set_account_slots(acc, ["10:00", "14:00", "18:00"])
    for i in range(videos):
        db.add_video(f"v{i}.mp4", f"fp{i}", f"v{i}", None, None, None)
    return db


def test_distribute_and_schedule_splits_evenly_and_plans_every_video(tmp_path):
    db = make(tmp_path)
    summary = planning.distribute_and_schedule(db, START, NOW, random.Random(3))
    assert "10 videos across 3 channels (4, 3, 3)" in summary
    videos = db.pending_videos()
    assert all(v.status == STATUS_PLANNED and v.account_id and v.publish_at for v in videos)
    counts = sorted(planning.split_counts(db).values())
    assert counts == [3, 3, 4]
    # a video never gets two publish times and a channel never publishes two videos at the same time
    for acc in db.list_accounts():
        times = [v.publish_at for v in videos if v.account_id == acc.id]
        assert len(times) == len(set(times))


def test_distribute_requires_channels(tmp_path):
    db = Database(tmp_path / "t.db")
    db.add_video("v.mp4", "fp", "v", None, None, None)
    with pytest.raises(ValueError, match="No active channels"):
        planning.distribute_and_schedule(db, START, NOW)


def test_distribute_requires_hours(tmp_path):
    db = make(tmp_path)
    db.set_account_slots(db.list_accounts()[0].id, [])
    with pytest.raises(scheduler.ScheduleError, match="no publishing hours"):
        planning.distribute_and_schedule(db, START, NOW, random.Random(1))


def test_recompute_keeps_order_and_revives_failed_videos(tmp_path):
    db = make(tmp_path, channels=1, videos=3)
    planning.distribute_and_schedule(db, START, NOW, random.Random(1))
    before = {v.id: v.publish_at for v in db.pending_videos()}
    victim = db.pending_videos()[0]
    db.mark_failed(victim.id, "publish time passed")

    planning.recompute(db, START, NOW, random.Random(1))

    after = {v.id: v for v in db.pending_videos()}
    assert after[victim.id].status == STATUS_PLANNED and after[victim.id].error is None
    order_before = sorted(before, key=before.get)
    order_after = sorted(after, key=lambda i: after[i].publish_at)
    assert order_before == order_after
    assert STATUS_FAILED not in {v.status for v in after.values()}


def test_already_uploaded_times_are_not_reused(tmp_path):
    db = make(tmp_path, channels=1, videos=1)
    acc = db.list_accounts()[0]
    done = db.add_video("done.mp4", "fpd", "done", None, None, None)
    db.set_assignments({done: acc.id})
    db.set_publish_times({done: "2026-10-15T08:00:00Z"})  # 10:00 local, taken
    db.mark_scheduled(done, "yt", "done.mp4", "done")

    planning.distribute_and_schedule(db, START, NOW, random.Random(1))
    new = db.pending_videos()[0]
    assert new.publish_at != "2026-10-15T08:00:00Z"
