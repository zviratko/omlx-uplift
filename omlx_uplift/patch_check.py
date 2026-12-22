"""Patch dry-run, PR-merge/upstream probes, check_all, and dev-build materializer feed."""

from __future__ import annotations

import hashlib
import json
import os
import re

from . import patches as _patches
from . import safeguards as _safeguards

_DEV_ROOT_DEFAULT = object()

def test_dry_run(store, patch_id: str, tree_root: str,
                 v: int | None = None) -> dict:
    """Re-validate stored desired version against the live keg, no writes.
    Build-scope patches re-validate against the dev-src checkout UNPRUNED
    (their gate tree by contract — the same bytes, sha-consistency rule).
    PAT-TABLE: v overrides the tested version (a pinned surface's copy)."""
    from . import patchsource as _ps
    manifest = store.load()
    p = store.find(manifest, patch_id)
    if p is None:
        return {"ok": False, "reason": f"unknown patch id: {patch_id}"}
    desired = store.get_version(p, v) if v else \
        _ps._desired_version_entry(store, p)
    if desired is None:
        return {"ok": False,
                "reason": f"no stored version v{v}" if v
                          else "no desired version stored"}
    data = _ps._read_patch_file(store, desired)
    if data is None:
        return {"ok": False, "reason": "stored patch file missing"}
    if _patches.scope_touches_dev(_patches.patch_scope(p)):
        # GATE-ROOT: 'would it apply on the next build' is asked of the
        # clean build base, not the carrier that already holds it
        with _ps.pristine_build_root(fetch=False) as clean:
            return _dry_run_on(store, manifest, p, tree_root, data,
                               dev_root=clean)
    return _dry_run_on(store, manifest, p, tree_root, data)


def _dry_run_on(store, manifest, p, tree_root, data,
                dev_root=_DEV_ROOT_DEFAULT) -> dict:
    from . import patchsource as _ps
    root, overrides, skip, kind = _ps._gate_root_selection(
        store, manifest, p, tree_root, dev_root=dev_root)
    if not root:
        return {"ok": False,
                "reason": "dev-src checkout not found — dev patch "
                          "cannot re-gate (omlx-uplift dev bootstrap)"}
    result = _ps.validate(data, root, overrides=overrides,
                      reverse=bool(p.get("reversal")), skip_patterns=skip,
                      tree_kind=kind)
    result.pop("diff", None)  # bytes are not JSON-serialisable; caller has the id
    p["last_verified"] = {"at": _patches.now_iso(),
                          "ok": result["ok"]}
    store.save(manifest)
    return result


def _gate_all_already(result: dict) -> bool:
    """BE-3: moved to patchgate.gate_all_already; alias kept for the
    module-internal name."""
    from . import patchsource as _ps
    return _ps.gate_all_already(result)


def _has_applied_record(patch: dict) -> bool:
    """True when this patch's store records claim it applied to ANY keg
    (any version, any keg id). The FALSE-OBSOLETE guard's witness: if the
    patch has ever been mounted, a live tree may still carry its hunks
    under a keg id the pristine overlay can no longer match — an 'already'
    read from that tree is the patch reading itself, not upstream."""
    for v in patch.get("versions") or []:
        for rec in (v.get("kegs") or {}).values():
            if rec.get("status") == "applied":
                return True
    return False


