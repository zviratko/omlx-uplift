"""dev-src build engine: run_dev_build, patch source refresh, build body, and recheck_build_patches."""

from __future__ import annotations

import os
import tempfile

from . import patches as _patches
from .devsrc_carry import BuildResult

def run_dev_build(*, with_custom_kernel: bool = False,
                  with_grammar: bool = False, dry_run: bool = False,
                  with_python312: bool = False,
                  conditional: bool = False,
                  skip_guard: bool = False,
                  warn=None, on_line=None, on_patch_failure=None,
                  trigger: str = "cli") -> BuildResult:
    """One rebuild path (DEV-context decision 3): re-cut uplift-dev from
    the synced base with one commit per enabled build patch, then the
    KEG-VERSIONED brew build (plain `install` of a freshly stamped fake
    version — never reinstall/--HEAD). Both always re-stage the branch
    tip (`brew upgrade` would no-op on a head).

    conditional: 'dev upgrade' semantics (user 2026-10-20) — after the
    deterministic materialize, skip the brew build entirely when the cut
    tip equals the last BUILT sha and that keg is still installed: omlx
    HEAD and the patch set both moved nothing, so the current keg IS
    this build. `dev install` (and --force on upgrade) stays the
    unconditional rebuild path.

    warn: optional callable printing the DEV-context-7 coexistence warning
    just before the brew subprocess (CLI passes its printer; the dashboard
    passes None — the service restart it manages itself).
    on_line: optional callback (result, stream, text) fired as each line
    is emitted — the CLI streams progress live instead of waiting for the
    engine to return. The result is the in-flight BuildResult (fields set
    so far).
    Returns BuildResult; never raises for expected failure stages."""
    from . import devsrc as _ds
    import logging as _logging

    from . import brewutil, patchsource
    from . import patches as _patches_mod

    res = _ds.BuildResult(ok=False, stage="config", returncode=2, lines=[],
                      on_line=on_line)
    cfg = _ds.load_config()
    if not cfg:
        _ds._emit(res, "err", "omlx-dev is not bootstrapped yet — run: "
                          "omlx-uplift dev bootstrap")
        return res
    path = _ds.src_path(cfg)
    # patch process log (PROCESS-LOG-1): opened BEFORE any guarded step so
    # even a clone-missing or fetch failure lands in the file the CLI
    # points at for 'investigation'. devsrc/patchsource/diffapply log their
    # decisions on the shared "omlx_uplift" logger via _ph; the milestone
    # stream (_emit) mirrors through res.fh into the same file. The previous
    # build moves to dev-install.log.1 — the CURRENT build is what an
    # investigation needs, and 'only useless past information' was the old
    # file's defining trait. try/finally: the OLD early returns skipped
    # removeHandler and leaked one handler per failed build into the
    # dashboard's process (LOG-1 family).
    #
    # LOG-2 (2026-10-09): the handler must be attached BEFORE the source
    # refresh, not after it. The refresh's curated sync + drift check are
    # exactly what emits the 'gate REJECTED' warning the user sees on the
    # console — attached late, that line printed to stderr, the log the
    # CLI points at for 'investigation' stayed empty, and a user who
    # disabled the offending patch saw the (now harmless) rejection echo
    # with no way to tell it apart from the failure that had stopped the
    # build. The printed hint stays truthful only if the log holds it.
    log_dir = os.path.join(_patches.default_base_dir(), "logs")
    os.makedirs(log_dir, exist_ok=True)
    res.log_path = os.path.join(log_dir, "dev-install.log")
    try:
        if os.path.exists(res.log_path):
            os.replace(res.log_path, res.log_path + ".1")
    except OSError:
        pass
    _ph = _logging.FileHandler(res.log_path)
    _ph.setFormatter(_logging.Formatter(
        "%(asctime)s - %(name)s - %(levelname)s - %(message)s"))
    _root = _logging.getLogger("omlx_uplift")
    _root.addHandler(_ph)
    _root.setLevel(min(_root.level or _logging.INFO, _logging.INFO))
    try:
        from . import __version__ as _uv
        res.fh = open(res.log_path, "a")
        _ds._emit(res, "out", "=== omlx-uplift dev build %s — uplift %s, "
                          "trigger %s%s%s" % (
            _patches.now_iso(), _uv, trigger,
            ", --with-custom-kernel" if with_custom_kernel else "",
            ", --with-grammar" if with_grammar else ""))
        if not os.path.isdir(os.path.join(path, ".git")):
            _ds._emit(res, "err", f"dev-src clone missing ({path}) — run: "
                              "omlx-uplift dev bootstrap")
            res.stage, res.returncode = "clone", 2
            return res
        _ds._emit(res, "detail", f"dev-src clone: {path}  origin: "
                             f"{cfg.get('origin') or '?'}  sync ref: "
                             f"{cfg.get('sync_ref') or '?'}")
        try:
            _ds.ensure_clone(cfg)            # drift guard before any fetch
            if not _ds.worktree_clean(path):
                _ds._emit(res, "err", f"dev-src worktree is dirty: {path}\n"
                                  "uplift refuses to re-cut the branch over "
                                  "local edits — commit or discard them "
                                  "first.")
                res.stage, res.returncode = "worktree", 1
                return res
            _ds.fetch_sync_ref(cfg)
            _ds._emit(res, "detail", f"fetched {cfg.get('sync_ref')} -> "
                                 f"{(_ds._rev_parse(cfg['sync_ref'], path) or '?')[:12]}")
        except _ds.DevsrcError as exc:
            _ds._emit(res, "err", f"dev-src: {exc}")
            res.stage, res.returncode = "fetch", 1
            return res

        # UP-60 (2026-10-29): the tap formula and the source tree must agree on
        # the shared git-pinned dependencies BEFORE anything is built. The tap
        # checkout only moves with `brew update` while the source is re-fetched
        # every build, and the formula's pip step runs AFTER the package
        # install - so a lagging tap silently downgrades mlx-audio/mlx-lm and
        # the engine dies at import on a keg brew called healthy.
        guard_err = _ds._prebuild_dependency_guard(
            cfg, path, res, skip_guard=skip_guard)
        if guard_err:
            res.stage, res.returncode = "guard", 2
            return res

        # source refresh BEFORE collecting build patches (user policy
        # 2026-10-09): curated catalog (every build, not only a first
        # one) + drift check; an auto-promoted curated candidate must
        # be part of THIS build. Best-effort: a dead network never
        # blocks a build.
        _ds._refresh_patch_sources(cfg, res)

        build_patches = patchsource.enabled_build_patches(
            _patches_mod.PatchStore())
        return _run_dev_build_body(res, cfg, build_patches, patchsource,
                                   brewutil, with_custom_kernel,
                                   with_grammar, dry_run, warn,
                                   on_patch_failure, conditional=conditional,
                                   with_python312=with_python312,
                                   skip_guard=skip_guard)
    finally:
        _root.removeHandler(_ph)
        _ph.close()
        if res.fh:
            try:
                res.fh.close()
            except OSError:
                pass
            res.fh = None


