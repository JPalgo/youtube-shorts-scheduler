import json

import httplib2
import pytest
from googleapiclient.errors import HttpError

from shorts_scheduler import config, youtube_api
from shorts_scheduler.metadata import Metadata


def http_error(status, reason=""):
    content = json.dumps({"error": {"message": "msg", "errors": [{"reason": reason}]}}).encode()
    return HttpError(httplib2.Response({"status": status}), content)


class FakeStatus:
    def __init__(self, p):
        self.p = p

    def progress(self):
        return self.p


class FakeService:
    """Imitates service.videos().insert(...).next_chunk() with a scripted sequence of steps."""

    def __init__(self, steps):
        self.steps = list(steps)
        self.body = None

    def videos(self):
        return self

    def insert(self, part, body, media_body):
        self.body = body
        return self

    def next_chunk(self):
        step = self.steps.pop(0)
        if isinstance(step, Exception):
            raise step
        return step


@pytest.fixture
def video_file(tmp_path):
    p = tmp_path / "v.mp4"
    p.write_bytes(b"x" * 1000)
    return p


def test_retries_then_succeeds_and_releases_file(video_file):
    svc = FakeService([http_error(503), (FakeStatus(0.5), None), ConnectionResetError(), (None, {"id": "abc"})])
    progress, sleeps = [], []
    vid = youtube_api.upload_video(svc, video_file, {}, on_progress=progress.append, sleep=sleeps.append)
    assert vid == "abc"
    assert progress == [0.5, 1.0]
    assert len(sleeps) == 2
    video_file.rename(video_file.with_name("moved.mp4"))  # the file is not locked any more


@pytest.mark.parametrize(
    "error, exc",
    [
        (http_error(403, "quotaExceeded"), youtube_api.QuotaExceeded),
        (http_error(400, "uploadLimitExceeded"), youtube_api.UploadLimitExceeded),
        (http_error(401, "authError"), youtube_api.AuthFailed),
        (http_error(400, "invalidTitle"), youtube_api.UploadError),
    ],
)
def test_error_classification(video_file, error, exc):
    with pytest.raises(exc):
        youtube_api.upload_video(FakeService([error]), video_file, {}, sleep=lambda s: None)


def test_gives_up_after_max_retries(video_file):
    svc = FakeService([http_error(500)] * (config.MAX_RETRIES + 1))
    with pytest.raises(youtube_api.UploadError, match="retries"):
        youtube_api.upload_video(svc, video_file, {}, sleep=lambda s: None)


def test_cancel_before_first_chunk(video_file):
    svc = FakeService([(None, {"id": "never"})])
    with pytest.raises(youtube_api.Cancelled):
        youtube_api.upload_video(svc, video_file, {}, should_cancel=lambda: True)
    assert svc.steps  # nothing was sent


def test_response_without_id_is_an_error(video_file):
    with pytest.raises(youtube_api.UploadError, match="Unexpected"):
        youtube_api.upload_video(FakeService([(None, {"kind": "x"})]), video_file, {})


def test_build_body_is_a_scheduled_private_upload():
    body = youtube_api.build_body(Metadata("T", "D", []), "24", "2026-10-15T10:00:00Z", False)
    assert body["status"]["privacyStatus"] == "private"
    assert body["status"]["publishAt"] == "2026-10-15T10:00:00Z"
    assert body["status"]["selfDeclaredMadeForKids"] is False
    assert body["snippet"]["categoryId"] == "24"
    assert "tags" not in body["snippet"]


def test_build_body_with_tags():
    body = youtube_api.build_body(Metadata("T", "D", ["a", "b"]), "22", "2026-10-15T10:00:00Z", True)
    assert body["snippet"]["tags"] == ["a", "b"]
    assert body["status"]["selfDeclaredMadeForKids"] is True
