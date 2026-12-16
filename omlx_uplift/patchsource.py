"""Patch sources + validation gate (PAT-2) — orchestration layer.

BE-3 split: the fetch layer lives in patchfetch.py, the gate in
patchgate.py; both are re-exported here (seam compatibility). What stays:
fetch_and_gate (the fetch|gate composition), manifest CRUD (add_patch,
set_enabled, promote, rollback, remove), the upstreamed/base-gate probes
and the materializer feed.

Fetch patch bodies from GitHub PRs, plain URLs, or UI uploads; run the
validation gate BEFORE anything becomes 'pending':

    fetch (2xx, non-empty, parses, >=1 hunk, <= SIZE_CAP)
      -> diffapply.parse (binary/mode/rename/unsafe paths rejected)
      -> strict dry-run against the LIVE keg
      -> py_compile each touched .py on the in-memory post-apply bytes
      -> json.load each touched .json
    only then: store as version, state=pending.

Fetch fail-safe (PAT-0): a failed fetch is display-only — stored version,
state and source_head_sha stay untouched. A network outage must never
degrade a healthy applied patch toward needs_review.

Stdlib only (urllib) — usable from the router AND the .pth startup path.
"""

from __future__ import annotations

import contextlib
import logging
import os
import re

from . import diffapply
from . import safeguards as _safeguards

# Propagates to the root logger — omlx's logging_config puts its stderr/
# file handler there, so these lines land in the omlx server log and obey
# the omlx log level (TRACE=5 down to CRITICAL) with no extra wiring.
_log = logging.getLogger("omlx_uplift.patchsource")

# --------------------------------------------------------------------------
# BE-3 step 1: fetch + gate logic moved verbatim to patchfetch.py /
# patchgate.py. Re-exported here so every existing seam keeps working:
# tests monkeypatch patchsource.fetch_pr/fetch_url/validate and the
# internal call sites below resolve the SAME module-global names, so a
# patch on patchsource still intercepts them (pure move, zero behavior
# change — the acceptance criterion for this step).
# --------------------------------------------------------------------------
from .patchfetch import (          # noqa: F401  (re-export seam)
    SIZE_CAP, _PR_URL_RE, _opener, _head_sha_from_patch,
    url_advisories, parse_pr_ref, fetch_bytes, fetch_pr, fetch_url,
    accept_upload,
)
from .patchgate import (           # noqa: F401  (re-export seam)
    _py_compiles, compile_gate, validate, gate_all_already,
)



