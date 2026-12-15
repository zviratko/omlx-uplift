"""Patch manifest operations: enable/approve/targets/pin/promote/update/rollback/remove/order."""

from __future__ import annotations

import hashlib
import os

from . import diffapply
from . import patches as _patches
from . import safeguards as _safeguards


def _apply_approval(patch: dict, version: dict, approve: str | None):
    codes = (version.get("safeguards") or {}).get("codes", [])
    held = _safeguards.held(codes, patch.get("safeguard_always"),
                            patch.get("safeguard_once"),
                            version.get("content_sha256"))
    if not held:
        return True, [], None
    if approve not in ("once", "always"):
        return False, [], {"ok": False,
                           "reason": "safeguards need approval: " + ", ".join(held),
                           "requires_approval": held}
    if approve == "always":
        patch["safeguard_always"] = sorted(set(patch.get("safeguard_always") or [])
                                           | set(held))
    else:
        patch["safeguard_once"] = {"sha": version.get("content_sha256"),
                                   "codes": sorted(held)}
    still = _safeguards.held(codes, patch.get("safeguard_always"),
                             patch.get("safeguard_once"),
                             version.get("content_sha256"))
    if still:  # approval did not cover everything (codes raced)
        return False, [], {"ok": False,
                           "reason": "still needs approval: " + ", ".join(still),
                           "requires_approval": still}
    return True, sorted(held), None


def set_enabled(store, patch_id: str, enabled: bool,
                approve: str | None = None) -> dict:
    """Enable/disable a patch. 'approve' ("once"|"always") explicitly
    accepts the safeguard codes of the desired version so auto-apply is
    allowed; the approval is recorded PER CODE — it never silences
    safeguards that do not apply to this patch. 'once' is bound to the
    exact content sha (a new version needs a fresh approval); 'always'
    covers the same codes on future versions."""
    from . import patchsource as _ps
    manifest = store.load()
    p = store.find(manifest, patch_id)
    if p is None:
        return {"ok": False, "reason": f"unknown patch id: {patch_id}"}
    if enabled and not p.get("versions"):
        return {"ok": False, "reason": "no validated version — add a source first"}
    target_v = p.get("desired_version") or max(
        (v.get("v", 0) for v in p["versions"]), default=0)
    desired = store.get_version(p, target_v) or {}
    approved_now: list[str] = []
    if enabled:
        ok, approved_now, err = _apply_approval(p, desired, approve)
        if not ok:
            return err
    p["enabled"] = bool(enabled)
    if enabled:
        if not p.get("desired_version"):
            p["desired_version"] = target_v
        if p.get("state") in ("disabled",):
            store.set_state(p, "pending",
                            f"enabled — applies on {_ps.applies_phrase(p)}")
    else:
        # a manual disable is a decision, not the kill switch's footprint:
        # drop any enabled_before_kill stamp so 'patch enable-all' cannot
        # resurrect what the user just switched off
        p.pop("enabled_before_kill", None)
        _ver = (store.get_version(p, p.get("desired_version")) or {})
        applied = bool(_ver.get("applied") or _ver.get("kegs")
                       or _ver.get("dev_applied"))
        # WHEN the restore happens is a scope fact (_ps.applies_phrase is the one
        # source): a build patch comes back only when omlx-dev is next
        # compiled, so telling its operator to restart the server was a lie
        # about the action that actually clears it.
        store.set_state(
            p, "disabled",
            "disabled — restores on %s" % _ps.applies_phrase(p) if applied
            else "disabled — nothing to restore (never applied)")
    store.save(manifest)
    return {"ok": True, "state": p["state"], "approved": approved_now}