def _refresh_patch_sources(cfg: dict, res) -> dict:
    """One source refresh before a dev build (user policy 2026-10-09):

    1. curated catalog sync — previously ran only when the store carried
       ZERO curated patches, so a published NEW VERSION of a bundled patch
       never reached the machine ('already_present' forever). Now every
       build runs it (network best-effort: any failure logs and the build
       continues; the store stays authoritative).
    2. drift check over github_pr/url sources against the CLEAN base
       checkout. For catalog-owned (not adopted) patches a validated
       candidate with no new safeguard hold auto-promotes inside
       check_all; user patches only light the update_available chip.

    Without a vanilla keg the dev keg stands in as the gate tree (DEC-1):
    the omlx-scope mount lands on it at boot, so it is the honest target
    (an empty tree_root silently skipped every new catalog entry — user-machine
    live bug: `dev upgrade` never installed bench-force-tg)."""
    from . import devsrc as _ds
    import tempfile

    from . import patchsource
    from . import patches as _patches_mod

    summary = {"catalog": None, "drift": None}
    store = _patches_mod.PatchStore()
    keg_sp = _ds._vanilla_keg_site_packages() or ""
    if not keg_sp:
        # DEC-1 (2026-10-20): a machine may have NO vanilla keg — then the
        # DEV keg is the runtime tree the omlx-scope mount lands on
        # (RUNTIME-MOUNT), and gating catalog entries against '' could never
        # install one (user-machine live: `dev upgrade` silently skipped
        # bench-force-tg while the dashboard, gating against the serving
        # tree, installed it fine). Resolve the dev keg through its OWN
        # interpreter probe (brewutil) — never by importing omlx here.
        from . import brewutil

        keg_sp = brewutil.keg_site_packages("omlx-dev") or ""
    # VER-1's doctrine covers NEW entries too, not just re-gates: the
    # catalog add-gate must run against the PRISTINE sync base — the tree
    # materialize will cut from — and not the live dev-src checkout, which
    # sits on the uplift-dev branch at the PREVIOUS base. A fresh catalog
    # patch whose context includes upstream commits newer than that branch
    # was gate-rejected there (devbox 2026-10-29: the first dev-scope
    # vendor refused 'gate refused — one or more files failed' while the
    # same bytes gated clean at the sync ref), and the box would only
    # converge one build after its base moved. The console path
    # (`patch curated --sync`) still gates the live tree.
    tmp = None
    base_wt = None
    try:
        tmp = tempfile.mkdtemp(prefix="uplift-drift-")
        base_wt = _ds.detached_base_worktree(cfg, tmp)
    except Exception as exc:                    # noqa: BLE001 — best-effort
        _ds._log.info("pristine base worktree unavailable (%s) — catalog gate "
                  "falls back to the live dev-src tree", exc)
        if tmp:
            import shutil

            shutil.rmtree(tmp, ignore_errors=True)
            tmp = None
    try:
        from . import curated as _curated

        cs = _curated.sync(store, keg_sp, build_root=base_wt or _ds.src_path(cfg))
        summary["catalog"] = cs
        changed = [k for k, v in cs["report"].items()
                   if not str(v.get("sync", "")).endswith("already_present")
                   and not str(v.get("sync", "")).startswith("skipped")]
        if changed:
            _ds._emit(res, "out", "curated: " + ", ".join(sorted(changed))
                  + (" — store updated" if cs.get("ok") else " (sync had errors)"))
        for note in cs.get("notes", []):
            _ds._log.info("curated sync note: %s", note)
        for pid, rep in sorted(cs["report"].items()):
            if rep.get("sync") == "pruned":
                _ds._emit(res, "out", "%s: retired on %s and still off after "
                          "%d days - deleted" % (pid, rep["retired"][:10],
                                                 _curated.PRUNE_AFTER_DAYS))
    except Exception as exc:                    # noqa: BLE001 — best-effort
        _ds._emit(res, "err", f"curated sync skipped: {exc}")
    if base_wt:
        try:
            dr = patchsource.check_all(store, keg_sp, dev_root=base_wt)
            summary["drift"] = dr
            # A row the user DISABLED already opted out of the build: a
            # re-gate that cannot land is its steady state, not a build
            # event (user report 2026-11-23: the retired specprefill-profile
            # printed 'source re-gate failed — 7/29 files' on every build
            # after `patch disable`). The same holds for a RETIRED (obsolete)
            # row: a merged PR's live diff can never forward-gate onto a
            # base that already carries it, so an upstreamed row would
            # reprint the failure line on EVERY build until removed
            # (user report 2026-12-14, oq-mem row after its graduation).
            # check_all still stores any candidate that validates — the
            # update_available announcement below is the cue to re-enable,
            # and that one stays on the console.
            quiet = set()
            try:
                quiet = _ds._drift_quiet_ids(store.load())
            except (OSError, ValueError, AttributeError) as exc:
                # display-only info: a store we cannot read keeps every row
                # treated as enabled (the old console behaviour) — but the
                # reason lands in the log, never silently (HYGIENE-3)
                _ds._log.info("patch store unreadable for the quiet check: %s", exc)
            regate_failed = []
            for pid, rep in (dr.get("reports") or {}).items():
                if rep.get("check") == "update_available" and rep.get("promoted"):
                    # "curated" only when it IS one of ours: a personal patch with
                    # AUTO UPDATE on used to be announced as a curated update
                    _ds._emit(res, "out", "%s: %s update v%s auto-promoted — %s" % (
                        pid,
                        "catalog" if rep.get("curated") else "source",
                        rep["v"],
                        "materialized in this build" if not rep.get("adopted_stale")
                        else "a stored version the source stopped changing"))
                elif rep.get("check") == "update_available":
                    _ds._emit(res, "out", f"{pid}: update v{rep['v']} available "
                                      "(Promote in the dashboard to adopt)")
                elif rep.get("check") == "obsolete":
                    _ds._emit(res, "out", f"{pid}: upstream now carries the patch "
                                      "(marked obsolete)")
                elif rep.get("check") == "obsolete_reversed":
                    _ds._emit(res, "out", f"{pid}: obsolete verdict REVERSED — the "
                                      "clean base re-gate still applies the "
                                      "diff, upstream does NOT carry it "
                                      "(restored to applied)")
                elif rep.get("check") == "delisted":
                    # a RETIRED catalog patch, not a failing source: say what
                    # happened to it and what is left for the operator (user
                    # report 2026-11-02 - this line used to read
                    # "source re-gate failed - HTTP 404")
                    _ds._emit(res, "out", f"{pid}: retired from the patch catalog"
                                      f" - {rep.get('reason') or 'no longer published'}")
                elif rep.get("check") == "source_behind":
                    # not a build fault and not a pin case: the stored copy
                    # builds; only the upstream source is behind it
                    if pid in quiet:
                        _ds._log.info("%s: %s", pid, rep.get("reason"))
                    else:
                        _ds._emit(res, "out", f"{pid}: {rep.get('reason')}")
                elif rep.get("check") == "error":
                    # LOG-2: the drift gate's failure used to vanish here while
                    # fetch_and_gate printed an unattributed 'gate REJECTED' —
                    # users read it as the build failing (it was not; the
                    # candidate simply cannot be stored). Name the patch.
                    detail = _ds.gate_failure_detail(rep)[:200]
                    if pid in quiet:
                        _ds._log.info("%s: source re-gate failed — %s "
                                  "(row disabled or retired — expected, not "
                                  "a build fault; stored version unchanged)",
                                  pid, detail)
                    else:
                        regate_failed.append(pid)
                        _ds._emit(res, "out", f"{pid}: source re-gate failed — "
                                          f"{detail} (stored version unchanged)")
            hint = _ds.pin_regate_hint(cfg, regate_failed)
            if hint:
                _ds._emit(res, "out", hint)
        except Exception as exc:                    # noqa: BLE001 — best-effort
            _ds._emit(res, "err", f"drift check skipped: {exc}")
        finally:
            if tmp:
                import shutil

                try:
                    _ds._git(["worktree", "remove", "--force", tmp],
                         cwd=_ds.src_path(cfg), check=False)
                except _ds.DevsrcError:
                    pass
                shutil.rmtree(tmp, ignore_errors=True)
    return summary


