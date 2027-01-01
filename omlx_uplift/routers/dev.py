"""DEV surface (SPLIT-1): omlx-dev build-scope management
(DEV-5/6/7/11) + the uplift-side server restart. Server truth is
file-backed (dev.json + dev-src git state) by design (DEV-context 8);
all git/brew/cli work runs in the threadpool. `from . import cli` MUST
stay function-local: cli imports viewer imports router — a head import
here is a cycle."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
from typing import Optional

from fastapi import Depends, HTTPException
from pydantic import BaseModel

from .base import api_router, require_admin


# --------------------------------------------------------------------------
# DEV (omlx-dev, DEV-5): build-scope patch management surface. Server truth
# is file-backed (dev.json + dev-src git state) — unlike the rest of the
# settings surface this IS server state, by design (DEV-context 8). Thin
# wrappers over devsrc/cli; all git/brew work runs in the threadpool.
# --------------------------------------------------------------------------

_DEV_BUILD = {"running": False, "log": [], "result": None}


_DEV_BOOT = {"running": False, "log": [], "result": None}


_DEV_BUILD_LOCK = threading.Lock()

# BUILD-ZONE transition log (see _dev_status_sync): remembers the last
# build_state reported so the poll loop logs once per change, not per poll.
_LOG = logging.getLogger("omlx_uplift.dev")
_LAST_BUILD_STATE: dict = {}


def _dev_share_realized(cfg: dict) -> dict:
    """Per knob: what the dev base path actually holds vs the share map."""
    import os

    from .. import devsrc

    base = os.path.expanduser(devsrc.runtime_config(cfg)["base_path"])
    vanilla = devsrc.vanilla_base()
    out = {}
    for name, want in devsrc.share_map(cfg).items():
        fname = devsrc.SHARE_FILENAMES.get(name, name)
        target = os.path.join(base, fname)
        src = os.path.join(vanilla, fname)
        if os.path.islink(target):
            has = os.path.realpath(target) == os.path.realpath(src)
            kind = "symlink" if has else "foreign-symlink"
        elif os.path.exists(target):
            kind = "private"
        else:
            kind = "missing"
        out[name] = {"shared_wanted": bool(want), "actual": kind,
                     "ok": (kind == "symlink") == bool(want)}
    return out


def _iso_to_epoch(s: str) -> float:
    from datetime import datetime

    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.now().astimezone().tzinfo)
    return dt.timestamp()


def _dev_service_info(formula: str = "omlx-dev") -> dict:
    """Single `brew services info <formula> --json` probe returning the raw
    service dict (or {} on failure). Replaces the back-to-back `brew
    services list` + `brew services info` pair in _dev_status_sync.

    DEVSTAT-1 (user 2026-11-02): each brew call costs ~0.4 s and one
    /dev/status answer needs both services (omlx-dev and omlx), so the two
    ride ONE call whose answer is kept for _SVC_TTL_S - back-to-back polls
    share it. A machine where the batch call fails (brew refuses the whole
    call when one formula name is unknown) falls back to single calls."""
    if formula in _SVC_FORMULAS:
        snap = _brew_services_snapshot()
        if formula in snap:
            return dict(snap[formula])
    return _brew_service_info_one(formula)


_SVC_FORMULAS = ("omlx-dev", "omlx")
_SVC_TTL_S = 3.0
_svc_lock = threading.Lock()
_svc_cache: dict = {"at": 0.0, "data": None, "batch_ok": True}


def _brew_services_snapshot() -> dict:
    """{formula: service dict} for _SVC_FORMULAS from ONE brew call,
    cached for _SVC_TTL_S. Empty when brew is missing or the batch call
    fails (then callers fall back to single calls)."""
    import subprocess

    with _svc_lock:
        now = time.monotonic()
        if (_svc_cache["data"] is not None
                and now - _svc_cache["at"] < _SVC_TTL_S):
            return _svc_cache["data"]
        data: dict = {}
        if _svc_cache["batch_ok"]:
            try:
                info = subprocess.run(
                    ["brew", "services", "info", *_SVC_FORMULAS, "--json"],
                    capture_output=True, text=True, timeout=30)
                rows = json.loads(info.stdout or "[]")
                if isinstance(rows, list):
                    for row in rows:
                        if isinstance(row, dict) and row.get("name"):
                            data[row["name"]] = row
                if info.returncode != 0 and not data:
                    _svc_cache["batch_ok"] = False   # stop retrying the batch
            except (OSError, ValueError, subprocess.TimeoutExpired):
                pass
        _svc_cache["at"] = now
        _svc_cache["data"] = data
        return data


def _brew_service_info_one(formula: str) -> dict:
    import subprocess

    try:
        info = subprocess.run(["brew", "services", "info", formula,
                               "--json"], capture_output=True, text=True,
                              timeout=30)
        data = json.loads(info.stdout or "[]")
        if isinstance(data, list) and data and isinstance(data[0], dict):
            return data[0]
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    return {}


def _dev_service_up(formula: str) -> bool:
    """Is this brew service up? Same verdict the omlx-dev line uses in
    _dev_status_sync (test seam on cli._service_state first, otherwise the
    brew `services info` probe) — spelled for any formula so the vanilla
    `omlx` service can be reported next to the dev one.

    Defensive by contract: this feeds a status POLL, so anything that goes
    wrong (brew missing, timeout, unexpected output) reports False — 'we
    cannot tell' must never read as 'running', and never as a 500."""
    from .. import cli          # function-local: cli -> viewer -> router cycle
    try:
        if getattr(cli._service_state, "__module__", "") != "omlx_uplift.cli":
            return cli._service_state(formula) in ("started", "running")
        info = _dev_service_info(formula)
        return bool(info.get("running")) or info.get("status") in (
            "started", "running")
    except Exception:
        return False


