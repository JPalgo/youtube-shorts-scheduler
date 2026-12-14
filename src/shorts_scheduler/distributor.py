"""Random, equal split of videos across channels."""

from __future__ import annotations

import random


def distribute(video_ids: list[int], account_ids: list[int], rng: random.Random | None = None) -> dict[int, list[int]]:
    """Return account_id -> list of video ids (in publishing order).

    Videos are shuffled and dealt out like cards, so the counts per channel differ by at most one
    and no video lands on two channels. The channel order is shuffled with the same rng, so when
    the videos do not divide evenly the extra ones go to random channels, not always to the first.
    """
    if not account_ids:
        raise ValueError("No active channels: add a channel and enable it first.")
    rng = rng or random.Random()
    videos = list(video_ids)
    rng.shuffle(videos)
    result: dict[int, list[int]] = {a: [] for a in sorted(account_ids)}
    deal_order = list(result)
    rng.shuffle(deal_order)
    for i, video_id in enumerate(videos):
        result[deal_order[i % len(deal_order)]].append(video_id)
    return result


def summarize(counts: list[int]) -> str:
    """Short description of a split, e.g. '3 each' or '4, 4, 3, 3, 3'."""
    if not counts:
        return "no channels"
    if len(set(counts)) == 1:
        return f"{counts[0]} each"
    return ", ".join(str(c) for c in counts)