def _pr_merged_into_base(src: dict, diff_bytes: bytes | None,
                         reverse: bool = False) -> bool | None:
    """For a github_pr source with state='applied' but no content drift:
    is the PR's CONTENT already in our dev base commit?
    True = upstreamed, False = definitely not, None = inconclusive (no PR
    ref, network/API/git failure — the caller keeps up_to_date).

    Two rules learned the hard way (2026-09-29, live probe with merged
    jundot/omlx#3874):
      * GitHub REST reports merged PRs as state='closed' with merged_at
        set — state=='merged' is GraphQL-only and NEVER fires here.
      * jundot/omlx squash-merges: merge_commit_sha is a dangling commit
        that exists on neither local objects nor main, so ancestry can
        never prove content-in-base. The ancestry check stays as a fast
        path (rc 0 -> True), but the decisive test is gating the stored
        diff against a clean worktree at the base commit — exactly what
        materialize would see. Works for merge, squash and rebase flows.
    """
    from . import patchsource as _ps
    ref = None
    if src.get("repo") and src.get("pr"):
        ref = (src["repo"], int(src["pr"]))
    elif src.get("url"):
        ref = _ps.parse_pr_ref(src["url"])
    if not ref or src.get("kind") != "github_pr":
        return None
    tls = bool(src.get("insecure_tls"))
    try:
        import subprocess
        api = _ps.fetch_bytes(
            f"https://api.github.com/repos/{ref[0]}/pulls/{ref[1]}", tls)
        if not api["ok"]:
            return None
        meta = json.loads(api["data"])
        if not meta.get("merged_at"):
            return False                      # open/closed-unmerged: needed
        merge_sha = meta.get("merge_commit_sha")
        from . import devsrc
        cfg = devsrc.load_config()
        if not cfg:
            return None
        root = devsrc.src_path(cfg)
        base = devsrc.base_sha_of(cfg)
        if not base or not os.path.isdir(os.path.join(root, ".git")):
            return None
        if isinstance(merge_sha, str) and re.fullmatch(r"[0-9a-f]{40}", merge_sha):
            proc = devsrc._git(["merge-base", "--is-ancestor", merge_sha, base],
                               cwd=root, check=False)
            if proc.returncode == 0:
                return True                   # true merge-commit flow, done
        if not diff_bytes:
            return None                       # nothing to content-gate with
        import tempfile
        wt = tempfile.mkdtemp(prefix="uplift-base-gate-")
        os.rmdir(wt)                          # worktree add wants it absent
        try:
            add = devsrc._git(["worktree", "add", "--detach", "--force",
                               wt, base], cwd=root, check=False)
            if add.returncode != 0:
                return None                   # objects not fetched yet
            res = _ps.fetch_and_gate({"kind": "upload", "data": diff_bytes}, wt,
                                 reverse=reverse, skip_patterns=None)
            return _gate_all_already(res) if res.get("ok") else False
        finally:
            devsrc._git(["worktree", "remove", "--force", wt], cwd=root,
                        check=False)
            subprocess.run(["rm", "-rf", wt], check=False)
    except Exception as exc:                         # noqa: BLE001 — fail soft
        # LOG-SILENT-1: fail-soft stays (None = inconclusive), but a
        # NameError or corrupt manifest used to read exactly like 'cannot
        # prove' — merged PRs sat at up_to_date forever with no trace.
        _ps._log.warning("merged-into-base probe errored (treated as "
                     "inconclusive): %s", exc, exc_info=True)
        return None


def _stored_still_applies(store, p, root, overrides, skip, kind) -> bool:
    """True when the version this row uses applies to the gated tree with
    at least one file still to change. Then a source that fails the same
    gate is behind the stored copy, not broken on this box."""
    from . import patchsource as _ps
    scope = _patches.patch_scope(p)
    target = "build" if _patches.scope_touches_dev(scope) else "runtime"
    tv = _patches.version_target(p, target)
    ver = store.get_version(p, tv) if tv else None
    data = _ps._read_patch_file(store, ver) if ver else None
    if not data:
        return False
    try:
        res = _ps.validate(data, root, overrides=overrides,
                           reverse=bool(p.get("reversal")),
                           skip_patterns=skip, tree_kind=kind)
    except Exception:                       # noqa: BLE001 - display verdict
        return False
    return bool(res.get("ok")) and any(
        f.get("status") == "ok" for f in res.get("files") or [])


def _source_behind_reason(p: dict, src: dict) -> str:
    if src.get("kind") == "github_pr" and src.get("pr"):
        what = "PR %s#%s" % (src.get("repo", "?"), src["pr"])
        fix = "the PR needs a rebase"
    else:
        what = "the source"
        fix = "the source needs a rebase"
    mine = "bundled" if p.get("curated") else "stored"
    return ("%s version is newer than %s - %s, try checking later "
            "(%s version stays in use)" % (mine, what, fix, mine))


