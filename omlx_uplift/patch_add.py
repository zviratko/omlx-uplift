"""Patch add pipeline: content deduplication, gating, version storage, adoption, and add_patch."""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass, field

from . import diffapply
from . import patches as _patches
from . import safeguards as _safeguards

@dataclass
class PatchOpResult:
    ok: bool
    stage: str = ""            # config|gate|gate-both|classification|stored|adopted|unchanged|obsolete-held|duplicate
    reason: str | None = None
    v: int | None = None
    state: str | None = None
    reversal: bool = False
    unchanged: bool = False
    adopted: bool | None = None
    obsolete: bool | None = None     # per-verdict key presence is decided
                                     # by render() (v1 emitted it only on
                                     # obsolete/adopted verdicts)
    requires_approval: list = field(default_factory=list)
    note: str | None = None
    extras: dict = field(default_factory=dict)

    def render(self) -> dict:
        """The wire dict, verdict by verdict — the EXACT key sets of the
        twelve v1 returns this replaced (tests and the UI read: config ->
        reason only; gate failures -> stage/reason/files/compile_problems/
        advisories; unchanged -> unchanged/v/state/advisories; obsolete-
        held -> obsolete/reason/advisories/files/safeguards/
        requires_approval; adopted -> adopted+obsolete/reversal/...;
        stored -> reversal/requires_approval/safeguards/note always)."""
        e = self.extras
        if self.stage == "config":
            return {"ok": False, "reason": self.reason}
        if self.stage in ("gate", "fetch", "source", "keg-gate"):
            d = {"ok": False, "stage": self.stage, "reason": self.reason}
            d["files"] = e.get("files", [])
            d["compile_problems"] = e.get("compile_problems", [])
            d["advisories"] = e.get("advisories", [])
            return d
        if self.stage == "classification":
            return {"ok": False, "stage": "classification",
                    "reason": self.reason,
                    "needs_build_scope": e.get("needs_build_scope"),
                    "files": e.get("files", []),
                    "compile_problems": e.get("compile_problems", []),
                    "advisories": e.get("advisories", [])}
        if self.stage == "unchanged":
            return {"ok": True, "unchanged": True, "v": self.v,
                    "state": self.state,
                    "advisories": e.get("advisories", [])}
        if self.stage == "duplicate":
            # one patch per content (see _content_twin): a REFUSAL — it
            # must never fall through to the stored verdict's ok: True
            return {"ok": False, "stage": "duplicate",
                    "reason": self.reason, "twin": e.get("twin")}
        if self.stage == "obsolete-held":
            return {"ok": True, "obsolete": True, "reason": self.reason,
                    "advisories": e.get("advisories", []),
                    "files": e.get("files", []),
                    "safeguards": e.get("safeguards", {}),
                    "requires_approval": self.requires_approval}
        if self.stage == "adopted":
            # v1: key ALWAYS present — None when adopted, True when the
            # hunks were already upstream but nothing was adopted
            return {"ok": True, "v": self.v, "adopted": self.adopted,
                    "obsolete": None if self.adopted else True,
                    "reversal": self.reversal,
                    "state": self.state, "reason": self.reason,
                    "advisories": e.get("advisories", []),
                    "files": e.get("files", [])}
        # 'stored' (and anything else): the v1 stored verdict — the note
        # key is ALWAYS present (v1 dict literal carried result.get('note'),
        # null when no root normalization happened)
        return {"ok": True, "v": self.v, "state": self.state,
                "reversal": self.reversal,
                "advisories": e.get("advisories", []),
                "files": e.get("files", []),
                "safeguards": e.get("safeguards", {}),
                "requires_approval": self.requires_approval,
                "note": self.note}


def _add_reject(reason: str) -> PatchOpResult:
    return PatchOpResult(ok=False, stage="config", reason=reason)


def _content_norm_sha(data: bytes) -> str:
    """sha256 of diff bytes with the ONLY noise that separates the same
    patch fetched through different routes normalized away: the abbreviated
    hash width on `index` lines (GitHub's .diff spells ten digits, a local
    `git diff` eight by default) and the function-context label GitHub
    appends after an `@@ ... @@` range. User report 2026-10-29: the vendored
    catalog copy of a branch and that branch's own PR sat installed side by
    side - raw bytes differed on nothing else, and source-identity could not
    see they were one patch."""
    b = re.sub(rb"(?m)^index [0-9a-fA-F]+\.\.[0-9a-fA-F]+", b"index H..H",
               data)
    b = re.sub(rb"(?m)^(@@ -\d+(?:,\d+)? \+\d+(?:,\d+)? @@).*", rb"\1", b)
    return hashlib.sha256(b).hexdigest()