def _dev_service_age(cfg: dict, pid: Optional[int] = None):
    """Seconds since the omlx-dev service process STARTED, or None when the
    service is not running. ps etime is locale-proof; a missing/unparseable
    value returns None (unknown, never a false 'fresh')."""
    from ..brewutil import process_age_s

    if pid is None:
        try:
            pid = _dev_service_info().get("pid")
        except Exception:
            return None
    return process_age_s(pid)


def _dev_boot_state() -> dict:
    """DEV-7(d): bootstrap progress rides EVERY status path — the not-
    installed view is exactly where a dashboard bootstrap runs."""
    with _DEV_BUILD_LOCK:
        return dict(_DEV_BOOT, log=list(_DEV_BOOT["log"][-20:]))


def _dev_status_sync() -> dict:
    from .. import cli, devsrc, kegstash, patchsource
    # SEAM-1: resolve patch_store THROUGH the sibling module (late lookup),
    # not by from-import value — tests monkeypatch patches_mod.patch_store
    # and a by-value copy silently kept calling the REAL store.
    from . import patches as _patches_mod

    cfg = devsrc.load_config()
    if not cfg:
        return {"installed": False,
                "reason": "dev.json missing — run: omlx-uplift dev bootstrap",
                "bootstrap": _dev_boot_state()}
    import os

    clone_ok = os.path.isdir(os.path.join(devsrc.src_path(cfg), ".git"))
    build_patches = patchsource.enabled_build_patches(
        _patches_mod.patch_store())
    # content that a DRIFT report must NOT blame on a hand edit: stored
    # diffs of patches that left the build set (rescope/disable residue)
    try:
        residue_pool = patchsource.build_residue_pool(
            _patches_mod.patch_store(), build_patches)
    except Exception:
        residue_pool = None
    out = devsrc.status(cfg, build_patches if clone_ok else None,
                        residue_patches=residue_pool)
    if not clone_ok:
        out["installed"] = False
        out["bootstrap"] = _dev_boot_state()
        return out
    # staleness: built keg vs the tip the CURRENT patch set would produce
    # (expected_tip replays materialize in a throwaway worktree — git-only,
    # deterministic shas)
    exp = devsrc.expected_tip(build_patches, cfg)
    built = cfg.get("built_sha")
    out["built_sha"] = built
    out["expected_tip"] = exp.get("tip")
    out["stale"] = bool(exp.get("ok")) and built != exp.get("tip")
    # BUILD-ZONE honesty (user-machine report, 2026-10-18): stale is a fact about
    # shas, not a verdict. Classify by CONTENT so the warning chip lights
    # only when the enabled patch set is genuinely not in the installed
    # build — residue from a rescope gets a quiet cleanup hint, and the
    # base advancing gets only the informational base_stale note.
    try:
        _cls = devsrc.classify_build(devsrc.src_path(cfg), built,
                                     cfg.get("built_base"), exp,
                                     build_patches, residue_pool)
    except Exception:
        _cls = {"needs_rebuild": bool(out["stale"]),
                "build_ahead": False, "build_state": "classify-error",
                "reason": "could not verify the installed build against "
                          "the patch set"}
    _build_reason = _cls.pop("reason", "")
    out.update(_cls)
    out["build_reason"] = _build_reason
    out["base_stale"] = bool(built and cfg.get("built_base")
                             and out.get("base")
                             and cfg["built_base"] != out.get("base"))
    # Log what was measured, once per transition — the dashboard poll runs
    # every few seconds, so an unconditional warning would flood the omlx
    # log. state+reason is the same pair the card shows: an operator grepping
    # the server log gets the concrete verdict, not just 'stale' (user ask:
    # "this should be a warning in there"). needs_rebuild/hand/missing are
    # real -> WARNING; the harmless cleanup/base states -> INFO.
    _state = out.get("build_state")
    if _state != _LAST_BUILD_STATE.get("state"):
        _LAST_BUILD_STATE["state"] = _state
        # name WHAT changed, not just that something did (user-machine ask
        # 2026-10-29): drift_check already resolves the evidence down to
        # files and versions, and it used to ride a hover tooltip only.
        # The same sentence the card shows now reaches the server log.
        _det = (out.get("drift") or {}).get("detail") or ""
        _msg = ("omlx-dev build [%s]: %s" % (_state, _build_reason))
        if _det and _det != "clean" and _det not in _build_reason:
            _msg += " | what changed: " + _det
        if out.get("needs_rebuild") or _state in ("hand-content",
                                                  "missing-content",
                                                  "version-fallback",
                                                  "never-built",
                                                  "classify-error"):
            _LOG.warning(_msg)
        elif _state != "current":
            _LOG.info(_msg)
        else:
            _LOG.debug(_msg)
    # DEV-11: AUTO UPDATE — TRACK HEAD. The tip probe is LOCAL-only (rev-parse
    # of the already-fetched sync ref) — the boot hook fetches first, the
    # dashboard poll must never pay for network.
    out["auto_update"] = bool(cfg.get("auto_update"))
    try:
        out["sync_tip"] = devsrc.base_sha_of(cfg)
    except devsrc.DevsrcError:
        out["sync_tip"] = None
    out["update_available"] = bool(out["auto_update"] and out["sync_tip"]
                                   and cfg.get("built_base")
                                   and cfg["built_base"] != out["sync_tip"])
    # RESTART NEEDED (DEV-6): the keg exists at tip but the RUNNING process
    # booted before the build finished. Wall-clock compare: the service's
    # start time is derived from `ps etime`; unknown age => never claim fresh.
    built_at = cfg.get("built_at")
    started_wall = None
    if getattr(cli._service_state, "__module__", "") != "omlx_uplift.cli":
        out["service_running"] = cli._service_state("omlx-dev") in (
            "started", "running")
        if out["service_running"] and built_at:
            age = _dev_service_age(cfg)
            if age is not None:
                started_wall = time.time() - age
    else:
        sinfo = _dev_service_info()
        out["service_running"] = bool(sinfo.get("running")) or (
            sinfo.get("status") in ("started", "running"))
        if out["service_running"] and built_at:
            try:
                age = _dev_service_age(cfg, pid=sinfo.get("pid"))
            except TypeError:
                age = _dev_service_age(cfg)
            if age is not None:
                started_wall = time.time() - age
    out["restart_needed"] = bool(built_at and started_wall is not None
                                 and _iso_to_epoch(built_at) > started_wall)
    rt = devsrc.runtime_config(cfg)
    out["port"] = rt["port"]
    out["base_path"] = rt["base_path"]
    out["vanilla_port"] = devsrc.vanilla_port()
    # The isolation strip names BOTH services on one line, so the vanilla
    # service's own state rides along — same verdict helper as the dev
    # service above, spelled for the `omlx` formula. Never raises: an
    # unknown state prints as 'not running' (see _dev_service_up).
    out["vanilla_service_running"] = _dev_service_up("omlx")
    out["vanilla_base_path"] = devsrc.vanilla_base()
    out["share_configured"] = devsrc.share_map(cfg)
    out["share_filenames"] = dict(devsrc.SHARE_FILENAMES)
    out["share_realized"] = _dev_share_realized(cfg)
    with _DEV_BUILD_LOCK:
        out["build"] = dict(_DEV_BUILD, log=list(_DEV_BUILD["log"][-20:]))
        out["bootstrap"] = dict(_DEV_BOOT, log=list(_DEV_BOOT["log"][-20:]))
    out["python"] = {"wanted": devsrc.wanted_python(cfg),
                     "installed": devsrc.keg_python(kegstash.active_keg()),
                     "choices": list(devsrc.PYTHON_MINORS)}
    out["python_pending"] = bool(out["python"]["installed"]) and (
        out["python"]["installed"] != out["python"]["wanted"])
    out["build_patches"] = [{"id": p["id"], "version": p.get("version")}
                            for p in build_patches]
    return out


