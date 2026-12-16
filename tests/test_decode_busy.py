"""BUSY-1: decode busy time (share of the window with a request decoding)."""
from omlx_uplift.decode_sampler import (DecodeSampler, KEY_GENERATION_BUSY,
                                        KEY_GENERATION_TOKENS)


def _seed(s):
    s.drain(now=100.0, channel="fast", mono=1000.0)


def test_busy_is_fast_channel_only():
    s = DecodeSampler()
    assert KEY_GENERATION_BUSY not in s.drain(now=100.0)
    assert KEY_GENERATION_BUSY in s.drain(now=100.0, channel="fast", mono=1000.0)
    assert KEY_GENERATION_BUSY not in s.drain(now=105.0)


def test_sub_window_request_seen_only_at_departure():
    """Born and finished between two walks: the departure hook carries the
    decode start, so the busy share is exact (0.4 s of a 0.5 s window)."""
    s = DecodeSampler()
    _seed(s)
    s.note_birth("m\x00r1")
    s.note_end("m\x00r1", 126, gen_start=1000.05, mono=1000.45)
    out = s.drain(now=100.5, channel="fast", mono=1000.5)
    assert abs(out[KEY_GENERATION_BUSY] - 0.8) < 1e-9
    assert abs(out[KEY_GENERATION_TOKENS] - 126 / 0.5) < 1e-9
    # tokens / busy seconds = the real decode rate
    assert abs(out[KEY_GENERATION_TOKENS] * 0.5 / (out[KEY_GENERATION_BUSY] * 0.5) - 315.0) < 1e-6


def test_open_interval_counts_up_to_the_drain():
    s = DecodeSampler()
    _seed(s)
    s.sample_running([("m\x00r1", 0, 1000.2)], now=100.2, mono=1000.2)
    out = s.drain(now=100.5, channel="fast", mono=1000.5)
    assert abs(out[KEY_GENERATION_BUSY] - 0.6) < 1e-9


def test_overlapping_requests_union_not_sum():
    s = DecodeSampler()
    _seed(s)
    s.note_end("m\x00a", 10, gen_start=1000.0, mono=1000.4)
    s.note_end("m\x00b", 10, gen_start=1000.1, mono=1000.3)
    out = s.drain(now=100.5, channel="fast", mono=1000.5)
    assert abs(out[KEY_GENERATION_BUSY] - 0.8) < 1e-9


def test_request_leaving_the_walk_closes_its_interval():
    s = DecodeSampler()
    _seed(s)
    s.sample_running([("m\x00r1", 5, 1000.0)], now=100.1, mono=1000.1)
    s.sample_running([], now=100.3, mono=1000.3)      # gone, no note_end yet
    out = s.drain(now=100.5, channel="fast", mono=1000.5)
    assert abs(out[KEY_GENERATION_BUSY] - 0.6) < 1e-9
    # the next window is idle: nothing stays open
    out = s.drain(now=101.0, channel="fast", mono=1001.0)
    assert out[KEY_GENERATION_BUSY] == 0.0


def test_two_tuple_rows_still_work():
    s = DecodeSampler()
    s.sample_running([("r1", 0)], now=100.0)
    s.drain(now=100.0)
    s.sample_running([("r1", 40)], now=101.0)
    assert abs(s.drain(now=105.0)[KEY_GENERATION_TOKENS] - 8.0) < 1e-9


def test_late_zero_departure_is_no_information():
    """The engine-core flush can read 0 after the scheduler dropped the
    Request; it must not reset the row (a later sighting would re-credit)."""
    s = DecodeSampler()
    s.drain(now=100.0)
    s.note_birth("m\x00r1")
    s.note_end("m\x00r1", 100, gen_start=1000.0, mono=1000.4)   # scheduler hook
    s.note_end("m\x00r1", 0)                                       # late core flush
    s.sample_running([("m\x00r1", 100)], now=101.0)              # stale sighting
    assert abs(s.drain(now=105.0)[KEY_GENERATION_TOKENS] - 100 / 5.0) < 1e-9


def test_scheduler_finish_hook_credits_exact_tail(monkeypatch):
    """install_decode_finish_hook wraps Scheduler._cleanup_finished: the
    Request is still in `running` there, so the final count and decode
    start are exact even when no walk ever saw the request."""
    import sys, types
    from omlx_uplift import decode_sampler, instrument

    import time as _t
    t_start = _t.monotonic() - 0.4      # the hook ends the interval at monotonic() now

    class Req:
        num_output_tokens = 100
        generation_started_at = t_start

    class Scheduler:
        def __init__(self):
            self.running = {"r1": Req()}
            self.cleaned = None

        def _cleanup_finished(self, finished_ids):
            self.cleaned = set(finished_ids)
            for rid in finished_ids:
                self.running.pop(rid, None)

    mod = types.ModuleType("omlx.scheduler")
    mod.Scheduler = Scheduler
    monkeypatch.setitem(sys.modules, "omlx.scheduler", mod)
    if "omlx" not in sys.modules:
        monkeypatch.setitem(sys.modules, "omlx", types.ModuleType("omlx"))
    fresh = DecodeSampler()
    monkeypatch.setattr(decode_sampler, "_sampler", fresh)
    monkeypatch.setattr(instrument, "_model_for_scheduler", lambda sched: "m")
    instrument.install_decode_finish_hook()
    sch = Scheduler()
    fresh.drain(now=100.0)
    fresh.drain(now=100.0, channel="fast", mono=t_start - 0.1)
    sch._cleanup_finished({"r1"})
    assert sch.cleaned == {"r1"}, "the real method still runs"
    assert abs(fresh.drain(now=105.0)[KEY_GENERATION_TOKENS] - 100 / 5.0) < 1e-9
    assert "m\x00r1" in fresh._rows
    assert fresh._busy.total(_t.monotonic()) >= 0.4 - 1e-6, "the exact decode start was used"


def test_late_start_lands_in_the_next_window():
    """A decode start learned only after the window it began in was drained
    is credited to the next window, never dropped (busy_clock.py)."""
    s = DecodeSampler()
    _seed(s)
    s.drain(now=100.5, channel="fast", mono=1000.5)                  # idle window
    s.note_end("m\x00r1", 120, gen_start=1000.3, mono=1000.7)       # seen late
    out = s.drain(now=101.0, channel="fast", mono=1001.0)
    assert abs(out[KEY_GENERATION_BUSY] * 0.5 - 0.4) < 1e-9          # all 0.4 s land
    assert abs(out[KEY_GENERATION_TOKENS] * 0.5 / (out[KEY_GENERATION_BUSY] * 0.5) - 300.0) < 1e-6