def _linkage_failure_file(log_path):
    """Name the file brew's fix_dynamic_linkage failed on, from the build
    log (the 'Failed changing dylib ID of <path>' line). None when the log
    is unreadable or the phrase is absent."""
    try:
        with open(log_path, encoding="utf-8", errors="replace") as fh:
            last = None
            for line in fh:
                if "Failed changing dylib ID of" in line:
                    last = line.split("Failed changing dylib ID of", 1)[1]
            if last:
                return os.path.basename(last.split()[0])
    except (OSError, IndexError):
        pass
    return None


def _failed_build_state(res, build_version, live_before, *,
                        cellar_root=None, opt_link=None, probes_runner=None):
    """BUG-11 failure-path state check.

    brew's fix_dynamic_linkage RESCUES the HeaderPadError (ofail, no raise),
    so finish() completes and optlink runs even when brew exits non-zero:
    opt/ can MOVE to the new keg although the build 'failed'. The fixed
    'never touched' message lied in that case (a user machine, 2026-12-16): the .pth
    remount never ran and the board came up without Uplift.

    Check the real state and recover:
      - opt/ not on the new keg -> the old message is true;
      - opt/ moved AND the new keg imports cleanly -> finish the activation
        (kegstash.activate remounts the .pth and fixes the linked record)
        with a WARN naming the file brew could not relink;
      - opt/ moved AND the probes fail -> point opt/ back at the old keg
        when it still exists, else a loud ERROR.

    Returns (ok, note). Never reports 'untouched' without checking.
    """
    from . import devguard, kegstash
    import subprocess as _sp

    cellar_root = cellar_root or kegstash.cellar_dir()
    opt_link = opt_link or kegstash.opt_link()
    new_keg = os.path.join(cellar_root, build_version)
    try:
        target = os.path.realpath(opt_link)
    except OSError:
        target = None
    now = os.path.basename(target) if target else None

    if now != build_version:
        return True, "the live keg was never touched (pin restored)"

    probes = devguard.post_build_probes(
        devguard.keg_python(new_keg),
        runner=probes_runner or _sp.run)
    if not probes:
        # The keg is sound; only brew's dylib-ID rewrite failed. Name the
        # file from the build log, finish the activation, and WARN.
        bad = _linkage_failure_file(res.log_path)
        try:
            sw = kegstash.activate(build_version, force=True)
            note = ("brew's linkage fixup failed%s but the new keg imports "
                    "cleanly — activation finished (%s); the relinked dylib "
                    "ID is the only difference"
                    % (" (%s)" % bad if bad else "",
                       sw.get("cellar_name") or build_version))
            return True, note
        except Exception as exc:
            return False, ("brew's linkage fixup failed and the activation "
                           "switch failed too: %s — retry with: omlx-uplift "
                           "dev use %s" % (exc, build_version))
    old_keg = os.path.join(cellar_root, live_before) if live_before else None
    if old_keg and os.path.isdir(old_keg):
        kegstash.activate(live_before, force=True)
        return False, ("the new keg cannot serve omlx AND opt/ had moved to "
                       "it — opt/ restored to %s; the board keeps the old "
                       "code until the next good build" % live_before)
    return False, ("the new keg cannot serve omlx AND opt/ had moved to it "
                   "with no old keg to restore — the board has no working "
                   "keg and no Uplift mount")


