"""Demo data: fictional channels and tiny placeholder video files, so the app can be explored without any
Google credentials. Nothing here talks to the network."""

from __future__ import annotations

import random
from datetime import date, timedelta
from pathlib import Path

from . import config, scanner
from .db import Database

DEMO_CHANNELS = [
    ("DEMO_CH_1", "Clip Corner", ["10:00", "14:00", "18:00"]),
    ("DEMO_CH_2", "Daily Facts", ["09:00", "13:00", "20:00"]),
    ("DEMO_CH_3", "Quick Tips", ["11:30", "16:00", "19:30"]),
    ("DEMO_CH_4", "Game Moments", ["12:00", "17:00", "21:00"]),
]


def seed(db: Database, home: Path, videos: int = 14, seed_value: int = 7) -> Path:
    """Creates demo channels and `videos` placeholder files, scans them, and returns the video folder.

    The files contain random bytes (they are not playable); they only exist so that fingerprinting,
    duplicate detection and the move-after-upload step work on real files."""
    rng = random.Random(seed_value)
    folder = home / "demo-videos"
    folder.mkdir(parents=True, exist_ok=True)
    for i in range(1, videos + 1):
        (folder / f"clip_{i:02d}.mp4").write_bytes(rng.randbytes(4096))

    for channel_id, title, slots in DEMO_CHANNELS:
        account_id = db.upsert_account(channel_id, title, str(home / "tokens" / f"{channel_id}.json"))
        db.set_account_slots(account_id, slots)

    # the fictional run uploads every demo video, so the real (conservative) default limit must not cut it short
    db.set_setting("daily_limit", str(max(config.DEFAULT_DAILY_UPLOAD_LIMIT, videos)))
    db.set_setting("source", "local")
    db.set_setting("folder", str(folder))
    db.set_setting("shared_title", "{file} | {channel}")
    db.set_setting("shared_desc", "Daily short video.")
    db.set_setting("tags", "shorts, demo")
    db.set_setting("start_date", (date.today() + timedelta(days=1)).isoformat())
    scanner.scan_folder(db, folder)
    return folder
