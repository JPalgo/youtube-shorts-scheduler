import random

import pytest

from shorts_scheduler.distributor import distribute, summarize


def counts(result):
    return [len(v) for v in result.values()]


@pytest.mark.parametrize(
    "n_videos, n_accounts, expected",
    [
        (15, 5, [3, 3, 3, 3, 3]),
        (17, 5, [4, 4, 3, 3, 3]),
        (2, 5, [1, 1, 0, 0, 0]),
        (0, 3, [0, 0, 0]),
        (1, 1, [1]),
        (100, 7, [15, 15, 14, 14, 14, 14, 14]),
    ],
)
def test_equal_split(n_videos, n_accounts, expected):
    result = distribute(list(range(n_videos)), list(range(100, 100 + n_accounts)), random.Random(1))
    assert counts(result) == expected


def test_every_video_exactly_once():
    videos = list(range(37))
    result = distribute(videos, [4, 2, 3, 1], random.Random(7))
    flat = [v for vs in result.values() for v in vs]
    assert sorted(flat) == videos


def test_no_accounts_raises():
    with pytest.raises(ValueError):
        distribute([1, 2], [])


def test_is_random():
    videos = list(range(20))
    a = distribute(videos, [1, 2], random.Random(1))
    b = distribute(videos, [1, 2], random.Random(2))
    assert a != b


def test_summarize():
    assert summarize([3, 3, 3]) == "3 each"
    assert summarize([4, 4, 3]) == "4, 4, 3"
    assert summarize([]) == "no channels"