def fetch_and_gate(source: dict, tree_root: str,
                   overrides: dict | None = None,
                   reverse: bool = False,
                   skip_patterns: list[str] | None = None,
                   tree_kind: str = "keg",
                   quiet: bool = False) -> dict:
    """One-stop for add/check: source = {kind, repo?, pr?, url?, data?,
    insecure_tls?}. Fetch (if needed) then validate. On fetch failure the
    caller MUST keep stored state untouched (fail-safe rule).
    reverse: True gates the fetched diff as a REVERSAL patch.
    skip_patterns: prune non-installable file sections (see validate).
    Build-scope gating passes skip_patterns=None and a source-checkout
    tree_root — the stored diff bytes are then UNPRUNED, which is what
    the dev-src materializer (DEV-2) applies as commits.
    tree_kind: 'keg' (default) or 'src' — what tree_root IS, for the
    safeguards heuristics only (advisory; never touches verdicts/bytes).
    quiet: log a failed gate at INFO instead of WARNING. The drift check
    (check_all) re-gates every stored source and its failure is EXPECTED
    and harmless — the candidate simply is not stored — so it must not
    print a build-failure-shaped 'gate REJECTED' to the console (LOG-2:
    users could not tell it apart from the error that stops a build).
    Logging only; verdicts and stored bytes are untouched."""
    kind = source.get("kind")
    tls = bool(source.get("insecure_tls"))
    if kind == "github_pr":
        ref = None
        if source.get("repo") and source.get("pr"):
            ref = (source["repo"], int(source["pr"]))
        elif source.get("url"):
            ref = parse_pr_ref(source["url"])
        if not ref:
            return {"ok": False, "stage": "source",
                    "reason": "invalid GitHub PR reference"}
        fetched = fetch_pr(ref[0], ref[1], tls)
        advisories = url_advisories(fetched.get("url", ""))
    elif kind == "url":
        url = source.get("url") or ""
        fetched = fetch_url(url, tls)
        advisories = url_advisories(url)
    elif kind == "upload":
        fetched = accept_upload(source.get("data") or b"")
        advisories = []
    else:
        return {"ok": False, "stage": "source", "reason": f"unknown kind: {kind}"}
    if not fetched["ok"]:
        _log.warning("fetch FAILED for %s: %s", source.get("url") or
                     f"{source.get('repo', '')}#{source.get('pr', '')}",
                     fetched["reason"])
        return {"ok": False, "stage": "fetch", "reason": fetched["reason"],
                # the HTTP code rides along: a 404 on a catalog URL is a
                # RETIREMENT, a 5xx or a dead socket is a transient failure,
                # and check_all must not read them the same way
                "status": fetched.get("status"),
                "advisories": advisories}
    gate = validate(fetched["data"], tree_root, overrides=overrides,
                    reverse=reverse, skip_patterns=skip_patterns,
                    tree_kind=tree_kind)
    ref = (fetched.get("url") or source.get("kind") or "?")
    if gate.get("skipped"):
        advisories = list(advisories) + [
            f"skipped {len(gate['skipped'])} file(s) not present in an "
            "installed keg: " + ", ".join(gate["skipped"][:10])
            + ("…" if len(gate["skipped"]) > 10 else "")]
        _log.info("pruned %d non-installable file(s) from %s: %s",
                  len(gate["skipped"]), ref, ", ".join(gate["skipped"]))
    if not gate["ok"]:
        # one warning with the REAL per-file verdicts — this is what the
        # HTTP response truncates to "one or more files failed"
        fails = [f for f in gate.get("files", []) if f["status"] == "fail"]
        detail = "; ".join(f"{f['path']}: {f.get('reason')}" for f in fails[:20])
        (_log.info if quiet else _log.warning)(
            "gate REJECTED %s (%d/%d files failed): %s", ref,
            len(fails), len(gate.get("files", [])),
            detail or gate.get("reason") or "no per-file detail")
    else:
        _log.debug("gate passed %s (%d files, sha %s)", ref,
                   len(gate.get("files", [])), gate["content_sha256"][:12])
    return {**gate, "stage": "gate", "advisories": advisories,
            "content_sha256": gate["content_sha256"],
            # VER-1: which tree actually saw this gate. _store_version
            # stamps the tree's git HEAD as the version's tested_base when
            # the root is a checkout (dev/build scope), so the dev
            # materializer can rank alternate versions by distance to the
            # user's current base. Display/metadata only — never diff bytes
            # (the sha-consistency rule is untouched).
            "gate_root": tree_root,
            "source_head_sha": fetched.get("source_head_sha")}


# --------------------------------------------------------------------------
# Orchestration — manifest bookkeeping over the gate (router + CLI share this)
# --------------------------------------------------------------------------

from . import patches as _patches


def dev_build_root() -> str | None:
    """Root of the dev-src checkout, or None when omlx-dev is not set up.
    NOT a clean tree: dev-src sits on the uplift-dev branch, which carries
    every build patch as a commit. Gate build-scope candidates through
    pristine_build_root() instead (GATE-ROOT, user report 2026-11-12: a
    rebased PR gated 26 files 'already' against its own old commit and
    failed on the one file that changed). Kept for callers that need the
    clone itself. dev.json's src_path is the single
    source of truth (the same one `dev status` reads) — a hardcoded
    <base>/dev-src guess broke whenever OMLX_BASE_PATH differed between
    the server process and the shell that ran bootstrap. Both candidate
    data dirs are checked (env base first, then canonical ~/.omlx/uplift):
    the bootstrap that created dev-src may have run under either. Kept
    tiny and import-safe — DEV-2/DEV-5 read the full config from dev.json."""
    from . import devsrc

    bases = []
    env_base = os.environ.get("OMLX_BASE_PATH")
    if env_base:
        bases.append(os.path.join(env_base, "uplift"))
    bases.append(os.path.expanduser(os.path.join("~", ".omlx", "uplift")))
    # the standard coexistence layout: bootstrap may have run inside a
    # shell that exported OMLX_BASE_PATH=~/.omlx-dev while the server does
    # not (or vice versa) — that split is exactly what rejected adds
    bases.append(os.path.join(os.path.expanduser(devsrc.RUNTIME_DEFAULTS["base_path"]),
                              "uplift"))
    for base in dict.fromkeys(bases):
        cfg = devsrc.load_config(base)
        cand = (devsrc.src_path(cfg) if cfg
                else os.path.join(base, "dev-src"))
        if os.path.isdir(os.path.join(cand, ".git")):
            return cand
    return None