def _run_dev_build_body(res, cfg, build_patches, patchsource, brewutil,
                        with_custom_kernel, with_grammar, dry_run, warn,
                        on_patch_failure=None, conditional=False,
                        with_python312=False, skip_guard=False):
    from . import devsrc as _ds
    import subprocess

    from . import devguard
    from . import patches as _patches_mod

    _ds._emit(res, "out", f"patch process log: {res.log_path}")

    # PROCESS-LOG-1: say what is NOT in this build and why. The '+1 patch
    # commit(s)' line next to a 'patch status' showing three APPLIED rows
    # looked like two patches vanished — they did not: runtime-scope patches
    # mount on the live install at server start and never belong to the
    # branch. The log must answer that without a phone call.
    # UPSTREAMED honesty (user report 2026-10-19): an enabled build patch
    # that dropped out because upstream now carries it vanished WITHOUT a
    # console line — the note was stream 'detail' (file + dashboard only)
    # and covered just the 'both' scope. Every enabled patch the build set
    # left out now gets a visible line naming the reason.
    try:
        _store = _patches_mod.PatchStore()
        _build_ids = {p["id"] for p in build_patches}
        for _e in (_store.load().get("patches") or []):
            if not _e.get("enabled") or _e.get("id") in _build_ids:
                continue
            _sc = _patches_mod.patch_scope(_e)
            if _sc == _patches_mod.SCOPE_OMLX:
                # KEG-VERSIONED visibility (user 2026-10-20): the runtime
                # note must answer 'is it actually in the running code',
                # not just 'it mounts at some start'. The active tree's
                # content-hash id is the witness.
                _live = ""
                try:
                    from . import brewutil as _bu

                    _sp = _bu.keg_site_packages("omlx-dev")
                    _kid = (_patches_mod.keg_id(
                        os.path.join(_sp, "omlx")) if _sp else None)
                    if _kid and any(
                            (_v.get("kegs") or {}).get(_kid, {}).get("status")
                            == "applied"
                            for _v in (_e.get("versions") or [])):
                        _live = (" — APPLIED in the active keg "
                                 "(never part of the omlx-dev build)")
                    else:
                        _live = (" — not yet mounted; lands at the next "
                                 "server start (never part of the "
                                 "omlx-dev build)")
                except Exception:
                    _ds._log.debug("runtime overlay status probe failed", exc_info=True)
                if not _live:
                    _live = (" — mounts onto the running install at server "
                             "start, NOT part of the omlx-dev build")
                _ds._emit(res, "out", f"{_e['id']} [omlx]: runtime patch{_live}")
                continue
            if not _patches_mod.scope_touches_dev(_sc):
                continue
            if _e.get("state") == "obsolete":
                _ds._emit(res, "out", f"{_e['id']} [{_sc}]: UPSTREAMED — "
                                  "upstream now carries this patch, it is "
                                  "marked obsolete and is deliberately NOT "
                                  "rebuilt into this branch (disable/remove "
                                  "to retire it; proof: `git apply -R "
                                  "--check <id>.diff` on the pristine "
                                  "upstream mirror)")
            else:
                _why = str((_e.get("dev_absent") or {}).get("reason")
                           or "no usable stored version")
                _ds._emit(res, "out", f"{_e['id']} [{_sc}]: enabled build patch "
                                  f"absent from this build — {_why}")
    except Exception as exc:                    # noqa: BLE001 — note only
        _ds._log.debug("devsrc: runtime-scope note skipped: %s", exc)

    res.stage = "materialize"
    mres = _ds.materialize(build_patches, cfg, on_patch_failure=on_patch_failure)
    res.materialize = mres
    # VER-1: the resolver said 'build without it' — loud, honest lines;
    # these patches are NOT in the keg this build ships.
    for sk in mres.get("skipped_patches") or []:
        _ds._emit(res, "err", f"{sk['id']}: SKIPPED this build — no stored "
                          f"version applies (tried "
                          + ", ".join(f"v{t}" for t in sk.get("tried", [])) + ")")
    for c in mres.get("commits") or []:
        if c.get("fallback_from"):
            _ds._emit(res, "out", f"{c['id']}: v{c['fallback_from']} does not "
                              f"apply onto this base — built v{c['v']} "
                              "(nearest tested version) instead")
    if not mres.get("ok"):
        _ds._emit(res, "err", f"materialize FAILED: {mres.get('reason')}")
        for c in mres.get("commits", []):
            _ds._emit(res, "err", f"  applied before failure: {c['id']} "
                              f"v{c.get('v')}")
        _ds._emit(res, "err", "fix or disable the named patch, then re-run")
        if mres.get("failed_patch"):
            _ds._emit(res, "err", "  one way out — disable it and re-run:")
            _ds._emit(res, "err", f"    omlx-uplift patch disable "
                              f"{mres['failed_patch']}")
        _ds._emit(res, "err", f"  investigation: {res.log_path}")
        res.ok, res.returncode = False, 1
        return res

    tip = mres["tip"]
    res.tip = tip
    res.sync_ref = cfg.get("sync_ref")
    res.base_sha = mres.get("base") or ""
    commits = mres.get("commits", [])
    # PROCESS-LOG-1: WHAT landed on the branch — per patch the apply
    # method, file count and resulting commit — so an investigation starts
    # with facts, not guesses.
    _ds._emit(res, "detail", "branch %s re-cut from %s (git checkout -B; one "
                         "commit per patch, deterministic dates)"
          % (mres.get("branch"), str(mres.get("base"))[:12]))
    for c in commits:
        if c.get("sha"):
            _ds._emit(res, "detail",
                  "APPLIED %s v%s — strict patch -p1-style apply "
                  "(uplift diffapply, pre-checked all-or-nothing), "
                  "%s file(s) -> commit %s"
                  % (c["id"], c.get("v"), c.get("files", "?"),
                     c["sha"][:12]))
        elif c.get("skipped") == "already-present":
            _ds._emit(res, "detail", "%s v%s: base already carries the "
                                 "content — no commit"
                  % (c["id"], c.get("v")))
    res.n_applied = len([c for c in commits if c.get("sha")])
    res.n_skipped = len([c for c in commits
                         if c.get("skipped") == "already-present"])

    # CONDITIONAL UPGRADE (user 2026-10-20): materialize is deterministic —
    # the same base + the same patch set cut the SAME tip. If that tip is
    # what the last successful build already produced AND its keg is still
    # on disk, neither omlx HEAD nor the patches moved: nothing to rebuild.
    # Only 'dev upgrade' reaches this (install/--force/dry-run are always
    # full paths); the re-gate below already ran for that tip at its last
    # real build, so skipping it is safe here. The branch-truth stamp is
    # NOT: the same tip can be cut by NEW store entries (a patch removed and
    # re-added with identical bytes, e.g. an upload replaced by its catalog
    # twin), and without a stamp those cards read PENDING until a forced
    # rebuild although the running keg carries them.
    if conditional and not dry_run:
        built_sha = (cfg.get("built_sha") or "").strip()
        bver = (cfg.get("built_version") or "").strip()
        from . import kegstash as _ks
        if built_sha and tip == built_sha and bver and os.path.isdir(
                os.path.join(_ks.cellar_dir(), bver)):
            from . import patches as _patches_skip
            patchsource.mark_dev_applied(
                _patches_skip.PatchStore(), commits,
                skipped=mres.get("skipped_patches") or [])
            res.ok, res.returncode, res.stage = True, 0, "up-to-date"
            _ds._emit(res, "out", "up to date — neither omlx HEAD nor the patch "
                              f"set moved; keg {bver} IS this build "
                              "(dev install or dev upgrade --force rebuilds "
                              "anyway)")
            active = _ks.active_keg()
            if active and active != bver:
                _ds._emit(res, "out", f"note: the ACTIVE keg is '{active}' "
                                  "(a rollback) — 'omlx-uplift dev use "
                                  f"{bver}' switches back")
            return res

    # a materialize skip means the base already carries the patch — when
    # the patch is a since-MERGED PR that means it is no longer needed, so
    # stamp it obsolete NOW (best-effort network). Must run BEFORE
    # mark_dev_applied (which saves its own manifest reload — store-write
    # ordering rule).
    from . import patches as _patches_mod
    store = _patches_mod.PatchStore()
    res.upstreamed = patchsource.mark_upstreamed_if_merged(store, commits)
    # the branch IS the apply step for dev/both scopes — record it so the
    # dashboard stops showing 'pending' forever (reconcile never sees these)
    patchsource.mark_dev_applied(store, commits,
                                 skipped=mres.get("skipped_patches") or [])

    # re-gate BEFORE the rebuild (DEV-context decision 9) — failures mark
    # needs_review per patch, never silently skipped. VER-1: re-gate what
    # ACTUALLY got built (commits carry the fallback versions; resolver-
    # skipped patches built nothing and must not light a needs_review the
    # user already chose — they are reported via skipped_patches).
    built = [c for c in commits if c.get("sha") or c.get("skipped")]
    gated = _ds._build_patches_from_commits(built, patchsource) if built else []
    res.regate_failures = _ds.recheck_build_patches(gated) if gated else {}
    for pid, why in (res.regate_failures or {}).items():
        _ds._emit(res, "err", f"{pid}: RE-GATE FAILED (needs_review): {why}")
        _ds._emit(res, "err", "  one way out — disable it and re-run:")
        _ds._emit(res, "err", "    omlx-uplift patch disable " + pid)
        _ds._emit(res, "err", f"  investigation: {res.log_path}")

    flags = _ds._effective_build_flags(cfg, _ds._explicit_flags(
        with_custom_kernel, with_grammar, with_python312), brewutil)
    explicit = bool(with_custom_kernel or with_grammar or with_python312)
    cmd = brewutil.brew_build_cmd(flags)
    if dry_run:
        res.ok, res.returncode, res.stage = True, 0, "dry-run"
        _ds._emit(res, "out", "dry-run: would run: " + " ".join(cmd))
        return res

    # PREFLIGHT (user 2026-10-22): a custom-kernel build on a Mac without
    # the Metal toolchain dies minutes INTO brew (the formula guard is the
    # backstop). Ask interactively up front and offer the setup. The
    # headless path (service, dashboard trigger) cannot ask — but since
    # the 2026-11-21 user laptop handoff it must NOT fall through either: a cold
    # MetalToolchain cryptex mount fails the brew guard 9 s into an
    # otherwise healthy build, and only a pre-build probe can wait the
    # ~1 min the async remount takes.
    if "--with-custom-kernel" in flags:
        import sys as _sys

        if _sys.stdin is not None and _sys.stdin.isatty():
            if not _ds._offer_metal_toolchain():
                _ds._emit(res, "err", "Metal toolchain missing — stopped "
                                  "BEFORE the build: a kernel build "
                                  "cannot succeed without it. Install "
                                  "Xcode + MetalToolchain and re-run, or "
                                  "build plain: remove "
                                  "'--with-custom-kernel' from "
                                  "build_options in dev.json")
                res.ok, res.returncode, res.stage = False, 2, "toolchain"
                return res
        elif not _ds._await_metal_compiler(
                emit=lambda stream, text: _ds._emit(res, stream, text)):
            _ds._emit(res, "err", "Metal compiler not answering — stopped "
                              "BEFORE the build (the formula guard would "
                              "fail the same way seconds in). If this Mac "
                              "has Xcode, the MetalToolchain disk image "
                              "may still be mounting: wait ~1 min and "
                              "press Build again. If it never had the "
                              "toolchain: install Xcode + 'xcodebuild "
                              "-downloadComponent MetalToolchain', or "
                              "build plain — remove "
                              "'--with-custom-kernel' from build_options "
                              "in dev.json")
            res.ok, res.returncode, res.stage = False, 2, "toolchain"
            return res

    # KEG-VERSIONED (user 2026-10-20): a unique fake version per build,
    # stamped right before brew runs so the formula (which reads dev.json)
    # and this build can never disagree. brew installs it into its OWN
    # Cellar directory while the live keg keeps serving — no `reinstall`,
    # no unlink/backup window, and the previous binaries stay in Cellar
    # as the rollback artifact ('same sha, different bytes' impossible).
    import datetime as _dtv

    build_version = (_dtv.datetime.now(_dtv.timezone.utc)
                     .strftime("%Y%m%d.%H%M%S") + "." + tip[:7])
    stale = _ds._ensure_tap_formula(
        emit=lambda m: _ds._emit(res, "out", m))
    if stale:
        _ds._emit(res, "err", stale)
        _ds._emit(res, "err", f"  investigation: {res.log_path}")
        res.ok, res.returncode, res.stage = False, 2, "formula"
        return res
    cfg = _ds.load_config() or cfg
    cfg["build_version"] = build_version
    cfg["build_commit"] = tip
    if explicit and sorted(flags) != sorted(cfg.get("build_options") or []):
        # an explicit CLI flag is STICKY: 'dev install --with-grammar' on a
        # box without vanilla must not undo itself on the next build
        cfg["build_options"] = sorted(flags)
    _ds.save_config(cfg)
    res.build_version = build_version

    if warn:
        warn()
    res.stage = "build"
    # U19: the legacy flow needed a stash because brew reinstall DESTROYS
    # the outgoing keg. KEG-VERSIONED: a versioned live keg is already an
    # immutable rollback artifact — stashing it would duplicate GiB for
    # nothing. Legacy HEAD-* live kegs (pre-scheme installs) still stash.
    try:
        from . import kegstash

        live = kegstash.active_keg()
        if live and not kegstash.is_versioned(live):
            r = kegstash.stash()
            _ds._emit(res, "out", f"previous keg stashed: {r['name']} "
                              f"({r['method']}) — rollback: omlx-uplift "
                              f"dev use {r['name'][5:12]}")
            # DEV-13: retention is a policy, not a chore — best-effort
            # prune right after the build-path stash (dev.json
            # keg_stash_keep, default 5 builds; never prunes the slot
            # the active keg occupies). Failure here must never block the
            # rebuild.
            try:
                gone = kegstash.prune()
                if gone:
                    _ds._emit(res, "out", f"keg stash pruned: {', '.join(gone)}")
            except Exception:
                _ds._log.debug("keg stash prune failed", exc_info=True)
    except Exception as exc:
        _ds._emit(res, "err", f"keg stash skipped: {exc}")
    # install owns the pin (decision 3): brew refuses to reinstall a pinned
    # formula, so lift it for this one rebuild and restore it afterwards —
    # on success AND on failure (the pin must never silently disappear)
    subprocess.run(["brew", "unpin", "omlx-dev"], capture_output=True)
    # LINK-RECORD: heal a brew linked-keg record left pointing at another
    # keg (stale after `dev use`/`rollback`, or dangling) — `brew
    # reinstall` aborts its link step on it and `brew unlink` cannot
    # clear it. Best-effort: must never block the rebuild.
    try:
        from . import kegstash

        healed = kegstash.repair_link_record()
        if healed:
            _ds._emit(res, "out", f"self-heal: {healed}")
    except Exception as exc:
        _ds._emit(res, "err", f"link-record repair skipped: {exc}")
    _ds._emit(res, "out", "running: " + " ".join(cmd))
    # --quiet skips brew's caveats entirely (formula_installer: return if
    # quiet?) — the restart hint we print after RESULT replaces them.
    # KEG-VERSIONED: brew's install-time cleanup would prune the PREVIOUS
    # Cellar versions we keep as rollback artifacts — retention is ours
    # (prune_cellar below, keg_stash_keep), never brew's.
    import os as _os
    import time as _t
    _env = dict(_os.environ, HOMEBREW_NO_INSTALL_CLEANUP="1")
    # BUG-11: remember the live keg BEFORE brew runs — the failure path needs
    # it to tell 'untouched' from 'opt/ moved to the new keg' (brew's
    # fix_dynamic_linkage RESCUES the HeaderPadError, so finish() completes
    # and optlink runs even when brew exits non-zero).
    try:
        from . import kegstash as _ks_live
        _live_before = _ks_live.active_keg()
    except Exception:
        _live_before = None
    _t0 = _t.monotonic()
    rc = _ds._stream_build(res, [*cmd, "--quiet"], env=_env)
    _ds._emit(res, "detail", "brew exited rc=%d after %ds (cwd %s)"
          % (rc, int(_t.monotonic() - _t0), os.getcwd()))
    if rc != 0:
        subprocess.run(["brew", "pin", "omlx-dev"], capture_output=True)
        _ds._emit(res, "err", "brew build FAILED — checking what the failed "
                          "build left behind (pin restored)")
        # BUG-11: the old fixed 'never touched' message lied whenever opt/
        # had moved. Check the real state and recover; res.ok stays False
        # because brew DID exit non-zero — the recovery lives in the note.
        ok, note = _failed_build_state(res, build_version, _live_before)
        _ds._emit(res, "warn" if ok else "err", note)
        _ds._emit(res, "err", f"  investigation: {res.log_path}")
        res.ok, res.returncode = False, rc
        return res
    subprocess.run(["brew", "pin", "omlx-dev"], capture_output=True)
    # HARD VERIFICATION: brew can print Error and still exit 0 (observed
    # 2026-10-20 with the already-installed refusal) — the ONLY proof a
    # build happened is the keg directory our stamped version names.
    _expected_keg = os.path.join(kegstash.cellar_dir(), build_version)
    if not os.path.isdir(_expected_keg):
        _ds._emit(res, "err", f"brew exited {rc} but no keg was installed at "
                          f"Cellar/omlx-dev/{build_version} — the build did "
                          "NOT happen (live keg untouched)")
        _ds._emit(res, "err", f"  investigation: {res.log_path}")
        res.ok, res.returncode, res.stage = False, rc or 1, "verify"
        return res
    # UP-60 guard #2/#3: brew can exit 0 with a keg that cannot import its own
    # engine (observed 2026-10-29: mlx-lm downgraded to 0.31.1 by the formula's
    # late pip step, `from mlx_lm.generate import GenerationBatch` failed at
    # BOOT, and the build log said success). Probe the NEW keg's own interpreter
    # BEFORE the link switch, so a bad resolution fails the install and the
    # running board keeps the old keg instead of dying on restart.
    probes = devguard.post_build_probes(devguard.keg_python(_expected_keg))
    if probes and skip_guard:
        _ds._emit(res, "warn", "post-build import probes FAILED but --force was "
                           "given — activating anyway; the board may not start")
        for label, err in probes:
            _ds._emit(res, "warn", f"  [{label}] {err}")
        probes = []
    if probes:
        _ds._emit(res, "err", "the freshly built keg CANNOT serve omlx - refusing "
                          "to activate it; the live keg is unchanged")
        for label, err in probes:
            _ds._emit(res, "err", f"  import check failed [{label}]: {err}")
        _ds._emit(res, "err", f"  keg: {_expected_keg}")
        _ds._emit(res, "err", "  most likely a tap/source dependency skew "
                          "(UP-60): brew update, then rebuild; "
                          "`omlx-uplift dev install --force` skips this check")
        _ds._emit(res, "err", f"  investigation: {res.log_path}")
        res.ok, res.returncode, res.stage = False, 1, "probe"
        return res
    _ds._emit(res, "detail", "post-build import probes OK")

    # LINK SWITCH: brew ran --skip-link, so the live keg is still linked.
    # Flip opt/, brew's link record and the bin symlinks through our own
    # activate (same tested path as `dev use`). force=True is legitimate
    # here: the dev board by design still runs from the OLD keg.
    try:
        sw = kegstash.activate(build_version, force=True)
        _ds._emit(res, "out", f"active keg switched to {sw['cellar_name']} "
                          "(the running server keeps the old code until "
                          "restart)")
    except Exception as exc:
        _ds._emit(res, "err", f"build OK but the link switch FAILED: {exc} — "
                          "the live keg is UNCHANGED; retry the switch "
                          f"with: omlx-uplift dev use {build_version}")
        res.ok, res.returncode, res.stage = False, 1, "switch"
        return res
    cfg = _ds.load_config() or cfg
    cfg["built_sha"] = tip
    cfg["built_version"] = build_version
    # DEV-11: the base commit this keg was cut from — the boot hook
    # compares the CURRENT sync-ref tip against it to decide "HEAD moved"
    # without re-running materialize.
    cfg["built_base"] = res.base_sha
    # wall-clock build completion: the dashboard compares it against the
    # running service's start time to show RESTART NEEDED (DEV-6)
    cfg["built_at"] = _patches.now_iso()
    _ds.save_config(cfg)
    res.cfg = cfg
    mounted = brewutil.mount_into_dev_keg()
    _ds._emit(res, "out", f"omlx-dev built from {tip[:12]}; .pth mount "
                      + ("refreshed" if mounted else
                         "skipped (python minor mismatch — the uplift "
                         "carry below may heal it; the mount proof is "
                         "the judge)"))
    # KEG-VERSIONED retention: newest keg_stash_keep build dirs plus the
    # active keg survive; older Cellar directories (and the legacy HEAD-*
    # one this scheme replaces) are dropped here, deliberately — brew's
    # own cleanup is disabled for our builds and knows no policy.
    # Best-effort: retention must never fail a good build.
    try:
        from . import kegstash as _ks

        gone = _ks.prune_cellar()
        if gone:
            _ds._emit(res, "out", "cellar retention: removed " + ", ".join(gone))
    except Exception:
        _ds._log.debug("cellar retention failed", exc_info=True)
    # UPLIFT CARRY (user 2026-10-27): one command must leave the BOARD
    # consistent. If the engine python minor just moved out from under
    # the deployed uplift keg (the .pth shares site-packages, minors must
    # match), rebuild the uplift HEAD keg now — its formula auto-follows
    # the engine. Runs in a child (the swap deletes THIS CLI's keg
    # mid-flight). Failure is loud but never fails the engine build: the
    # keg switch already happened; the emitted lines name the manual fix.
    try:
        need = _ds._uplift_carry_needed(brewutil)
        if need:
            _ds._emit(res, "out", f"engine python {need[0][0]}.{need[0][1]} != "
                              f"uplift keg {need[1][0]}.{need[1][1]} — "
                              "carrying the uplift keg over")
            if not _ds._carry_uplift_keg(
                    lambda s, t: _ds._emit(res, s, t)):
                _ds._emit(res, "err", "uplift carry incomplete — finish by "
                                  "hand: brew uninstall omlx-uplift && "
                                  "HOMEBREW_NO_INSTALL_CLEANUP=1 brew "
                                  "install --HEAD omlx-uplift && "
                                  "omlx-uplift install")
    except Exception as exc:
        _ds._emit(res, "err", f"uplift carry probe failed (engine build "
                          f"unaffected): {exc}")
    # MOUNT PROOF (one-command close, user 2026-11-05): the README and the
    # SYNC-1 fire stop at 'dev install' now, so the proof that used to
    # live in the trailing 'omlx-uplift install' runs here — after the
    # carry, which may just have healed a minor mismatch.
    if _ds._mount_proof(brewutil, lambda s, t: _ds._emit(res, s, t)) is False:
        res.ok, res.returncode, res.stage = False, 1, "mount"
        return res
    res.ok, res.returncode, res.stage = True, 0, "ok"
    return res


