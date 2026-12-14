import random
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest

from shorts_scheduler import scheduler
from shorts_scheduler.scheduler import ScheduleError, build_schedule, next_slots

# 2026-10-14 10:00 in Warsaw (CEST, UTC+2)
NOW = datetime(2026, 10, 14, 8, 0, tzinfo=UTC)


def local(iso: str) -> datetime:
    return scheduler.from_iso(iso).astimezone(scheduler.local_tz())


def hm(iso: str) -> str:
    return local(iso).strftime("%H:%M")


def assert_gaps(result: list[str], minutes: int = 10) -> None:
    ts = sorted(scheduler.from_iso(x) for x in result)
    assert all(b - a >= timedelta(minutes=minutes) for a, b in zip(ts, ts[1:], strict=False)), [hm(x) for x in result]


def test_free_slots_first_when_they_suffice():
    result = next_slots(["18:00", "12:00"], date(2026, 10, 15), 2, NOW)
    assert result == ["2026-10-15T10:00:00Z", "2026-10-15T16:00:00Z"]


def test_extra_videos_get_random_times_the_same_day():
    result = next_slots(["18:00", "12:00"], date(2026, 10, 15), 4, NOW, rng=random.Random(1))
    assert result == sorted(result) and len(set(result)) == 4
    assert {local(x).date() for x in result} == {date(2026, 10, 15)}  # no cap: all of them on that day
    assert {"12:00", "18:00"} <= {hm(x) for x in result}
    for x in result:
        assert "12:00" <= hm(x) <= "18:00" and local(x).minute % 5 == 0  # window = first to last configured hour
    assert_gaps(result)


def test_forty_videos_on_five_accounts_all_on_start_day():
    slots = ["07:00", "14:30", "16:00", "18:00", "20:00"]
    order = {a: list(range(a * 100, a * 100 + 8)) for a in range(1, 6)}  # 40 videos, 8 per channel
    result = build_schedule(order, {a: slots for a in order}, date(2026, 10, 15), NOW, rng=random.Random(7))
    assert len(result) == 40
    for vids in order.values():
        times = [result[v] for v in vids]
        assert {local(x).date() for x in times} == {date(2026, 10, 15)}
        assert set(slots) <= {hm(x) for x in times}  # 5 configured hours + 3 random ones
        assert all("07:00" <= hm(x) <= "20:00" for x in times)
        assert_gaps(times)


def test_random_times_keep_gap_from_earlier_videos():
    occupied = {"2026-10-15T12:00:00Z"}  # 12:00Z = 14:00 local, a video from an earlier upload
    for seed in range(20):
        result = next_slots(["12:00", "18:00"], date(2026, 10, 15), 6, NOW, occupied=occupied, rng=random.Random(seed))
        assert "2026-10-15T12:00:00Z" not in result
        assert_gaps(result + sorted(occupied))


def test_full_window_spills_to_next_day():
    # a 12:00-15:00 window on a 5 min grid with a 10 min gap fits 13-19 videos (depends on the draw)
    result = next_slots(["12:00", "15:00"], date(2026, 10, 15), 30, NOW, rng=random.Random(3))
    days = [local(x).date() for x in result]
    assert len(result) == 30 and 13 <= days.count(date(2026, 10, 15)) <= 19
    assert set(days) == {date(2026, 10, 15), date(2026, 10, 16)}
    assert_gaps(result)


def test_single_slot_repeats_daily_without_expanding_window():
    result = next_slots(["12:00"], date(2026, 10, 15), 3, NOW, rng=random.Random(5))
    assert result == [f"2026-10-{day}T10:00:00Z" for day in (15, 16, 17)]

def test_narrow_slots_do_not_expand_window():
    result = next_slots(["12:30", "13:00"], date(2026, 10, 15), 8, NOW, rng=random.Random(5))
    assert len(result) == 8
    assert all("12:30" <= hm(value) <= "13:00" for value in result)
    assert_gaps(result)

@pytest.mark.parametrize("day", [date(2026, 10, 24), date(2026, 10, 25), date(2026, 11, 10)])
def test_requested_window_with_overflow_and_timezone(day):
    result = next_slots(["12:30", "14:00", "15:30", "17:00", "18:00"], day, 40, NOW,
                        rng=random.Random(7))
    assert len(result) == len(set(result)) == 40
    assert all("12:30" <= hm(value) <= "18:00" for value in result)
    assert_gaps(result)