def check_all(store, tree_root: str, dev_root=_DEV_ROOT_DEFAULT) -> dict:
    """Re-fetch every github_pr/url source — ENABLED AND DISABLED alike.
    A user who disabled a broken patch still wants to know when upstream
    fixes it (an update_available chip is the cue to re-enable). Changed
    content becomes a validated CANDIDATE version (state=update_available).
    Errors are per-patch display-only, never state-degrading (fail-safe
    rule). Disabled patches only ever get the candidate stored — nothing
    auto-applies to the tree for them (apply stays an enabled-patch act).

    dev_root: override for the source-checkout gate root (the dev build
    passes the pristine base worktree, so a candidate gates against the
    tree materialize will cut from). Default: a pristine base worktree
    made here (GATE-ROOT 2026-11-12) - the old default, the dev-src
    carrier, holds every build patch as a commit, so a dev/both candidate
    read its own old hunks back as 'already' and failed on any file the
    new version changed."""
    from . import patchsource as _ps
    if dev_root is _ps._DEV_ROOT_DEFAULT and any(
            (q.get("source") or {}).get("kind") in ("github_pr", "url")
            and _patches.scope_touches_dev(_patches.patch_scope(q))
            for q in store.load().get("patches", [])):
        with _ps.pristine_build_root() as clean:
            if clean and clean != _ps.dev_build_root():
                return check_all(store, tree_root, dev_root=clean)
    manifest = store.load()
    reports = {}
    changed_any = False
    to_retire = []          # retired catalog rows, applied after the save
    for p in manifest.get("patches", []):
        src = p.get("source") or {}
        pid = p.get("id")
        if src.get("kind") not in ("github_pr", "url"):
            continue
        if p.get("delisted"):
            # RETIRED (user report 2026-11-02): the catalog no longer
            # publishes this source, so re-fetching it can only produce a 404
            # that reads as a gate fault. curated.sync decided it once, with
            # the listing as proof; say the same thing here and change
            # nothing (the entry stays stored and disabled until the operator
            # removes it).
            reports[pid] = {"check": "delisted",
                            "reason": p.get("delisted_reason")
                            or "removed from the curated catalog"}
            continue
        root, overrides, skip, kind = _ps._gate_root_selection(
            store, manifest, p, tree_root, dev_root=dev_root)
        if not root:
            scope = _patches.patch_scope(p)
            reports[pid] = {
                "check": "error",
                "reason": ("dev-src checkout not found — cannot re-gate a "
                           "dev patch") if _patches.scope_touches_dev(scope)
                else "no omlx tree found — cannot re-gate a runtime patch"}
            continue
        result = _ps.fetch_and_gate(src, root, overrides=overrides,
                                reverse=bool(p.get("reversal")),
                                skip_patterns=skip, tree_kind=kind,
                                quiet=True)
        if not result["ok"]:
            # A merged-then-touched PR fails the drift gate in EXACTLY
            # this shape: its content landed in the base and later
            # commits moved the context (path moves, trimmed hunks).
            # Stopping here made the upstreamed probe — which lives on
            # the not-drifted path below — unreachable for precisely
            # that class (live case jundot/omlx#4320: 6/17 files failed
            # on a base that ALREADY carried every line). Probe
            # merged-ness before reporting the error; only an
            # affirmative verdict changes state (fail-safe rule).
            # An update_available row is ALSO a live row: its build
            # target still rides the base, and the merged-then-touched
            # shape is identical (live case 2026-12-14: an oq-mem row
            # awaiting promotion printed 'source re-gate failed' minutes
            # before materialize proved the same patch UPSTREAMED). Probe
            # the version the BUILD uses, not the newest stored — in
            # update_available the newest is the candidate that just
            # failed, while the base carries the applied one.
            if (result.get("stage") == "gate"
                    and p.get("state") in ("applied", "update_available")):
                tv0 = _patches.version_target(p, "build")
                cur_v0 = store.get_version(p, tv0) if tv0 else None
                diff_b0 = _ps._read_patch_file(store, cur_v0) if cur_v0 else None
                merged = _ps._pr_merged_into_base(
                    src, diff_b0, reverse=bool(p.get("reversal")))
                if merged is True and store.set_state(
                        p, "obsolete",
                        "upstream now contains the patch — "
                        "consider removing"):
                    reports[pid] = {"check": "obsolete"}
                    changed_any = True
                    continue
            if (result.get("stage") == "fetch"
                    and result.get("status") == 404
                    and p.get("curated") and not p.get("curated_adopted")):
                # A catalog row whose own URL 404s is a patch the catalog
                # retired (the sync lane is the normal decider; a box that
                # only ever runs `patch check` must not read that as a gate
                # fault). Queue the same verdict and the same rule: disabled,
                # stored, removable by the operator only.
                #
                # ORDER IS LOAD-BEARING: retire() writes through set_enabled,
                # which saves its own reload - and this function saves ITS
                # manifest copy at the end of the loop. Doing it inline made
                # that final save restore the pre-retirement row (enabled,
                # un-stamped), i.e. the fix silently undid itself.
                to_retire.append(
                    (pid, "the catalog no longer serves this patch (HTTP 404)"))
                from . import curated as _curated
                reports[pid] = {"check": "delisted",
                                "reason": "the catalog no longer serves this "
                                          "patch (HTTP 404) - disabled; "
                                          "deleted after %d days unless you "
                                          "enable it"
                                          % _curated.PRUNE_AFTER_DAYS}
                continue
            if (result.get("stage") == "gate"
                    and _stored_still_applies(store, p, root, overrides,
                                              skip, kind)):
                # SOURCE BEHIND (user report 2026-12-22, mistral-open-think):
                # the catalog shipped a rebased copy, then pointed the entry
                # at the upstream PR, whose branch still sits on an older
                # base. The stored copy applies here and the PR diff does
                # not, so this is not a fault on the box: the PR needs a
                # rebase. Nothing changes; the next check retries.
                reports[pid] = {"check": "source_behind",
                                "reason": _source_behind_reason(p, src),
                                "files": _ps._ui_files(result),
                                "curated": bool(p.get("curated"))}
                continue
            reports[pid] = {"check": "error", "reason": result.get("reason"),
                            "files": _ps._ui_files(result)}
            continue
        sha = result["content_sha256"]
        newest = max((v.get("v", 0) for v in p["versions"]), default=0)
        latest = store.get_version(p, newest) if newest else None
        head = result.get("source_head_sha")
        drifted = (latest is not None and (
            (latest.get("content_sha256") != sha
             and not _ps._same_route_noise_only(store, latest,
                                            result.get("diff"))) or
            (head and latest.get("source_head_sha") and
             latest.get("source_head_sha") != head)))
        # FALSE-OBSOLETE guard (user report 2026-10-20, user machine + devbox):
        # all-'already' read from a tree that still carries the PATCH'S
        # OWN hunks is self-confirmation, never evidence of upstream. The
        # pristine strip is keyed by the tree's content-hash keg id and
        # that id churns on every rebuild/mount — when it no longer
        # matches the applied records the strip silently degrades to
        # None and the gate reads our own mounted code. Two witnesses:
        # base_lacks — the stored diff still APPLIES to the tree the
        # first gate ran on (for dev-scope that is the clean base
        # worktree: content absent upstream cannot be 'upstreamed');
        # tree_clean — the gate provably ran without this patch (strip
        # found, or the patch never applied anywhere).
        base_lacks = (not p.get("reversal") and bool(result.get("files"))
                      and any(f.get("status") == "ok"
                              for f in result["files"]))
        tree_clean = overrides is not None or not _has_applied_record(p)
        if not drifted:
            # An upstream-MERGED PR stops drifting but also stops being
            # needed: the code is in upstream now. Detect that here — the
            # drifted path above already had an obsolete check; without it
            # a merged PR stays state='applied' forever.
            if p.get("state") == "applied":
                scope = _patches.patch_scope(p)
                if _patches.scope_touches_dev(scope):
                    if dev_root is not _ps._DEV_ROOT_DEFAULT \
                            and _gate_all_already(result):
                        # the caller (dev build drift path) handed us a
                        # PRISTINE base worktree — 'already' across it is
                        # DECISIVE: upstream itself carries the content.
                        # (The default root is the MATERIALIZED branch,
                        # where 'already' reads uplift's own commits — the
                        # very trap this whole block exists to avoid.)
                        upstreamed = True
                    else:
                        # the dev gate ran against the uplift worktree which
                        # carries uplift's OWN commits — 'already' there means
                        # nothing; ask GitHub merged_at + content-gate the
                        # stored diff against a clean base checkout instead
                        newest0 = max((v.get("v", 0)
                                       for v in p["versions"]), default=0)
                        cur_v = (store.get_version(p, newest0)
                                 if newest0 else None)
                        diff_b = (_ps._read_patch_file(store, cur_v)
                                  if cur_v else None)
                        verdict = _ps._pr_merged_into_base(
                            src, diff_b, reverse=bool(p.get("reversal")))
                        if (verdict is None and not base_lacks
                                and _patches.scope_touches_keg(scope)):
                            # ancestry inconclusive: all-'already' across
                            # the pruned KEG gate is a strong signal too —
                            # but only when the gate provably ran WITHOUT
                            # this patch's own hunks (working strip, or
                            # never applied): a stale-id strip that found
                            # nothing reads our mounted code back at us
                            # (the exact shape that falsely retired three
                            # patches 2026-10-20).
                            _ov = _ps._pristine_overlay(store, p, tree_root)
                            if _ov is None and _has_applied_record(p):
                                upstreamed = False
                            else:
                                keg_res = _ps.fetch_and_gate(
                                    src, tree_root,
                                    overrides=_ov,
                                    reverse=bool(p.get("reversal")),
                                    skip_patterns=_patches.skip_patterns(
                                        manifest),
                                    quiet=True)
                                upstreamed = (keg_res.get("ok")
                                              and _gate_all_already(keg_res))
                        else:
                            upstreamed = verdict is True
                else:
                    # runtime gate against the real tree already ran
                    # above — trust 'already' only from a tree that
                    # provably lacks this patch (see tree_clean witness)
                    upstreamed = _gate_all_already(result) if tree_clean \
                        else False
                if upstreamed and store.set_state(
                        p, "obsolete",
                        "upstream now contains the patch — consider removing"):
                    reports[pid] = {"check": "obsolete"}
                    changed_any = True
                    continue
            elif (p.get("state") == "obsolete"
                    and "upstream now contains"
                    in (p.get("state_detail") or "")
                    and base_lacks):
                # SELF-HEAL of the false-obsolete class (2026-10-20): the
                # re-gate proves the stored diff still APPLIES to the
                # tree it was gated on — upstream cannot carry what it
                # demonstrably lacks; the old verdict read a tree's own
                # mounted hunks (stale keg-id strip). Walk the state back;
                # 'enabled' was never touched, the next materialize or
                # boot mount restores the code for real.
                if store.set_state(
                        p, "applied",
                        "revalidated — upstream does NOT carry the patch "
                        "(former obsolete verdict read the tree's own "
                        "mounted hunks)"):
                    p.pop("dev_absent", None)  # stale note from the build
                    reports[pid] = {"check": "obsolete_reversed"}
                    changed_any = True
                    continue
            # ADOPTION GAP (user-machine report 2026-10-29): a candidate can already
            # be stored and un-adopted when this line is reached — it drifted
            # while the patch was disabled, or AUTO UPDATE was switched on
            # afterwards, or a safeguard hold blocked promote() and no later
            # fetch drifted again. Promotion otherwise rides the DRIFT EDGE
            # alone, so the newest stored version never lands while the source
            # sits still: desired_version 1 with versions [1, 2], auto_update
            # true, and this loop answering 'up_to_date' forever. Adopt under
            # the same rule the drifted path uses, or name the waiting
            # candidate — silence is what made this invisible for a day.
            newest_u = max((v.get("v", 0) for v in p.get("versions", [])),
                           default=0)
            if newest_u and newest_u != p.get("desired_version"):
                cand = store.get_version(p, newest_u) or {}
                codes = (cand.get("safeguards") or {}).get("codes") or []
                adopt = bool(p.get("enabled")) and (
                    bool(p.get("auto_update"))
                    or (p.get("curated") and not p.get("curated_adopted")))
                if adopt and not _safeguards.held(
                        codes, p.get("safeguard_always"),
                        p.get("safeguard_once"), cand.get("content_sha256")):
                    p["desired_version"] = newest_u
                    store.set_state(p, "pending",
                                    "v%s auto-promoted — applies on %s"
                                    % (newest_u, _ps.applies_phrase(p)))
                    reports[pid] = {"check": "update_available", "v": newest_u,
                                    "promoted": True, "adopted_stale": True,
                                    "curated": bool(p.get("curated"))}
                    changed_any = True
                    continue
                # not adopting, but not staying quiet either: the card keys
                # its chip on the STATE, and a Build that landed the older
                # version had already written 'applied' over the candidate —
                # which is how a stored v2 went invisible behind an APPLIED
                # row (user-machine: 'it has auto-update enabled', showing v1)
                store.set_state(p, "update_available",
                                "v%s is stored but not in use — press Promote"
                                % newest_u)
                reports[pid] = {"check": "update_available", "v": newest_u,
                                "promoted": False, "adopted_stale": True,
                                "curated": bool(p.get("curated")),
                                "reason": "v%s is stored but not in use — "
                                          "press Promote" % newest_u}
                changed_any = True
                continue
            reports[pid] = {"check": "up_to_date"}
            continue
        obsolete = [f for f in result["files"] if f["status"] == "already"]
        if obsolete and len(obsolete) == len(result["files"]) \
                and not _patches.scope_touches_dev(_patches.patch_scope(p)) \
                and tree_clean:
            store.set_state(p, "obsolete",
                            "upstream now contains the patch — consider removing")
            reports[pid] = {"check": "obsolete"}
            changed_any = True
            continue
        if p.get("state") == "applied" and _patches.scope_touches_dev(
                _patches.patch_scope(p)):
            # drifted dev/both patch: the dev-tree gate above says nothing
            # (the checkout carries uplift's OWN commits), so a merged PR
            # whose head merely MOVED would land a useless update_available
            # candidate instead of the honest obsolete verdict. Ask GitHub.
            newest1 = max((v.get("v", 0) for v in p["versions"]), default=0)
            cur_v1 = store.get_version(p, newest1) if newest1 else None
            diff_b1 = _ps._read_patch_file(store, cur_v1) if cur_v1 else None
            if _ps._pr_merged_into_base(src, diff_b1,
                                    reverse=bool(p.get("reversal"))) is True:
                store.set_state(
                    p, "obsolete",
                    "upstream now contains the patch — consider removing")
                reports[pid] = {"check": "obsolete"}
                changed_any = True
                continue
        # (BE-3 step 5: the old unreachable `if not result["ok"]` guard
        # lived here — result.ok was already required right after the
        # first gate in this loop, and nothing reassigned `result` since.)
        # BE-3 step 2 behavior fix: drift candidates now carry the SAME
        # schema as add_patch (safeguards/root_note were silently dropped).
        if _patches.patch_scope(p) == _patches.SCOPE_BOTH and tree_root:
            # a drifted 'both' candidate stores the SRC-gate report; the
            # keg overlay has its own real hazard (custom_kernels/*.py
            # wrapper landing next to stale compiled artifacts). Re-run
            # the keg gate (cheap, already the pattern above) and adopt
            # ITS problems — same merge _add_gate does at add time. When
            # the keg re-gate cannot answer (fetch dead), keep the src
            # report untouched: a lost hold is worse than an over-strict
            # one (the pre-change behaviour).
            keg_res = _ps.fetch_and_gate(
                src, tree_root,
                overrides=_ps._pristine_overlay(store, p, tree_root),
                reverse=bool(p.get("reversal")),
                skip_patterns=_patches.skip_patterns(manifest))
            keg_sg = keg_res.get("safeguards")
            if keg_sg is not None:
                result["safeguards"] = {
                    "problems": keg_sg.get("problems", []),
                    "codes": keg_sg.get("codes", []),
                    "advisories": (result.get("safeguards") or {}).get("advisories", []),
                    "truncated": keg_sg.get("truncated", False)}
        version = _ps._store_version(store, p, result)
        v = version["v"]
        store.set_state(p, "update_available", f"v{v} available from source")
        promoted = False
        codes = (version.get("safeguards") or {}).get("codes") or []
        held_now = _safeguards.held(codes, p.get("safeguard_always"),
                                    p.get("safeguard_once"), sha)
        if (p.get("enabled") and not held_now
                and (p.get("auto_update")
                     or (p.get("curated") and not p.get("curated_adopted")))):
            # PAT-TABLE: per-patch AUTO UPDATE rides the same rule the
            # curated catalog tracks (validated candidate with no NEW
            # safeguard hold is adopted without a Promote click — the
            # operator's standing yes lives in the manifest, so CLI and
            # boot honour it too). A surface PINNED in Manage keeps its
            # pin: the promote moves desired_version, the pin wins at
            # apply time — auto update can never walk over a remembered
            # choice. User policy 2026-10-09: a BUNDLED (catalog-owned,
            # not adopted) patch tracks its catalog version — the catalog
            # selected the patch and its upgrade, the human decision was
            # made at publish time.
            p["desired_version"] = v
            store.set_state(p, "pending",
                            f"v{v} auto-promoted — applies on "
                            f"{_ps.applies_phrase(p)}")
            promoted = True
        reports[pid] = {"check": "update_available", "v": v,
                        "promoted": promoted, "curated": bool(p.get("curated"))}
        if not promoted:
            # P1 transparency (stress harness 2026-10-31): a candidate that
            # is stored but NOT adopted must always say why and what to
            # press — the bare 'update available (v2)' toast over an unchanged
            # card read as an error to the operator.
            if held_now:
                reports[pid]["reason"] = (
                    f"v{v} stored, needs your approval "
                    f"({', '.join(held_now)}) — press Approve")
            elif not p.get("enabled"):
                reports[pid]["reason"] = (
                    f"v{v} stored — enable the patch to pick it up")
            else:
                reports[pid]["reason"] = (
                    f"v{v} is stored but not in use — press Promote")
        changed_any = True
    if changed_any:
        store.save(manifest)
    if to_retire:
        from . import curated as _curated
        for pid, why in to_retire:
            _curated.retire(store, pid, why)
    return {"ok": True, "reports": reports}