def approve(store, patch_id: str, mode: str = "once") -> dict:
    """Record a safeguard approval WITHOUT enabling the patch (CLI parity
    with the dashboard's approve-then-enable flow). 'mode' is 'once' (bound
    to the desired version's exact content sha) or 'always' (covers the
    same codes on future versions). The approval targets the desired
    version, falling back to the newest stored candidate — the same
    version Enable would have to approve. Reconcile still owns the apply;
    this only unblocks it."""
    if mode not in ("once", "always"):
        return {"ok": False,
                "reason": "approve needs --approve once|always"}
    manifest = store.load()
    p = store.find(manifest, patch_id)
    if p is None:
        return {"ok": False, "reason": f"unknown patch id: {patch_id}"}
    if not p.get("versions"):
        return {"ok": False, "reason": "no validated version — add a source first"}
    target_v = p.get("desired_version") or max(
        (v.get("v", 0) for v in p["versions"]), default=0)
    desired = store.get_version(p, target_v) or {}
    held = _safeguards.held((desired.get("safeguards") or {}).get("codes", []),
                            p.get("safeguard_always"), p.get("safeguard_once"),
                            desired.get("content_sha256"))
    ok, approved, err = _apply_approval(p, desired, mode)
    if not ok:
        return err
    if p.get("state") == "pending" and not p.get("enabled"):
        p["state_detail"] = (f"approved ({mode}) — enable to apply on "
                             "next restart")
    store.save(manifest)
    out = {"ok": True, "state": p["state"],
           "enabled": bool(p.get("enabled")),
           "approved": approved, "version": target_v}
    if not held:
        out["note"] = "no safeguards were held for this version"
    return out


def set_targets(store, patch_id: str, runtime: bool, dev: bool,
                approve: str | None = None, tree_root: str = "") -> dict:
    """PAT-TABLE: the VANILLA / DEV checkboxes — scope AND enable in one act.
    (runtime, dev) maps onto the scope model: (1,0)->omlx (0,1)->dev
    (1,1)->both; (0,0) disables and KEEPS the last scope so re-checking the
    same box re-lands the same context.

    The historical 'scope is fixed per patch' rule (add_patch) stays: a
    re-add cannot silently move a patch between surfaces, but THIS call is
    the explicit human decision the old rule could not express. A surface
    that starts being used now re-gates the selected version against that
    tree first (an omlx patch widening to dev must still fit the dev
    sources; a dev patch adding runtime must fit the keg overlay) — the
    same gates add_patch runs, never a blind flip. Newly surfaced
    safeguard problems merge into the stored version so approval and card
    display see the union, and unapproved codes answer exactly like
    enable: requires_approval, nothing written."""
    from . import patchsource as _ps
    manifest = store.load()
    p = store.find(manifest, patch_id)
    if p is None:
        return {"ok": False, "reason": f"unknown patch id: {patch_id}"}
    cur = _patches.patch_scope(p)
    if not runtime and not dev:
        # nothing selected: disable (the last scope stays recorded so
        # re-checking the same box returns the same context)
        res = _ps.set_enabled(store, patch_id, False)
        res["scope"] = cur
        return res
    new = (_patches.SCOPE_BOTH if (runtime and dev)
           else _patches.SCOPE_DEV if dev else _patches.SCOPE_OMLX)
    target_v = p.get("desired_version") or max(
        (v.get("v", 0) for v in p.get("versions", [])), default=0)
    ver = store.get_version(p, target_v) if target_v else None
    if not p.get("enabled") or new != cur:
        if not ver:
            return {"ok": False,
                    "reason": "no validated version — add a source first"}
    data = _ps._read_patch_file(store, ver) if ver else None
    if (not p.get("enabled") or new != cur) and data is None:
        return {"ok": False, "reason": "stored patch file missing"}
    # Re-gate the half that is NEWLY used. 'both' gated both roots at store
    # time, so any narrowing needs no gate; omlx->dev/both gates the dev
    # root, dev->omlx gates the pruned keg overlay.
    acting = new != cur or not p.get("enabled")
    merged_new_codes = False
    if acting and new != cur and data is not None:
        newly_dev = (_patches.scope_touches_dev(new)
                     and not _patches.scope_touches_dev(cur))
        newly_keg = (_patches.scope_touches_keg(new)
                     and not _patches.scope_touches_keg(cur))
        gates = []
        if newly_dev:
            root = _ps.dev_build_root()
            if not root:
                return {"ok": False,
                        "reason": "omlx-dev is not set up on this machine — "
                                  "bootstrap it first (Manage shows how) "
                                  "before selecting the build surface"}
            def _dev_gate():
                # GATE-ROOT: the carrier holds the other build patches'
                # commits; gate against the clean build base
                with _ps.pristine_build_root(fetch=False) as clean:
                    return _ps.fetch_and_gate(
                        {"kind": "upload", "data": data}, clean or root,
                        reverse=bool(p.get("reversal")), tree_kind="src")
            gates.append(("the omlx-dev sources", _dev_gate))
        if newly_keg:
            if not tree_root or not os.path.isdir(tree_root):
                return {"ok": False,
                        "reason": "no omlx tree found — cannot re-gate the "
                                  "runtime surface"}
            gates.append(("the installed server",
                          lambda: _ps.fetch_and_gate(
                              {"kind": "upload", "data": data}, tree_root,
                              overrides=_ps._pristine_overlay(store, p, tree_root),
                              reverse=bool(p.get("reversal")),
                              skip_patterns=_patches.skip_patterns(manifest),
                              tree_kind="keg")))
        for what, run in gates:
            res = run()
            if not res.get("ok"):
                return {"ok": False,
                        "reason": f"does not fit {what}: "
                                  f"{res.get('reason') or 'gate rejected'}"}
            sg = res.get("safeguards") or {}
            if sg.get("problems") or sg.get("codes") or sg.get("advisories"):
                cur_sg = ver.setdefault("safeguards", {})
                codes = sorted(set(cur_sg.get("codes") or [])
                               | set(sg.get("codes") or []))
                problems = list(cur_sg.get("problems") or [])
                seen = {g.get("code") for g in problems}
                for g in sg.get("problems") or []:
                    if g.get("code") not in seen:
                        problems.append(g)
                        seen.add(g.get("code"))
                advisories = list(cur_sg.get("advisories") or [])
                seen_a = {(g.get("code"), tuple(g.get("paths") or ()))
                          for g in advisories}
                for g in sg.get("advisories") or []:
                    if (g.get("code"), tuple(g.get("paths") or ())) \
                            not in seen_a:
                        advisories.append(g)
                cur_sg.update({"problems": problems, "codes": codes,
                               "advisories": advisories})
                merged_new_codes = bool(problems or codes)
    # approval first (in memory) — a held enable (plain or via widening)
    # must leave scope AND safeguards untouched so the checkbox can
    # honestly revert
    if acting:
        ok, _approved, err = _apply_approval(p, ver, approve)
        if not ok:
            return err
    if new != cur:
        if new == _patches.SCOPE_OMLX:
            p.pop("scope", None)   # default scope: keep the historical shape
        else:
            p["scope"] = new
        if p.get("enabled"):
            # a newly selected surface is work NOT yet on disk — 'applied'
            # would freeze mid-transition; reconcile/Build clear the pending
            store.set_state(p, "pending",
                            f"surface selection changed — applies on "
                            f"{_ps.applies_phrase(p)}")
    store.save(manifest)
    res = _ps.set_enabled(store, patch_id, True,
                      approve=None)  # already recorded above
    res["scope"] = new
    if merged_new_codes:
        res["note"] = ("the newly selected surface raised safeguards — "
                       "approved codes now cover both surfaces")
    return res


