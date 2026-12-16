"""BUSY-1 prefill twin: prefill.busy_s, the share of the window in plain prefill."""
from omlx_uplift.prefill_sampler import (KEY_PREFILL_BUSY, KEY_PREFILL_TOKENS,
                                         PrefillSampler)


def _seed(s):
    s.drain(now=100.0, channel="fast", mono=1000.0)


def test_busy_is_fast_channel_only():
    s = PrefillSampler()
    assert KEY_PREFILL_BUSY not in s.drain(now=100.0)
    assert KEY_PREFILL_BUSY in s.drain(now=100.0, channel="fast", mono=1000.0)


def test_single_event_prompt_uses_prefill_started_at():
    """A short prompt arrives as ONE complete event; its start comes from
    the scheduler's prefill_started_at (340 tokens in 0.125 s)."""
    s = PrefillSampler()
    _seed(s)
    s.note_chunk("r1", 340, 340, "m", "prefill", now=100.3, started=1000.2, mono=1000.325)
    out = s.drain(now=100.5, channel="fast", mono=1000.5)
    assert abs(out[KEY_PREFILL_BUSY] - 0.25) < 1e-9
    toks = out[KEY_PREFILL_TOKENS] * 0.5
    assert abs(toks / (out[KEY_PREFILL_BUSY] * 0.5) - 2720.0) < 1e-6


def test_chunked_prompt_open_until_remove():
    s = PrefillSampler()
    _seed(s)
    s.note_chunk("r1", 0, 4096, "m", "prefill", now=100.1, mono=1000.1)
    s.note_chunk("r1", 2048, 4096, "m", "prefill", now=100.3, mono=1000.3)
    out = s.drain(now=100.5, channel="fast", mono=1000.5)
    assert abs(out[KEY_PREFILL_BUSY] - 0.8) < 1e-9          # open up to the drain
    s.note_end("r1", mono=1000.8)                             # completion via remove
    out = s.drain(now=101.0, channel="fast", mono=1001.0)
    assert abs(out[KEY_PREFILL_BUSY] * 0.5 - 0.3) < 1e-9     # 1000.5 -> 1000.8


def test_draft_phase_is_not_busy():
    s = PrefillSampler()
    _seed(s)
    s.note_chunk("r1", 100, 1000, "m", "specprefill_scoring", now=100.1, mono=1000.1)
    out = s.drain(now=100.5, channel="fast", mono=1000.5)
    assert out[KEY_PREFILL_BUSY] == 0.0


def test_parallel_prefills_union():
    s = PrefillSampler()
    _seed(s)
    s.note_chunk("a", 10, 10, "m", "prefill", now=100.2, started=1000.0, mono=1000.2)
    s.note_chunk("b", 10, 10, "m", "prefill", now=100.3, started=1000.1, mono=1000.3)
    out = s.drain(now=100.5, channel="fast", mono=1000.5)
    assert abs(out[KEY_PREFILL_BUSY] - 0.6) < 1e-9


def test_chunked_start_known_only_with_the_first_done_chunk():
    """Measured upstream shape: the first event of a 2426-token prompt came
    0.45 s after prefill_started_at, and no event reports processed >= total
    (the last is total-1); the tracker remove ends it. All of the interval
    must be credited across the windows."""
    s = PrefillSampler()
    _seed(s)
    s.drain(now=100.5, channel="fast", mono=1000.5)                   # nothing known yet
    s.note_chunk("r1", 2048, 2426, "m", "prefill", now=100.66, started=1000.21, mono=1000.66)
    s.note_chunk("r1", 2425, 2426, "m", "prefill", now=100.80, started=1000.21, mono=1000.80)
    a = s.drain(now=101.0, channel="fast", mono=1001.0)
    s._busy.close("r1", 1001.10)                                       # remove (note_end)
    b = s.drain(now=101.5, channel="fast", mono=1001.5)
    busy = (a[KEY_PREFILL_BUSY] + b[KEY_PREFILL_BUSY]) * 0.5
    assert abs(busy - (1001.10 - 1000.21)) < 1e-6


def test_upstream_total_minus_one_events_stay_open_until_remove():
    s = PrefillSampler()
    _seed(s)
    s.note_chunk("r1", 356, 357, "m", "prefill", now=100.2, started=1000.1, mono=1000.2)
    assert s._busy.is_open("r1")
