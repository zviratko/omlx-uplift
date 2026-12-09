"""PERF-1: performance profile controller + routes.

The controller is driven with injected seams (power source, background
setter/reader, store) so the suite never changes the scheduling policy of
the test process. One test exercises the REAL Darwin syscall in a child
process, because that is the load-bearing claim (no root, reads back).
"""
import subprocess
import sys
import textwrap
import time

import pytest

from omlx_uplift import perf_profile as pp


class Fake:
    def __init__(self, power="ac", stored=None):
        self.power = power
        self.bg = False
        self.stored = stored
        self.saves = []
        self.set_calls = []

    def ctl(self, poll_s=0.02):
        return pp.PerfProfile(
            power_fn=lambda: self.power,
            set_bg=self._set, is_bg=lambda: self.bg,
            load=lambda: self.stored or pp.DEFAULT_PROFILE,
            save=self.saves.append, poll_s=poll_s)

    def _set(self, on):
        self.set_calls.append(on)
        self.bg = on


@pytest.fixture(autouse=True)
def _darwin(monkeypatch):
    monkeypatch.setattr(pp, "supported", lambda: True)


def test_target_mapping():
    assert pp.target_for("performance", "battery") == "performance"
    assert pp.target_for("efficiency", "ac") == "efficiency"
    assert pp.target_for("balanced", "ac") == "performance"
    assert pp.target_for("balanced", "battery") == "efficiency"
    # unknown power source (desktop Mac, pmset failure) never throttles
    assert pp.target_for("balanced", None) == "performance"


def test_set_efficiency_applies_and_persists():
    f = Fake()
    c = f.ctl()
    snap = c.set("efficiency")
    assert f.bg is True and f.saves == ["efficiency"]
    assert snap["profile"] == "efficiency" and snap["applied"] == "efficiency"
    assert snap["power_source"] is None
    snap = c.set("performance")
    assert f.bg is False and snap["applied"] == "performance"


def test_unknown_profile_rejected_without_side_effects():
    f = Fake()
    with pytest.raises(ValueError):
        f.ctl().set("turbo")
    assert f.set_calls == [] and f.saves == []


def test_unsupported_platform(monkeypatch):
    monkeypatch.setattr(pp, "supported", lambda: False)
    f = Fake()
    c = f.ctl()
    with pytest.raises(RuntimeError):
        c.set("efficiency")
    assert c.snapshot()["supported"] is False
    c.boot()
    assert f.set_calls == []


def test_balanced_follows_power_source():
    f = Fake(power="ac")
    c = f.ctl(poll_s=0.02)
    try:
        assert c.set("balanced")["applied"] == "performance"
        f.power = "battery"
        deadline = time.time() + 2
        while not f.bg and time.time() < deadline:
            time.sleep(0.01)
        assert f.bg is True, "watcher switched to efficiency on battery"
        snap = c.snapshot()
        assert snap["applied"] == "efficiency" and snap["power_source"] == "battery"
        f.power = "ac"
        deadline = time.time() + 2
        while f.bg and time.time() < deadline:
            time.sleep(0.01)
        assert f.bg is False, "back to full speed on AC"
    finally:
        c.shutdown()


def test_leaving_balanced_stops_the_watcher():
    f = Fake(power="ac")
    c = f.ctl(poll_s=0.02)
    c.set("balanced")
    c.set("performance")
    n = len(f.set_calls)
    f.power = "battery"
    time.sleep(0.15)
    assert f.bg is False and len(f.set_calls) == n


def test_boot_default_touches_nothing():
    f = Fake(stored=None)
    f.ctl().boot()
    assert f.set_calls == []


def test_boot_restores_stored_profile():
    f = Fake(stored="efficiency")
    c = f.ctl()
    c.boot()
    assert f.bg is True and c.snapshot()["profile"] == "efficiency"
    assert f.saves == [], "boot re-applies, it does not re-write the store"


def test_applied_reports_os_state_not_intent():
    f = Fake()
    c = f.ctl()
    c.set("efficiency")
    f.bg = False          # someone else (taskpolicy -B) changed it
    assert c.snapshot()["applied"] == "performance"


def test_power_source_parses_pmset(monkeypatch):
    class R:
        def __init__(self, out): self.stdout = out
    outs = {"ac": "Now drawing from 'AC Power'\n -InternalBattery-0\n",
            "battery": "Now drawing from 'Battery Power'\n",
            None: ""}
    for want, out in outs.items():
        monkeypatch.setattr(pp.subprocess, "run", lambda *a, _o=out, **k: R(_o))
        assert pp.power_source() == want


@pytest.mark.skipif(sys.platform != "darwin", reason="Darwin syscall")
def test_real_darwin_background_roundtrip():
    code = textwrap.dedent("""
        import os
        from omlx_uplift import perf_profile as pp
        pp._set_background(True); a = pp._is_background()
        pp._set_background(False); b = pp._is_background()
        print(a, b)
    """)
    out = subprocess.run([sys.executable, "-c", code], capture_output=True,
                         text=True, timeout=60)
    assert out.stdout.split()[-2:] == ["True", "False"], out.stderr


def test_routes_registered():
    from omlx_uplift.routers.policy import api_router
    paths = {(r.path, m) for r in api_router.routes for m in getattr(r, "methods", ())}
    assert ("/perf-profile", "GET") in paths
    assert ("/perf-profile", "POST") in paths