def _surfaces_current(store, p) -> bool:
    """True when every surface the patch is selected for already holds its
    targeted version: runtime -> an applied keg record on that exact
    version, build -> the branch carries it (dev_applied). A surface with no
    record means work is outstanding — the honest answer is then 'pending'.
    """
    scope = _patches.patch_scope(p)
    want = (("runtime", scope in ("omlx", "both")),
            ("build", scope in ("dev", "both")))
    if not any(sel for _, sel in want):
        return False
    for target, selected in want:
        if not selected:
            continue
        v = _patches.version_target(p, target)
        ver = store.get_version(p, v) if v else None
        if ver is None:
            return False
        if target == "build":
            if not ver.get("dev_applied"):
                return False
        elif not any((rec or {}).get("status") == "applied"
                     for rec in (ver.get("kegs") or {}).values()):
            return False
    return True


def set_pin(store, patch_id: str, target: str,
            version: int | None) -> dict:
    """PAT-TABLE: Manage dialog's per-surface version choice. version=None
    means 'latest' (follow desired_version, auto update applies); an int
    freezes THIS surface at that stored version while the other follows on.
    The pin changes what the NEXT restart (runtime) or Build (dev) lands —
    same two-phase doctrine as every other patch mutation."""
    from . import patchsource as _ps
    if target not in _patches.TARGET_SURFACES:
        return {"ok": False,
                "reason": f"target must be one of "
                          f"{list(_patches.TARGET_SURFACES)}"}
    manifest = store.load()
    p = store.find(manifest, patch_id)
    if p is None:
        return {"ok": False, "reason": f"unknown patch id: {patch_id}"}
    if version is not None:
        version = int(version)
        if store.get_version(p, version) is None:
            return {"ok": False,
                    "reason": f"no stored version v{version} for this patch"}
    pins = _patches.patch_pins(p)
    if pins[target] == version:
        return {"ok": True, "unchanged": True, "pins": pins}
    pins[target] = version
    stored = {k: v for k, v in pins.items() if v is not None}
    if stored:
        p["pins"] = stored
    else:
        p.pop("pins", None)
    if p.get("enabled"):
        # PAT-TABLE honesty (user 2026-10-20): pinning to the version that
        # is ALREADY on disk changes nothing on disk — the row must not turn
        # amber for a no-op, and releasing such a pin must not stay amber.
        if _surfaces_current(store, p):
            store.set_state(
                p, "applied",
                "every selected surface already carries its target")
        else:
            store.set_state(
                p, "pending",
                f"version target changed — applies on {_ps.applies_phrase(p)}")
    store.save(manifest)
    return {"ok": True, "pins": pins, "state": p.get("state")}