@api_router.get("/dev/status")
async def dev_status(is_admin: bool = Depends(require_admin)):
    return await asyncio.to_thread(_dev_status_sync)


class DevBuildRequest(BaseModel):
    with_custom_kernel: Optional[bool] = None   # None = inherit receipt
    with_grammar: Optional[bool] = None
    restart_after: bool = False                  # DEV-6: REBUILD AND RESTART


def _dev_build_run(opts: dict) -> None:
    """BE-1: consume devsrc.run_dev_build's structured BuildResult — no
    more SimpleNamespace contract, no stdout capture, no print scraping.
    BUILD-PROGRESS-1 (user 2026-10-10: "omlx-dev (re)build from the
    dashboard should log the progress"): every engine line — including
    the streamed brew build output — appends to the shared job log the
    moment it is emitted, so the panel's BUILDING chip and (on failure)
    the log tail show live progress instead of silence for minutes.
    DEV-10 quiet-success kept honestly: on SUCCESS the filled log is
    dropped at completion (the toast + fresh status line are the success
    signal; the audit trail lives in dev-install.log); on FAILURE the
    streamed lines stay — that is the progress the user needs to read."""
    from .. import devsrc

    state = {"streamed": False}

    def on_line(_res, _stream, text):
        state["streamed"] = True
        with _DEV_BUILD_LOCK:
            _DEV_BUILD["log"].append(str(text))

    rc = 1
    try:
        res = devsrc.run_dev_build(
            with_custom_kernel=bool(opts.get("with_custom_kernel")),
            with_grammar=bool(opts.get("with_grammar")),
            dry_run=False, on_line=on_line, trigger="dashboard")
        if not res.ok:
            keep = ["the previous omlx-dev keg and branch are "
                    "intact — nothing to roll back; fix or disable "
                    "the named patch, then rebuild"]
            if not state["streamed"]:
                # a caller-engine without on_line support (tests, older
                # fakes): carry the err lines over from the finished
                # result so the failure log stays complete
                keep = [t for s, t in res.lines if s == "err"] + keep
            with _DEV_BUILD_LOCK:
                _DEV_BUILD["log"].extend(keep)
        else:
            with _DEV_BUILD_LOCK:
                _DEV_BUILD["log"] = []
        rc = res.returncode
    except Exception as exc:  # never leave the job stuck on "running"
        with _DEV_BUILD_LOCK:
            _DEV_BUILD["log"].append(f"build crashed: {exc}")
    restart_after = bool(opts.get("restart_after")) and rc == 0
    with _DEV_BUILD_LOCK:
        _DEV_BUILD["running"] = False
        _DEV_BUILD["result"] = rc
    if restart_after:
        # detached (the builder thread's own server may be the dev service)
        import subprocess

        subprocess.Popen(
            ["sh", "-c", "sleep 1; brew services restart omlx-dev "
                         ">> /tmp/omlx-dev-restart.log 2>&1"],
            start_new_session=True)