def recheck_build_patches(build_patches: list[dict]) -> dict:
    """BE-1(4): public re-gate of every enabled build patch against the
    freshly checked-out base — the loop that cli._regate_build_patches used
    to reimplement from devsrc PRIVATES. Gated against a detached worktree
    at the pristine base, each patch applied in materialization order so
    the next gates against the tree materialize actually built.
    Returns {patch_id: reason} for failures (state=needs_review stamped,
    store saved once, only on failures)."""
    from . import devsrc as _ds
    from . import patchsource

    cfg = _ds.load_config() or {}
    from . import patches as _patches_mod
    store = _patches_mod.PatchStore()
    failures: dict[str, str] = {}
    if not build_patches or not cfg.get("src_path"):
        return failures
    path = _ds.src_path(cfg)
    tmp = tempfile.mkdtemp(prefix="uplift-regate-")
    try:
        wt = _ds.detached_base_worktree(cfg, tmp)
    except _ds.DevsrcError as exc:
        _ds._log.warning("re-gate skipped (worktree at base failed): %s", exc)
        return failures
    try:
        manifest = store.load()
        for p in build_patches:
            # gate against the tree as the NEXT patch will find it: base +
            # all earlier patches in materialization order
            entry = store.find(manifest, p["id"])
            if entry is None:
                continue
            result = patchsource.validate(
                p["diff_bytes"], wt,
                reverse=bool(entry.get("reversal")), skip_patterns=None,
                tree_kind="src")     # detached base worktree, not a keg
            if not result["ok"]:
                entry["state"] = "needs_review"
                why = _ds.gate_failure_detail(result)
                entry["state_detail"] = "re-gate after dev install failed: " + why
                failures[p["id"]] = why
                # still apply so later patches gate against the same tree
                # materialize actually built (materialize committed them)
            try:
                _ds.apply_one(wt, p["id"], p.get("version", 0), p["diff_bytes"])
            except _ds.DevsrcError:
                pass
        if failures:
            store.save(manifest)
    finally:
        _ds._git(["worktree", "remove", "--force", tmp], cwd=path, check=False)
    return failures