def set_auto_update(store, patch_id: str, enabled: bool) -> dict:
    """PAT-TABLE: per-patch AUTO UPDATE. On, a validated candidate from the
    source is promoted without a Promote click (check_all owns that), and
    the choice rides the manifest — CLI, boot and every browser see it.
    Turning it ON with a candidate already waiting adopts it right now;
    held safeguards still refuse (fail-safe rule: auto never approves)."""
    from . import patchsource as _ps
    manifest = store.load()
    p = store.find(manifest, patch_id)
    if p is None:
        return {"ok": False, "reason": f"unknown patch id: {patch_id}"}
    enabled = bool(enabled)
    if bool(p.get("auto_update")) == enabled:
        return {"ok": True, "unchanged": True, "auto_update": enabled}
    p["auto_update"] = enabled
    store.save(manifest)
    out: dict = {"ok": True, "auto_update": enabled}
    if enabled and p.get("enabled") and p.get("state") == "update_available":
        pr = _ps.promote(store, patch_id)
        out["promoted"] = bool(pr.get("ok"))
        if not pr.get("ok"):
            out["promote_reason"] = pr.get("reason")
        else:
            out["desired_version"] = pr.get("desired_version")
    return out


def promote(store, patch_id: str, approve: str | None = None) -> dict:
    """Accept the newest validated candidate as desired; on-disk stays until
    the next reconcile (restart). A candidate whose safeguards are not yet
    approved needs the same explicit 'once'/'always' approval as enable."""
    from . import patchsource as _ps
    manifest = store.load()
    p = store.find(manifest, patch_id)
    if p is None:
        return {"ok": False, "reason": f"unknown patch id: {patch_id}"}
    newest = max((v.get("v", 0) for v in p.get("versions", [])), default=0)
    if not newest or newest == p.get("desired_version"):
        return {"ok": False, "reason": "no candidate to promote"}
    cand = store.get_version(p, newest) or {}
    # BE-3 step 3: promote now ALSO re-checks coverage after recording
    # (the drifted copy skipped it; the once-sha binding is the point).
    ok, _approved, err = _apply_approval(p, cand, approve)
    if not ok:
        return err
    p["desired_version"] = newest
    store.set_state(p, "pending",
                    f"promoted to v{newest} — applies on {_ps.applies_phrase(p)}")
    p["enabled"] = True
    store.save(manifest)
    return {"ok": True, "state": p["state"], "desired_version": newest}


