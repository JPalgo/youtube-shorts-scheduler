"""Scanning the video source (folder or Google Drive), duplicate detection, moving files after upload."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

from . import config
from .db import Database
from .models import PENDING_STATUSES, STATUS_REMOVED, STATUS_SCHEDULED

_CHUNK = 1024 * 1024


@dataclass
class ScanResult:
    added: int = 0
    updated: int = 0
    removed: int = 0
    already_published: list[str] = field(default_factory=list)
    duplicates: list[str] = field(default_factory=list)  # the same video twice in the source
    skipped_removed: int = 0  # previously removed from the list by the user


def fingerprint(path: Path) -> str:
    """MD5 of the whole file: the same format as Google Drive's md5Checksum, so a duplicate is detected
    regardless of the source and of the file name."""
    h = hashlib.md5()  # noqa: S324 - content fingerprint, not a security feature
    with path.open("rb") as f:
        while chunk := f.read(_CHUNK):
            h.update(chunk)
    return h.hexdigest()


def list_video_files(folder: Path) -> list[Path]:
    return sorted(p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in config.VIDEO_EXTENSIONS)


def probe(path: Path) -> tuple[float | None, int | None, int | None]:
    """(duration in s, width, height) via ffprobe; all None when ffprobe is missing or fails."""
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return None, None, None
    cmd = [
        ffprobe,
        "-v",
        "error",
        "-select_streams",
        "v:0",
        "-show_entries",
        "stream=width,height:stream_side_data=rotation:stream_tags=rotate:format=duration",
        "-of",
        "json",
        str(path),
    ]
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=30, creationflags=flags)
        data = json.loads(out.stdout or "{}")
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
        return None, None, None

    duration = data.get("format", {}).get("duration")
    duration = float(duration) if duration else None
    streams = data.get("streams") or [{}]
    s = streams[0]
    width, height = s.get("width"), s.get("height")
    rotation = s.get("tags", {}).get("rotate")
    for side in s.get("side_data_list", []):
        if "rotation" in side:
            rotation = side["rotation"]
    try:
        if rotation is not None and abs(int(float(rotation))) % 180 == 90:
            width, height = height, width
    except ValueError:
        pass
    return duration, width, height


def warnings_for(duration: float | None, width: int | None, height: int | None) -> list[str]:
    warnings = []
    if duration is not None and duration > config.SHORTS_MAX_SECONDS:
        warnings.append(f"lasts {duration:.0f} s (Shorts max {config.SHORTS_MAX_SECONDS} s)")
    if width and height and width > height:
        warnings.append("landscape video (Shorts should be vertical)")
    return warnings


Meta = tuple[float | None, int | None, int | None]  # duration, width, height
# (fingerprint, path or file name, Drive file id, function returning Meta - called only for new videos)
SourceItem = tuple[str, str, str | None, Callable[[], Meta]]


def _sync(db: Database, items: Iterable[SourceItem]) -> ScanResult:
    """Reconciles the videos in the database with the current content of the source."""
    result = ScanResult()
    seen_ids: set[int] = set()
    seen_fps: set[str] = set()

    for fp, path, drive_id, meta in items:
        name = Path(path).name
        if fp in seen_fps:
            result.duplicates.append(name)
            continue
        seen_fps.add(fp)
        existing = db.get_video_by_fingerprint(fp)
        if existing:
            if existing.status == STATUS_SCHEDULED:
                result.already_published.append(name)
                continue
            if existing.status == STATUS_REMOVED:
                result.skipped_removed += 1
                continue
            seen_ids.add(existing.id)
            if (existing.path, existing.drive_id) != (path, drive_id):
                db.update_video_source(existing.id, path, drive_id)
                result.updated += 1
            continue
        duration, width, height = meta()
        video_id = db.add_video(path, fp, Path(path).stem, duration, width, height, drive_id)
        seen_ids.add(video_id)
        result.added += 1

    # Videos that are no longer in the source disappear from the list (unless they were already uploaded).
    for video in db.list_videos(PENDING_STATUSES):
        if video.id not in seen_ids:
            db.delete_video(video.id)
            result.removed += 1
    return result


def scan_folder(db: Database, folder: Path) -> ScanResult:
    return _sync(db, ((fingerprint(p), str(p), None, lambda p=p: probe(p)) for p in list_video_files(folder)))


def scan_drive(db: Database, files) -> ScanResult:
    """files: list of drive.DriveFile. Without an md5 (rare) the fingerprint is the Drive file id."""
    return _sync(
        db,
        (
            (f.md5 or f"drive:{f.id}", _safe_name(f.name), f.id, lambda f=f: (f.duration, f.width, f.height))
            for f in files
        ),
    )


def _safe_name(name: str) -> str:
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .") or "channel"


def move_to_published(path: Path, folder: Path, channel_title: str) -> Path:
    target_dir = folder / config.PUBLISHED_SUBDIR / _safe_name(channel_title)
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / path.name
    n = 1
    while target.exists():
        target = target_dir / f"{path.stem} ({n}){path.suffix}"
        n += 1
    shutil.move(str(path), str(target))
    return target
