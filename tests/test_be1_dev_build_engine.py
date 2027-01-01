"""BE-1: devsrc.run_dev_build engine tests — the handler-leak regression
and the early-return stage contracts.

The old cli.cmd_dev_install added a logging.FileHandler and removed it
only on the LATE paths; every early return (not bootstrapped, clone
missing, dirty worktree, fetch error) leaked one handler into the
dashboard's long-running process per failed build. run_dev_build wraps
the whole pipeline in try/finally; these tests pin that.
"""
import logging
import os

import pytest

from omlx_uplift import devsrc


@pytest.fixture()
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("UPLIFT_HOME", str(tmp_path / "uplift"))
    return tmp_path


def _cfg(tmp_path, monkeypatch, **over):
    cfg = {"src_path": str(tmp_path / "dev-src"), "sync_ref": "origin/main",
           "formula_branch": "uplift-dev"}
    cfg.update(over)
    monkeypatch.setattr(devsrc, "load_config", lambda *a, **k: dict(cfg))
    return cfg


def handler_count():
    return len(logging.getLogger("omlx_uplift").handlers)


def test_materialize_fail_leaks_no_handler(home, monkeypatch):
    """THE BE-1 regression: the old code added the patch FileHandler and
    removed it only on the two late paths; materialize-fail and dry-run
    returned early and leaked one handler per failed build into the
    dashboard process. Two failed builds, handler count unchanged."""
    _cfg(home, monkeypatch)
    (home / "dev-src" / ".git").mkdir(parents=True)
    monkeypatch.setattr(devsrc, "ensure_clone", lambda cfg: None)
    monkeypatch.setattr(devsrc, "worktree_clean", lambda p: True)
    monkeypatch.setattr(devsrc, "fetch_sync_ref", lambda cfg: None)
    from omlx_uplift import patchsource, curated
    monkeypatch.setattr(curated, "sync", lambda *a, **k: {"report": {}})
    monkeypatch.setattr(patchsource, "enabled_build_patches", lambda store: [])
    monkeypatch.setattr(devsrc, "materialize",
                        lambda patches, cfg, **kw: {"ok": False,
                                                    "reason": "p-bad does not apply",
                                                    "failed_patch": "p-bad"})
    before = handler_count()
    r1 = devsrc.run_dev_build()
    r2 = devsrc.run_dev_build()
    assert handler_count() == before, "FileHandler leaked into the process"
    assert r1.ok is False and r1.returncode == 1
    assert r1.stage == "materialize"
    assert any("does not apply" in t for _, t in r2.lines)
    assert any("patch disable p-bad" in t for _, t in r2.lines)


def test_log_handler_covers_the_source_refresh(home, monkeypatch):
    """LOG-2 (2026-10-09): the 'gate REJECTED' warning users are told to
    investigate in dev-install.log was emitted by _refresh_patch_sources —
    which ran BEFORE the FileHandler was attached. The console got the
    line, the named log stayed empty. The handler must cover the refresh:
    a warning logged during the refresh has to land in the file."""
    _cfg(home, monkeypatch)
    (home / "dev-src" / ".git").mkdir(parents=True)
    monkeypatch.setattr(devsrc, "ensure_clone", lambda cfg: None)
    monkeypatch.setattr(devsrc, "worktree_clean", lambda p: True)
    monkeypatch.setattr(devsrc, "fetch_sync_ref", lambda cfg: None)
    from omlx_uplift import patchsource

    def _refresh_side_effect(cfg, res):
        # the exact thing the real refresh does when a stored source has
        # drifted onto a tree it no longer matches
        logging.getLogger("omlx_uplift.patchsource").warning(
            "gate REJECTED fake-url (1/1 files failed): x: context mismatch")
        return {"catalog": {"report": {}}, "drift": None}

    monkeypatch.setattr(devsrc, "_refresh_patch_sources", _refresh_side_effect)
    monkeypatch.setattr(patchsource, "enabled_build_patches", lambda store: [])
    monkeypatch.setattr(devsrc, "materialize",
                        lambda patches, cfg, **kw: {"ok": True, "tip": "t" * 40,
                                                    "base": "b" * 40,
                                                    "commits": []})
    r = devsrc.run_dev_build(dry_run=True)
    assert r.ok, [(s, t) for s, t in r.lines]
    text = open(r.log_path).read()
    assert "gate REJECTED fake-url" in text, \
        "warning logged during the source refresh never reached the log"


