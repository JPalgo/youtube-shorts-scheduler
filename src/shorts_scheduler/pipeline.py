"""The upload pipeline: one queue per channel, several channels in parallel, one video per channel at a time.

It is independent of Qt. The GUI wraps it in a thread (see ``gui/worker.py``); tests and the CLI call
``UploadPipeline.run()`` directly with a ``FakeUploaderProvider``.
"""

from __future__ import annotations

import contextlib
import threading
import traceback
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from . import auth, config, metadata, scanner, scheduler, youtube_api
from .db import Database
from .models import STATUS_PLANNED, Account, Video
from .uploaders import DriveSource, FakeUploaderProvider, UploaderProvider, VideoSource

DRIVE_REAUTH = "The Google Drive account must sign in again (Videos tab)."
ACCOUNT_REAUTH = "The channel must sign in again (Channels tab)."

PHASE_DOWNLOAD = "Downloading from Drive"
PHASE_UPLOAD = "Uploading"


class PipelineListener:
    """Receives progress events. The default implementation ignores everything."""

    def log(self, level: str, message: str) -> None: ...
    def phase(self, video_id: int, phase: str) -> None: ...
    def progress(self, video_id: int, fraction: float) -> None: ...
    def video_finished(self, video_id: int, ok: bool) -> None: ...
    def overall(self, done: int, total: int) -> None: ...


@dataclass
class RunSummary:
    done: int
    total: int
    stopped: bool
    dry_run: bool


