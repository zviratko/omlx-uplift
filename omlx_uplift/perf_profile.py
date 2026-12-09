"""PERF-1: performance profile of the omlx server process (header dropdown).

The profile changes the macOS scheduling policy of THIS process (the board:
engine and uplift share one process). Same lever as `taskpolicy -b -p <pid>`,
applied from inside with setpriority(PRIO_DARWIN_PROCESS, 0, PRIO_DARWIN_BG),
so no helper binary, no root, and the state reads back with getpriority().

Measured on the devbox (M1 Max, AC power, Qwen3-1.7B-4bit, ~2.4k prompt):

    profile        decode tok/s   TTFT    CPU+GPU power
    performance    142            1.1 s   ~29 W
    efficiency     33             2.5 s   ~6.6 W

Background state runs every thread on the efficiency cores, drops the GPU
work to background priority and throttles disk reads (~6 GB/s -> ~1.6 GB/s,
so model loads are slower too). Energy per generated token stayed about the
same (~0.2 J), so the efficiency profile lowers power draw, heat and fan
noise, and leaves the GPU to other apps; it does not make one answer cheaper.

There is no OS middle step: throughput/latency tiers (`taskpolicy -t/-l`)
and the utility QoS clamp measured no change at all on AC power. So the
middle profile is power-source driven: "balanced" = max performance on AC
power, high efficiency on battery (a desktop Mac without battery always runs
at max performance).

The choice persists in the uplift store meta table (key `perf_profile`) and
is re-applied at server start (lifespan hook in omlx_uplift/__init__.py).
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import threading

log = logging.getLogger("omlx_uplift.perf_profile")

PROFILES = ("performance", "balanced", "efficiency")
DEFAULT_PROFILE = "performance"
META_KEY = "perf_profile"

# <sys/resource.h> (Darwin): process-wide background state
PRIO_DARWIN_PROCESS = 4
PRIO_DARWIN_BG = 0x1000

POWER_POLL_S = 20.0


def supported() -> bool:
    return sys.platform == "darwin" and hasattr(os, "setpriority")


def power_source() -> str | None:
    """'ac' | 'battery' | None (unknown). `pmset -g ps` first line:
    "Now drawing from 'AC Power'" / "'Battery Power'" / "'UPS Power'"."""
    try:
        out = subprocess.run(["/usr/bin/pmset", "-g", "ps"], capture_output=True,
                             text=True, timeout=5).stdout
    except Exception:
        return None
    head = out.splitlines()[0] if out else ""
    if "Battery Power" in head:
        return "battery"
    if "AC Power" in head or "UPS Power" in head:
        return "ac"
    return None


def target_for(profile: str, power: str | None) -> str:
    """Effective policy ('performance' | 'efficiency') for a profile."""
    if profile == "efficiency":
        return "efficiency"
    if profile == "balanced" and power == "battery":
        return "efficiency"
    return "performance"


def _set_background(on: bool) -> None:
    os.setpriority(PRIO_DARWIN_PROCESS, 0, PRIO_DARWIN_BG if on else 0)


def _is_background() -> bool | None:
    try:
        return os.getpriority(PRIO_DARWIN_PROCESS, 0) != 0
    except Exception:
        return None


def _load_profile() -> str:
    try:
        from .store import get_store

        v = get_store().get_meta(META_KEY)
    except Exception:
        log.debug("perf profile: store read failed", exc_info=True)
        return DEFAULT_PROFILE
    return v if v in PROFILES else DEFAULT_PROFILE


def _save_profile(profile: str) -> None:
    from .store import get_store

    get_store().set_meta(META_KEY, profile)


class PerfProfile:
    def __init__(self, *, power_fn=power_source, set_bg=_set_background,
                 is_bg=_is_background, load=_load_profile, save=_save_profile,
                 poll_s: float = POWER_POLL_S):
        self._power_fn = power_fn
        self._set_bg = set_bg
        self._is_bg = is_bg
        self._load = load
        self._save = save
        self._poll_s = poll_s
        self._lock = threading.Lock()
        self._profile = DEFAULT_PROFILE
        self._applied: str | None = None
        self._power: str | None = None
        self._error: str | None = None
        self._watch: threading.Thread | None = None
        self._stop = threading.Event()

    # -- core ----------------------------------------------------------------
    def _apply_locked(self) -> None:
        if self._profile == "balanced":
            self._power = self._power_fn()
        want = target_for(self._profile, self._power)
        try:
            self._set_bg(want == "efficiency")
            self._applied = want
            self._error = None
        except OSError as e:
            self._error = str(e)
            log.warning("perf profile: could not apply %s: %s", want, e)
            raise

    def _ensure_watch_locked(self) -> None:
        if self._profile != "balanced":
            return
        if self._watch is not None and self._watch.is_alive():
            return
        self._stop.clear()
        self._watch = threading.Thread(target=self._watch_loop, daemon=True,
                                       name="uplift-perf-profile")
        self._watch.start()

    def _watch_loop(self) -> None:
        """Follows the power source while the profile is 'balanced'; exits
        when the user picks another profile (set() restarts it)."""
        while not self._stop.wait(self._poll_s):
            with self._lock:
                if self._profile != "balanced":
                    self._watch = None
                    return
                before = self._applied
                try:
                    self._apply_locked()
                except OSError:
                    continue
                if self._applied != before:
                    log.info("perf profile balanced: power=%s -> %s",
                             self._power, self._applied)

    # -- API -----------------------------------------------------------------
    def boot(self) -> None:
        """Server start: re-apply a stored non-default profile. The default
        leaves the process untouched (no write when nobody chose anything)."""
        if not supported():
            return
        with self._lock:
            self._profile = self._load()
            if self._profile == DEFAULT_PROFILE:
                return
            try:
                self._apply_locked()
            except OSError:
                return
            self._ensure_watch_locked()
        log.info("perf profile %s applied at start (%s)", self._profile, self._applied)

    def set(self, profile: str) -> dict:
        if profile not in PROFILES:
            raise ValueError(f"unknown profile: {profile}")
        if not supported():
            raise RuntimeError("performance profiles need macOS")
        with self._lock:
            self._profile = profile
            self._apply_locked()
            self._save(profile)
            if profile == "balanced":
                self._ensure_watch_locked()
            else:
                self._stop.set()
        log.info("perf profile set to %s (%s)", profile, self._applied)
        return self.snapshot()

    def snapshot(self) -> dict:
        ok = supported()
        with self._lock:
            if ok and self._profile == "balanced":
                self._power = self._power_fn()
            bg = self._is_bg() if ok else None
            return {
                "supported": ok,
                "profiles": list(PROFILES),
                "profile": self._profile,
                # effective policy as the OS reports it, not as we intended
                "applied": (None if bg is None
                            else "efficiency" if bg else "performance"),
                "background": bg,
                "power_source": self._power if self._profile == "balanced" else None,
                "error": self._error,
            }

    def shutdown(self) -> None:
        self._stop.set()


_controller: PerfProfile | None = None
_controller_lock = threading.Lock()


def get_controller() -> PerfProfile:
    global _controller
    with _controller_lock:
        if _controller is None:
            _controller = PerfProfile()
        return _controller