def update_patch(store, patch_id: str, tree_root: str,
                 source: dict | None = None, scope: str | None = None,
                 build_root: str | None = None,
                 approve: str | None = None) -> dict:
    """CLI 'patch update': re-fetch (stored online source, or an explicit
    --pr/--url/--file re-point), gate, store — and then ADOPT the result.

    An update a human asked for must actually take effect. The plain add
    flow deliberately leaves a DISABLED or stale-desired patch waiting
    ('validated, not enabled' — auto-promote is enabled-only by design,
    check_all owns that lane), which made 'patch update' a verb that
    fetched the fix, stored the fix, and then applied the OLD desired
    version at the next restart (live user-machine case 2026-10-09: v2 bytes on
    disk, desired stuck at broken v1). Explicit request = the human
    decision the auto-promote gate waits for: promote after storing.

    A held-new-safeguards candidate is stored but NOT adopted without an
    --approve: the safeguard hold survives the shortcut (same codes as
    enable/promote). Gate/fetch failures keep stored state untouched."""
    from . import patchsource as _ps
    manifest = store.load()
    p = store.find(manifest, patch_id)
    if p is None:
        return {"ok": False,
                "reason": f"unknown patch id: {patch_id} — use 'add' for a "
                          "new patch"}
    if source is None:
        stored_src = dict(p.get("source") or {})
        if stored_src.get("kind") not in ("github_pr", "url"):
            return {"ok": False,
                    "reason": "the stored source cannot be re-fetched "
                              "(upload has no URL) — pass --file, --url "
                              "or --pr"}
        source = stored_src
    res = _ps.add_patch(store, patch_id, source, tree_root, scope=scope,
                    build_root=build_root, quiet=True)
    if not res.get("ok") or res.get("obsolete"):
        # failure verdicts and all-already-obsolete pass through as-is:
        # nothing was stored that the user could adopt
        return res
    # _ps.add_patch saved its own reload — read the manifest FRESH (store-write
    # ordering rule: stamps on a stale copy are silently discarded)
    manifest = store.load()
    p = store.find(manifest, patch_id)
    newest = max((v.get("v", 0) for v in p.get("versions", [])), default=0)
    res["newest_version"] = newest
    if not newest or newest == p.get("desired_version"):
        res["promoted"] = False
        if not res.get("unchanged"):
            res["note"] = ((res.get("note") or "") +
                           f"; desired already at v{newest}").lstrip("; ")
        return res
    out = _ps.promote(store, patch_id, approve=approve)
    if not out.get("ok"):
        # the bytes ARE stored — make the recovery one flag away
        if out.get("requires_approval"):
            out["v"] = newest
            out["reason"] = (f"v{newest} stored, not adopted: "
                             + str(out.get("reason"))
                             + " (re-run with --approve once|always)")
        return out
    res.update({"promoted": True, "state": out["state"],
                "desired_version": out["desired_version"]})
    if _patches.scope_touches_dev(_patches.patch_scope(p)):
        res["note"] = ((res.get("note") or "") +
                       "; dev scope: lands on the next "
                       "'omlx-uplift dev install'").lstrip("; ")
    return res


def update_all(store, tree_root: str,
               build_root: str | None = None) -> dict:
    """CLI 'patch update-all': update_patch over every re-fetchable
    source — github_pr and url, ENABLED AND DISABLED alike (same scope
    rule as check_all: a disabled patch is exactly where the fix must
    land). Upload sources have no URL: skipped with an honest note, not
    a failure. One patch's gate failure never stops the others."""
    from . import patchsource as _ps
    manifest = store.load()
    reports = {}
    all_ok = True
    for p in manifest.get("patches", []):
        pid = p.get("id")
        src = p.get("source") or {}
        if src.get("kind") not in ("github_pr", "url"):
            reports[pid] = {"ok": True,
                            "skipped": "upload source — no URL to re-fetch"}
            continue
        r = _ps.update_patch(store, pid, tree_root, build_root=build_root)
        reports[pid] = r
        all_ok = all_ok and bool(r.get("ok"))
    return {"ok": all_ok, "reports": reports,
            "kill_switch_active": store.patches_disabled()}


def rollback(store, patch_id: str, to_v: int | None = None) -> dict:
    """Point desired_version at a previous stored version; reconcile will
    restore its backup and re-apply those bytes at next restart."""
    from . import patchsource as _ps
    manifest = store.load()
    p = store.find(manifest, patch_id)
    if p is None:
        return {"ok": False, "reason": f"unknown patch id: {patch_id}"}
    vs = sorted(v.get("v", 0) for v in p.get("versions", []))
    if to_v is None:
        older = [v for v in vs if v < p.get("desired_version", 0)]
        if not older:
            return {"ok": False, "reason": "no previous version to roll back to"}
        to_v = older[-1]
    if store.get_version(p, to_v) is None:
        return {"ok": False, "reason": f"version v{to_v} not stored"}
    p["desired_version"] = to_v
    store.set_state(p, "pending",
                    f"rolled back to v{to_v} — applies on {_ps.applies_phrase(p)}")
    p["enabled"] = True
    store.save(manifest)
    return {"ok": True, "state": p["state"], "desired_version": to_v}