@api_router.post("/dev/build")
async def dev_build(req: DevBuildRequest,
                    is_admin: bool = Depends(require_admin)):
    with _DEV_BUILD_LOCK:
        if _DEV_BUILD["running"]:
            return {"started": False, "running": True,
                    "reason": "a build is already running"}
        _DEV_BUILD["running"] = True
        _DEV_BUILD["result"] = None
        _DEV_BUILD["log"] = ["build started"]
    threading.Thread(target=_dev_build_run, daemon=True,
                     args=(req.model_dump(),)).start()
    return {"started": True}


class DevReconfigureRequest(BaseModel):
    port: Optional[int] = None
    base_path: Optional[str] = None
    share: Optional[list[str]] = None
    no_share: Optional[list[str]] = None


def _dev_reconfigure_sync(req: DevReconfigureRequest) -> dict:
    from types import SimpleNamespace

    from .. import cli

    rc = cli.cmd_dev_reconfigure(SimpleNamespace(
        port=req.port, base_path=req.base_path,
        share=req.share or [], no_share=req.no_share or [],
        interactive=False))
    return {"ok": rc == 0, "status": _dev_status_sync()}


class DevBaseRequest(BaseModel):
    # DEV-7 base-root chooser: None/"" clears the pin (= follow the sync
    # ref, dashboard wording "follow vanilla omlx keg"); otherwise a commit
    # sha/short sha from GET /dev/commits — validated against dev-src.
    pin: Optional[str] = None


