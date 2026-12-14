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
    # which channel gets the extra videos is random, so compare the sorted counts
    assert sorted(counts(result), reverse=True) == expected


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


def test_extra_videos_go_to_random_channels():
    # 7 videos on 5 channels: two channels get 2 videos. It must not always be the first two.
    accounts = [1, 2, 3, 4, 5]
    with_extra = set()
    for seed in range(40):
        result = distribute(list(range(7)), accounts, random.Random(seed))
        assert sorted(counts(result)) == [1, 1, 1, 2, 2]
        with_extra.update(a for a, vs in result.items() if len(vs) == 2)
    assert with_extra == set(accounts)


def test_same_seed_gives_same_split():
    a = distribute(list(range(17)), [1, 2, 3, 4, 5], random.Random(5))
    b = distribute(list(range(17)), [1, 2, 3, 4, 5], random.Random(5))
    assert a == b


def test_summarize():
    assert summarize([3, 3, 3]) == "3 each"
    assert summarize([4, 4, 3]) == "4, 4, 3"
    assert summarize([]) == "no channels"
