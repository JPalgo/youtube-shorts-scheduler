import hashlib
import json
from datetime import UTC, datetime, timedelta

import httplib2
import pytest
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import HttpMockSequence

from shorts_scheduler import auth, config, drive
from shorts_scheduler.db import Database
from shorts_scheduler.drive import DriveFile, parse_ids, resolve
from shorts_scheduler.models import STATUS_PLANNED, STATUS_SCHEDULED
from shorts_scheduler.pipeline import DRIVE_REAUTH, UploadPipeline
from shorts_scheduler.scanner import fingerprint, scan_drive, scan_folder
from shorts_scheduler.scheduler import to_iso
from shorts_scheduler.uploaders import FakeUploaderProvider

FILE_A = "1AbCdEfGhIjKlMnOpQrStUvWxYz012345"
FILE_B = "1BbCdEfGhIjKlMnOpQrStUvWxYz012345"
FOLDER = "1FoLdErGhIjKlMnOpQrStUvWxYz012345"


# ---------- links ----------


def test_parse_ids_mixed_bulk_paste():
    text = f"""
    https://drive.google.com/file/d/{FILE_A}/view?usp=sharing
    https://drive.google.com/drive/u/0/folders/{FOLDER}?usp=drive_link,
    https://drive.google.com/open?id={FILE_B} https://drive.google.com/file/d/{FILE_A}/view
    some text, https://example.com/page
    https://drive.google.com/uc?id={FILE_B}&export=download
    """
    assert parse_ids(text) == [FILE_A, FOLDER, FILE_B]


def test_parse_ids_raw_id_and_noise():
    assert parse_ids(f"{FILE_A}; short_word") == [FILE_A]
    assert parse_ids("") == []


def test_parse_twenty_links():
    ids = [f"1{i:02d}xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx" for i in range(20)]
    text = "\n".join(f"https://drive.google.com/file/d/{i}/view?usp=sharing" for i in ids)
    assert parse_ids(text) == ids


# ---------- resolving links ----------


def http_error(status):
    return HttpError(
        httplib2.Response({"status": status}),
        json.dumps({"error": {"message": "nope", "errors": [{"reason": "notFound"}]}}).encode(),
    )


class _Exec:
    def __init__(self, fn):
        self.fn = fn

    def execute(self):
        return self.fn()


class FakeDrive:
    def __init__(self, meta, children):
        self.meta, self.children = meta, children

    def files(self):
        return self

    def get(self, fileId, **_):
        def run():
            if fileId not in self.meta:
                raise http_error(404)
            return self.meta[fileId]

        return _Exec(run)

    def list(self, q, **_):
        folder_id = q.split("'")[1]
        return _Exec(lambda: {"files": self.children.get(folder_id, [])})


def video(id, name, md5):
    return {
        "id": id,
        "name": name,
        "mimeType": "video/mp4",
        "md5Checksum": md5,
        "size": "100",
        "videoMediaMetadata": {"width": 1080, "height": 1920, "durationMillis": "45000"},
    }


def test_resolve_files_folders_and_problems():
    svc = FakeDrive(
        meta={
            FILE_A: video(FILE_A, "a.mp4", "md5a"),
            FOLDER: {"id": FOLDER, "name": "Shorts", "mimeType": drive.FOLDER_MIME},
            "DOC": {"id": "DOC", "name": "notes", "mimeType": "application/pdf"},
            "TRASH": {**video("TRASH", "old.mp4", "md5t"), "trashed": True},
        },
        children={
            FOLDER: [
                video(FILE_A, "a.mp4", "md5a"),
                video("C", "c.mov", "md5c"),
                {"id": "P", "name": "cover.png", "mimeType": "image/png"},
            ]
        },
    )
    r = resolve(svc, [FILE_A, FOLDER, "DOC", "MISSING", "TRASH"])
    assert [f.id for f in r.files] == [FILE_A, "C"]  # A counts once, even though it is linked twice
    assert r.folders == 1
    assert r.files[0].duration == 45.0 and r.files[0].height == 1920
    assert len(r.problems) == 3
    assert any("not a video" in p for p in r.problems)
    assert any("trash" in p for p in r.problems)
    assert any("Not found" in p for p in r.problems)


def test_scan_drive_dedup_and_published(tmp_path):
    db = Database(tmp_path / "t.db")
    files = [
        DriveFile("id1", "a.mp4", "md5a", 1, 30.0, 1080, 1920),
        DriveFile("id2", "a_copy.mp4", "md5a", 1, 30.0, 1080, 1920),  # same content
        DriveFile("id3", "b/c.mp4", None, 1, None, None, None),  # no md5, "/" in the name
    ]
    r = scan_drive(db, files)
    assert r.added == 2 and r.duplicates == ["a_copy.mp4"]
    videos = {v.drive_id: v for v in db.pending_videos()}
    assert videos["id3"].fingerprint == "drive:id3"
    assert videos["id3"].path == "b_c.mp4"
    assert videos["id1"].label == "a.mp4 (Drive)"

    db.mark_scheduled(videos["id1"].id, "yt", "a.mp4", "a")
    r = scan_drive(db, files)
    assert r.already_published == ["a.mp4"]