def _dev_stamp(p: dict, target: dict | None, rec: dict) -> None:
    """Record ONE branch truth per patch: the branch is re-cut whole on
    every build, so at most one stored version can be the copy that is
    actually on it. Clears stamps left on other versions and any absence
    note."""
    for ver in p.get("versions", []):
        ver.pop("dev_applied", None)
    p.pop("dev_absent", None)
    if target is not None:
        target["dev_applied"] = rec


def _dev_absent(p: dict, reason: str, kind: str) -> bool:
    """Record that THIS build cut the branch without the patch. Returns
    True when anything changed (so a first-ever build on a fresh store
    does not write notes nobody asked for)."""
    had = any(v.pop("dev_applied", None) is not None
              for v in p.get("versions", []))
    stale = p.pop("dev_absent", None)
    if not had and not stale and kind != "skipped":
        return False
    p["dev_absent"] = {"at": _patches.now_iso(), "reason": reason,
                       "kind": kind}
    return True


def mark_dev_applied(store, commits: list[dict],
                     skipped: list[dict] | None = None) -> None:
    """DEV-6: the uplift-dev branch IS the apply target for dev/both
    scopes — after a successful materialize, record each committed patch's
    desired version as applied on the branch so dashboards show 'applied'
    instead of a pending state that reconcile (which ignores these) will
    never clear.

    BUILD-STAMP honesty (user report 2026-10-19, user-machine): a build RE-CUTS the
    branch from the base, so a stamp left over from an earlier build names a
    commit that no longer exists. A patch the VER-1 resolver skipped
    ('continue without it') kept its 'APPLIED — applied to the omlx-dev
    build sources' card while the installed keg did NOT carry it. So the
    build now stamps what it carries and records an honest `dev_absent`
    note on every build-scope entry it left out.

    Per-tree truth: the store's global `state` is shared by both boards (a
    'both' patch also lives on the vanilla keg — RUNTIME-MOUNT), and the
    skip was the operator's own choice, so this function never flips state
    backwards (the same rule that keeps a skipped patch out of
    needs_review). view() / the CLI render the absence verdict ON the dev
    board."""
    from . import patchsource as _ps
    manifest = store.load()
    stamped = {c["id"]: c for c in commits if c.get("sha")}
    carried = {c["id"] for c in commits
               if c.get("sha") or c.get("skipped")}
    left_out = {s["id"]: s for s in (skipped or [])}
    now = _patches.now_iso()
    changed = False
    for p in manifest.get("patches", []):
        if not _patches.scope_touches_dev(_patches.patch_scope(p)):
            continue
        pid = p.get("id")
        c = stamped.get(pid)
        # an OBSOLETE entry never gets a build stamp: upstream carries its
        # content, so the branch is deliberately cut without it and the old
        # commit stamp must not keep claiming a dot on the version chip
        obsolete = p.get("state") == "obsolete"
        if c is not None and not obsolete:
            # VER-1: the ladder may have built an OLDER stored version than
            # desired — stamp the version that IS on the branch, and say so
            # in the state detail (a silent 'applied' on the desired v would
            # make the dashboard claim bytes the keg does not carry).
            built = (store.get_version(p, c.get("v"))
                     if c.get("v") is not None else None)
            desired = store.get_version(p, p.get("desired_version"))
            target = built if built is not None else desired
            if target is None:
                continue
            _dev_stamp(p, target, {"at": now, "sha": c["sha"]})
            if p.get("enabled"):
                p["state"] = "applied"
                if (built is not None and desired is not None
                        and built.get("v") != desired.get("v")):
                    p["state_detail"] = (f"applied to the omlx-dev build "
                                         f"sources as v{built.get('v')} "
                                         f"(v{desired.get('v')} did not fit "
                                         "the current sources)")
                else:
                    p["state_detail"] = "applied to the omlx-dev build sources"
                p["state_changed_at"] = now
            changed = True
            continue
        if pid in carried and not obsolete:
            # materialize found the hunks already on the base: the branch
            # carries the patch without a commit of its own
            target = (store.get_version(p, p.get("desired_version"))
                      or (p.get("versions") or [None])[-1])
            _dev_stamp(p, target, {"at": now, "sha": None, "base": True})
            if p.get("enabled"):
                p["state"] = "applied"
                p["state_detail"] = ("applied to the omlx-dev build sources "
                                     "(the current sources already carry the "
                                     "content — no separate commit)")
                p["state_changed_at"] = now
            changed = True
            continue
        sk = left_out.get(pid)
        if sk is not None:
            tried = ", ".join(f"v{t}" for t in sk.get("tried") or []) or "none"
            reason = ("NOT in the current omlx-dev build — no stored version "
                      f"applies onto these sources (tried {tried}); the "
                      "running server does not contain this patch")
            changed = _dev_absent(p, reason, "skipped") or changed
        elif obsolete:
            reason = ("upstream now carries this patch — marked obsolete, "
                      "not rebuilt into this branch (disable/remove to "
                      "retire it)")
            changed = _dev_absent(p, reason, "obsolete") or changed
        elif p.get("enabled"):
            reason = ("NOT in the current omlx-dev build — the patch was "
                      "enabled but nothing of it was materialized into this "
                      "branch")
            changed = _dev_absent(p, reason, "unbuilt") or changed
        else:
            changed = _dev_absent(
                p, "disabled — not in the current omlx-dev build",
                "disabled") or changed
    # P3: a build RE-CUTS the branch from the base with the enabled set, so
    # every retired patch's commit is gone from the sources as of this call —
    # the tombstones (and the diff bytes they kept for the build zone) expire
    # now. A failed build never reaches here, so the quiet 'retired' verdict
    # survives exactly as long as the branch still carries the content.
    live_paths = _ps._live_patch_paths(manifest, store)
    for rec in manifest.get("retired") or []:
        for rv in rec.get("versions", []):
            _ps._unlink_retired(store, rv, live_paths)
    if manifest.get("retired"):
        manifest["retired"] = []
        changed = True
    if changed:
        store.save(manifest)


