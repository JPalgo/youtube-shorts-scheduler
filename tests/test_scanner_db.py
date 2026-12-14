import hashlib
import shutil

from shorts_scheduler.db import Database
from shorts_scheduler.models import STATUS_NEW, STATUS_PLANNED, STATUS_REMOVED
from shorts_scheduler.scanner import fingerprint, move_to_published, scan_folder


def make_folder(tmp_path):
    folder = tmp_path / "videos"
    folder.mkdir()
    (folder / "a.mp4").write_bytes(b"A" * 100)
    (folder / "b.mp4").write_bytes(b"B" * 3_000_000)
    (folder / "notes.txt").write_text("not a video")
    return folder


def test_fingerprint_is_md5_of_content(tmp_path):
    f = tmp_path / "x.mp4"
    f.write_bytes(b"video content")
    assert fingerprint(f) == hashlib.md5(b"video content").hexdigest()


def test_scan_rename_duplicates_and_removal(tmp_path):
    db = Database(tmp_path / "t.db")
    folder = make_folder(tmp_path)

    r = scan_folder(db, folder)
    assert r.added == 2
    assert {v.filename for v in db.pending_videos()} == {"a.mp4", "b.mp4"}

    # renaming a file does not create a new video
    (folder / "a.mp4").rename(folder / "a2.mp4")
    r = scan_folder(db, folder)
    assert (r.added, r.updated) == (0, 1)

    # a copy of the same video is detected
    shutil.copy(folder / "b.mp4", folder / "b_copy.mp4")
    r = scan_folder(db, folder)
    assert r.duplicates == ["b_copy.mp4"]
    assert len(db.pending_videos()) == 2

    # an uploaded video never comes back to the queue
    b = db.get_video_by_fingerprint(fingerprint(folder / "b.mp4"))
    db.mark_scheduled(b.id, "yt123", str(folder / "b.mp4"), "b")
    r = scan_folder(db, folder)
    assert "b.mp4" in r.already_published
    assert [v.filename for v in db.pending_videos()] == ["a2.mp4"]

    # a deleted file disappears from the list
    (folder / "a2.mp4").unlink()
    r = scan_folder(db, folder)
    assert r.removed == 1
    assert db.pending_videos() == []


def test_removed_video_does_not_come_back_on_rescan(tmp_path):
    db = Database(tmp_path / "t.db")
    folder = tmp_path / "f"
    folder.mkdir()
    for name in ("a.mp4", "b.mp4"):
        (folder / name).write_bytes(name.encode())
    scan_folder(db, folder)
    a = next(v for v in db.pending_videos() if v.filename == "a.mp4")

    db.remove_videos([a.id])
    assert [v.filename for v in db.pending_videos()] == ["b.mp4"]
    assert db.get_video(a.id).status == STATUS_REMOVED

    r = scan_folder(db, folder)
    assert r.skipped_removed == 1 and r.added == 0

    assert db.removed_count() == 1
    db.restore_removed()
    assert sorted(v.filename for v in db.pending_videos()) == ["a.mp4", "b.mp4"]


def test_remove_does_not_touch_uploaded(tmp_path):
    db = Database(tmp_path / "t.db")
    vid = db.add_video("x.mp4", "fp", "x", None, None, None)
    db.mark_scheduled(vid, "yt", "x.mp4", "x")
    db.remove_videos([vid])
    assert db.get_video(vid).status == "scheduled"


def test_move_to_published_avoids_overwrite(tmp_path):
    folder = make_folder(tmp_path)
    first = move_to_published(folder / "a.mp4", folder, 'Channel: "Test"')
    assert first.parent.name == "Channel_ _Test_"
    (folder / "a.mp4").write_bytes(b"other")
    second = move_to_published(folder / "a.mp4", folder, 'Channel: "Test"')
    assert second.name == "a (1).mp4"
    assert first.exists() and second.exists()


def test_delete_account_returns_videos_to_pool(tmp_path):
    db = Database(tmp_path / "t.db")
    acc = db.upsert_account("UC1", "Channel 1", "t.json")
    vid = db.add_video("x.mp4", "fp1", "x", None, None, None)
    db.set_assignments({vid: acc})
    db.set_publish_times({vid: "2026-10-15T10:00:00Z"})
    assert db.get_video(vid).status == STATUS_PLANNED

    db.delete_account(acc)
    v = db.get_video(vid)
    assert (v.status, v.account_id, v.publish_at) == (STATUS_NEW, None, None)


def test_upsert_account_clears_reauth(tmp_path):
    db = Database(tmp_path / "t.db")
    acc = db.upsert_account("UC1", "Old name", "t.json")
    db.set_account_reauth(acc, True)
    assert db.upsert_account("UC1", "New name", "t.json") == acc
    a = db.get_account(acc)
    assert (a.channel_title, a.needs_reauth) == ("New name", False)


def test_reset_stuck_uploads_flags_them_for_review(tmp_path):
    db = Database(tmp_path / "t.db")
    vid = db.add_video("x.mp4", "fp", "x", None, None, None)
    db.mark_uploading(vid)
    assert db.reset_stuck_uploads() == 1
    v = db.get_video(vid)
    assert v.status == "failed" and "YouTube Studio" in v.error


def test_daily_counter(tmp_path):
    db = Database(tmp_path / "t.db")
    assert db.quota_today() == 0
    db.increment_quota()
    db.increment_quota()
    assert db.quota_today() == 2