def request_removal(store, patch_id: str, tree_root: str) -> dict:
    """The OPERATOR-facing remove (dashboard + CLI). For a catalog
    (curated, non-adopted) patch this verb means DISABLE, not forget:
    every dev check re-adds catalog entries missing from the store
    (policy 2026-10-09), so a removed catalog row reappeared as a
    pending/enabled patch at the next check — the remove silently
    undone is the bug (user report 2026-10-29). Disabling is the
    closest true outcome: the patch leaves the running set, the row
    stays listed so the sync's already_present path respects the
    decision and never re-enables. Real deletion stays reachable:
    adopt first (cuts the catalog tie), then remove. The kernel
    remove_patch below stays raw — internal flows (rescope widen)
    remove-and-re-add under the same id and must not be intercepted.

    RETIRED exception (user report 2026-11-03): once a catalog patch is
    delisted the re-add argument is void - the catalog no longer names
    it, so nothing can add the row back. A delisted row is therefore
    removable for good without the adopt step; the verb is Remove."""
    from . import patchsource as _ps
    manifest = store.load()
    p = store.find(manifest, patch_id)
    if (p is not None and p.get("curated") and not p.get("curated_adopted")
            and not p.get("delisted")):
        res = _ps.set_enabled(store, patch_id, False)
        if not res.get("ok"):
            return res
        res["disabled_instead"] = True
        res["reason"] = ("this patch comes from the curated catalog, so it "
                         "was disabled, not removed — a removed catalog "
                         "entry is re-added by the next check; a disabled "
                         "one stays disabled. It drops out with "
                         f"{_ps.applies_phrase(p)} and remains listed. Use "
                         "Adopt if you want to own this patch and delete "
                         "it for good")
        return res
    return _ps.remove_patch(store, patch_id, tree_root)


RETIRED_CAP = 50


def _tombstone_build_copies(manifest, store, p) -> set:
    """P3 (stress harness 2026-10-31): removing a patch the omlx-dev branch
    carries leaves its materialized commit on the branch until the next
    Build. With no store entry left, that commit reads as an unexplained
    HAND edit — the operator who just removed a patch gets told the sources
    carry changes no patch explains, identical to a real out-of-band edit.
    A removed-but-committed patch therefore leaves a tombstone: id + stored
    diff pointers. build_residue_pool honours it, so the build zone says
    'retired content — next Build drops it' (quiet), and the next successful
    build clears the tombstones (mark_dev_applied — the re-cut branch no
    longer carries them). Returns the patch_file paths to KEEP on disk."""
    from . import patchsource as _ps
    if not _patches.scope_touches_dev(_patches.patch_scope(p)):
        return set()
    vers = []
    for v in p.get("versions", []):
        if not (v.get("dev_applied") or {}).get("sha") or not v.get("patch_file"):
            continue
        data = _ps._read_patch_file(store, v)
        if data is None:
            continue
        # RAW file hash (not the pipeline's normalized content_sha256): the
        # tombstone proves the bytes on disk are still what was materialized
        v = dict(v, _tombstone_file_sha=hashlib.sha256(data).hexdigest())
        vers.append(v)
    if not vers:
        return set()
    rec = {"id": p.get("id"), "at": _patches.now_iso(),
           "scope": _patches.patch_scope(p),
           "versions": [{"v": v.get("v"),
                         "patch_file": v.get("patch_file"),
                         "content_sha256": v.get("content_sha256"),
                         "file_sha256": v["_tombstone_file_sha"]}
                        for v in vers]}
    retired = list(manifest.get("retired") or [])
    retired = [r for r in retired if r.get("id") != rec["id"]]
    retired.append(rec)
    dropped, kept = retired[:-RETIRED_CAP], retired[-RETIRED_CAP:]
    live_paths = _live_patch_paths(manifest, store)
    for d in dropped:                       # cap: oldest falls off with files
        for rv in d.get("versions", []):
            _unlink_retired(store, rv, live_paths)
    manifest["retired"] = kept
    return {_abs_patch_file(store, rv) for r in kept if r.get("id") == rec["id"]
            for rv in r.get("versions", [])}


def _abs_patch_file(store, version: dict) -> str:
    pf = version.get("patch_file") or ""
    return pf if os.path.isabs(pf) else os.path.join(store.base_dir, pf)


def _live_patch_paths(manifest, store) -> set:
    """Absolute diff paths still referenced by live manifest entries."""
    return {os.path.abspath(_abs_patch_file(store, rv))
            for p in manifest.get("patches", [])
            for rv in p.get("versions", []) if rv.get("patch_file")}


def _unlink_retired(store, version: dict, live_paths: set) -> None:
    """Delete only unreferenced bytes; remove/re-add reuses v1 filenames."""
    path = os.path.abspath(_abs_patch_file(store, version))
    if path in live_paths:
        return
    try:
        os.remove(path)
    except OSError:
        pass


