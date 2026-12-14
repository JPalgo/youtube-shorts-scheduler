"""Shared builders for pipeline tests."""

from datetime import UTC, datetime, timedelta

from shorts_scheduler.db import Database
from shorts_scheduler.pipeline import PipelineListener
from shorts_scheduler.scheduler import to_iso


class RecordingListener(PipelineListener):
    def __init__(self):
        self.logs: list[tuple[str, str]] = []
        self.finished: list[tuple[int, bool]] = []

    def log(self, level, message):
        self.logs.append((level, message))

    def video_finished(self, video_id, ok):
        self.finished.append((video_id, ok))


def make_db(tmp_path, channels=1, per_channel=2, past_for=()):
    """A database with `channels` channels, each with `per_channel` planned videos (real files).

    Video i of channel c is published 2 h + i h from now, unless its global index is in `past_for`
    (then it is in the past, which the pipeline must refuse to upload)."""
    db = Database(tmp_path / "t.db")
    folder = tmp_path / "videos"
    folder.mkdir()
    future = datetime.now(UTC) + timedelta(hours=2)
    n = 0
    ids = []
    for c in range(channels):
        acc = db.upsert_account(f"UC{c}", f"Channel {c}", f"token{c}.json")
        db.set_account_slots(acc, ["12:00"])
        for i in range(per_channel):
            path = folder / f"v{n}.mp4"
            path.write_bytes(bytes([n]) * 10)
            vid = db.add_video(str(path), f"fp{n}", f"v{n}", None, None, None)
            db.set_assignments({vid: acc})
            when = datetime.now(UTC) - timedelta(hours=1) if n in past_for else future + timedelta(hours=i)
            db.set_publish_times({vid: to_iso(when)})
            ids.append(vid)
            n += 1
    return db, folder, ids