def _dev_build_info_sync() -> dict:
    """BUILD-1: the header's DEV superscript — which omlx commit + version the
    built omlx-dev keg tracks, and which build-scope patches it carries.

    Deliberately CHEAP: file reads only. No fetch, no worktree replay, no
    `git rev-list` (unlike /dev/status, which is the patches page's heavy
    truth). The base commit comes from the build receipt (dev.json
    'built_base'); only a keg built before that key existed pays one local
    rev-parse. Never raises: any problem answers installed=False so the
    header simply shows no badge instead of a wrong one.
    """
    from .. import devsrc, patchsource

    try:
        from . import patches as _patches_mod

        cfg = devsrc.load_config()
        if not cfg:
            return {"installed": False}
        base = (cfg.get("built_base") or "").strip()
        if not base:
            # no receipt (pre-DEV-11 keg): devsrc remains the ONE definition
            # of the base (pin else sync-ref tip); costs one local rev-parse
            base = devsrc.base_sha_of(cfg) or ""
        patches = [{"id": p.get("id"), "version": p.get("version")}
                   for p in patchsource.enabled_build_patches(
                       _patches_mod.patch_store(), with_bytes=False)]
        keg = None
        try:
            from .. import kegstash

            keg = kegstash.active_keg() or None
        except Exception:
            _LOG.debug("active keg unknown", exc_info=True)
        return {"installed": True,
                "base_sha": base or None,
                "keg": keg,
                "built_sha": (cfg.get("built_sha") or "").strip() or None,
                "built_at": cfg.get("built_at"),
                "sync_ref": cfg.get("sync_ref"),
                "omlx_version": _omlx_running_version(),
                "patches": patches}
    except Exception:
        return {"installed": False}


def _omlx_running_version() -> str | None:
    """Version of the omlx package THIS process serves. The uplift .pth runs
    inside the keg that mounted it, so on the dev keg this is exactly the
    built version (BUILD-1: never read a file on disk — the U10 lesson)."""
    import importlib.metadata

    for name in ("omlx", "omlx-dev"):
        try:
            return importlib.metadata.version(name)
        except Exception:
            continue
    try:
        import omlx

        v = getattr(omlx, "__version__", None)
        return str(v) if v else None
    except Exception:
        return None


@api_router.get("/dev/build-info")
async def dev_build_info(is_admin: bool = Depends(require_admin)):
    return await asyncio.to_thread(_dev_build_info_sync)


@api_router.get("/dev/commits")
async def dev_commits(limit: int = 50,
                      is_admin: bool = Depends(require_admin)):
    """Bounded upstream commit list for the base-root chooser (DEV-7)."""
    from .. import devsrc

    def sync():
        cfg = devsrc.load_config()
        if not cfg:
            return {"installed": False, "commits": []}
        try:
            return {"installed": True,
                    "commits": devsrc.recent_commits(cfg, limit=limit),
                    "sync_ref": cfg.get("sync_ref")}
        except devsrc.DevsrcError as exc:
            raise HTTPException(status_code=409, detail=str(exc))

    return await asyncio.to_thread(sync)