def test_source_refresh_lines_always_name_their_patch(home, monkeypatch):
    """user-machine 2026-10-29: while rewording the auto-promote line I dropped its
    patch id, so the build log printed

        source update v2 auto-promoted — a stored version the source stopped changing
        omlx-tts-say: source re-gate failed — one or more files failed

    one directly above the other. It read as `omlx-tts-say` being promoted to v2
    at the same moment it fell back to v1, and nothing on the line told the
    reader the two were about different patches. Per-patch lines carry their id:
    this pass prints nothing that cannot be attributed."""
    cfg = _cfg(home, monkeypatch)
    from omlx_uplift import brewutil, curated, patchsource, patches as _pm

    (home / "dev-src").mkdir(parents=True, exist_ok=True)   # the cleanup in
    cfg["src_path"] = str(home / "dev-src")                 # finally: runs git
    monkeypatch.setattr(devsrc, "_vanilla_keg_site_packages", lambda: "")
    monkeypatch.setattr(brewutil, "keg_site_packages", lambda name: "/tmp/fake-sp")
    monkeypatch.setattr(devsrc, "detached_base_worktree",
                        lambda cfg, tmp: str(home))
    monkeypatch.setattr(_pm, "PatchStore", lambda *a, **k: object())
    monkeypatch.setattr(
        curated, "sync", lambda store, keg, build_root=None: {
            "ok": True, "report": {}, "notes": []})
    reports = {
        "specprefill-alias-fix": {"check": "update_available", "v": 2,
                                  "promoted": True, "adopted_stale": True,
                                  "curated": False},
        "warm-before-ready": {"check": "update_available", "v": 3,
                              "promoted": False, "curated": True},
        "omlx-tts-say": {"check": "error",
                         "reason": "one or more files failed",
                         "files": [
                             {"path": "omlx/api/audio_routes.py",
                              "status": "fail",
                              "reason": "context mismatch — strict apply "
                                        "failed (zero fuzz)"},
                             {"path": "omlx/tts.py", "status": "ok"},
                         ]},
    }
    monkeypatch.setattr(patchsource, "check_all",
                        lambda store, keg, dev_root=None: {
                            "ok": True, "reports": dict(reports)})
    res = devsrc.BuildResult(ok=True, stage="refresh", returncode=0)
    devsrc._refresh_patch_sources({"src_path": str(home / "dev-src")}, res)

    assert res.lines, "the refresh pass emitted nothing"
    for _stream, line in res.lines:
        # a patch id, or the catalog pass naming the ids it touched — anything
        # else is an unattributable line (the shape that started this)
        assert any(line.startswith(pid + ":") for pid in reports) \
            or line.startswith("curated:"), line
    out = "\n".join(t for _, t in res.lines)
    assert "specprefill-alias-fix: source update v2 auto-promoted" in out, out
    assert "warm-before-ready: update v3 available" in out, out
    assert "Promote" in out, out
    assert "omlx-tts-say: source re-gate failed" in out, out
    # ... and it says WHICH file. `validate` answered the failing path in the
    # same report all along; the console printed only "one or more files
    # failed" and left the name in the log file (user-machine, 2026-10-29) — the
    # UP-61 rule applies to build output too, not just the dashboard card.
    assert "omlx/api/audio_routes.py: context mismatch" in out, out
    assert "one or more files failed" not in out, out


