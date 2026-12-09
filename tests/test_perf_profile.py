"""PERF-1: performance profile controller + routes.

The controller is driven with injected seams (background setter/reader,
store) so the suite never changes the scheduling policy of the test process.
One test exercises the REAL Darwin syscall in a child process, because that
is the load-bearing claim (no root, reads back).
"""
import subprocess
import sys
import textwrap

import pytest

from omlx_uplift import perf_profile as pp


class Fake:
    def __init__(self, stored=None):
        self.bg = False
        self.stored = stored
        self.saves = []
        self.set_calls = []

    def ctl(self):
        return pp.PerfProfile(
            set_bg=self._set, is_bg=lambda: self.bg,
            load=lambda: (self.stored if self.stored in pp.PROFILES
                          else pp.DEFAULT_PROFILE),
            save=self.saves.append)

    def _set(self, on):
        self.set_calls.append(on)
        self.bg = on


@pytest.fixture(autouse=True)
def _darwin(monkeypatch):
    monkeypatch.setattr(pp, "supported", lambda: True)


def test_two_profiles_only():
    # 'balanced' (power-source driven) and 'efficiency' were retired after
    # whole-Mac J/token measurements: background never saves battery
    assert pp.PROFILES == ("performance", "background")


def test_set_background_applies_and_persists():
    f = Fake()
    c = f.ctl()
    snap = c.set("background")
    assert f.bg is True and f.saves == ["background"]
    assert snap["profile"] == "background" and snap["applied"] == "background"
    snap = c.set("performance")
    assert f.bg is False and snap["applied"] == "performance"


@pytest.mark.parametrize("bad", ["turbo", "balanced", "efficiency"])
def test_unknown_profile_rejected_without_side_effects(bad):
    f = Fake()
    with pytest.raises(ValueError):
        f.ctl().set(bad)
    assert f.set_calls == [] and f.saves == []


def test_unsupported_platform(monkeypatch):
    monkeypatch.setattr(pp, "supported", lambda: False)
    f = Fake()
    c = f.ctl()
    with pytest.raises(RuntimeError):
        c.set("background")
    assert c.snapshot()["supported"] is False
    c.boot()
    assert f.set_calls == []


def test_boot_default_touches_nothing():
    f = Fake(stored=None)
    f.ctl().boot()
    assert f.set_calls == []


def test_boot_restores_stored_profile():
    f = Fake(stored="background")
    c = f.ctl()
    c.boot()
    assert f.bg is True and c.snapshot()["profile"] == "background"
    assert f.saves == [], "boot re-applies, it does not re-write the store"


def test_boot_retired_stored_value_means_default(monkeypatch):
    class Store:
        def get_meta(self, key): return "balanced"
    import omlx_uplift.store as store_mod
    monkeypatch.setattr(store_mod, "get_store", lambda: Store())
    assert pp._load_profile() == "performance"


def test_applied_reports_os_state_not_intent():
    f = Fake()
    c = f.ctl()
    c.set("background")
    f.bg = False          # someone else (taskpolicy -B) changed it
    assert c.snapshot()["applied"] == "performance"


@pytest.mark.skipif(sys.platform != "darwin", reason="Darwin syscall")
def test_real_darwin_background_roundtrip():
    code = textwrap.dedent("""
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
