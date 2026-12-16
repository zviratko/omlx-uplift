"""BUSY-1: busy-time accumulator shared by the decode and prefill samplers.

Answers "for how many seconds was at least one request decoding (or in
prefill)" as a MONOTONIC running total, the same shape as the samplers'
token totals, so every reporting channel drains its own delta and late
knowledge lands in the next window instead of being lost.

Why a running total and not a per-window union: the start of an interval
is often known only AFTER the window it began in was drained. A chunked
prefill reports its first event when the first chunk is DONE (its start,
Request.prefill_started_at, can be 0.45 s earlier - measured), and a short
generation is seen only at its departure. A per-window union read at drain
time dropped that part (2340-token prompts read 0.30 s busy for a 0.59 s
prefill). With a running union total the late part is credited to the next
drain, exactly like the tokens the same event credits.

Consequence for readers: a window's busy seconds can exceed its length when
late knowledge lands in it. The ratio tokens / busy over a span of several
windows is exact; a single window's share is not a valid 0..1 gauge.

Clock: time.monotonic() - the scheduler's own clock for
generation_started_at / prefill_started_at. Not thread-safe by itself; the
owning sampler holds its lock around every call.
"""

from __future__ import annotations

from typing import Optional

# Merged intervals that ended this long ago move into the pruned total.
KEEP_S = 120.0


class BusyClock:
    def __init__(self) -> None:
        self._ivs: list[list[float]] = []      # merged, sorted [start, end]
        self._open: dict[str, float] = {}      # key -> start (open up to now)
        self._pruned = 0.0
        self._bases: dict[str, float] = {}     # channel -> total at last drain

    # -- events ------------------------------------------------------------

    def open(self, key: str, start: float) -> None:
        """An interval for ``key`` is running since ``start`` (first call
        wins; a later, earlier start replaces it)."""
        cur = self._open.get(key)
        if cur is None or start < cur:
            self._open[key] = float(start)

    def is_open(self, key: str) -> bool:
        return key in self._open

    def open_keys(self) -> list[str]:
        return list(self._open)

    def stale_keys(self, now: float, age_s: float) -> list[str]:
        """Open keys whose interval started more than ``age_s`` ago."""
        return [k for k, s in self._open.items() if now - s > age_s]

    def close(self, key: str, end: float, start: Optional[float] = None) -> None:
        """``key`` stopped at ``end``. ``start`` (when known exactly) wins
        over the open start; with neither, nothing is recorded."""
        s = self._open.pop(key, None)
        if start is not None:
            s = float(start) if s is None else min(s, float(start))
        if s is not None and end > s:
            self._add(s, float(end))

    def drop(self, key: str) -> None:
        self._open.pop(key, None)

    # -- totals ------------------------------------------------------------

    def total(self, now: float) -> float:
        """Busy seconds so far: the union of all intervals, open ones up to
        ``now``, plus the pruned history."""
        ivs = [tuple(iv) for iv in self._ivs]
        ivs += [(s, now) for s in self._open.values() if s < now]
        ivs.sort()
        busy, cs, ce = 0.0, None, None
        for s, e in ivs:
            if ce is None or s > ce:
                if ce is not None:
                    busy += ce - cs
                cs, ce = s, e
            elif e > ce:
                ce = e
        if ce is not None:
            busy += ce - cs
        return self._pruned + busy

    def drain(self, channel: str, now: float) -> Optional[float]:
        """Busy seconds credited since this channel's last drain; None on
        the channel's first call (baseline only). Never negative."""
        t = self.total(now)
        base = self._bases.get(channel)
        if base is None or t > base:
            self._bases[channel] = t
        if base is None:
            return None
        return max(0.0, t - base)

    def prune(self, now: float, keep_s: float = KEEP_S) -> None:
        """Fold old merged intervals into the pruned total. An interval is
        folded only if no open interval started before its end (the union
        with an open one must still be computable)."""
        horizon = now - keep_s
        if self._open:
            horizon = min(horizon, min(self._open.values()))
        while self._ivs and self._ivs[0][1] < horizon:
            s, e = self._ivs.pop(0)
            self._pruned += e - s

    # -- internals ----------------------------------------------------------

    def _add(self, s: float, e: float) -> None:
        ivs = self._ivs
        ivs.append([s, e])
        ivs.sort()
        merged: list[list[float]] = []
        for a, b in ivs:
            if merged and a <= merged[-1][1]:
                if b > merged[-1][1]:
                    merged[-1][1] = b
            else:
                merged.append([a, b])
        self._ivs = merged