def test_same_seed_same_schedule():
    a = next_slots(["07:00", "20:00"], date(2026, 10, 15), 10, NOW, rng=random.Random(42))
    b = next_slots(["07:00", "20:00"], date(2026, 10, 15), 10, NOW, rng=random.Random(42))
    assert a == b


def test_skips_past_slots_and_buffer():
    # 09:00 has passed, 10:20 is inside the 30 min buffer, 12:00 is fine; video 2 gets a random time 10:30-11:50
    result = next_slots(["09:00", "10:20", "12:00"], date(2026, 10, 14), 2, NOW, rng=random.Random(2))
    assert result[1] == "2026-10-14T10:00:00Z"
    assert "10:30" <= hm(result[0]) <= "11:50"


def test_start_date_in_past_starts_from_now():
    result = next_slots(["12:00"], date(2026, 10, 1), 1, NOW)
    assert result == ["2026-10-14T10:00:00Z"]


def test_dst_change_keeps_local_hour():
    # 2026-10-25 is the end of DST: 12:00 local is UTC+2 once and UTC+1 once
    assert next_slots(["12:00"], date(2026, 10, 24), 1, NOW) == ["2026-10-24T10:00:00Z"]
    assert next_slots(["12:00"], date(2026, 10, 25), 1, NOW) == ["2026-10-25T11:00:00Z"]
    extra = next_slots(["12:00"], date(2026, 10, 25), 5, NOW, rng=random.Random(9))
    assert extra == [f"2026-10-{day}T11:00:00Z" for day in range(25, 30)]


def test_day_with_all_slots_taken_is_skipped():
    occupied = {"2026-10-15T10:00:00Z"}
    result = next_slots(["12:00"], date(2026, 10, 15), 2, NOW, occupied=occupied, rng=random.Random(4))
    assert "2026-10-16T10:00:00Z" in result
    assert {local(x).date() for x in result} == {date(2026, 10, 16), date(2026, 10, 17)}


def test_duplicate_slot_strings_are_merged():
    result = next_slots(["12:00", "12:00"], date(2026, 10, 15), 2, NOW, rng=random.Random(6))
    assert "2026-10-15T10:00:00Z" in result and len(set(result)) == 2
    assert_gaps(result)


def test_build_schedule_per_account():
    order = {1: [10, 11, 12], 2: [20, 21, 22]}
    slots = {1: ["12:00", "16:00", "20:00"], 2: ["08:00"]}
    result = build_schedule(order, slots, date(2026, 10, 15), NOW, rng=random.Random(8))
    assert [result[v] for v in (10, 11, 12)] == [
        "2026-10-15T10:00:00Z", "2026-10-15T14:00:00Z", "2026-10-15T18:00:00Z"]
    times2 = [result[v] for v in (20, 21, 22)]
    assert times2 == [f"2026-10-{day}T06:00:00Z" for day in (15, 16, 17)]


def test_account_without_slots_raises_with_name():
    with pytest.raises(ScheduleError, match="Channel X"):
        build_schedule({1: [10]}, {1: []}, date(2026, 10, 15), NOW, names={1: "Channel X"})


def test_account_without_videos_needs_no_slots():
    assert build_schedule({1: []}, {1: []}, date(2026, 10, 15), NOW) == {}


def test_is_safe_to_upload():
    assert scheduler.is_safe_to_upload(scheduler.to_iso(NOW + timedelta(hours=1)), NOW)
    assert not scheduler.is_safe_to_upload(scheduler.to_iso(NOW + timedelta(minutes=5)), NOW)
    assert not scheduler.is_safe_to_upload(scheduler.to_iso(NOW - timedelta(days=1)), NOW)


def test_format_local():
    assert scheduler.format_local("2026-10-15T10:00:00Z") == "2026-10-15 12:00"
    assert scheduler.format_local(None) == ""


def test_current_order_keeps_publish_order():
    def v(id, acc, at):
        return SimpleNamespace(id=id, account_id=acc, publish_at=at)

    videos = [
        v(1, 1, "2026-10-16T10:00:00Z"),
        v(2, 1, "2026-10-15T10:00:00Z"),
        v(3, 1, None),               # moved without a time: goes last
        v(4, 2, "2026-10-15T10:00:00Z"),
        v(5, None, None),            # no channel: ignored
    ]
    assert scheduler.current_order(videos) == {1: [2, 1, 3], 2: [4]}