@api_router.post("/dev/base")
async def dev_base(req: DevBaseRequest,
                   is_admin: bool = Depends(require_admin)):
    """Pin (or un-pin) the commit omlx-dev materializes from (DEV-7).
    Writing the pin alone changes nothing on disk — the next rebuild
    re-cuts uplift-dev from it, same as every other patch-set change."""
    from .. import devsrc

    def sync():
        cfg = devsrc.load_config()
        if not cfg:
            raise HTTPException(status_code=409,
                                detail="omlx-dev not bootstrapped — run "
                                       "omlx-uplift dev bootstrap first")
        pin = (req.pin or "").strip()
        if pin:
            try:
                resolved = devsrc.base_sha_of(dict(cfg, base_pin=pin))
            except devsrc.DevsrcError as exc:
                raise HTTPException(status_code=400, detail=str(exc))
            if not resolved:
                raise HTTPException(status_code=400,
                                    detail=f"{pin!r} is not a commit in dev-src")
            cfg["base_pin"] = resolved
            # DEV-11 invariant: pinned to a commit = never auto-updates.
            # Turn the flag off as part of the pin, not as a boot-time
            # secret override that contradicts what the UI shows.
            cfg["auto_update"] = False
        else:
            cfg.pop("base_pin", None)
        devsrc.save_config(cfg)
        return {"ok": True, "base_pin": cfg.get("base_pin"),
                "status": _dev_status_sync()}

    return await asyncio.to_thread(sync)


class DevBootstrapRequest(BaseModel):
    # DEV-7(d): bootstrap from the dashboard. All optional: omitted fields
    # take the same defaults as `omlx-uplift dev bootstrap --yes` (origin
    # from the installed omlx tap head, sync origin/main, port 8001).
    origin: Optional[str] = None
    sync_ref: Optional[str] = None
    port: Optional[int] = None


def _dev_boot_run(opts: dict) -> None:
    from .. import cli

    argv = ["bootstrap", "--yes"]
    if opts.get("origin"):
        argv += ["--origin", str(opts["origin"])]
    if opts.get("sync_ref"):
        argv += ["--sync-ref", str(opts["sync_ref"])]
    if opts.get("port"):
        argv += ["--port", str(int(opts["port"]))]
    rc = 1
    try:
        import contextlib
        import io

        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.cmd_dev(argv)
        lines = [l.strip() for l in (out.getvalue() + err.getvalue()).splitlines()
                 if l.strip()]
    except Exception as exc:  # never leave the job stuck on "running"
        lines = [f"bootstrap crashed: {exc}"]
    with _DEV_BUILD_LOCK:
        _DEV_BOOT["log"].extend(lines[-25:])
        _DEV_BOOT["running"] = False
        _DEV_BOOT["result"] = rc


@api_router.post("/dev/bootstrap")
async def dev_bootstrap(req: DevBootstrapRequest,
                        is_admin: bool = Depends(require_admin)):
    """Clone dev-src + create the formula branch (the CLI bootstrap, run
    detached). The brew build afterwards still needs `dev build` /
    Rebuild — and, first time only, Homebrew's own install step."""
    with _DEV_BUILD_LOCK:
        if _DEV_BOOT["running"] or _DEV_BUILD["running"]:
            return {"started": False, "running": True,
                    "reason": "a bootstrap or build is already running"}
        _DEV_BOOT["running"] = True
        _DEV_BOOT["result"] = None
        _DEV_BOOT["log"] = ["bootstrap started"]
    threading.Thread(target=_dev_boot_run, daemon=True,
                     args=(req.model_dump(),)).start()
    return {"started": True}