def mark_upstreamed_if_merged(store, commits: list[dict]) -> dict:
    """Skipped-as-already-present at materialize usually means the patch's
    PR was MERGED upstream: the base grew the code, the patch is no longer
    needed, yet its state would sit 'applied' forever. Ask GitHub (merged_at
    + content gate on a clean base — the _pr_merged_into_base rules) and
    stamp obsolete where proven. Best-effort: a dead network or an
    inconclusive verdict changes nothing (fail-safe rule — a check never
    degrades state). Returns {patch_id: detail} for the caller's table."""
    from . import patchsource as _ps
    marked: dict[str, str] = {}
    skipped = [c for c in commits if c.get("skipped") == "already-present"]
    if not skipped:
        return marked
    by_id = {c["id"]: c for c in skipped}
    manifest = store.load()
    changed = False
    for p in manifest.get("patches", []):
        c = by_id.get(p.get("id"))
        if c is None:
            continue
        src = p.get("source") or {}
        if src.get("kind") != "github_pr":
            continue
        ver = store.get_version(p, c.get("v", p.get("desired_version")))
        diff_b = _ps._read_patch_file(store, ver) if ver else None
        verdict = _ps._pr_merged_into_base(
            src, diff_b, reverse=bool(p.get("reversal")))
        if verdict is not True:
            continue
        detail = "upstream merged the PR — patch no longer needed " \
                 "(disable/remove)"
        if store.set_state(p, "obsolete", detail):
            marked[p["id"]] = detail
            changed = True
    if changed:
        store.save(manifest)
    return marked