def clean_source(source: dict) -> dict:
    """The stored form of a patch source: only the fields that locate it
    (never the data blob of an upload)."""
    return {k: source.get(k) for k in
            ("kind", "repo", "pr", "url", "insecure_tls")
            if source.get(k) is not None}


def _same_route_noise_only(store, version: dict | None, data: bytes) -> bool:
    """True when a stored version and `data` are the same patch reached
    through another route: they differ at most by the noise
    _content_norm_sha removes. A catalog vendor repointed to its own PR
    (curated.sync) is exactly that pair; without this check the drift pass
    stored the PR bytes as a new version and rebuilt identical code."""
    from . import patchsource as _ps
    if not version or not data:
        return False
    stored = _ps._read_patch_file(store, version)
    return stored is not None and (
        _content_norm_sha(stored) == _content_norm_sha(data))


def _content_twin(manifest: dict, patch_id: str, result: dict,
                  store, reversal: bool = False) -> dict | None:
    """Another installed patch whose stored version carries the SAME
    INSTALLABLE CONTENT as the candidate. Content, not URL, is what
    double-installs into a build twice; the twin is reported so the add
    can name it. Comparison runs in the PRUNED KEG VIEW (both sides
    through the manifest's skip patterns before hashing): the vendored
    catalog copy stores the FULL diff (dev scope), a user-added PR twin
    stores the keg-pruned one — the two byte strings differ by the
    tests/apps sections while the installable change is one patch (live
    catch 2026-10-29, the very pair the guard exists for).
    DIRECTION counts as content: the same bytes installed as a reversal
    (undo a merged change) are not a copy of the forward patch."""
    from . import diffapply

    data = result.get("diff")
    if not data:
        return None
    pats = _patches.skip_patterns(manifest)

    def view(b: bytes) -> str:
        return _content_norm_sha(diffapply.prune_sections(b, pats)[0])

    want = view(data)
    for q in manifest.get("patches", []):
        if q.get("id") == patch_id:
            continue
        if bool(q.get("reversal")) != bool(reversal):
            continue
        ver = store.get_version(q, q.get("desired_version")) or {}
        if not ver.get("patch_file") and q.get("versions"):
            # a fresh add stays 'validated, not enabled' (desired 0) — the
            # content is still installed in the store, and adding the same
            # bytes a second time is the duplicate we are guarding against
            ver = max(q["versions"], key=lambda v: v.get("v", 0))
        pf = ver.get("patch_file")
        if not pf:
            continue
        try:
            with open(os.path.join(store.base_dir, pf), "rb") as fh:
                other = fh.read()
        except OSError:
            continue
        if view(other) == want:
            return q
    return None


