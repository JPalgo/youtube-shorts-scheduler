"""High-level planning steps shared by the GUI, the CLI and the tests: split videos, compute publish times."""
from __future__ import annotations

import random
from collections import Counter
from datetime import UTC, date, datetime

from . import distributor, scheduler
from .db import Database
from .models import STATUS_FAILED


def apply_schedule(db: Database, order: dict[int, list[int]], start: date,
                   now: datetime | None = None, rng: random.Random | None = None) -> None:
    """Computes publish times for `order` (account_id -> video ids in publishing order) and stores them.
    Raises ScheduleError when a channel has no hours configured."""
    accounts = {a.id: a for a in db.list_accounts()}
    now = now or datetime.now(UTC)
    now_iso = scheduler.to_iso(now)
    schedule = scheduler.build_schedule(
        order,
        {aid: accounts[aid].slots for aid in order if aid in accounts},
        start,
        now,
        {aid: db.occupied_times(aid, now_iso) for aid in order},
        {aid: accounts[aid].channel_title for aid in order if aid in accounts},
        rng=rng,
    )
    db.set_publish_times(schedule)


def distribute_and_schedule(db: Database, start: date, now: datetime | None = None,
                            rng: random.Random | None = None) -> str:
    """Randomly splits all pending videos evenly across the enabled channels and plans their times.
    Returns a one-line summary."""
    videos = db.pending_videos()
    accounts = db.list_accounts(enabled_only=True)
    order = distributor.distribute([v.id for v in videos], [a.id for a in accounts], rng)
    db.set_assignments({vid: aid for aid, vids in order.items() for vid in vids})
    apply_schedule(db, order, start, now, rng)
    counts = sorted((len(v) for v in order.values()), reverse=True)
    return f"Split {len(videos)} videos across {len(accounts)} channels ({distributor.summarize(counts)})."


def recompute(db: Database, start: date, now: datetime | None = None,
              rng: random.Random | None = None) -> None:
    """Recomputes publish times keeping the current order. Videos that failed only because of a bad time
    (or anything else) get another chance."""
    videos = db.pending_videos()
    apply_schedule(db, scheduler.current_order(videos), start, now, rng)
    for v in videos:
        if v.status == STATUS_FAILED and v.account_id:
            db.mark_planned(v.id)


def split_counts(db: Database) -> Counter:
    return Counter(v.account_id for v in db.pending_videos() if v.account_id)