def test_local_and_drive_share_fingerprint(tmp_path):
    """A video uploaded from the local disk does not come back when it shows up on Drive."""
    db = Database(tmp_path / "t.db")
    folder = tmp_path / "f"
    folder.mkdir()
    (folder / "x.mp4").write_bytes(b"video content")
    scan_folder(db, folder)
    v = db.pending_videos()[0]
    assert v.fingerprint == hashlib.md5(b"video content").hexdigest() == fingerprint(folder / "x.mp4")
    db.mark_scheduled(v.id, "yt", v.path, "x")
    r = scan_drive(db, [DriveFile("d1", "x.mp4", v.fingerprint, 11, None, None, None)])
    assert r.already_published == ["x.mp4"] and r.added == 0


# ---------- download ----------


def drive_with_media(content: bytes):
    http = HttpMockSequence(
        [({"status": "200", "content-range": f"bytes 0-{len(content) - 1}/{len(content)}"}, content)]
    )
    return build("drive", "v3", http=http)


def test_download_verifies_md5(tmp_path):
    dest = tmp_path / "cache" / "f.mp4"
    progress = []
    drive.download(
        drive_with_media(b"hello"), "fid", dest, hashlib.md5(b"hello").hexdigest(), on_progress=progress.append
    )
    assert dest.read_bytes() == b"hello"
    assert progress[-1] == 1.0


def test_download_rejects_corrupted(tmp_path):
    with pytest.raises(drive.DriveError, match="MD5"):
        drive.download(drive_with_media(b"hello"), "fid", tmp_path / "f.mp4", "wrong_checksum")


# ---------- uploading a Drive video through the pipeline ----------


class FakeDriveSource:
    def __init__(self, error=None):
        self.error = error
        self.downloads = []

    def download(self, video, dest, on_progress=None, should_cancel=None):
        if self.error:
            raise self.error
        self.downloads.append((video.drive_id, video.fingerprint))
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"x")

    def close(self):
        pass


def _drive_video(tmp_path):
    db = Database(tmp_path / "t.db")
    acc = db.upsert_account("UC1", "Channel", "token.json")
    vid = db.add_video("video.mp4", "md5x", "video", None, None, None, drive_id="DRIVEID")
    db.set_assignments({vid: acc})
    db.set_publish_times({vid: to_iso(datetime.now(UTC) + timedelta(hours=2))})
    return db, vid


def test_pipeline_uploads_drive_video_and_cleans_cache(tmp_path):
    cache = tmp_path / "cache"
    db, vid = _drive_video(tmp_path)
    source = FakeDriveSource()
    provider = FakeUploaderProvider()
    UploadPipeline(db, provider, drive_source=source, cache_dir=cache).run()

    v = db.get_video(vid)
    assert (v.status, v.youtube_id, v.path) == (STATUS_SCHEDULED, "fake0001", "video.mp4")
    assert source.downloads == [("DRIVEID", "md5x")]
    assert provider.uploads[0].path.parent == cache
    assert list(cache.iterdir()) == []  # the local copy is removed


def test_pipeline_drive_reauth_postpones(tmp_path):
    db, vid = _drive_video(tmp_path)
    source = FakeDriveSource(error=auth.ReauthRequired("no token"))
    UploadPipeline(db, FakeUploaderProvider(), drive_source=source, cache_dir=tmp_path / "cache").run()
    v = db.get_video(vid)
    assert v.status == STATUS_PLANNED and v.error == DRIVE_REAUTH


def test_pipeline_drive_download_error_fails_video(tmp_path):
    db, vid = _drive_video(tmp_path)
    source = FakeDriveSource(error=drive.DriveError("corrupted"))
    UploadPipeline(db, FakeUploaderProvider(), drive_source=source, cache_dir=tmp_path / "cache").run()
    v = db.get_video(vid)
    assert v.status == "failed" and "corrupted" in v.error


def test_dry_run_does_not_download_from_drive(tmp_path):
    db, vid = _drive_video(tmp_path)
    source = FakeDriveSource()
    UploadPipeline(db, dry_run=True, drive_source=source, cache_dir=tmp_path / "cache").run()
    assert source.downloads == []
    assert db.get_video(vid).status == STATUS_PLANNED


# ---------- schema migration ----------


def test_old_database_gets_drive_column(tmp_path):
    import sqlite3

    path = tmp_path / "old.db"
    con = sqlite3.connect(path)
    con.execute(
        "CREATE TABLE videos (id INTEGER PRIMARY KEY, path TEXT NOT NULL, fingerprint TEXT UNIQUE NOT NULL, "
        "title TEXT NOT NULL DEFAULT '', description TEXT NOT NULL DEFAULT '', duration REAL, width INTEGER, "
        "height INTEGER, account_id INTEGER, publish_at TEXT, status TEXT NOT NULL DEFAULT 'new', "
        "youtube_id TEXT, error TEXT, uploaded_at TEXT)"
    )
    con.execute("INSERT INTO videos(path, fingerprint) VALUES('a.mp4', 'fp')")
    con.commit()
    con.close()
    db = Database(path)
    assert db.pending_videos()[0].drive_id is None
    db.add_video("b.mp4", "fp2", "b", None, None, None, drive_id="X")


def test_cache_dir_defaults_to_data_dir():
    assert config.paths().cache_dir.name == "cache"