def _add_gate(store, manifest, patch, creating: bool, patch_id: str,
              source: dict, tree_root: str, effective_scope: str,
              build_root: str | None,
              quiet: bool = False) -> tuple[PatchOpResult | None, dict | None]:
    """Fetch + gate for the add/update flow. Returns (failure, result).

    quiet=True logs a failed gate at INFO, not WARNING: the curated sync
    re-adds every catalog patch on every dev build (user policy
    2026-10-09), and a catalog source whose stored content no longer
    matches the new base fails that gate BY DESIGN — the honest verdict
    rides the sync report and notes, but an unattributed 'gate REJECTED'
    warning on the console reads as the build itself failing (LOG-2).

    'both' scope double-gates: clean on the FULL diff at the dev root,
    AND clean as the PRUNED overlay at the keg — a 'both' patch must never
    store something the vanilla keg cannot host. A failed keg gate may be
    a scope signal: when the failing/pruned sections exist only in a
    source checkout (DEV-1 classification), name them so the caller can
    offer scope=both instead of a bare rejection."""
    from . import patchsource as _ps
    gate_root, gate_overrides, patterns, gate_kind = _ps._gate_root_selection(
        store, manifest, patch, tree_root, scope=effective_scope,
        dev_root=build_root)          # add_patch gates the CALLER's root
    is_dev = _patches.scope_touches_dev(effective_scope)
    result = _ps.fetch_and_gate(source, gate_root, overrides=gate_overrides,
                            reverse=bool(patch.get("reversal")),
                            skip_patterns=patterns, tree_kind=gate_kind,
                            quiet=quiet)
    if result["ok"] and effective_scope == _patches.SCOPE_BOTH:
        keg_res = _ps.fetch_and_gate(source, tree_root,
                                 overrides=_ps._pristine_overlay(store, patch, tree_root),
                                 reverse=bool(patch.get("reversal")),
                                 skip_patterns=_patches.skip_patterns(manifest))
        if not keg_res["ok"]:
            fail = PatchOpResult(
                ok=False, stage="keg-gate",
                reason=("the dev side gates clean but the pruned keg "
                        "overlay does not — use scope=dev: "
                        + str(keg_res.get("reason"))),
                extras={"files": _ps._ui_files(keg_res),
                        "compile_problems": keg_res.get("compile_problems", []),
                        "advisories": keg_res.get("advisories", [])})
            _discard_patch(store, manifest, patch, creating)
            return fail, None
        # both stores the SRC-gate report, but the keg half carries its own
        # real hazard (a pruned overlay can still land custom_kernels/*.py
        # wrappers next to stale compiled artifacts). The keg gate just ran
        # and passed — adopt ITS problems as the blocking set and keep the
        # src advisories for display, so 'both' never loses kernel hold.
        result["safeguards"] = {
            "problems": (keg_res.get("safeguards") or {}).get("problems", []),
            "codes": (keg_res.get("safeguards") or {}).get("codes", []),
            "advisories": (result.get("safeguards") or {}).get("advisories", []),
            "truncated": (keg_res.get("safeguards") or {}).get("truncated", False)}
    if not result["ok"]:
        if not is_dev:
            fails = [f for f in result.get("files", []) if f["status"] == "fail"]
            missing = [f["path"] for f in fails
                       if (f.get("reason") or "").startswith("target file missing")]
            pruned = list(result.get("skipped", []))
            build_only = sorted(set(pruned) | set(missing))
            if build_only and build_root:
                verdict = _ps.fetch_and_gate(source, build_root, reverse=
                                         bool(patch.get("reversal")),
                                         skip_patterns=None)
                if verdict.get("ok"):
                    fail = PatchOpResult(
                        ok=False, stage="classification",
                        reason=(f"{len(build_only)} section(s) exist only "
                                "in a source checkout — add with "
                                "scope=both (or scope=dev to skip "
                                "the keg)"),
                        extras={"needs_build_scope": build_only,
                                "files": _ps._ui_files(result),
                                "compile_problems": result.get("compile_problems", []),
                                "advisories": result.get("advisories", [])})
                    _discard_patch(store, manifest, patch, creating)
                    return fail, None
        # files/compile_problems ride along so the UI per-file gate table
        # can show WHY (the top-level reason is only "one or more files failed").
        # stage passes through: 'fetch'/'source' failures keep their identity
        # (the router answers 422 for exactly those two).
        fail = PatchOpResult(
            ok=False, stage=result.get("stage", "gate"),
            reason=result.get("reason"),
            extras={"files": _ps._ui_files(result),
                    "compile_problems": result.get("compile_problems", []),
                    "advisories": result.get("advisories", [])})
        _discard_patch(store, manifest, patch, creating)
        return fail, None
    return None, result


def _discard_patch(store, manifest, patch, creating: bool) -> None:
    """A failed add of a NEW patch leaves no trace (updates keep the old
    manifest untouched — nothing was appended)."""
    if creating:
        manifest["patches"].remove(patch)
        store.save(manifest)


