"""Google Drive ingest (read-only): links to files/folders, video listing, download with MD5 verification."""

from __future__ import annotations

import json
import random
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from google.auth.exceptions import RefreshError
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaIoBaseDownload

from . import auth, config
from .scanner import fingerprint
from .youtube_api import RETRIABLE_EXCEPTIONS, RETRIABLE_STATUS, Cancelled

FOLDER_MIME = "application/vnd.google-apps.folder"
FILE_FIELDS = "id,name,mimeType,size,md5Checksum,videoMediaMetadata,trashed"
_URL_ID_PATTERNS = (
    re.compile(r"/(?:file/d|folders|document/d)/([A-Za-z0-9_-]{10,})"),
    re.compile(r"[?&]id=([A-Za-z0-9_-]{10,})"),
)
_RAW_ID = re.compile(r"[A-Za-z0-9_-]{25,}")  # a bare id without a link; Drive ids are ~33 characters


class DriveError(Exception):
    pass


@dataclass
class DriveFile:
    id: str
    name: str
    md5: str | None
    size: int | None
    duration: float | None
    width: int | None
    height: int | None


def parse_ids(text: str) -> list[str]:
    """All ids found in pasted text: file and folder links in any layout (one per line, space or comma
    separated...). Order is preserved, duplicates are dropped."""
    ids: list[str] = []
    for token in re.split(r"[\s,;]+", text):
        if not token:
            continue
        found = None
        for pattern in _URL_ID_PATTERNS:
            m = pattern.search(token)
            if m:
                found = m.group(1)
                break
        if found is None and "/" not in token and _RAW_ID.fullmatch(token):
            found = token
        if found and found not in ids:
            ids.append(found)
    return ids


# ---------- sign-in ----------


def token_path() -> Path:
    return config.paths().tokens_dir / "drive.json"


def has_token() -> bool:
    return token_path().exists()


def login() -> str:
    """Browser sign-in (blocks). Returns the e-mail of the Drive account."""
    creds = auth.run_oauth_flow(config.DRIVE_SCOPES)
    auth.save_credentials(creds, token_path())
    return account_email(auth.build_api(creds, "drive", "v3"))


def load_service():
    return auth.build_api(auth.load_credentials(str(token_path()), config.DRIVE_SCOPES), "drive", "v3")


def account_email(service) -> str:
    about = service.about().get(fields="user(emailAddress)").execute()
    return about.get("user", {}).get("emailAddress", "")


# ---------- folders and files ----------


def _error_message(e: HttpError) -> str:
    try:
        message = json.loads(e.content.decode("utf-8"))["error"]["message"]
    except (ValueError, KeyError, AttributeError, TypeError):
        message = str(e)
    if e.resp.status == 404:
        return "Not found on Drive: the item was deleted or the signed-in account has no access to it."
    if e.resp.status == 403:
        return f"No access to Google Drive: {message}"
    return f"Google Drive error: {message} ({e.resp.status})"


def _is_video(f: dict) -> bool:
    return (
        f.get("mimeType", "").startswith("video/") or Path(f.get("name", "")).suffix.lower() in config.VIDEO_EXTENSIONS
    )


def _to_drive_file(f: dict) -> DriveFile:
    vm = f.get("videoMediaMetadata") or {}
    ms = vm.get("durationMillis")
    return DriveFile(
        id=f["id"],
        name=f["name"],
        md5=f.get("md5Checksum"),
        size=int(f["size"]) if f.get("size") else None,
        duration=int(ms) / 1000 if ms else None,
        width=vm.get("width"),
        height=vm.get("height"),
    )


def list_videos(service, folder_id: str) -> list[DriveFile]:
    """Videos placed directly in the folder (no subfolders, no trash)."""
    query = f"'{folder_id}' in parents and trashed = false and mimeType != '{FOLDER_MIME}'"
    files: list[DriveFile] = []
    page_token = None
    while True:
        try:
            resp = (
                service.files()
                .list(
                    q=query,
                    pageSize=1000,
                    pageToken=page_token,
                    orderBy="name",
                    fields=f"nextPageToken, files({FILE_FIELDS})",
                    supportsAllDrives=True,
                    includeItemsFromAllDrives=True,
                )
                .execute()
            )
        except HttpError as e:
            raise DriveError(_error_message(e)) from e
        files.extend(_to_drive_file(f) for f in resp.get("files", []) if _is_video(f))
        page_token = resp.get("nextPageToken")
        if not page_token:
            return files


@dataclass
class Resolved:
    files: list[DriveFile]
    folders: int = 0  # how many of the links were folders
    problems: list[str] = field(default_factory=list)  # links that could not be used, with the reason


def resolve(service, ids: list[str]) -> Resolved:
    """Turns ids from pasted links into videos: a file is one video, a folder is its videos.
    A failing link does not stop the others; it is reported in `problems`."""
    files: dict[str, DriveFile] = {}
    folders = 0
    problems: list[str] = []
    for n, file_id in enumerate(ids, 1):
        try:
            meta = service.files().get(fileId=file_id, fields=FILE_FIELDS, supportsAllDrives=True).execute()
        except HttpError as e:
            problems.append(f"Link {n} ({file_id[:12]}...): {_error_message(e)}")
            continue
        if meta.get("trashed"):
            problems.append(f'Link {n} "{meta.get("name")}": the file is in the trash.')
        elif meta.get("mimeType") == FOLDER_MIME:
            folders += 1
            for f in list_videos(service, file_id):
                files.setdefault(f.id, f)
        elif _is_video(meta):
            files.setdefault(meta["id"], _to_drive_file(meta))
        else:
            problems.append(f'Link {n} "{meta.get("name")}": not a video.')
    return Resolved(files=list(files.values()), folders=folders, problems=problems)


def download(
    service,
    file_id: str,
    dest: Path,
    expected_md5: str | None,
    on_progress: Callable[[float], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Downloads the file in chunks (retrying transient errors) and verifies its MD5 checksum."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    request = service.files().get_media(fileId=file_id, supportsAllDrives=True)
    with dest.open("wb") as fh:
        downloader = MediaIoBaseDownload(fh, request, chunksize=config.UPLOAD_CHUNK_SIZE)
        done, attempt = False, 0
        while not done:
            if should_cancel and should_cancel():
                raise Cancelled("Download stopped.")
            error = None
            try:
                status, done = downloader.next_chunk()
                attempt = 0
                if status and on_progress:
                    on_progress(status.progress())
            except HttpError as e:
                if e.resp.status not in RETRIABLE_STATUS:
                    raise DriveError(_error_message(e)) from e
                error = f"HTTP {e.resp.status}"
            except RefreshError as e:
                raise auth.ReauthRequired(f"Drive token expired or revoked ({e}).") from e
            except RETRIABLE_EXCEPTIONS as e:
                error = str(e) or type(e).__name__
            if error:
                attempt += 1
                if attempt > config.MAX_RETRIES:
                    raise DriveError(f"Download failed after {config.MAX_RETRIES} retries: {error}")
                sleep(min(2**attempt, 60) + random.random())
    if expected_md5 and fingerprint(dest) != expected_md5:
        raise DriveError("The downloaded file is corrupted (MD5 mismatch): try again.")
