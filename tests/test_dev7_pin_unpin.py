"""DEV-7 pin honesty (user report 2026-12-14): a pinned base silently blocks
catalog updates that were rebased onto a newer upstream. The operator saw
three 'source re-gate failed - context mismatch' lines plus 'up to date'
with no hint that the pin was the shared cause, and no one-command fix.
These tests pin the two additions: the hint line and 'dev upgrade --unpin'.
"""
from omlx_uplift import cli, devsrc

SHA = "99817e053f544361662e9e8b616d1fb923762cc0"


# --- pin_regate_hint (pure) -------------------------------------------------

def test_hint_absent_without_pin():
    assert devsrc.pin_regate_hint({}, ["a"]) is None
    assert devsrc.pin_regate_hint({"base_pin": "  "}, ["a"]) is None


def test_hint_absent_without_failures():
    assert devsrc.pin_regate_hint({"base_pin": SHA}, []) is None


def test_hint_names_pin_count_and_fix():
    h = devsrc.pin_regate_hint({"base_pin": SHA},
                               ["memory-requeue-store-budget",
                                "qwen4-wide-verify-ctxcopy"])
    assert SHA[:12] in h
    assert "2 catalog update(s)" in h
    assert "dev upgrade --unpin" in h


# --- _apply_unpin -----------------------------------------------------------

class FakeDevsrc:
    def __init__(self, cfg):
        self.cfg = dict(cfg)
        self.saved = []

    def load_config(self):
        return dict(self.cfg)

    def save_config(self, c):
        self.saved.append(dict(c))
        self.cfg = dict(c)


def test_apply_unpin_clears_and_says_so():
    fd = FakeDevsrc({"base_pin": SHA, "sync_ref": "origin/main"})
    msg = cli._apply_unpin(fd)
    assert "cleared" in msg
    assert "base_pin" not in fd.saved[0]
    assert fd.saved[0]["sync_ref"] == "origin/main"  # rest of dev.json kept


def test_apply_unpin_without_pin_is_honest():
    fd = FakeDevsrc({"sync_ref": "origin/main"})
    assert "nothing to clear" in cli._apply_unpin(fd)
    assert fd.saved == []


# --- _drift_quiet_ids -------------------------------------------------------

def test_drift_quiet_covers_retired_rows():
    # an upstreamed (obsolete) row's source can never forward-gate onto the
    # base that carries it - the failure line must not shout every build
    # (user report 2026-12-14, oq-mem graduation echo)
    m = {"patches": [
        {"id": "live", "enabled": True, "state": "applied"},
        {"id": "off", "enabled": False, "state": "applied"},
        {"id": "oq-mem", "enabled": True, "state": "obsolete"},
    ]}
    assert devsrc._drift_quiet_ids(m) == {"off", "oq-mem"}


def test_drift_quiet_empty_manifest():
    assert devsrc._drift_quiet_ids({}) == set()


# --- CLI wiring -------------------------------------------------------------

def test_dev_parser_accepts_unpin_on_upgrade(monkeypatch):
    seen = {}

    def fake_install(args):
        seen["action"] = args.action
        seen["unpin"] = args.unpin
        return 0
    monkeypatch.setattr(cli, "cmd_dev_install", fake_install)
    rc = cli.cmd_dev(["upgrade", "--unpin"])
    assert rc == 0
    assert seen == {"action": "upgrade", "unpin": True}


def test_unpin_defaults_off(monkeypatch):
    seen = {}

    def fake_install(args):
        seen["unpin"] = args.unpin
        return 0
    monkeypatch.setattr(cli, "cmd_dev_install", fake_install)
    assert cli.cmd_dev(["upgrade"]) == 0
    assert seen["unpin"] is False


def test_upgrade_unpins_before_the_build(monkeypatch):
    # the flag must land in dev.json BEFORE run_dev_build reads the base:
    # order is what makes the catalog updates gate on the fresh tip
    from types import SimpleNamespace
    fd = FakeDevsrc({"base_pin": SHA})
    order = []
    monkeypatch.setattr(devsrc, "load_config", fd.load_config)
    monkeypatch.setattr(devsrc, "save_config", fd.save_config)
    monkeypatch.setattr(devsrc, "run_dev_build",
                        lambda **kw: order.append("build") or SimpleNamespace(
                            ok=True, returncode=0, stage="up-to-date",
                            cfg={}, sync_ref="origin/main", base_sha=SHA,
                            n_applied=0, tip="t" * 12,
                            materialize={"commits": [], "ok": False,
                                         "skipped_patches": []},
                            upstreamed={}, out=[], err=[]))
    monkeypatch.setattr(cli, "_coexistence_warnings", lambda: None)
    args = SimpleNamespace(action="upgrade", unpin=True, force=False,
                           dry_run=False, restart=False, with_custom_kernel=False,
                           with_grammar=False, with_python312=False, json=False)
    cli.cmd_dev_install(args)
    assert order == ["build"]
    assert "base_pin" not in fd.cfg