def _dev_cfg_for(root: str | None) -> dict | None:
    """dev.json whose clone is `root` (same base-dir search as
    dev_build_root, so a server and a shell with different OMLX_BASE_PATH
    still find the same config)."""
    from . import devsrc

    if not root:
        return None
    bases = []
    env_base = os.environ.get("OMLX_BASE_PATH")
    if env_base:
        bases.append(os.path.join(env_base, "uplift"))
    bases.append(os.path.expanduser(os.path.join("~", ".omlx", "uplift")))
    bases.append(os.path.join(os.path.expanduser(
        devsrc.RUNTIME_DEFAULTS["base_path"]), "uplift"))
    for base in dict.fromkeys(bases):
        cfg = devsrc.load_config(base)
        if cfg and os.path.realpath(devsrc.src_path(cfg)) == \
                os.path.realpath(root):
            return cfg
    return None


@contextlib.contextmanager
def pristine_build_root(fetch: bool = True):
    """Yield a CLEAN tree to gate dev/both candidates against: a detached
    worktree of the build base (pin-aware), the same tree the dev build's
    own source refresh uses. Removed on exit.

    fetch: refresh the sync ref first (best-effort), so the gate answers
    for the base the NEXT build will cut from.
    Falls back to the dev-src carrier (with a WARNING naming why) when no
    worktree can be made, and yields None when omlx-dev is not set up -
    callers then refuse dev scope exactly as before."""
    import shutil
    import tempfile

    from . import devsrc

    carrier = dev_build_root()
    cfg = _dev_cfg_for(carrier)
    if not cfg:
        yield carrier
        return
    if fetch:
        try:
            devsrc.fetch_sync_ref(cfg)
        except Exception as exc:            # noqa: BLE001 - offline is fine
            _log.info("gate root: sync ref fetch skipped (%s)", exc)
    tmp = tempfile.mkdtemp(prefix="uplift-gate-")
    made = False
    try:
        try:
            devsrc.detached_base_worktree(cfg, tmp)
            made = True
        except Exception as exc:            # noqa: BLE001
            _log.warning("gate root: clean base worktree unavailable (%s) - "
                         "gating against %s, which carries the build's own "
                         "patch commits", exc, carrier)
        yield tmp if made else carrier
    finally:
        if made:
            # check=False never raises (a timeout comes back as rc 124)
            devsrc._git(["worktree", "remove", "--force", tmp],
                        cwd=devsrc.src_path(cfg), check=False)
        shutil.rmtree(tmp, ignore_errors=True)


def _read_patch_file(store, version: dict) -> bytes | None:
    pf = version.get("patch_file") or ""
    path = pf if os.path.isabs(pf) else os.path.join(store.base_dir, pf)
    try:
        with open(path, "rb") as fh:
            return fh.read()
    except OSError:
        return None


def _prune_once(store, manifest) -> None:
    """Retention cap runs once when uplift starts work (PAT-5 rule)."""
    try:
        _patches.prune_versions(manifest, store)
    except OSError:
        pass


def _ui_files(result: dict) -> list[dict]:
    """Gate files plus SKIPPED rows for pruned paths — display-only: the
    gate's own all-'already'/all-'ok' logic must keep seeing the real
    check results without the pruned noise."""
    return list(result.get("files", [])) + [
        {"path": p, "status": "skipped", "reason": "matches skip pattern"}
        for p in result.get("skipped", [])]


def _desired_version_entry(store, patch) -> dict | None:
    return store.get_version(patch, patch.get("desired_version"))


# --------------------------------------------------------------------------
# BE-3 step 2: ONE gate-root rule. Three call sites (add_patch,
# test_dry_run, check_all) each spelled "dev scope -> clean dev checkout
# with the FULL unpruned diff; keg -> live tree with the pristine overlay
# and manifest skip patterns"; check_all's copy silently omitted future
# drift. Selection returns (root, overrides, skip_patterns); a falsy root
# for a dev-touching scope means dev-src is missing and the CALLER owns
# the error wording (each site has its own UI/CLI contract).
# --------------------------------------------------------------------------

from .patch_check import _DEV_ROOT_DEFAULT  # noqa: F401


