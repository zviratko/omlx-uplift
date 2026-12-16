"""busy_clock: running union total, per-channel drains, late knowledge."""
from omlx_uplift.busy_clock import BusyClock


def test_union_and_open_intervals():
    b = BusyClock()
    b.close("a", 2.0, start=1.0)
    b.close("b", 2.5, start=1.5)              # overlaps a
    b.open("c", 3.0)
    assert abs(b.total(4.0) - (1.5 + 1.0)) < 1e-9


def test_drain_is_monotonic_and_carries_late_knowledge():
    b = BusyClock()
    assert b.drain("fast", 0.0) is None
    assert b.drain("fast", 1.0) == 0.0
    b.close("a", 1.4, start=0.6)               # began before the last drain
    assert abs(b.drain("fast", 2.0) - 0.8) < 1e-9
    assert b.drain("fast", 3.0) == 0.0


def test_channels_do_not_steal():
    b = BusyClock()
    b.drain("fast", 0.0); b.drain("tick", 0.0)
    b.close("a", 1.0, start=0.0)
    assert b.drain("fast", 1.0) == 1.0
    assert b.drain("tick", 1.0) == 1.0


def test_prune_keeps_the_total():
    b = BusyClock()
    b.close("a", 2.0, start=1.0)
    t = b.total(500.0)
    b.prune(500.0, keep_s=10.0)
    assert b.total(500.0) == t and not b._ivs