def remove_patch(store, patch_id: str, tree_root: str) -> dict:
    """Remove a patch: restore its pristine files NOW if it is applied, then
    drop manifest entry + stored files (backups included). Unwinds EVERY
    applied version's backup for the live keg (a version cycle leaves a
    chain; restoring only one link does not reach vanilla bytes). Other
    kegs that recorded this patch (multi-board store, RUNTIME-MOUNT) are
    unwound best-effort via their recorded tree root; a tree that is gone
    leaves its backups on disk — honest leftovers over silent data loss."""
    manifest = store.load()
    p = store.find(manifest, patch_id)
    if p is None:
        return {"ok": False, "reason": f"unknown patch id: {patch_id}"}
    if not tree_root:
        # No resolvable tree. The operator MUST still be able to forget a patch
        # (that is the recovery path when a patch is what broke the build), but
        # deleting pristine backups whose target tree is currently unreachable
        # turns a repair into permanent data loss - those bytes exist nowhere
        # else. Forget the entry, keep the backups, say exactly that.
        _tombstone_build_copies(manifest, store, p)   # P3 (files stay anyway)
        manifest["patches"] = [x for x in manifest.get("patches", [])
                              if x.get("id") != patch_id]
        store.save(manifest)
        return {"ok": True,
                "restored": {"ok": True, "reason": None, "files": []},
                "tree_bytes": "not restored - no resolvable tree",
                "backups_kept": True,
                "note": ("forgot '%s' in the manifest and LEFT its pristine "
                         "backups and diff bytes on disk; with no tree to "
                         "restore into, deleting them would destroy the only "
                         "copy. Nothing re-applies it at boot: the manifest is "
                         "what reconcile reads. To finish by hand once the keg "
                         "resolves, compare the tree against upstream's file."
                         % patch_id)}
    restore_report = {"ok": True, "reason": None, "files": []}
    keg = _patches.keg_id(os.path.join(tree_root, "omlx"))
    chain = [v for v in p.get("versions", [])
             if _patches.keg_record(v, keg)]
    chain.sort(key=lambda v: ((_patches.keg_record(v, keg) or {}).get("at") or "",
                              v.get("v", 0)),
               reverse=True)
    swept: dict = {}  # version -> backup dirs restored on this remove

    def _sweep(v, bd):
        if bd:
            swept.setdefault(id(v), []).append(bd)

    for v in chain:
        bd = (_patches.keg_record(v, keg) or {}).get("backup_dir")
        if not bd:
            continue
        bd_full = bd if os.path.isabs(bd) else os.path.join(store.base_dir, bd)
        one = diffapply.restore_backup(bd_full, tree_root)
        for key in ("files",):
            restore_report[key] = restore_report[key] + one.get(key, [])
        if not one["ok"]:
            restore_report["ok"] = False
            restore_report["reason"] = one["reason"]
            break
        _sweep(v, bd)
        _patches.clear_keg_record(v, keg)
    # other boards' trees: restore where the recorded root still exists
    for v in p.get("versions", []):
        for other_keg, rec in list((v.get("kegs") or {}).items()):
            if other_keg == keg or (rec or {}).get("status") != "applied":
                continue
            other_root = rec.get("tree_root")
            bd = rec.get("backup_dir")
            if not other_root or not bd or not os.path.isdir(other_root):
                continue
            bd_full = (bd if os.path.isabs(bd)
                       else os.path.join(store.base_dir, bd))
            diffapply.restore_backup(bd_full, other_root)
            _sweep(v, bd)
            _patches.clear_keg_record(v, other_keg)
    import shutil

    for v in p.get("versions", []):
        if v.get("kegs"):
            continue  # another tree still needs these backups
        for bd in swept.get(id(v), []):
            bd_full = (bd if os.path.isabs(bd)
                       else os.path.join(store.base_dir, bd))
            # sweep every keg's leaf under backups/<id>.v<N>/
            shutil.rmtree(os.path.dirname(bd_full), ignore_errors=True)
        # PAT-TABLE QA (2026-10-20): a disable+restart cycle restores and
        # clears the records BEFORE the remove, so `swept` is empty and the
        # dirs used to survive the entry. With no keg record left anywhere
        # nothing needs the pristine copies — sweep the whole leaf.
        if not swept.get(id(v)):
            shutil.rmtree(os.path.join(store.base_dir, "backups",
                                       f"{p['id']}.v{v.get('v')}"),
                          ignore_errors=True)
        v.pop("kegs", None)
    # P3: a carried build patch leaves a tombstone; its diff bytes must
    # survive so the build zone can keep explaining the branch content
    keep = _tombstone_build_copies(manifest, store, p)
    for ver in p.get("versions", []):
        pf = ver.get("patch_file")
        if pf:
            path = pf if os.path.isabs(pf) else os.path.join(store.base_dir, pf)
            if path in keep:
                continue
            try:
                os.remove(path)
            except OSError:
                pass
    manifest["patches"].remove(p)
    store.save(manifest)
    return {"ok": True, "restored": restore_report}


