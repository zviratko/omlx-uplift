"""Counter and lifetime contracts shared by independent sampler families."""
from concurrent.futures import ThreadPoolExecutor


def test_rates_keep_each_channel_and_reject_nonpositive_intervals():
    from omlx_uplift.sampler_common import RateSampler

    s = RateSampler()
    s._credited = 8
    assert s._rates("tick", 10) == (None, 0, 0)
    assert s._rates("fast", 11) == (None, 0, 0)
    s._credited += 3
    assert s._rates("fast", 11) == (0, 0, 0)
    assert s._rates("tick", 9) == (-1, 0, 0)
    assert s._rates("fast", 12) == (1, 3, 0)
    assert s._rates("tick", 15) == (5, 0.6, 0)


def test_first_persisted_mtp_window_includes_early_work():
    from omlx_uplift.sampler_common import RateSampler

    s = RateSampler()
    s._credited = 8
    assert s._rates("tick", 10, cycles=4, seed_zero=True) == (None, 0, 0)
    assert s._rates("tick", 12, cycles=4) == (2, 4, 2)


def test_sweep_keeps_seen_and_evicts_oldest_over_cap():
    from omlx_uplift.sampler_common import sweep_rows

    rows = {n: (None, n) for n in range(5)}
    sweep_rows(rows, seen={0}, cutoff=2, limit=4, stamp=1)
    assert set(rows) == {0, 2, 3, 4}
    sweep_rows(rows, cutoff=0, limit=2, stamp=1)
    assert set(rows) == {3, 4}


def test_singleton_concurrent_first_access():
    import time
    from omlx_uplift.sampler_common import lazy_sampler

    built = []

    @lazy_sampler
    def first():
        time.sleep(0.002)
        built.append(object())
        return built[-1]

    with ThreadPoolExecutor(max_workers=8) as pool:
        instances = list(pool.map(lambda _: first(), range(32)))
    assert len(built) == 1
    assert all(i is built[0] for i in instances)