def test_gate_failure_detail_composes_named_evidence():
    """devsrc.gate_failure_detail — the shared composer behind those lines."""
    from omlx_uplift import devsrc
    # one failure out of many: the count replaces the generic reason, and the
    # file's own trailing prose is trimmed
    assert devsrc.gate_failure_detail(
        {"reason": "one or more files failed",
         "files": [{"path": "a.py", "status": "fail",
                    "reason": "context mismatch — strict apply failed"},
                   {"path": "b.py", "status": "ok"}]}) == \
        "1/2 files failed: a.py: context mismatch"
    # a single-file diff needs no count
    assert devsrc.gate_failure_detail(
        {"reason": "one or more files failed",
         "files": [{"path": "a.py", "status": "fail", "reason": "hunk refused"}]}) == \
        "a.py: hunk refused"
    # several failures: capped at three and counted, never truncated silently
    got = devsrc.gate_failure_detail(
        {"reason": "", "files": [{"path": f"{c}.py", "status": "fail",
                                  "reason": "hunk refused"} for c in "abcd"]})
    assert got == ("4/4 files failed: a.py: hunk refused; b.py: hunk refused; "
                   "c.py: hunk refused (+1 more)"), got
    # no per-file answer at all (fetch or HTTP failure): the reason alone
    assert devsrc.gate_failure_detail({"reason": "HTTP 403 from x"}) == \
        "HTTP 403 from x"
    assert devsrc.gate_failure_detail(None) == ""
    assert devsrc.gate_failure_detail({}) == "gate failed"


def test_missing_config_stage_and_rc(home, monkeypatch):
    monkeypatch.setattr(devsrc, "load_config", lambda *a, **k: None)
    before = handler_count()
    r = devsrc.run_dev_build()
    assert handler_count() == before
    assert (r.ok, r.returncode, r.stage) == (False, 2, "config")
    assert any("bootstrap" in t for _, t in r.lines)


def test_dirty_worktree_early_return(home, monkeypatch):
    _cfg(home, monkeypatch)
    (home / "dev-src" / ".git").mkdir(parents=True)
    monkeypatch.setattr(devsrc, "ensure_clone", lambda cfg: None)
    monkeypatch.setattr(devsrc, "worktree_clean", lambda p: False)
    before = handler_count()
    r = devsrc.run_dev_build()
    assert handler_count() == before
    assert (r.ok, r.returncode, r.stage) == (False, 1, "worktree")


def test_dry_run_builds_branch_and_reports(home, monkeypatch):
    """Full happy path minus brew: real fixture repos, materialize runs,
    dry_run stops before the subprocess. The dashboard's build button
    lands here through the same engine the CLI uses."""
    import subprocess as sp

    origin = home / "origin.git"
    seed = home / "seed"
    seed.mkdir()
    sp.run(["git", "init", "-q", "--bare", str(origin)], check=True)
    sp.run(["git", "init", "-q", str(seed)], check=True)
    (seed / "hello.txt").write_text("base\n")
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
    sp.run(["git", "-C", str(seed), "add", "-A"], check=True, env=env)
    sp.run(["git", "-C", str(seed), "commit", "-q", "-m", "base"], check=True, env=env)
    sp.run(["git", "-C", str(seed), "branch", "-M", "main"], check=True, env=env)
    sp.run(["git", "-C", str(seed), "remote", "add", "origin", str(origin)], check=True, env=env)
    sp.run(["git", "-C", str(seed), "push", "-q", "-u", "origin", "main"], check=True, env=env)

    clone = home / "dev-src"
    sp.run(["git", "clone", "-q", str(origin), str(clone)], check=True, env=env)
    sp.run(["git", "-C", str(clone), "remote", "set-url", "origin", str(origin)], check=True)

    cfg = _cfg(home, monkeypatch, origin=str(origin))
    # zero build patches: the engine's stores land in the tmp UPLIFT_HOME
    # (empty manifest), and the curated best-effort sync must not touch
    # the network here
    from omlx_uplift import patchsource, curated
    monkeypatch.setattr(curated, "sync", lambda *a, **k: {"report": {}})
    monkeypatch.setattr(devsrc, "fetch_sync_ref",
                        lambda c: sp.run(["git", "-C", str(clone), "fetch", "-q", "origin",
                                          "+main:refs/remotes/origin/main"], check=True))
    monkeypatch.setattr(patchsource, "enabled_build_patches", lambda store: [])

    r = devsrc.run_dev_build(dry_run=True)
    assert r.ok, [(s, t) for s, t in r.lines]
    assert r.stage == "dry-run"
    assert r.returncode == 0
    assert any(t.startswith("dry-run: would run:") for _, t in r.lines)
    assert r.tip and handler_count() == handler_count()  # handler closed
    names = [h.__class__.__name__ for h in logging.getLogger("omlx_uplift").handlers]
    assert "FileHandler" not in names


