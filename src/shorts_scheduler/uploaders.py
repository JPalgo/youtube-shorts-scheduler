"""Upload back ends behind small interfaces, so the pipeline never talks to Google directly.

* ``YouTubeUploaderProvider``: the real thing (official YouTube Data API, resumable upload).
* ``FakeUploaderProvider``: in-memory stand-in used by the dry-run mode and by the tests. It needs no
  credentials and no network, records every call, and can simulate latency and failures.
* ``DriveSource``: downloads a Google Drive video to the local cache and verifies its MD5.
"""

from __future__ import annotations

import itertools
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from . import auth, drive, youtube_api
from .models import Account, Video

ProgressCallback = Callable[[float], None]
CancelCallback = Callable[[], bool]


class Uploader(Protocol):
    def upload(
        self,
        path: Path,
        body: dict,
        on_progress: ProgressCallback | None = None,
        should_cancel: CancelCallback | None = None,
    ) -> str:
        """Uploads one video and returns its YouTube id."""

    def close(self) -> None: ...


class UploaderProvider(Protocol):
    def open(self, account: Account) -> Uploader:
        """Returns an uploader for one channel. Raises ``auth.ReauthRequired`` when it must sign in again."""


class VideoSource(Protocol):
    def download(
        self,
        video: Video,
        dest: Path,
        on_progress: ProgressCallback | None = None,
        should_cancel: CancelCallback | None = None,
    ) -> None:
        """Downloads a Drive video to `dest`. Raises ``auth.ReauthRequired`` / ``drive.DriveError``."""

    def close(self) -> None: ...


# ---------- real implementations ----------


class YouTubeUploader:
    def __init__(self, service):
        self._service = service

    def upload(self, path, body, on_progress=None, should_cancel=None) -> str:
        return youtube_api.upload_video(self._service, path, body, on_progress=on_progress, should_cancel=should_cancel)

    def close(self) -> None:
        close = getattr(self._service, "close", None)
        if close:
            close()


class YouTubeUploaderProvider:
    def open(self, account: Account) -> Uploader:
        creds = auth.load_credentials(account.token_file)
        return YouTubeUploader(youtube_api.build_service(creds))


class DriveSource:
    """Lazily creates the Drive client on the first download."""

    def __init__(self):
        self._service = None

    def download(self, video, dest, on_progress=None, should_cancel=None) -> None:
        if self._service is None:
            self._service = drive.load_service()
        expected_md5 = None if video.fingerprint.startswith("drive:") else video.fingerprint
        drive.download(
            self._service, video.drive_id, dest, expected_md5, on_progress=on_progress, should_cancel=should_cancel
        )

    def close(self) -> None:
        close = getattr(self._service, "close", None)
        if close:
            close()


# ---------- fake implementation (dry run and tests) ----------


@dataclass
class FakeUpload:
    account_id: int
    path: Path
    body: dict
    youtube_id: str


@dataclass
class FakeUploaderProvider:
    """Records uploads instead of sending them.

    delay:      seconds each simulated upload takes (to exercise the parallelism in tests)
    fail_with:  exceptions raised by the next uploads, in order (consumed one per upload)
    barrier:    every upload waits on it before it starts, which proves that N uploads really run at once
                (a sequential pipeline would make the barrier time out)
    """

    delay: float = 0.0
    barrier: threading.Barrier | None = None
    fail_with: list[Exception] = field(default_factory=list)
    uploads: list[FakeUpload] = field(default_factory=list)
    opened_for: list[int] = field(default_factory=list)
    unauthorized: set[int] = field(default_factory=set)  # account ids that must sign in again
    max_concurrent: int = 0
    max_concurrent_per_account: int = 0

    def __post_init__(self):
        self._lock = threading.Lock()
        self._ids = itertools.count(1)
        self._active_total = 0
        self._active: dict[int, int] = {}

    def open(self, account: Account) -> Uploader:
        if account.id in self.unauthorized:
            raise auth.ReauthRequired("Token expired (simulated).")
        with self._lock:
            self.opened_for.append(account.id)
        return _FakeUploader(self, account.id)

    # called by _FakeUploader
    def _begin(self, account_id: int) -> None:
        with self._lock:
            self._active_total += 1
            self._active[account_id] = self._active.get(account_id, 0) + 1
            self.max_concurrent = max(self.max_concurrent, self._active_total)
            self.max_concurrent_per_account = max(self.max_concurrent_per_account, self._active[account_id])

    def _end(self, account_id: int) -> None:
        with self._lock:
            self._active_total -= 1
            self._active[account_id] -= 1

    def _next_failure(self) -> Exception | None:
        with self._lock:
            return self.fail_with.pop(0) if self.fail_with else None

    def _record(self, account_id: int, path: Path, body: dict) -> str:
        with self._lock:
            youtube_id = f"fake{next(self._ids):04d}"
            self.uploads.append(FakeUpload(account_id, path, body, youtube_id))
            return youtube_id


class _FakeUploader:
    def __init__(self, provider: FakeUploaderProvider, account_id: int):
        self._provider = provider
        self._account_id = account_id

    def upload(self, path, body, on_progress=None, should_cancel=None) -> str:
        provider = self._provider
        provider._begin(self._account_id)
        try:
            if provider.barrier is not None:
                provider.barrier.wait()
            steps = 4
            for step in range(1, steps + 1):
                if should_cancel and should_cancel():
                    raise youtube_api.Cancelled("Upload stopped.")
                if provider.delay:
                    time.sleep(provider.delay / steps)
                if on_progress:
                    on_progress(step / steps)
            failure = provider._next_failure()
            if failure is not None:
                raise failure
            status = body.get("status", {})
            if status.get("privacyStatus") != "private" or not status.get("publishAt"):
                raise youtube_api.UploadError("Fake uploader: a scheduled upload needs private + publishAt.")
            return provider._record(self._account_id, path, body)
        finally:
            provider._end(self._account_id)

    def close(self) -> None:
        pass
