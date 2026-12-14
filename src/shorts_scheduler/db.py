"""Application state in SQLite: channels, videos, settings, daily upload counter, event log."""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from . import config
from .models import (
    DEFAULT_SETTINGS,
    PENDING_STATUSES,
    STATUS_FAILED,
    STATUS_NEW,
    STATUS_PLANNED,
    STATUS_REMOVED,
    STATUS_SCHEDULED,
    STATUS_UPLOADING,
    Account,
    Video,
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    channel_id    TEXT UNIQUE NOT NULL,
    channel_title TEXT NOT NULL,
    token_file    TEXT NOT NULL,
    slots         TEXT NOT NULL DEFAULT '[]',
    enabled       INTEGER NOT NULL DEFAULT 1,
    needs_reauth  INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS videos (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    path        TEXT NOT NULL,
    fingerprint TEXT UNIQUE NOT NULL,
    title       TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    duration    REAL,
    width       INTEGER,
    height      INTEGER,
    account_id  INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
    publish_at  TEXT,
    status      TEXT NOT NULL DEFAULT 'new',
    youtube_id  TEXT,
    error       TEXT,
    uploaded_at TEXT,
    drive_id    TEXT
);
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS quota_log (
    day     TEXT PRIMARY KEY,
    uploads INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS events (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    ts      TEXT NOT NULL,
    level   TEXT NOT NULL,
    message TEXT NOT NULL
);
"""


def utc_now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _row_to_account(r: sqlite3.Row) -> Account:
    return Account(
        id=r["id"],
        channel_id=r["channel_id"],
        channel_title=r["channel_title"],
        token_file=r["token_file"],
        slots=json.loads(r["slots"] or "[]"),
        enabled=bool(r["enabled"]),
        needs_reauth=bool(r["needs_reauth"]),
    )


def _row_to_video(r: sqlite3.Row) -> Video:
    return Video(**{k: r[k] for k in r.keys()})  # noqa: SIM118 (sqlite3.Row iterates values)


class Database:
    """Thread-safe wrapper: every statement runs under one lock, so the upload threads and the GUI can share it."""

    def __init__(self, path: Path | str):
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        with self._lock:
            self._conn.execute("PRAGMA foreign_keys = ON")
            self._conn.executescript(SCHEMA)
            self._migrate()
            self._conn.commit()

    def _migrate(self) -> None:
        """Adds columns that databases created by earlier versions do not have yet."""
        columns = {r["name"] for r in self._conn.execute("PRAGMA table_info(videos)")}
        if "drive_id" not in columns:
            self._conn.execute("ALTER TABLE videos ADD COLUMN drive_id TEXT")

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _exec(self, sql: str, params: tuple = ()) -> sqlite3.Cursor:
        with self._lock:
            cur = self._conn.execute(sql, params)
            self._conn.commit()
            return cur

    def _query(self, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, params).fetchall()

    # ---------- settings ----------

    def get_settings(self) -> dict[str, str]:
        result = dict(DEFAULT_SETTINGS)
        for r in self._query("SELECT key, value FROM settings"):
            result[r["key"]] = r["value"]
        return result

    def set_setting(self, key: str, value: str) -> None:
        self._exec(
            "INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, str(value)),
        )

    # ---------- accounts (YouTube channels) ----------

    def list_accounts(self, enabled_only: bool = False) -> list[Account]:
        sql = "SELECT * FROM accounts"
        if enabled_only:
            sql += " WHERE enabled = 1 AND needs_reauth = 0"
        sql += " ORDER BY id"
        return [_row_to_account(r) for r in self._query(sql)]

    def get_account(self, account_id: int) -> Account | None:
        rows = self._query("SELECT * FROM accounts WHERE id = ?", (account_id,))
        return _row_to_account(rows[0]) if rows else None

    def upsert_account(self, channel_id: str, channel_title: str, token_file: str) -> int:
        self._exec(
            "INSERT INTO accounts(channel_id, channel_title, token_file) VALUES(?, ?, ?) "
            "ON CONFLICT(channel_id) DO UPDATE SET channel_title = excluded.channel_title, "
            "token_file = excluded.token_file, needs_reauth = 0",
            (channel_id, channel_title, token_file),
        )
        return self._query("SELECT id FROM accounts WHERE channel_id = ?", (channel_id,))[0]["id"]

    def set_account_slots(self, account_id: int, slots: list[str]) -> None:
        self._exec("UPDATE accounts SET slots = ? WHERE id = ?", (json.dumps(sorted(set(slots))), account_id))

    def set_account_enabled(self, account_id: int, enabled: bool) -> None:
        self._exec("UPDATE accounts SET enabled = ? WHERE id = ?", (int(enabled), account_id))

    def set_account_reauth(self, account_id: int, needs_reauth: bool) -> None:
        self._exec("UPDATE accounts SET needs_reauth = ? WHERE id = ?", (int(needs_reauth), account_id))

    def delete_account(self, account_id: int) -> None:
        """Videos that were waiting for this channel go back to the unassigned pool."""
        with self._lock:
            self._conn.execute(
                "UPDATE videos SET account_id = NULL, publish_at = NULL, status = ?, error = NULL "
                "WHERE account_id = ? AND status IN (?, ?, ?)",
                (STATUS_NEW, account_id, *PENDING_STATUSES),
            )
            self._conn.execute("DELETE FROM accounts WHERE id = ?", (account_id,))
            self._conn.commit()

    # ---------- videos ----------

    def get_video(self, video_id: int) -> Video | None:
        rows = self._query("SELECT * FROM videos WHERE id = ?", (video_id,))
        return _row_to_video(rows[0]) if rows else None

    def get_video_by_fingerprint(self, fingerprint: str) -> Video | None:
        rows = self._query("SELECT * FROM videos WHERE fingerprint = ?", (fingerprint,))
        return _row_to_video(rows[0]) if rows else None

    def add_video(
        self,
        path: str,
        fingerprint: str,
        title: str,
        duration: float | None,
        width: int | None,
        height: int | None,
        drive_id: str | None = None,
    ) -> int:
        cur = self._exec(
            "INSERT INTO videos(path, fingerprint, title, duration, width, height, drive_id) "
            "VALUES(?, ?, ?, ?, ?, ?, ?)",
            (path, fingerprint, title, duration, width, height, drive_id),
        )
        return cur.lastrowid

    def update_video_source(self, video_id: int, path: str, drive_id: str | None) -> None:
        self._exec("UPDATE videos SET path = ?, drive_id = ? WHERE id = ?", (path, drive_id, video_id))

    def delete_video(self, video_id: int) -> None:
        self._exec("DELETE FROM videos WHERE id = ?", (video_id,))

    def remove_videos(self, video_ids: list[int]) -> None:
        """Drops videos from the to-publish list. The row stays so that the next scan does not re-add them."""
        with self._lock:
            for video_id in video_ids:
                self._conn.execute(
                    "UPDATE videos SET status = ?, account_id = NULL, publish_at = NULL, error = NULL "
                    "WHERE id = ? AND status IN (?, ?, ?)",
                    (STATUS_REMOVED, video_id, *PENDING_STATUSES),
                )
            self._conn.commit()

    def restore_removed(self) -> int:
        cur = self._exec("UPDATE videos SET status = ? WHERE status = ?", (STATUS_NEW, STATUS_REMOVED))
        return cur.rowcount

    def removed_count(self) -> int:
        return self._query("SELECT COUNT(*) AS n FROM videos WHERE status = ?", (STATUS_REMOVED,))[0]["n"]

    def list_videos(self, statuses: tuple[str, ...] | None = None) -> list[Video]:
        if statuses:
            marks = ",".join("?" * len(statuses))
            rows = self._query(f"SELECT * FROM videos WHERE status IN ({marks}) ORDER BY path", statuses)
        else:
            rows = self._query("SELECT * FROM videos ORDER BY path")
        return [_row_to_video(r) for r in rows]

    def pending_videos(self) -> list[Video]:
        return self.list_videos(PENDING_STATUSES)

    def plan_videos(self) -> list[Video]:
        """For the plan table: waiting videos plus the ones being uploaded right now."""
        return self.list_videos((*PENDING_STATUSES, STATUS_UPLOADING))

    def scheduled_videos(self) -> list[Video]:
        rows = self._query("SELECT * FROM videos WHERE status = ? ORDER BY publish_at DESC", (STATUS_SCHEDULED,))
        return [_row_to_video(r) for r in rows]

    def set_video_text(self, video_id: int, title: str | None = None, description: str | None = None) -> None:
        if title is not None:
            self._exec("UPDATE videos SET title = ? WHERE id = ?", (title, video_id))
        if description is not None:
            self._exec("UPDATE videos SET description = ? WHERE id = ?", (description, video_id))

    def assign_video(self, video_id: int, account_id: int | None) -> None:
        if account_id is None:
            self._exec(
                "UPDATE videos SET account_id = NULL, publish_at = NULL, status = ?, error = NULL WHERE id = ?",
                (STATUS_NEW, video_id),
            )
        else:
            # publish_at is kept so that re-planning preserves the queue order.
            self._exec(
                "UPDATE videos SET account_id = ?, status = ?, error = NULL WHERE id = ?",
                (account_id, STATUS_PLANNED, video_id),
            )

    def set_assignments(self, mapping: dict[int, int]) -> None:
        """New distribution (video_id -> account_id). Old publish times are cleared."""
        with self._lock:
            for video_id, account_id in mapping.items():
                self._conn.execute(
                    "UPDATE videos SET account_id = ?, publish_at = NULL, status = ?, error = NULL WHERE id = ?",
                    (account_id, STATUS_PLANNED, video_id),
                )
            self._conn.commit()

    def set_publish_times(self, mapping: dict[int, str | None]) -> None:
        with self._lock:
            for video_id, publish_at in mapping.items():
                self._conn.execute("UPDATE videos SET publish_at = ? WHERE id = ?", (publish_at, video_id))
            self._conn.commit()

    def mark_uploading(self, video_id: int) -> None:
        self._exec("UPDATE videos SET status = ?, error = NULL WHERE id = ?", (STATUS_UPLOADING, video_id))

    def mark_scheduled(self, video_id: int, youtube_id: str, path: str, title: str) -> None:
        """`title` is the final title the video was uploaded with (kept for the history view)."""
        self._exec(
            "UPDATE videos SET status = ?, youtube_id = ?, path = ?, title = ?, error = NULL, uploaded_at = ? "
            "WHERE id = ?",
            (STATUS_SCHEDULED, youtube_id, path, title, utc_now_iso(), video_id),
        )

    def mark_failed(self, video_id: int, error: str) -> None:
        self._exec("UPDATE videos SET status = ?, error = ? WHERE id = ?", (STATUS_FAILED, error, video_id))

    def mark_planned(self, video_id: int, error: str | None = None) -> None:
        self._exec("UPDATE videos SET status = ?, error = ? WHERE id = ?", (STATUS_PLANNED, error, video_id))

    def reset_stuck_uploads(self) -> int:
        """After a crash, videos in 'uploading' may or may not have reached YouTube: flag them for a manual check."""
        cur = self._exec(
            "UPDATE videos SET status = ?, error = ? WHERE status = ?",
            (
                STATUS_FAILED,
                "Upload interrupted (application closed?). Check YouTube Studio for this video "
                "before uploading it again.",
                STATUS_UPLOADING,
            ),
        )
        return cur.rowcount

    def occupied_times(self, account_id: int, after_iso: str) -> set[str]:
        """Publish times already taken by previously uploaded videos of this channel."""
        rows = self._query(
            "SELECT publish_at FROM videos WHERE account_id = ? AND status = ? AND publish_at > ?",
            (account_id, STATUS_SCHEDULED, after_iso),
        )
        return {r["publish_at"] for r in rows}

    # ---------- daily upload counter ----------

    @staticmethod
    def _quota_day() -> str:
        return datetime.now(ZoneInfo(config.QUOTA_TZ)).date().isoformat()

    def quota_today(self) -> int:
        rows = self._query("SELECT uploads FROM quota_log WHERE day = ?", (self._quota_day(),))
        return rows[0]["uploads"] if rows else 0

    def increment_quota(self) -> None:
        self._exec(
            "INSERT INTO quota_log(day, uploads) VALUES(?, 1) ON CONFLICT(day) DO UPDATE SET uploads = uploads + 1",
            (self._quota_day(),),
        )

    # ---------- event log ----------

    def add_event(self, level: str, message: str) -> None:
        ts = datetime.now(ZoneInfo(config.LOCAL_TZ)).strftime("%Y-%m-%d %H:%M:%S")
        self._exec("INSERT INTO events(ts, level, message) VALUES(?, ?, ?)", (ts, level, message))

    def list_events(self, limit: int = 500) -> list[sqlite3.Row]:
        rows = self._query("SELECT ts, level, message FROM events ORDER BY id DESC LIMIT ?", (limit,))
        return list(reversed(rows))