def test_stream_build_forwards_output_and_rc(home, monkeypatch):
    """BUILD-PROGRESS-1: _stream_build pipes the child's merged output
    into res.lines AS IT ARRIVES (timestamped) and returns its rc. A
    failing build's log must reach the dashboard even though brew used to
    write to the server's inherited stdout."""
    import sys as _sys
    res = devsrc.BuildResult(ok=False, stage="build", returncode=2, lines=[])
    seen = []
    res.on_line = lambda _r, stream, text: seen.append((stream, text))
    rc = devsrc._stream_build(
        res, [_sys.executable, "-c",
              "print('==> Downloading things'); print('boom', file=__import__('sys').stderr); raise SystemExit(3)"])
    assert rc == 3
    assert any("Downloading things" in t for _, t in res.lines)
    assert any("boom" in t for _, t in res.lines)
    assert seen == [(s, t) for s, t in res.lines]   # live, not batched
    assert res.lines[0][1].startswith("[0"), "lines carry an elapsed stamp"


def test_stream_build_tells_brew_the_output_is_wide(home):
    # brew cut every build line at 80 columns (user report 2027-01-01)
    import sys as _sys
    res = devsrc.BuildResult(ok=False, stage="build", returncode=2, lines=[])
    devsrc._stream_build(
        res, [_sys.executable, "-c",
              "import os; print('cols', os.environ['COLUMNS'])"])
    assert any("cols 500" in t for _, t in res.lines)


def test_stream_build_missing_binary(home):
    res = devsrc.BuildResult(ok=False, stage="build", returncode=0, lines=[])
    rc = devsrc._stream_build(res, ["/nonexistent/uplift-test-binary"])
    assert rc == 127
    assert any("could not start" in t for _, t in res.lines)


def test_dashboard_build_streams_progress_then_clears_on_success(home, monkeypatch):
    """The router handler must forward live lines into _DEV_BUILD['log']
    and KEEP them on failure, but clear them on success (DEV-10)."""
    from omlx_uplift.routers import dev as dev_mod
    from omlx_uplift import devsrc

    def fake_build(**kw):
        on_line = kw["on_line"]
        res = devsrc.BuildResult(ok=True, stage="build", returncode=0, lines=[])
        on_line(res, "out", "[00:12] ==> brew reinstall")
        res.ok, res.stage = True, "ok"
        return res
    monkeypatch.setattr(devsrc, "run_dev_build", fake_build)
    with dev_mod._DEV_BUILD_LOCK:
        dev_mod._DEV_BUILD.update({"running": True, "result": None, "log": []})
    dev_mod._dev_build_run({})
    with dev_mod._DEV_BUILD_LOCK:
        assert dev_mod._DEV_BUILD["log"] == []      # success: quiet again
        assert dev_mod._DEV_BUILD["result"] == 0

    def fake_fail(**kw):
        on_line = kw["on_line"]
        res = devsrc.BuildResult(ok=False, stage="build", returncode=1, lines=[])
        on_line(res, "out", "[01:03] Error: failure while building")
        return res
    monkeypatch.setattr(devsrc, "run_dev_build", fake_fail)
    with dev_mod._DEV_BUILD_LOCK:
        dev_mod._DEV_BUILD.update({"running": True, "result": None, "log": []})
    dev_mod._dev_build_run({})
    with dev_mod._DEV_BUILD_LOCK:
        log = list(dev_mod._DEV_BUILD["log"])
    assert any("failure while building" in l for l in log), log
    assert any("intact" in l for l in log), log