def _add_store_version(store, manifest, patch, creating: bool,
                       result: dict) -> tuple[PatchOpResult, dict | None]:
    """Source/scope recorded, version written (or verdict: unchanged /
    obsolete-but-held). Returns (result, version_entry|None)."""
    from . import patchsource as _ps
    sha = result["content_sha256"]
    same = [v for v in patch["versions"] if v.get("content_sha256") == sha]
    if same:
        # unchanged source content -> nothing new; report candidate status
        v = same[0]
        return (PatchOpResult(ok=True, stage="unchanged", v=v["v"],
                              state=patch["state"],
                              unchanged=True,
                              extras={"advisories": result.get("advisories", [])}),
                None)
    held = _safeguards.held(result.get("safeguards", {}).get("codes", []),
                            patch.get("safeguard_always"),
                            patch.get("safeguard_once"), sha)
    obsolete = [f for f in result["files"] if f["status"] == "already"]
    if obsolete and len(obsolete) == len(result["files"]) and held:
        # all hunks already present but safeguards need approval: refuse to
        # adopt silently — nothing stored, the user approves from the
        # preview (same gate as a normal pending patch). v1 removed a
        # newly-created entry here BEFORE saving:
        if creating:
            manifest["patches"].remove(patch)
        return (PatchOpResult(
            ok=True, stage="obsolete-held",
            reason="all hunks already present upstream — patch looks obsolete",
            obsolete=True, requires_approval=held,
            extras={"advisories": result.get("advisories", []),
                    "files": _ps._ui_files(result),
                    "safeguards": result.get("safeguards", {})}), None)
    version = _ps._store_version(store, patch, result)
    return (PatchOpResult(ok=True, stage="stored", v=version["v"],
                          requires_approval=held), version)


def _add_adopt(store, manifest, patch, creating: bool, patch_id: str,
               tree_root: str, result: dict, version: dict,
               is_dev: bool, held: list) -> PatchOpResult | None:
    """ADOPT phase: every hunk is already present in the live tree (the
    user patched by hand or a previous omlx merged it) and no safeguard is
    outstanding. Store the version, record it as applied on THIS keg and
    keep byte-exact backups — so it shows APPLIED and reconcile re-applies
    it automatically after a keg upgrade, or restores the originals on
    disable/remove. The user patched first, persisted later: that is a
    supported flow, not an error.
    For a REVERSAL 'already' means the tree is already at the PRE-image
    (the merged change is gone); its disable-restore target is the MERGED
    image, so the backup records the forward-applied bytes instead.
    Returns a verdict (always ok=True) when the adopt path ran."""
    from . import patchsource as _ps
    all_already = result["files"] and all(
        f["status"] == "already" for f in result["files"])
    if not (all_already and not held and not is_dev):
        return None
    v = version["v"]
    keg = _patches.keg_id(os.path.join(tree_root, "omlx"))
    adopted = False
    if keg:
        backup_dir = store.backup_dir(patch_id, v, keg)
        try:
            res = diffapply.apply_diff(result["diff"], tree_root, backup_dir,
                                       reverse=bool(patch.get("reversal")))
        except OSError as exc:
            _ps._log.warning("adopt backup write failed for %s v%d: %s",
                         patch_id, v, exc)
            res = {"ok": False}
        if res.get("ok"):
            applied_files = []
            for f in res["files"]:
                target, _why = diffapply.safe_join(tree_root, f["path"])
                try:
                    with open(target, "rb") as fh:
                        cur = fh.read()
                except OSError:
                    cur = None
                applied_files.append(
                    {"path": f["path"],
                     "sha256": (hashlib.sha256(cur).hexdigest()
                                if cur is not None else None),
                     "status": f["status"]})
            # apply_diff only backs up files it WRITES; on an all-already
            # adopt it wrote nothing. Revert the patch in memory (reverse
            # hunks -> vanilla pre-image) and store that as the backup,
            # so disable/remove restore byte-exact originals without the
            # tree ever going unpatched on disk. A reversal inverts the
            # direction: its backup holds the merged (forward-applied)
            # image, because that is what disable must bring back.
            if patch.get("reversal"):
                diffapply.record_merged_backup(result["diff"], tree_root, backup_dir)
            else:
                diffapply.record_pristine_backup(result["diff"], tree_root, backup_dir)
            _patches.set_keg_record(
                version, keg, at=_patches.now_iso(), files=applied_files,
                backup_dir=_patches.rel(backup_dir, store.base_dir),
                tree_root=tree_root)
            version["adopted"] = True
            patch["enabled"] = True
            patch["desired_version"] = v
            store.set_state_if(patch, "applied",
                               "adopted — hunks already present in the "
                               "live tree")
            patch["last_verified"] = {"keg_id": keg,
                                      "at": _patches.now_iso()}
            adopted = True
    _ps._log.info("patch %s v%d ADOPTED as applied (%d files already "
              "present, keg %s)", patch_id, v, len(result["files"]), keg)
    store.save(manifest)
    rev = bool(patch.get("reversal"))
    reason = (("reversal already in effect — stored; reverts "
               "again after an omlx update, disable restores the "
               "merged bytes" if adopted else
               "reversal has nothing to undo on this tree")
              if rev else
              ("already applied — stored; re-applies after an "
               "omlx update, disable restores the originals"
               if adopted else
               "all hunks already present upstream — patch looks "
               "obsolete"))
    return PatchOpResult(
        ok=True, stage="adopted", v=v, state=patch["state"], reversal=rev,
        adopted=adopted, obsolete=not adopted, reason=reason,
        extras={"advisories": result.get("advisories", []),
                "files": _ps._ui_files(result)})