def _dev11_evaluate(cfg: dict) -> dict:
    """DEV-11: decide whether the boot auto-upgrade should run. Pure git +
    config, no brew — cheap enough for a boot thread, safe to unit-test.

    Invariants (ticket acceptance 5): the flag must be ON *and* the base
    un-pinned (tracking HEAD). A pinned base never auto-updates no matter
    what the flag says. 'HEAD moved' = sync-ref tip != base commit the
    current keg was cut from (built_base, written by run_dev_build).
    Kegs built before this field existed re-baseline silently: no
    auto-build from unknown provenance."""
    from .. import devsrc

    if not cfg.get("auto_update"):
        return {"run": False, "reason": "flag off"}
    if (cfg.get("base_pin") or "").strip():
        return {"run": False, "reason": "base pinned"}
    try:
        devsrc.fetch_sync_ref(cfg)      # network — boot thread only
        tip = devsrc.base_sha_of(cfg)   # sync-ref tip (no pin: the tip)
    except devsrc.DevsrcError as exc:
        return {"run": False, "reason": f"sync ref: {exc}"}
    if not tip:
        return {"run": False, "reason": "sync tip unknown"}
    built_base = cfg.get("built_base") or ""
    if not built_base:
        return {"run": False, "reason": "rebuilt once to record base",
                "rebaseline": tip}
    if built_base == tip:
        return {"run": False, "reason": "up to date"}
    return {"run": True, "reason": f"HEAD moved {built_base[:12]} -> "
                                   f"{tip[:12]}"}