def enabled_build_patches(store, with_bytes: bool = True) -> list[dict]:
    """The materialization input for devsrc (DEV-2): every ENABLED
    build-scope patch as {id, version, diff_bytes} in manifest order
    (order, id). Bytes are the stored UNPRUNED diffs — exactly what the
    gate accepted, sha-consistent.

    with_bytes=False is the cheap enumeration for the header badge
    (BUILD-1): the same eligibility rule, WITHOUT reading the diff files.
    One definition on purpose — a second filter chain would drift from
    'what actually materializes' and the badge would lie.

    An OBSOLETE patch is retired, not merely off: the base already
    carries its content, so materializing its stale diff would either
    abort the build (context moved — live case jundot/omlx#4320) or
    resurrect lines upstream trimmed away. Removing it is an explicit
    user act (remove/disable); until then it builds NOTHING."""
    from . import patchsource as _ps
    manifest = store.load()
    out: list[dict] = []
    for p in sorted(manifest.get("patches", []),
                    key=lambda q: (q.get("order", 100), q.get("id", ""))):
        if not _patches.scope_touches_dev(_patches.patch_scope(p)):
            continue
        if not p.get("enabled"):
            continue
        if p.get("state") == "obsolete":
            continue
        ver = store.get_version(p, _patches.version_target(p, "build"))
        if ver is None:
            continue
        if not with_bytes:
            out.append({"id": p.get("id"), "version": ver.get("v", 0)})
            continue
        data = _ps._read_patch_file(store, ver)
        if data is None:
            continue
        out.append({"id": p.get("id"), "version": ver.get("v", 0),
                    "diff_bytes": data})
    return out


