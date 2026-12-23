"""Shared accounting for the persistent tick and independent display samples."""
from __future__ import annotations

import threading
from functools import wraps


def lazy_sampler(factory):
    """Construct once, including concurrent first calls from the engine and collector."""
    lock = threading.Lock()
    instance = None

    @wraps(factory)
    def get():
        nonlocal instance
        if instance is None:
            with lock:
                if instance is None:
                    instance = factory()
        return instance

    return get


def sweep_rows(rows, *, cutoff, limit, stamp, seen=()):
    """Expire abandoned rows before enforcing the hard size cap under the caller's lock."""
    for key in [k for k, v in rows.items() if v[stamp] < cutoff and k not in seen]:
        del rows[key]
    extra = len(rows) - limit
    if extra > 0:
        for key in sorted(rows, key=lambda k: rows[k][stamp])[:extra]:
            del rows[key]


class RateSampler:
    def __init__(self):
        self._lock = threading.Lock()
        self._credited = 0.0
        self._bases: dict[str, tuple[float, float, float]] = {}

    def _rates(self, channel, now, *, cycles=0.0, seed_zero=False):
        """Return (elapsed, tokens/s, cycles/s) under the caller's lock.

        None elapsed seeds the channel. Only the first persistent MTP window
        includes work before its seed. Nonpositive spans keep all credits.
        """
        base = self._bases.get(channel)
        if base is None:
            self._bases[channel] = ((now, 0.0, 0.0) if seed_zero else
                                    (now, self._credited, cycles))
            return None, 0.0, 0.0
        start, old_tokens, old_cycles = base
        dt = now - start
        if dt <= 0:
            return dt, 0.0, 0.0
        self._bases[channel] = (now, self._credited, cycles)
        return dt, (self._credited - old_tokens) / dt, (cycles - old_cycles) / dt

    def _busy_rates(self, now, channel, mono, token_key, busy_key):
        """Pair a wall-clock rate with monotonic busy time on the fast lane only."""
        dt, rate, _ = self._rates(channel, now)
        out = {token_key: rate}
        if channel == "fast":
            busy = 0.0
            if dt is None or dt > 0:
                busy = self._busy.drain(channel, mono) or 0.0
            out[busy_key] = max(0.0, busy / dt) if dt and dt > 0 else 0.0
        return out, dt
