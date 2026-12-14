"""Computes publishAt times from the hours configured for each channel."""
from __future__ import annotations

import random
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from . import config

ISO_FMT = "%Y-%m-%dT%H:%M:%SZ"
MAX_DAYS = 3650


class ScheduleError(Exception):
    pass


def local_tz() -> ZoneInfo:
    return ZoneInfo(config.LOCAL_TZ)


def parse_slot(slot: str) -> time:
    return datetime.strptime(slot.strip(), "%H:%M").time()


def to_iso(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime(ISO_FMT)


def from_iso(value: str) -> datetime:
    return datetime.strptime(value, ISO_FMT).replace(tzinfo=UTC)


def format_local(value: str | None) -> str:
    """'2026-10-15T10:00:00Z' -> '2026-10-15 12:00' in the configured local time zone."""
    if not value:
        return ""
    return from_iso(value).astimezone(local_tz()).strftime("%Y-%m-%d %H:%M")


def is_safe_to_upload(publish_at: str, now_utc: datetime | None = None) -> bool:
    """A publishAt in the past would publish the video immediately, which must never happen."""
    now_utc = now_utc or datetime.now(UTC)
    return from_iso(publish_at) > now_utc + timedelta(minutes=config.UPLOAD_SAFETY_MIN)


def _random_times(day: date, window: tuple[time, time], earliest: datetime, taken: list[datetime],
                  count: int, rng: random.Random) -> list[datetime]:
    """Up to `count` random times of `day` inside the window, on a RANDOM_STEP_MIN grid,
    at least RANDOM_GAP_MIN away from everything in `taken`."""
    tz = local_tz()
    start = datetime.combine(day, window[0], tzinfo=tz).astimezone(UTC)
    end = datetime.combine(day, window[1], tzinfo=tz).astimezone(UTC)
    step, gap = timedelta(minutes=config.RANDOM_STEP_MIN), timedelta(minutes=config.RANDOM_GAP_MIN)
    candidates = []
    t = start
    while t <= end:
        if t >= earliest:
            candidates.append(t)
        t += step
    rng.shuffle(candidates)
    picked: list[datetime] = []
    for c in candidates:
        if all(abs(c - x) >= gap for x in taken) and all(abs(c - x) >= gap for x in picked):
            picked.append(c)
            if len(picked) == count:
                break
    return picked


def next_slots(slots: list[str], start_date: date, count: int, now_utc: datetime,
               occupied: set[str] | frozenset[str] = frozenset(),
               buffer_min: int = config.PLAN_BUFFER_MIN,
               rng: random.Random | None = None) -> list[str]:
    """Publish times (ISO UTC, ascending) for `count` videos of one channel. There is no per-day cap.

    Starting at `start_date`, the first day that still has a free configured hour is used: the configured
    hours are filled first, extra videos get random times of the same day between the channel's first and
    last hour. The next day starts only when the window has no room left.
    """
    if count <= 0:
        return []
    times = sorted({parse_slot(s) for s in slots})
    if not times:
        raise ScheduleError("No publishing hours configured.")
    rng = rng or random.Random()
    tz = local_tz()
    window = (times[0], times[-1])
    earliest = now_utc + timedelta(minutes=buffer_min)
    taken = [from_iso(x) for x in occupied]
    result: list[datetime] = []
    day = start_date
    for _ in range(MAX_DAYS):
        free = []
        for t in times:
            when = datetime.combine(day, t, tzinfo=tz).astimezone(UTC)
            if when >= earliest and when not in taken and when not in result:
                free.append(when)
        if free:
            result += free[:count - len(result)]
            if len(result) < count:
                result += _random_times(day, window, earliest, taken + result, count - len(result), rng)
            if len(result) == count:
                return [to_iso(x) for x in sorted(result)]
        day += timedelta(days=1)
    raise ScheduleError("Could not schedule all videos.")


def build_schedule(order_by_account: dict[int, list[int]],
                   slots_by_account: dict[int, list[str]],
                   start_date: date,
                   now_utc: datetime | None = None,
                   occupied_by_account: dict[int, set[str]] | None = None,
                   names: dict[int, str] | None = None,
                   rng: random.Random | None = None) -> dict[int, str]:
    """Return video_id -> publishAt (ISO UTC) for every given channel."""
    now_utc = now_utc or datetime.now(UTC)
    occupied_by_account = occupied_by_account or {}
    names = names or {}
    result: dict[int, str] = {}
    for account_id, video_ids in order_by_account.items():
        if not video_ids:
            continue
        slots = slots_by_account.get(account_id) or []
        if not slots:
            name = names.get(account_id, f"#{account_id}")
            raise ScheduleError(f"Channel \"{name}\" has no publishing hours (Channels tab).")
        times = next_slots(slots, start_date, len(video_ids), now_utc,
                           occupied_by_account.get(account_id, set()), rng=rng)
        result.update(zip(video_ids, times, strict=True))
    return result


def current_order(videos) -> dict[int, list[int]]:
    """Group videos by channel, keeping the current order (by publish_at, then id)."""
    order: dict[int, list] = {}
    for v in videos:
        if v.account_id is None:
            continue
        order.setdefault(v.account_id, []).append(v)
    return {
        a: [v.id for v in sorted(vs, key=lambda v: (v.publish_at is None, v.publish_at or "", v.id))]
        for a, vs in order.items()
    }