def build_residue_pool(store, enabled: list[dict]) -> list[dict]:
    """Stored diffs that EXPLAIN build/branch content without it being a
    hand edit: every patch's desired-version bytes NOT in the enabled
    build set — disabled, retired, or rescoped away (BUILD-ZONE honesty,
    user-machine report 2026-10-18: a curated 'both' patch narrowed to runtime
    keeps its old materialized commit on the branch until the next
    build; that residue must not light the DRIFT warning).

    A VERSION FALLBACK rides along for the same reason (user-machine report
    2026-10-29): a patch whose newest stored version no longer applies onto
    the current base is materialized at an OLDER stored version by the
    ladder. The branch then legitimately carries that older version's lines
    while the expectation is built from the wanted version — without this
    entry those lines read as a hand edit and the card blames the operator
    for a fallback the build itself reported. Tagged `alternate_version` so
    drift_check can name the patch instead of folding it into residue.
    """
    from . import patchsource as _ps
    excl = {(p.get("id"), p.get("version")) for p in enabled}
    manifest = store.load()
    out: list[dict] = []
    # P3: tombstones of REMOVED build patches (remove_patch) explain branch
    # content too — until a tombstone's sha stops matching the file on disk
    # (a re-added patch under the same id reused the path), the bytes are
    # trustworthy residue, never a hand edit.
    for rec in manifest.get("retired") or []:
        for rv in rec.get("versions", []):
            data = _ps._read_patch_file(store, rv)
            if (data is None or not rv.get("file_sha256")
                    or hashlib.sha256(data).hexdigest() != rv["file_sha256"]):
                continue
            out.append({"id": rec.get("id"), "version": rv.get("v", 0),
                        "diff_bytes": data, "retired": True})
    for p in manifest.get("patches", []):
        ver = _ps._desired_version_entry(store, p)
        if ver is None:
            continue
        key = (p.get("id"), ver.get("v", 0))
        if key not in excl:
            data = _ps._read_patch_file(store, ver)
            if data is not None:
                out.append({"id": p.get("id"), "version": key[1],
                            "diff_bytes": data})
            continue
        # enabled: only the version the last build actually stamped here,
        # when that is not the wanted one (one extra file read per fallback)
        for bv in p.get("versions", []):
            rec = bv.get("dev_applied") or {}
            bkey = (p.get("id"), bv.get("v", 0))
            if not rec.get("sha") or bkey == key or bkey in excl:
                continue
            data = _ps._read_patch_file(store, bv)
            if data is not None:
                out.append({"id": p.get("id"), "version": bkey[1],
                            "diff_bytes": data,
                            "alternate_version": p.get("id"),
                            "wanted_version": key[1]})
    return out