class UploadPipeline:
    def __init__(
        self,
        db: Database,
        provider: UploaderProvider | None = None,
        *,
        drive_source: VideoSource | None = None,
        listener: PipelineListener | None = None,
        dry_run: bool = False,
        cache_dir: Path | None = None,
    ):
        self.db = db
        self.dry_run = dry_run
        # A dry run never talks to Google: whatever provider was passed is ignored on purpose.
        self.provider: UploaderProvider = FakeUploaderProvider() if dry_run else provider
        if self.provider is None:
            raise ValueError("A real run needs an uploader provider.")
        self.drive_source: VideoSource = drive_source or DriveSource()
        self.listener = listener or PipelineListener()
        self.cache_dir = cache_dir
        self._stop = False  # the user pressed Stop
        self._halt = False  # API quota exhausted: stop starting new videos on every channel
        self._lock = threading.Lock()
        self._in_flight = 0  # uploads in progress (they count against the daily limit)
        self._done = 0
        self._total = 0
        self._drive_blocked: str | None = None

    def request_stop(self) -> None:
        self._stop = True

    # ---------- helpers ----------

    def _log(self, level: str, message: str) -> None:
        self.db.add_event(level, message)
        self.listener.log(level, message)

    def _fail(self, video: Video, message: str) -> None:
        self.db.mark_failed(video.id, message)
        self._log("ERROR", f"FAILED {video.filename}: {message}")
        self.listener.video_finished(video.id, False)

    def _postpone(self, video: Video, message: str) -> None:
        """The problem is with the channel, not the video: the video stays planned for the next attempt."""
        self.db.mark_planned(video.id, message)
        self.listener.video_finished(video.id, False)

    def _count_done(self) -> None:
        with self._lock:
            self._done += 1
            self.listener.overall(self._done, self._total)

    def _reserve_quota(self, limit: int) -> bool:
        with self._lock:
            if self.db.quota_today() + self._in_flight >= limit:
                return False
            self._in_flight += 1
            return True

    def _release_quota(self, uploaded: bool) -> None:
        with self._lock:
            if uploaded:
                self.db.increment_quota()
            self._in_flight -= 1

    def _should_stop(self) -> bool:
        """Do not start another video."""
        return self._stop or self._halt

    def _user_stopped(self) -> bool:
        """Interrupt a running video: only when the user asks. An exhausted quota (_halt) does not abort
        uploads that are already running, it only prevents new ones."""
        return self._stop

    # ---------- main loop ----------

    def run(self) -> RunSummary:
        try:
            self._run()
        except Exception as e:  # last line of defence: an error must not kill the application
            self._log("ERROR", f"Unexpected error: {e}\n{traceback.format_exc()}")
        return RunSummary(self._done, self._total, self._stop, self.dry_run)

    def _run(self) -> None:
        settings = self.db.get_settings()
        parallel = max(1, int(settings.get("parallel") or 1))

        cache_dir = self.cache_dir or config.paths().cache_dir
        self.cache_dir = cache_dir
        if cache_dir.exists():  # leftovers of an interrupted download
            for leftover in cache_dir.iterdir():
                with contextlib.suppress(OSError):
                    leftover.unlink(missing_ok=True)

        videos = [v for v in self.db.pending_videos() if v.account_id is not None and v.publish_at]
        videos.sort(key=lambda v: v.publish_at)
        queues: dict[int, list[Video]] = {}
        for v in videos:
            queues.setdefault(v.account_id, []).append(v)
        self._total = len(videos)
        workers = min(parallel, len(queues)) or 1

        self._log(
            "INFO",
            f"Start: {self._total} videos on {len(queues)} channels, {workers} at a time"
            + (" (DRY RUN: nothing is sent)" if self.dry_run else ""),
        )
        self.listener.overall(0, self._total)

        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="upload") as pool:
            futures = [
                pool.submit(self._run_account, account_id, queue, settings) for account_id, queue in queues.items()
            ]
            for f in futures:
                try:
                    f.result()
                except Exception as e:
                    self._log("ERROR", f"Unexpected queue error: {e}\n{traceback.format_exc()}")

        if self._stop:
            self._log("WARN", "Stopped on request.")
        self.listener.overall(self._done, self._total)
        self._log("INFO", f"Finished: {'checked' if self.dry_run else 'uploaded'} {self._done} of {self._total}.")
        self.drive_source.close()

    def _run_account(self, account_id: int, queue: list[Video], settings: dict) -> None:
        """The queue of one channel: videos one after another."""
        account = self.db.get_account(account_id)
        if account is None:
            for video in queue:
                self._fail(video, "The channel was deleted.")
            return
        ctx = {"uploader": None, "blocked": None}
        try:
            for video in queue:
                if self._should_stop():
                    return
                if not self._process(video, account, settings, ctx):
                    return
        except Exception as error:
            self._log("ERROR", f"Queue error for {account.channel_title}: {error}")
            for video in queue:
                current = self.db.get_video(video.id)
                if current is not None and current.status == STATUS_PLANNED:
                    self._fail(video, f"Channel connection error: {error}")
        finally:
            if ctx["uploader"] is not None:
                ctx["uploader"].close()

    def _process(self, video: Video, account: Account, settings: dict, ctx: dict) -> bool:
        """Handles one video. Returns False when the queue of this channel must stop."""
        limit = int(settings.get("daily_limit") or config.DEFAULT_DAILY_UPLOAD_LIMIT)

        if ctx["blocked"]:
            self._postpone(video, ctx["blocked"])
            return True
        if not account.enabled:
            ctx["blocked"] = "The channel is disabled."
            self._postpone(video, ctx["blocked"])
            return True
        if account.needs_reauth:
            ctx["blocked"] = ACCOUNT_REAUTH
            self._postpone(video, ctx["blocked"])
            return True

        from_drive = video.drive_id is not None
        if from_drive and self._drive_blocked:
            self._postpone(video, self._drive_blocked)
            return True
        if not from_drive and not Path(video.path).exists():
            self._fail(video, "File not found: scan the folder again.")
            return True
        if not scheduler.is_safe_to_upload(video.publish_at):
            self._fail(
                video,
                f"Publish time {scheduler.format_local(video.publish_at)} has passed or is too "
                "close: recompute the schedule.",
            )
            return True

        meta = metadata.resolve(video, settings, account.channel_title)
        problems = metadata.validate(meta)
        if problems:
            self._fail(video, "; ".join(problems))
            return True

        when = scheduler.format_local(video.publish_at)
        if self.dry_run:
            return self._process_dry_run(video, account, settings, meta, when, from_drive)

        if not self._reserve_quota(limit):
            if not self._halt:
                self._halt = True
                self._log("WARN", f"Daily limit of {limit} uploads reached. Upload the rest tomorrow.")
            return False

        uploaded = False
        file_path = Path(video.path)
        try:
            try:
                if ctx["uploader"] is None:
                    ctx["uploader"] = self.provider.open(account)
            except auth.ReauthRequired as e:
                self.db.set_account_reauth(account.id, True)
                ctx["blocked"] = ACCOUNT_REAUTH
                self._log("ERROR", f"{account.channel_title}: {e}")
                self._postpone(video, ACCOUNT_REAUTH)
                return True
            except Exception as e:
                self._fail(video, f"Cannot connect to the channel: {e}")
                return True

            if from_drive:
                try:
                    file_path = self._download(video)
                except auth.ReauthRequired as e:
                    self._drive_blocked = DRIVE_REAUTH
                    self._log("ERROR", f"Google Drive: {e}")
                    self._postpone(video, DRIVE_REAUTH)
                    return True
                except youtube_api.Cancelled:
                    self.db.mark_planned(video.id)
                    self.listener.video_finished(video.id, False)
                    return False
                except Exception as e:
                    self._fail(video, f"Drive download: {e}")
                    return True

            self.db.mark_uploading(video.id)
            self.listener.phase(video.id, PHASE_UPLOAD)
            self._log("INFO", f"Uploading {video.filename} -> {account.channel_title}...")
            body = youtube_api.build_body(
                meta, settings.get("category_id") or "22", video.publish_at, settings.get("made_for_kids") == "1"
            )
            try:
                youtube_id = ctx["uploader"].upload(
                    file_path,
                    body,
                    on_progress=lambda p, vid=video.id: self.listener.progress(vid, p),
                    should_cancel=self._user_stopped,
                )
            except youtube_api.Cancelled:
                self.db.mark_planned(video.id)
                self.listener.video_finished(video.id, False)
                return False
            except youtube_api.QuotaExceeded as e:
                self._halt = True
                self._postpone(video, str(e))
                self._log("ERROR", str(e))
                return False
            except youtube_api.UploadLimitExceeded as e:
                ctx["blocked"] = str(e)
                self._postpone(video, str(e))
                self._log("ERROR", f"{account.channel_title}: {e}")
                return True
            except youtube_api.AuthFailed as e:
                self.db.set_account_reauth(account.id, True)
                ctx["blocked"] = ACCOUNT_REAUTH
                self._postpone(video, ACCOUNT_REAUTH)
                self._log("ERROR", f"{account.channel_title}: {e}")
                return True
            except Exception as e:
                self._fail(video, str(e))
                return True

            uploaded = True
            final_path = video.path
            if not from_drive:  # nothing is changed on Drive (read-only access)
                try:
                    final_path = str(scanner.move_to_published(file_path, file_path.parent, account.channel_title))
                except OSError as e:
                    self._log("WARN", f"Uploaded, but moving {video.filename} failed: {e}")
            self.db.mark_scheduled(video.id, youtube_id, final_path, meta.title)
            self._log(
                "OK",
                f"Uploaded {video.filename} -> {account.channel_title}, publishes {when}: "
                f"https://youtu.be/{youtube_id}",
            )
            self.listener.video_finished(video.id, True)
            self._count_done()
            return True
        finally:
            self._release_quota(uploaded)
            if from_drive and file_path != Path(video.path):
                file_path.unlink(missing_ok=True)

    def _process_dry_run(
        self, video: Video, account: Account, settings: dict, meta, when: str, from_drive: bool
    ) -> bool:
        """Runs every check and the fake upload, but leaves the database and the files untouched."""
        uploader = self.provider.open(account)
        try:
            body = youtube_api.build_body(
                meta, settings.get("category_id") or "22", video.publish_at, settings.get("made_for_kids") == "1"
            )
            uploader.upload(
                Path(video.path),
                body,
                on_progress=lambda p, vid=video.id: self.listener.progress(vid, p),
                should_cancel=self._user_stopped,
            )
        except youtube_api.Cancelled:
            return False
        except youtube_api.UploadError as e:
            self._log("ERROR", f"[DRY RUN] {video.filename}: {e}")
            self.listener.video_finished(video.id, False)
            return True
        finally:
            uploader.close()
        source = " (from Drive)" if from_drive else ""
        self._log(
            "INFO",
            f'[DRY RUN] {video.filename}{source} -> {account.channel_title}, publishes {when}, title: "{meta.title}"',
        )
        self.listener.video_finished(video.id, True)
        self._count_done()
        return True

    def _download(self, video: Video) -> Path:
        """Downloads a Drive video into the cache directory. Raises ReauthRequired / Cancelled / DriveError."""
        dest = self.cache_dir / f"{video.drive_id}{Path(video.path).suffix.lower() or '.mp4'}"
        self.listener.phase(video.id, PHASE_DOWNLOAD)
        try:
            self.drive_source.download(
                video,
                dest,
                on_progress=lambda p, vid=video.id: self.listener.progress(vid, p),
                should_cancel=self._user_stopped,
            )
        except BaseException:
            dest.unlink(missing_ok=True)
            raise
        return dest