def get_diff(store, patch_id: str, v: int) -> bytes | None:
    from . import patchsource as _ps
    manifest = store.load()
    p = store.find(manifest, patch_id)
    if p is None:
        return None
    ver = store.get_version(p, v)
    if ver is None:
        return None
    return _ps._read_patch_file(store, ver)


def set_order(store, patch_id: str, order) -> dict:
    """P4 (Apply priority, stress harness 2026-10-31): the apply engines
    (boot mount, build materialize) order patches by (order, id) — with the
    default 100 everywhere the tie-break is the patch id, so an overlapping
    pair silently picked an alphabetical winner the operator could not see
    or steer. This is the store-only verb behind the Manage control; the
    engines already honour the field, nothing else moves. Takes effect at
    the next restart (runtime) / Build (dev) via applies_phrase."""
    from . import patchsource as _ps
    try:
        n = int(order)
    except (TypeError, ValueError):
        return {"ok": False, "reason": "apply priority must be a number"}
    if not 0 <= n <= 9999:
        return {"ok": False, "reason": "apply priority must be 0-9999"}
    manifest = store.load()
    p = store.find(manifest, patch_id)
    if p is None:
        return {"ok": False, "reason": f"unknown patch id: {patch_id}"}
    old = p.get("order", 100)
    p["order"] = n
    store.save(manifest)
    return {"ok": True, "order": n, "previous": old,
            "note": f"apply order changes from {_ps.applies_phrase(p)}"}


def set_config(store, auto_update_check: bool | None = None,
               default_target: str | None = None) -> dict:
    manifest = store.load()
    cfg = manifest.setdefault("config", {"auto_update_check": False})
    if auto_update_check is not None:
        cfg["auto_update_check"] = bool(auto_update_check)
    if default_target is not None:
        # CLI default target (per-target patch commands): which keg an
        # unqualified `omlx-uplift patch ...` works on. 'omlx' = vanilla
        # keg (historic behaviour), 'dev' = the omlx-dev keg.
        if default_target not in ("omlx", "dev"):
            return {"ok": False,
                    "reason": "default_target must be 'omlx' or 'dev'",
                    "config": cfg}
        cfg["default_target"] = default_target
    store.save(manifest)
    return {"config": cfg}


def fix_hint(store, patch_id: str) -> str:
    """One line that tells the operator what makes a failed build patch
    land again (user 2026-11-12: a PATCH FAILED prompt must name the
    command, not leave him to find five manual steps). Read-only; the
    wording follows who owns the bytes:
      catalog patch -> nothing to do, the next dev upgrade fetches it;
      PR / URL      -> 'patch update' fetches the source again;
      own upload    -> 'patch rebase' carries it onto the new base."""
    try:
        p = store.find(store.load(), patch_id)
    except Exception:               # a hint must never break the prompt
        p = None
    if p is None:
        return ""
    src = p.get("source") or {}
    kind = src.get("kind")
    if p.get("curated") and not p.get("curated_adopted"):
        return ("catalog patch: no version for this base is published yet - "
                "the next 'omlx-uplift dev upgrade' fetches it when it ships")
    if kind == "github_pr":
        return (f"source is PR {src.get('repo')}#{src.get('pr')}: rebase the "
                f"PR, then 'omlx-uplift patch update {patch_id}' fetches and "
                "adopts it")
    if kind == "url":
        return (f"publish a rebased diff at the source URL, then "
                f"'omlx-uplift patch update {patch_id}' fetches and adopts it")
    return (f"run 'omlx-uplift patch rebase {patch_id}' to carry it onto this "
            "base (stores a new version; conflicts stop for your edit)")
