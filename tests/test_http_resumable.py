"""A real resumable upload through httplib2 to a local server that behaves like YouTube (HTTP 308 between
chunks). Guards against the "Redirected but the response is missing a Location" error."""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from importlib import resources

import httplib2
import pytest
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build_from_document

from shorts_scheduler import auth, config, youtube_api
from shorts_scheduler.metadata import Metadata


class FakeYouTube(BaseHTTPRequestHandler):
    received = 0
    insert_body = None

    def log_message(self, *args):
        pass

    def do_POST(self):  # start of the upload session
        length = int(self.headers.get("Content-Length", 0))
        FakeYouTube.insert_body = json.loads(self.rfile.read(length) or b"{}")
        self.send_response(200)
        self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/session")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_PUT(self):  # next chunks
        length = int(self.headers.get("Content-Length", 0))
        self.rfile.read(length)
        total = int(self.headers["Content-Range"].split("/")[1])
        FakeYouTube.received += length
        if FakeYouTube.received < total:
            self.send_response(308)  # "Resume Incomplete" without a Location header
            self.send_header("Range", f"bytes=0-{FakeYouTube.received - 1}")
            self.send_header("Content-Length", "0")
            self.end_headers()
        else:
            body = json.dumps({"id": "vid123"}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)


@pytest.fixture
def server():
    FakeYouTube.received = 0
    srv = HTTPServer(("127.0.0.1", 0), FakeYouTube)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    srv.shutdown()


def local_youtube(port: int):
    doc = json.loads(
        resources.files("googleapiclient")
        .joinpath("discovery_cache/documents/youtube.v3.json")
        .read_text(encoding="utf-8")
    )
    doc["rootUrl"] = f"http://127.0.0.1:{port}/"
    return build_from_document(doc, http=auth.make_http(Credentials(token="test")))


def test_multi_chunk_upload_with_308(server, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "UPLOAD_CHUNK_SIZE", 256 * 1024)
    video = tmp_path / "v.mp4"
    video.write_bytes(b"x" * (700 * 1024))  # 3 chunks -> two 308 responses
    body = youtube_api.build_body(Metadata("Title", "Description", []), "22", "2026-10-15T10:00:00Z", False)
    progress = []

    vid = youtube_api.upload_video(
        local_youtube(server.server_port), video, body, on_progress=progress.append, sleep=lambda s: None
    )

    assert vid == "vid123"
    assert FakeYouTube.received == 700 * 1024
    assert FakeYouTube.insert_body["status"]["publishAt"] == "2026-10-15T10:00:00Z"
    assert len(progress) >= 3 and progress[-1] == 1.0


def test_plain_httplib2_would_fail_on_308(server):
    """Proof that the problem is real: a bare httplib2 client treats 308 as a redirect."""
    url = f"http://127.0.0.1:{server.server_port}/session"
    headers = {"Content-Range": "bytes 0-0/10", "Content-Length": "1"}
    with pytest.raises(httplib2.RedirectMissingLocation):
        httplib2.Http().request(url, "PUT", body=b"x", headers=headers)
    resp, _ = auth.make_http(Credentials(token="t")).request(url, "PUT", body=b"x", headers=headers)
    assert resp.status == 308