def dev11_boot_check() -> None:
    """DEV-11 boot hook — runs in a daemon thread from the lifespan wrap.
    Flag ON + tracking HEAD + tip moved → runs the SAME manual build path
    (run_dev_build: materialize → stamp build_version → brew install
    --skip-link → activate switch, KEG-VERSIONED: live keg untouched the
    whole build) in a detached subprocess. Never blocks or crashes
    serving; any surprise logs at debug and vanishes (a dev-box nicety,
    not a serving dependency)."""
    import logging
    import subprocess
    import sys

    log = logging.getLogger("omlx_uplift")
    try:
        from .. import devsrc

        # Only the DEV keg may auto-build omlx-dev. A vanilla-keg server
        # sharing this machine (or a foreign interpreter via the .pth)
        # must never trigger dev builds (DEV-6 scope discipline).
        probe = f"{sys.prefix} {sys.executable}".lower()
        if "/omlx-dev/" not in probe:
            return
        cfg = devsrc.load_config()
        if not cfg:
            return
        v = _dev11_evaluate(cfg)
        log.debug("dev-11 boot check: %s", v.get("reason"))
        if v.get("rebaseline"):
            fresh = devsrc.load_config() or cfg
            fresh["built_base"] = v["rebaseline"]
            devsrc.save_config(fresh)
            return
        if not v.get("run"):
            return
        # Detached like /dev/restart: a brew reinstall may replace THIS
        # process's own files (dev keg serving) — build outside, restart
        # after, and the new build answers the next load.
        subprocess.Popen(
            [sys.executable, "-m", "omlx_uplift.cli", "dev", "auto-build"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True)
    except Exception:
        log.debug("dev-11 boot check failed", exc_info=True)


class DevAutoUpdateRequest(BaseModel):
    enabled: bool


@api_router.post("/dev/auto-update")
async def dev_auto_update(req: DevAutoUpdateRequest,
                          is_admin: bool = Depends(require_admin)):
    """Toggle AUTO UPDATE — TRACK HEAD (DEV-11). Default OFF; persists in
    dev.json. Turning it ON while pinned is refused (the invariant is the
    UI's truth, not a boot-time secret)."""
    from .. import devsrc

    on = bool(req.enabled)

    def sync():
        cfg = devsrc.load_config()
        if not cfg:
            raise HTTPException(status_code=409,
                                detail="omlx-dev not bootstrapped — run "
                                       "omlx-uplift dev bootstrap first")
        if on and (cfg.get("base_pin") or "").strip():
            raise HTTPException(status_code=409,
                                detail="base is pinned — un-pin (follow "
                                       "HEAD) before enabling auto-update")
        cfg["auto_update"] = on
        devsrc.save_config(cfg)
        return {"ok": True, "auto_update": on,
                "status": _dev_status_sync()}

    return await asyncio.to_thread(sync)


class DevPythonRequest(BaseModel):
    version: str


@api_router.post("/dev/python")
async def dev_python(req: DevPythonRequest,
                     is_admin: bool = Depends(require_admin)):
    """Save the python omlx-dev builds on - the same dev.json choice as
    `dev install --with-python3XX`. The next build applies it."""
    from .. import brewutil, devsrc

    def sync():
        if req.version not in devsrc.PYTHON_MINORS:
            raise HTTPException(status_code=422,
                                detail="unsupported Python version")
        cfg = devsrc.load_config()
        if not cfg:
            raise HTTPException(status_code=409,
                                detail="omlx-dev is not set up - run "
                                       "omlx-uplift dev setup first")
        cfg["build_options"] = sorted(devsrc._effective_build_flags(
            cfg, devsrc._explicit_flags(False, False, req.version),
            brewutil))
        devsrc.save_config(cfg)
        return {"ok": True, "status": _dev_status_sync()}

    return await asyncio.to_thread(sync)


@api_router.post("/dev/reconfigure")
async def dev_reconfigure(req: DevReconfigureRequest,
                          is_admin: bool = Depends(require_admin)):
    res = await asyncio.to_thread(_dev_reconfigure_sync, req)
    if not res["ok"]:
        raise HTTPException(status_code=422, detail="reconfigure failed")
    return res


@api_router.post("/dev/restart")
async def dev_restart(is_admin: bool = Depends(require_admin)):
    """brew services restart omlx-dev. When the dev dashboard calls this,
    ITS OWN server is the target — so the restart runs DETACHED after a
    short grace: the JSON response must leave the socket before launchd
    takes the process down."""
    import subprocess

    out = await asyncio.to_thread(_dev_status_sync)
    subprocess.Popen(
        ["sh", "-c", "sleep 2; brew services restart omlx-dev "
                     ">> /tmp/omlx-dev-restart.log 2>&1"],
        start_new_session=True)
    out["ok"] = True
    out["restarting"] = True
    return out


def _supervisor_kind(env: dict) -> Optional[str]:
    """Which watchdog respawns THIS process, or None when none is provable.

    Order = most specific marker first:
      OMLX_SUPERVISED   — 'menubar' from the app, 'launchd' from the
                          brew formulas (vanilla contract).
      XPC_SERVICE_NAME  — launchd injects the job label into EVERY job's
                          environment (verified via `launchctl print`);
                          a terminal `omlx serve` never carries it. PPID
                          is deliberately NOT a signal: a reparented CLI
                          run looks identical to a launchd child.
    """
    sup = (env.get("OMLX_SUPERVISED") or "").strip()
    label = (env.get("XPC_SERVICE_NAME") or "").strip()
    # the formulas (vanilla and omlx-dev) set OMLX_SUPERVISED=launchd too
    if sup == "launchd" or (not sup and label):
        return f"launchd:{label}" if label else "launchd"
    if sup:
        return sup
    return None


class ServerRestartRequest(BaseModel):
    force: bool = False


# Path deliberately avoids vanilla's /admin/api/server/restart: FastAPI
# matches duplicates in registration order and vanilla registers first, so
# a same-name route would still hit the OMLX_SUPERVISED gate — on the
# /admin/api alias AND through the viewer's /uplift/api→/admin/api proxy.
@api_router.post("/restart-server")
async def server_restart(req: ServerRestartRequest,
                         is_admin: bool = Depends(require_admin)):
    """Self-terminate so the supervisor restarts this server.

    Detection failure is a 200 {ok: false, supervised: false} — NOT an
    exception: the caller's next move (arm FORCE RESTART) is normal flow,
    not an error path. force=true kills regardless of detection.
    """
    import subprocess

    kind = _supervisor_kind(os.environ)
    if not kind and not req.force:
        return {"ok": False, "supervised": False,
                "detail": "no supervisor detected (not a launchd job, no "
                          "menubar) — a restart would end the server. "
                          "Use FORCE RESTART if you know it gets respawned."}

    # Detached, like /dev/restart: the kill must fire AFTER this JSON
    # leaves the socket. SIGTERM = uvicorn graceful shutdown; launchd /
    # menubar respawn with their usual ~5 s backoff.
    subprocess.Popen(
        ["sh", "-c", f"sleep 1.5; kill -TERM {os.getpid()}"],
        start_new_session=True)
    return {"ok": True, "restarting": True, "supervisor": kind,
            "forced": bool(req.force and not kind),
            "expected_downtime_seconds": 7}