def _add_transition(store, manifest, patch, patch_id: str, version: dict,
                    result: dict, held: list,
                    creating: bool = False) -> PatchOpResult:
    """STATE phase: what the stored version means for the patch now
    (validated-not-enabled / awaiting approval / update candidate /
    pending-new)."""
    from . import patchsource as _ps
    v = version["v"]
    if creating and not held:
        # user policy 2026-10-09: a NEW patch that applies cleanly lands
        # ENABLED (pending + enabled = the next reconcile applies it — the
        # same verdict the ADOPT path gives hand-patched trees). The old
        # flow left every fresh add disabled behind a manual Enable click.
        store.set_state(patch, "pending",
                        f"v{v} validated, awaiting {_ps.applies_phrase(patch)}")
        patch["enabled"] = True
        patch["desired_version"] = v
    elif patch["state"] in ("disabled",) and not patch.get("enabled"):
        patch["state_detail"] = ("validated, safeguards need approval" if held
                                 else "validated, not enabled")
    elif held:
        # auto-apply is refused by reconcile until each code is approved
        store.set_state(patch, "pending",
                        "safeguards need approval: " + ", ".join(held))
    else:
        # new candidate on top of an applied patch -> update_available
        if any(ver.get("applied") or ver.get("kegs")
               for ver in patch["versions"]):
            store.set_state(patch, "update_available",
                            f"candidate v{v} fetched and validated")
        else:
            store.set_state(patch, "pending",
                            f"v{v} validated, awaiting {_ps.applies_phrase(patch)}")
            patch["enabled"] = True
            patch["desired_version"] = v
    store.save(manifest)
    _ps._log.info("patch %s stored as v%d state=%s (sha %s, reversal=%s)",
              patch_id, v, patch["state"], result["content_sha256"][:12],
              bool(patch.get("reversal")))
    return PatchOpResult(
        ok=True, stage="stored", v=v, state=patch["state"],
        reversal=bool(patch.get("reversal")), requires_approval=held,
        note=result.get("note"),
        extras={"advisories": result.get("advisories", []),
                "files": _ps._ui_files(result),
                "safeguards": result.get("safeguards", {})})