def test_cli_no_longer_reaches_devsrc_privates():
    """BE-1(4): the private-name edges in both directions are deleted."""
    from pathlib import Path
    repo = Path(__file__).resolve().parents[1]
    cli_src = (repo / "omlx_uplift" / "cli.py").read_text()
    dev_router = (repo / "omlx_uplift" / "routers" / "dev.py").read_text()
    for priv in ("_sync_parts", "_apply_one", "_regate_build_patches"):
        assert priv not in cli_src, f"cli still touches devsrc.{priv}"
    assert "cmd_dev_install" not in dev_router, "router must use the engine"
    assert "RESULT:" not in dev_router and "RESULT:" not in (repo / "omlx_uplift" / "static" / "uplift_devpanel.js").read_text()


def test_disabled_patch_regate_noise_goes_to_the_log(home, monkeypatch, caplog):
    """user report 2026-11-23: after `patch disable specprefill-profile` (the
    PR closed as superseded by upstream #5562), EVERY build printed

        specprefill-profile: source re-gate failed — 7/29 files failed: ...

    for the disabled row. Disabling is opting out of the build - a re-gate
    that cannot land is that row's steady state, not a build event. The
    failure line belongs in the process log only; positive announcements
    (update vN available) still print - that is the cue to re-enable.

    Same class, second half (user report 2026-12-14): a RETIRED (obsolete)
    row is the steady state of a merged PR - its live diff can never
    forward-gate onto the base that already carries it, so graduation used
    to echo 'source re-gate failed' on every build until `patch remove`."""
    cfg = _cfg(home, monkeypatch)
    from omlx_uplift import brewutil, curated, patchsource, patches as _pm

    (home / "dev-src").mkdir(parents=True, exist_ok=True)
    cfg["src_path"] = str(home / "dev-src")
    monkeypatch.setattr(devsrc, "_vanilla_keg_site_packages", lambda: "")
    monkeypatch.setattr(brewutil, "keg_site_packages", lambda name: "/tmp/fake-sp")
    monkeypatch.setattr(devsrc, "detached_base_worktree",
                        lambda cfg, tmp: str(home))

    class _Store:
        def load(self):
            return {"patches": [{"id": "dead-pr", "enabled": False},
                                {"id": "retired-pr", "enabled": True,
                                 "state": "obsolete"},
                                {"id": "live-pr", "enabled": True}]}

    monkeypatch.setattr(_pm, "PatchStore", lambda *a, **k: _Store())
    monkeypatch.setattr(
        curated, "sync", lambda store, keg, build_root=None: {
            "ok": True, "report": {}, "notes": []})
    err = lambda f: {"check": "error", "reason": "context mismatch",
                     "files": [{"path": f, "status": "fail",
                                "reason": "context mismatch"}]}
    reports = {"dead-pr": err("omlx/engine/batched.py"),
               "retired-pr": err("tests/test_oq.py"),
               "live-pr": err("omlx/x.py")}
    monkeypatch.setattr(patchsource, "check_all",
                        lambda store, keg, dev_root=None: {
                            "ok": True, "reports": dict(reports)})
    res = devsrc.BuildResult(ok=True, stage="refresh", returncode=0)
    with caplog.at_level(logging.INFO):
        devsrc._refresh_patch_sources({"src_path": str(home / "dev-src")}, res)
    out = "\n".join(t for _, t in res.lines)
    assert "live-pr: source re-gate failed" in out, out
    assert "dead-pr" not in out, \
        "a disabled row's re-gate failure must not print on the console"
    assert "retired-pr" not in out, \
        "a retired (obsolete) row's re-gate failure must not print either"
    assert any("dead-pr: source re-gate failed" in r.getMessage()
               and "disabled or retired" in r.getMessage()
               for r in caplog.records), \
        "the disabled row's failure must stay discoverable in the log"
    assert any("retired-pr: source re-gate failed" in r.getMessage()
               for r in caplog.records), \
        "the retired row's failure must stay discoverable in the log"
