"""Plain data types shared by the database, the scheduler and the upload pipeline."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

STATUS_NEW = "new"              # known, no channel assigned yet
STATUS_PLANNED = "planned"      # has a channel and a publish time
STATUS_UPLOADING = "uploading"
STATUS_SCHEDULED = "scheduled"  # uploaded to YouTube, YouTube publishes it at publishAt
STATUS_FAILED = "failed"
STATUS_REMOVED = "removed"      # dropped from the list by the user; a rescan does not bring it back

PENDING_STATUSES = (STATUS_NEW, STATUS_PLANNED, STATUS_FAILED)

STATUS_LABELS = {
    STATUS_NEW: "New",
    STATUS_PLANNED: "Planned",
    STATUS_UPLOADING: "Uploading...",
    STATUS_SCHEDULED: "Scheduled",
    STATUS_FAILED: "Failed",
    STATUS_REMOVED: "Removed",
}

DEFAULT_SETTINGS = {
    "source": "local",           # local | drive
    "folder": "",
    "drive_links": "",           # pasted links to Drive files / folders
    "drive_email": "",
    "title_mode": "shared",      # shared | per_video
    "shared_title": "{file}",
    "desc_mode": "shared",       # shared | per_video
    "shared_desc": "",
    "tags": "",
    "add_shorts_tag": "1",
    "made_for_kids": "0",
    "category_id": "22",
    "start_date": "",
    "dry_run": "0",
    "daily_limit": "100",
    "parallel": "3",             # how many channels upload at the same time
}


@dataclass
class Account:
    id: int
    channel_id: str
    channel_title: str
    token_file: str
    slots: list[str]
    enabled: bool
    needs_reauth: bool


@dataclass
class Video:
    id: int
    path: str
    fingerprint: str
    title: str
    description: str
    duration: float | None
    width: int | None
    height: int | None
    account_id: int | None
    publish_at: str | None
    status: str
    youtube_id: str | None
    error: str | None
    uploaded_at: str | None
    drive_id: str | None = None  # set for videos that come from Google Drive (path is then the file name)

    @property
    def filename(self) -> str:
        return Path(self.path).name

    @property
    def stem(self) -> str:
        return Path(self.path).stem

    @property
    def label(self) -> str:
        """Name for tables; videos from Google Drive get a "(Drive)" suffix."""
        return f"{self.filename} (Drive)" if self.drive_id else self.filename