def add_patch(store, patch_id: str, source: dict, tree_root: str,
              order: int = 100, reversal: bool = False,
              scope: str | None = None, build_root: str | None = None,
              quiet: bool = False) -> dict:
    """Add (or update-check) a patch source: fetch -> gate -> store version.
    New patch lands as state=pending (needs Enable semantics are: pending +
    enabled=true -> applied at next reconcile).
    quiet: log a failed gate at INFO (see _add_gate) — the curated sync's
    re-gate of a stale catalog source is an EXPECTED verdict, reported in
    its own right; it must not print a build-failure-shaped warning.

    reversal: True records the patch as a REVERSAL — the stored diff stays
    the forward (merged) diff, everything downstream evaluates it in the
    un-apply direction. Used to undo a PR upstream already merged.

    scope (DEV-1): None = auto-classify — gate against the keg first, and
    when sections exist only in a full source checkout (csrc/, tests/,
    build files) return a verdict naming them so the caller can offer the
    'build' scope for the WHOLE patch. 'build' gates the UNPRUNED diff
    against build_root (a clean checkout of the dev-src sync ref) and the
    patch never touches the keg; requires build_root. 'runtime' forces the
    existing keg behaviour (pruned diff). The whole diff is one scope —
    no mixed patches.

    BE-3 step 5: thin orchestrator over the phases (_add_gate,
    _add_store_version, _add_adopt, _add_transition); every verdict is a
    PatchOpResult rendered to the historical dict shape — one contract for
    CLI, router and JS instead of 12 ad-hoc dicts."""
    from . import patchsource as _ps
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,63}", patch_id or ""):
        return _add_reject("name must match [a-z0-9][a-z0-9._-]{0,63}").render()
    if scope is not None:
        scope = _patches._LEGACY_SCOPE_NAMES.get(scope, scope)
        if scope not in _patches.SCOPES:
            return _add_reject(
                f"scope must be one of {list(_patches.SCOPES)}").render()
    if scope in (_patches.SCOPE_DEV, _patches.SCOPE_BOTH) and not build_root:
        return _add_reject(
            f"scope={scope} needs a source checkout: bootstrap omlx-dev "
            "(omlx-uplift dev bootstrap) or pass --build-root").render()
    manifest = store.load()
    _ps._prune_once(store, manifest)
    patch = store.find(manifest, patch_id)
    creating = patch is None
    if not creating and bool(patch.get("reversal")) != bool(reversal):
        return _add_reject(
            ("this patch is recorded as a REVERSAL — keep "
             "'reverse a merged change' checked to update it"
             if patch.get("reversal") else
             "this patch applies forward — to reverse a merged "
             "PR, remove it and re-add with 'reverse' checked")
            + " (direction is fixed per patch)").render()
    cur_scope = _patches.patch_scope(patch) if not creating else None
    if not creating and scope is not None and scope != cur_scope:
        return _add_reject(
            f"this patch is recorded as scope={cur_scope} — "
            "scope is fixed per patch; remove and re-add to "
            "change it").render()
    effective_scope = scope or cur_scope or _patches.SCOPE_RUNTIME
    if creating:
        patch = {"id": patch_id, "enabled": False, "order": order,
                 "source": {}, "desired_version": 0, "versions": [],
                 "state": "disabled", "state_detail": "not yet validated"}
        manifest["patches"].append(patch)
    if reversal:
        patch["reversal"] = True

    is_dev = _patches.scope_touches_dev(effective_scope)
    fail, result = _add_gate(store, manifest, patch, creating, patch_id,
                             source, tree_root, effective_scope, build_root,
                             quiet=quiet)
    if fail is not None:
        return fail.render()

    # one patch per CONTENT: the twin the source identity cannot see (a
    # catalog vendor and the PR behind it are the same bytes under two URLs
    # — user report 2026-10-29). The gate just ran, so these bytes are
    # real; comparing them against the installed desired versions is the
    # cheapest proof the add would double-install.
    twin = _content_twin(manifest, patch["id"], result, store,
                         bool(patch.get("reversal")))
    if twin is not None:
        _discard_patch(store, manifest, patch, creating)
        fail = PatchOpResult(
            ok=False, stage="duplicate",
            reason=(f"identical content is already installed as "
                    f"'{twin['id']}' — a catalog copy and the PR behind it "
                    "are one patch seen twice; keep one (adopt it to own "
                    "it, remove the other)"),
            extras={"twin": twin["id"]})
        return fail.render()

    # v1 order kept: a PASSED gate rewrites the source record + scope
    # before any verdict (even 'unchanged' persists a changed source URL —
    # the last verified origin wins, source_clean never carries the data
    # blob).
    patch["source"] = clean_source(source)
    if effective_scope != _patches.SCOPE_OMLX:
        # record only the non-default scope so omlx manifests keep the
        # exact v1 shape (no-migration pattern); legacy runtime/build
        # normalize on read (DEV-6)
        patch["scope"] = effective_scope

    stored, version = _add_store_version(store, manifest, patch, creating,
                                         result)
    if version is None:
        store.save(manifest)
        return stored.render()

    held = stored.requires_approval
    adopt = _add_adopt(store, manifest, patch, creating, patch_id, tree_root,
                       result, version, is_dev, held)
    if adopt is not None:
        return adopt.render()
    return _add_transition(store, manifest, patch, patch_id, version,
                           result, held, creating=creating).render()

