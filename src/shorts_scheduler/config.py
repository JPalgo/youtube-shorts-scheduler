"""Paths and constants.

Runtime data (SQLite database, OAuth tokens, download cache) lives in one data directory.
Override it with the ``SHORTS_SCHEDULER_HOME`` environment variable; the default is
``~/.shorts-scheduler``. The Google OAuth client file is expected at ``<data dir>/client_secret.json``.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

APP_NAME = "Shorts Scheduler"

SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
]
DRIVE_SCOPES = ["https://www.googleapis.com/auth/drive.readonly"]

# Time zone used to interpret the publishing hours typed into the UI (IANA name).
# Override with SHORTS_SCHEDULER_TZ, for example "Europe/Warsaw".
LOCAL_TZ = os.environ.get("SHORTS_SCHEDULER_TZ", "UTC")
# YouTube API quotas reset at midnight Pacific time.
QUOTA_TZ = "America/Los_Angeles"

VIDEO_EXTENSIONS = {".mp4", ".mov", ".webm", ".mkv", ".avi", ".m4v"}
PUBLISHED_SUBDIR = "published"

# Slots closer than this to "now" are skipped when planning.
PLAN_BUFFER_MIN = 30
# Videos beyond the configured hours of an account get a random time of the same day, between the
# first and the last hour of that account, on a RANDOM_STEP_MIN grid and at least RANDOM_GAP_MIN apart
# from every other video of the account. The next day is used only when the window is full.
RANDOM_STEP_MIN = 5
RANDOM_GAP_MIN = 10
# publishAt in the past would publish immediately, so right before an upload it must be at least
# this many minutes in the future.
UPLOAD_SAFETY_MIN = 15

# Conservative default: the YouTube Data API quota of a project is shared by all its channels and a
# videos.insert call is expensive, so the real number of uploads per day is often small. Raise it only
# if your project has been granted more quota.
DEFAULT_DAILY_UPLOAD_LIMIT = 6
MAX_TITLE_LEN = 100
MAX_DESC_BYTES = 5000
MAX_TAGS_LEN = 500
SHORTS_MAX_SECONDS = 180

UPLOAD_CHUNK_SIZE = 8 * 1024 * 1024
MAX_RETRIES = 5
HTTP_TIMEOUT = 300
OAUTH_TIMEOUT = 300

# YouTube category ids offered in the UI.
CATEGORIES = {
    "22": "People & Blogs",
    "24": "Entertainment",
    "23": "Comedy",
    "20": "Gaming",
    "17": "Sports",
    "10": "Music",
    "1": "Film & Animation",
    "2": "Autos & Vehicles",
    "15": "Pets & Animals",
    "19": "Travel & Events",
    "26": "Howto & Style",
    "27": "Education",
    "28": "Science & Technology",
    "25": "News & Politics",
    "29": "Nonprofits & Activism",
}


@dataclass(frozen=True)
class Paths:
    data_dir: Path

    @property
    def tokens_dir(self) -> Path:
        return self.data_dir / "tokens"

    @property
    def cache_dir(self) -> Path:
        """Videos downloaded from Google Drive live here only while they are being uploaded."""
        return self.data_dir / "cache"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "scheduler.db"

    @property
    def client_secret_path(self) -> Path:
        return self.data_dir / "client_secret.json"

    def ensure(self) -> None:
        self.tokens_dir.mkdir(parents=True, exist_ok=True)


def paths() -> Paths:
    """Resolved on every call so tests and the demo mode can redirect it via the environment."""
    override = os.environ.get("SHORTS_SCHEDULER_HOME")
    return Paths(Path(override) if override else Path.home() / ".shorts-scheduler")