def _gate_root_selection(store, manifest, patch, tree_root: str, *,
                         scope: str | None = None,
                         dev_root=_DEV_ROOT_DEFAULT):
    """(root, overrides, skip_patterns, tree_kind) for gating this patch.
    tree_kind tells the safeguards heuristics WHAT the root is ('src'
    checkout vs installed 'keg'); verdicts and bytes are unaffected."""
    scope = scope or _patches.patch_scope(patch)
    if _patches.scope_touches_dev(scope):
        root = dev_build_root() if dev_root is _DEV_ROOT_DEFAULT else dev_root
        # 'both' ALSO runs a keg overlay gate in _add_gate — that pass
        # passes tree_kind='keg' explicitly, so the kernel heuristic is
        # still heard for the overlay half.
        return root, None, None, "src"
    return (tree_root, _pristine_overlay(store, patch, tree_root),
            _patches.skip_patterns(manifest), "keg")


def _tested_base(gate_root) -> str | None:
    """VER-1: HEAD commit of the git checkout the gate ran against, or
    None (not a repo, no commit yet, git missing — every failure mode
    reads as 'untagged', never as an error). Cheap: one rev-parse at
    store time, not on the gate hot path."""
    import subprocess

    if not gate_root or not os.path.isdir(gate_root):
        return None
    try:
        p = subprocess.run(["git", "-C", gate_root, "rev-parse", "HEAD"],
                           capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    sha = (p.stdout or "").strip()
    return sha if p.returncode == 0 and re.fullmatch(r"[0-9a-f]{40}", sha) else None


def _store_version(store, patch: dict, result: dict) -> dict:
    """BE-3 step 2: write the gated diff to the patch store and append the
    version entry — ONE schema everywhere (add_patch and check_all's drift
    detector previously carried near-copies, and the check_all one lacked
    safeguards/root_note, so update candidates silently lost the fields
    the pending path enforced. Superset schema now: both paths record
    them). Returns the version dict (appended, not yet saved)."""
    from datetime import datetime, timezone

    v = store.next_version(patch)
    data = result["diff"]
    pf_rel = _patches.rel(store.patch_file(patch["id"], v), store.base_dir)
    pf_full = os.path.join(store.base_dir, pf_rel)
    os.makedirs(os.path.dirname(pf_full), exist_ok=True)
    tmp = pf_full + ".tmp"
    with open(tmp, "wb") as fh:
        fh.write(data)
    os.replace(tmp, pf_full)
    version = {
        "v": v, "content_sha256": result["content_sha256"],
        "source_head_sha": result.get("source_head_sha"),
        "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "patch_file": pf_rel,
    }
    # VER-1 (user 2026-10-10): a version's REAL identity is the base commit
    # it was validated against — not just its sequence number. Gate against
    # a git checkout (dev/build scope, and the 'both' src half) and the
    # checkout's HEAD is what the diff hunks saw; stamp it so the dev
    # materializer can rank alternates by distance to the user's base.
    # A keg tree has no HEAD — the runtime half simply stays untagged
    # (honest absence; materialize never reads these).
    tb = _tested_base(result.get("gate_root"))
    if tb:
        version["tested_base"] = tb
    sg = result.get("safeguards") or {}
    if sg.get("problems") or sg.get("advisories"):
        # one schema: problems block auto-apply, advisories are display-only
        # (e.g. native kernel paths on a dev carrier — stored so the card
        # shows its one honest line after a restart). 'both' carries both:
        # the keg overlay's hold AND the src-side advisory.
        version["safeguards"] = {
            "problems": sg.get("problems", []),
            "codes": sg.get("codes", []),
            "advisories": sg.get("advisories", []),
        }
        if sg.get("truncated"):
            version["safeguards"]["truncated"] = True
    if result.get("note"):
        version["root_note"] = result["note"]
    patch["versions"].append(version)
    return version


def _pristine_overlay(store, patch, tree_root: str) -> dict | None:
    """{rel_path: pristine_bytes} for files the patch currently has applied
    against the LIVE keg — the backup copies are byte-exact pre-apply state.
    Gating a fresh (vanilla-based) candidate must see the tree WITHOUT this
    patch's own hunks, the way reconcile unwinds them before (re)applying.
    None when the patch has nothing applied -> gate against the live tree."""
    keg = _patches.keg_id(os.path.join(tree_root, "omlx"))
    overlay: dict[str, bytes] = {}
    seen = False
    vers = sorted(patch.get("versions", []),
                  key=lambda v: ((_patches.keg_record(v, keg) or {}).get("at") or "",
                                 v.get("v", 0)))
    for v in vers:
        rec = _patches.keg_record(v, keg)
        if not rec or rec.get("status") != "applied":
            continue
        bd = rec.get("backup_dir")
        if not bd:
            continue
        seen = True
        bd_full = bd if os.path.isabs(bd) else os.path.join(store.base_dir, bd)
        meta_path = os.path.join(bd_full, "meta.json")
        meta = diffapply._load_backup_meta(meta_path)
        for rel_key, info in meta.get("files", {}).items():
            if rel_key in overlay:
                continue  # oldest backup wins: newest-first unwind restores it last
            if info.get("existed"):
                try:
                    with open(diffapply._backup_path(bd_full, rel_key), "rb") as fh:
                        overlay[rel_key] = fh.read()
                except OSError:
                    overlay.pop(rel_key, None)
            else:
                overlay[rel_key] = None  # file was created by the patch
    return (overlay or None) if seen else None


def applies_phrase(patch: dict) -> str:
    """Plain 'when does this take effect' wording for state_detail stamps
    (the operator reads this line on the dashboard card and in CLI
    output): a runtime patch lands at the next server restart; a build
    patch only when omlx-dev is next compiled (PATCH-ZONES wording pass,
    user 2026-10-18)."""
    if _patches.patch_scope(patch) == _patches.SCOPE_DEV:
        return "the next omlx-dev build"
    return "the next server restart"


def _prune_day(patch: dict) -> str | None:
    """YYYY-MM-DD from which a catalog sync deletes this retired row (D6),
    or None when no prune is pending (not retired, switched back on,
    adopted, or an unreadable stamp)."""
    from . import curated as _curated
    at = _curated.prune_at(patch)
    if at is None or patch.get("enabled") or patch.get("curated_adopted"):
        return None
    return at.date().isoformat()


def view(store, tree_root: str, keg: str | None) -> dict:
    """Manifest view + live verification snapshot for GET /patches."""
    manifest = store.load()
    # TARGET FROM THE TREE, not the process (per-target CLI, 2026-10-19):
    # the server always passes its own tree, so behaviour is unchanged
    # there; the CLI can now ask for the OTHER board's view by handing in
    # that keg's site-packages. An empty tree_root keeps the historic
    # process answer (tests call view(store, "", ...)).
    target = (_patches.detect_patch_target() if not tree_root
              else _patches.detect_patch_target(
                  os.path.join(tree_root, "omlx")))
    out = []
    for p in manifest.get("patches", []):
        desired = _desired_version_entry(store, p) or {}
        applied = desired.get("applied") or {}
        rec = _patches.keg_record(desired, keg)
        applied_here = bool(rec and rec.get("status") == "applied")
        applied_any = (applied_here or bool(applied)
                       or any((r or {}).get("status") == "applied"
                              for r in (desired.get("kegs") or {}).values()))
        scope = _patches.patch_scope(p)
        # approvals are evaluated against the desired version; a never-
        # enabled patch has no desired yet -> judge its newest candidate so
        # the UI can show what Enable would require
        gate_ver = desired or (p.get("versions", [])[-1] if p.get("versions") else {})
        inactive_reason = None
        # BUILD-STAMP honesty (user report 2026-10-19, user-machine): on the dev
        # board the truth for a dev/both patch is the BRANCH, and every
        # build re-cuts it. When the build ran WITHOUT an enabled patch
        # (the resolver's 'continue without it'), the stored global state
        # still says 'applied' — legitimately so for a 'both' patch on the
        # vanilla keg, a lie if the dev card repeats it. mark_dev_applied
        # leaves a dev_absent note for exactly that case; show it here as a
        # per-board verdict instead of rewriting shared state (the two
        # boards would otherwise fight over one field every restart).
        shown_state = p.get("state")
        shown_detail = p.get("state_detail", "")
        absent = p.get("dev_absent") or {}
        if (target == "dev" and p.get("enabled")
                and shown_state == "applied" and absent.get("reason")
                and _patches.scope_touches_dev(scope)):
            shown_state = "not_in_build"
            shown_detail = str(absent["reason"])
        # The store carries ONE state_detail, written by whichever lane ran
        # last — the dev build's wording must not follow the patch onto the
        # vanilla card, where the fact is a runtime mount.
        if (target != "dev" and applied_here
                and str(shown_detail).startswith(
                        "applied to the omlx-dev build sources")):
            shown_detail = ("applied to the running server (a restart "
                            "re-mounts it)")
        if not _patches.scope_touches_keg(scope) and target != "dev":
            # dev-scope patches are inert on a vanilla keg by design
            # (DEV-context 1): the dev-src materializer owns them
            inactive_reason = ("dev scope — applied to the omlx-dev build "
                               "sources, not to the running server")
        if target == "dev" and _patches.scope_touches_dev(scope):
            active = bool(p.get("enabled")) and shown_state == "applied"
        else:
            active = (_patches.scope_touches_keg(scope)
                      and bool(p.get("enabled")))
        # RE-APPLY honesty (user-machine false alarm, 2026-10-18): the chip means
        # 'a restart here mounts this patch'. A dev/both patch NEVER mounts
        # on the dev keg — the uplift-dev branch carries it — so 'not
        # applied here' on the dev board is by design, not drift, and
        # nagging there is a permanent lie. Only a scope this tree can
        # actually overlay may raise the chip.
        mounts_here = (_patches.scope_touches_keg(scope)
                       if target != "dev"
                       else scope == _patches.SCOPE_OMLX)
        # On the dev board the version dot must name the copy the BRANCH
        # carries (mark_dev_applied stamps exactly one version; a build that
        # skipped the patch leaves none), never the keg record — a dev/both
        # patch has no dev-keg record by design.
        applied_v = desired.get("v") if applied_here else None
        if (applied_v is None and target == "dev"
                and _patches.scope_touches_dev(scope)
                and shown_state != "not_in_build"):
            for _ver in p.get("versions", []):
                if _ver.get("dev_applied"):
                    applied_v = _ver.get("v")
                    break
        entry = {
            "id": p.get("id"), "enabled": p.get("enabled", False),
            "scope": scope,
            "active": active,
            "inactive_reason": inactive_reason,
            "reversal": bool(p.get("reversal")),
            "order": p.get("order", 100), "state": shown_state,
            "state_detail": shown_detail,
            "source": p.get("source", {}),
            "desired_version": p.get("desired_version"),
            "versions": [{k: v.get(k) for k in
                          ("v", "content_sha256", "source_head_sha",
                           "fetched_at", "applied", "kegs", "safeguards",
                           "root_note", "adopted")}
                         for v in p.get("versions", [])],
            "safeguard_always": p.get("safeguard_always") or [],
            "safeguard_once": p.get("safeguard_once"),
            "requires_approval": _safeguards.held(
                (gate_ver.get("safeguards") or {}).get("codes", []),
                p.get("safeguard_always"), p.get("safeguard_once"),
                gate_ver.get("content_sha256")),
            "kernel_rebuild_hint": (_safeguards.KERNEL_REBUILD_HINT
                                    if "kernel_source" in
                                    (gate_ver.get("safeguards") or {}).get("codes", [])
                                    else None),
            "applied_v": applied_v,
            # PAT-TABLE: the branch truth is the same fact on EVERY board
            # (applied_v is per-target by design; the Manage dialog's build
            # note must know what the uplift-dev branch carries even when
            # it is served by the vanilla board). Single stamp per patch —
            # mark_dev_applied guarantees at most one version holds one.
            "dev_applied_v": next((v.get("v") for v in p.get("versions", [])
                                   if v.get("dev_applied")), None),
            "keg_changed": bool(applied_any and not applied_here
                                and p.get("enabled") and mounts_here),
            "this_keg": (rec or {}).get("status") if rec else None,
            "this_keg_detail": (rec or {}).get("detail"),
            "advisories": url_advisories(
                (p.get("source") or {}).get("url") or ""),
            "last_verified": p.get("last_verified"),
            "description": p.get("description") or "",
            "curated": p.get("curated"),
            "curated_adopted": bool(p.get("curated_adopted")),
            # retired from the catalog (curated.retire): a distinct fact from
            # 'the user switched it off', so the card can say so and offer
            # Remove instead of an Enable that has no source behind it
            "delisted": p.get("delisted"),
            "delisted_reason": p.get("delisted_reason") or "",
            # D6: the date the next catalog sync may delete it (while off)
            "delisted_prune_at": _prune_day(p),
            # PAT-TABLE: checkbox + Manage state, computed server-side so
            # every surface (both boards, CLI view) reads one truth.
            # surfaces.*.checked = what the VANILLA / DEV boxes show;
            # version = the effective stored version for that surface
            # (pin or desired); pinned drives the status-text note.
            "auto_update": bool(p.get("auto_update")),
            "pins": _patches.patch_pins(p),
            "latest_v": max((v.get("v", 0)
                             for v in p.get("versions", [])), default=0),
            "surfaces": {
                "runtime": {
                    "checked": bool(p.get("enabled"))
                    and _patches.scope_touches_keg(scope),
                    "version": _patches.version_target(p, "runtime"),
                    "pinned": _patches.patch_pins(p)["runtime"] is not None,
                },
                "build": {
                    "checked": bool(p.get("enabled"))
                    and _patches.scope_touches_dev(scope),
                    "version": _patches.version_target(p, "build"),
                    "pinned": _patches.patch_pins(p)["build"] is not None,
                },
            },
        }
        out.append(entry)
    return {"patches": out, "config": manifest.get("config", {}),
            "keg_id": keg, "target": target, "tree": tree_root,
            "kill_switch_active": store.patches_disabled(),
            "warning": store.warning_active(manifest),
            "load_error": manifest.get("load_error")}


from .patch_add import (  # noqa: E402, F401
    PatchOpResult,
    _add_adopt,
    _add_gate,
    _add_reject,
    _add_store_version,
    _add_transition,
    _content_norm_sha,
    _content_twin,
    _discard_patch,
    _same_route_noise_only,
    add_patch,
    clean_source,
)
from .patch_ops import (  # noqa: E402, F401
    RETIRED_CAP,
    _abs_patch_file,
    _apply_approval,
    _live_patch_paths,
    _surfaces_current,
    _tombstone_build_copies,
    _unlink_retired,
    approve,
    fix_hint,
    get_diff,
    promote,
    remove_patch,
    request_removal,
    rollback,
    set_auto_update,
    set_config,
    set_enabled,
    set_order,
    set_pin,
    set_targets,
    update_all,
    update_patch,
)
from .patch_check import (  # noqa: E402, F401
    _dev_absent,
    _dev_stamp,
    _dry_run_on,
    _gate_all_already,
    _has_applied_record,
    _pr_merged_into_base,
    build_residue_pool,
    check_all,
    enabled_build_patches,
    mark_dev_applied,
    mark_upstreamed_if_merged,
    test_dry_run,
)

__all__ = [
    "PatchOpResult",
    "RETIRED_CAP",
    "SIZE_CAP",
    "_DEV_ROOT_DEFAULT",
    "_PR_URL_RE",
    "_abs_patch_file",
    "_add_adopt",
    "_add_gate",
    "_add_reject",
    "_add_store_version",
    "_add_transition",
    "_apply_approval",
    "_content_norm_sha",
    "_content_twin",
    "_desired_version_entry",
    "_dev_absent",
    "_dev_cfg_for",
    "_dev_stamp",
    "_discard_patch",
    "_dry_run_on",
    "_gate_all_already",
    "_gate_root_selection",
    "_has_applied_record",
    "_head_sha_from_patch",
    "_live_patch_paths",
    "_log",
    "_opener",
    "_pr_merged_into_base",
    "_pristine_overlay",
    "_prune_once",
    "_py_compiles",
    "_read_patch_file",
    "_same_route_noise_only",
    "_store_version",
    "_surfaces_current",
    "_tested_base",
    "_tombstone_build_copies",
    "_ui_files",
    "_unlink_retired",
    "accept_upload",
    "add_patch",
    "applies_phrase",
    "approve",
    "build_residue_pool",
    "check_all",
    "clean_source",
    "compile_gate",
    "dev_build_root",
    "enabled_build_patches",
    "fetch_and_gate",
    "fetch_bytes",
    "fetch_pr",
    "fetch_url",
    "fix_hint",
    "gate_all_already",
    "get_diff",
    "mark_dev_applied",
    "mark_upstreamed_if_merged",
    "parse_pr_ref",
    "pristine_build_root",
    "promote",
    "remove_patch",
    "request_removal",
    "rollback",
    "set_auto_update",
    "set_config",
    "set_enabled",
    "set_order",
    "set_pin",
    "set_targets",
    "test_dry_run",
    "update_all",
    "update_patch",
    "url_advisories",
    "validate",
    "view",
]
