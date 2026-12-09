"""PERF-1: performance profile of the omlx server process (header dropdown).

Two profiles:

- ``performance``: default macOS scheduling.
- ``background``: the process runs as a macOS background task, same lever as
  ``taskpolicy -b -p <pid>``, applied from inside with
  setpriority(PRIO_DARWIN_PROCESS, 0, PRIO_DARWIN_BG): no helper binary, no
  root, and the state reads back with getpriority().

Measured (Qwen3-1.7B, 800 generated tokens, AC power, whole-Mac power from
macmon sys_power):

    chip      profile       tok/s   whole Mac   J/token
    M1 Max    performance   195     44 W        0.23
    M1 Max    background    48      14 W        0.29
    M5 Max    performance   350     62 W        0.18
    M5 Max    background    196     40 W        0.21

Background pins the GPU to a low clock and runs every thread on the
efficiency cores; disk reads drop too (~6 GB/s -> ~1.6 GB/s on M1, so model
loads are slower). It lowers heat, fan noise and power draw and leaves the
GPU to other apps, but every token costs MORE energy: it never saves
battery. Rejected middle steps (no effect or worse): taskpolicy -t/-l tiers,
the utility QoS clamp, a power-source driven 'balanced' profile, and
generation on the ANE (ANEMLL: 0.53 J/token on M1, 1.23 on M5).

The choice persists in the uplift store meta table (key ``perf_profile``)
and is re-applied at server start (lifespan hook in omlx_uplift/__init__.py).
"""

from __future__ import annotations

import logging
import os
import sys
import threading

log = logging.getLogger("omlx_uplift.perf_profile")

PROFILES = ("performance", "background")
DEFAULT_PROFILE = "performance"
META_KEY = "perf_profile"

# <sys/resource.h> (Darwin): process-wide background state
PRIO_DARWIN_PROCESS = 4
PRIO_DARWIN_BG = 0x1000


def supported() -> bool:
    return sys.platform == "darwin" and hasattr(os, "setpriority")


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
    # an unknown stored value (e.g. a retired profile name) means default
    return v if v in PROFILES else DEFAULT_PROFILE


def _save_profile(profile: str) -> None:
    from .store import get_store

    get_store().set_meta(META_KEY, profile)


class PerfProfile:
    def __init__(self, *, set_bg=_set_background, is_bg=_is_background,
                 load=_load_profile, save=_save_profile):
        self._set_bg = set_bg
        self._is_bg = is_bg
        self._load = load
        self._save = save
        self._lock = threading.Lock()
        self._profile = DEFAULT_PROFILE
        self._error: str | None = None

    def _apply_locked(self) -> None:
        try:
            self._set_bg(self._profile == "background")
            self._error = None
        except OSError as e:
            self._error = str(e)
            log.warning("perf profile: could not apply %s: %s", self._profile, e)
            raise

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
        log.info("perf profile %s applied at start", self._profile)

    def set(self, profile: str) -> dict:
        if profile not in PROFILES:
            raise ValueError(f"unknown profile: {profile}")
        if not supported():
            raise RuntimeError("performance profiles need macOS")
        with self._lock:
            self._profile = profile
            self._apply_locked()
            self._save(profile)
        log.info("perf profile set to %s", profile)
        return self.snapshot()

    def snapshot(self) -> dict:
        ok = supported()
        with self._lock:
            bg = self._is_bg() if ok else None
            return {
                "supported": ok,
                "profiles": list(PROFILES),
                "profile": self._profile,
                # effective state as the OS reports it, not as we intended
                "applied": (None if bg is None
                            else "background" if bg else "performance"),
                "background": bg,
                "error": self._error,
            }


_controller: PerfProfile | None = None
_controller_lock = threading.Lock()


def get_controller() -> PerfProfile:
    global _controller
    with _controller_lock:
        if _controller is None:
            _controller = PerfProfile()
        return _controller
