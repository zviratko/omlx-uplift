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
import hashlib
import json
import logging
import os
import re
from dataclasses import dataclass, field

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


# --------------------------------------------------------------------------
# BE-3 step 5: add_patch as PHASES returning ONE response shape.
# The old version was 275 lines with 33 branches and 12 non-uniform dict
# returns; UI/CLI/tests depend on a stable subset. PatchOpResult is that
# subset; `extras` carries the gate payloads (files/compile_problems/
# advisories/safeguards/needs_build_scope) that some verdicts include.
# render() reproduces the historical wire format key-for-key.
# --------------------------------------------------------------------------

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
    if not version or not data:
        return False
    stored = _read_patch_file(store, version)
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
    gate_root, gate_overrides, patterns, gate_kind = _gate_root_selection(
        store, manifest, patch, tree_root, scope=effective_scope,
        dev_root=build_root)          # add_patch gates the CALLER's root
    is_dev = _patches.scope_touches_dev(effective_scope)
    result = fetch_and_gate(source, gate_root, overrides=gate_overrides,
                            reverse=bool(patch.get("reversal")),
                            skip_patterns=patterns, tree_kind=gate_kind,
                            quiet=quiet)
    if result["ok"] and effective_scope == _patches.SCOPE_BOTH:
        keg_res = fetch_and_gate(source, tree_root,
                                 overrides=_pristine_overlay(store, patch, tree_root),
                                 reverse=bool(patch.get("reversal")),
                                 skip_patterns=_patches.skip_patterns(manifest))
        if not keg_res["ok"]:
            fail = PatchOpResult(
                ok=False, stage="keg-gate",
                reason=("the dev side gates clean but the pruned keg "
                        "overlay does not — use scope=dev: "
                        + str(keg_res.get("reason"))),
                extras={"files": _ui_files(keg_res),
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
                verdict = fetch_and_gate(source, build_root, reverse=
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
                                "files": _ui_files(result),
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
            extras={"files": _ui_files(result),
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
    source_clean = {k: result.get("source_" + k) or result.get(k)
                    for k in ("kind", "repo", "pr", "url", "insecure_tls")
                    if (result.get("source_" + k) or result.get(k)) is not None}
    data = result["diff"]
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
                    "files": _ui_files(result),
                    "safeguards": result.get("safeguards", {})}), None)
    version = _store_version(store, patch, result)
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
            _log.warning("adopt backup write failed for %s v%d: %s",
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
    _log.info("patch %s v%d ADOPTED as applied (%d files already "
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
                "files": _ui_files(result)})


def _add_transition(store, manifest, patch, patch_id: str, version: dict,
                    result: dict, held: list,
                    creating: bool = False) -> PatchOpResult:
    """STATE phase: what the stored version means for the patch now
    (validated-not-enabled / awaiting approval / update candidate /
    pending-new)."""
    v = version["v"]
    if creating and not held:
        # user policy 2026-10-09: a NEW patch that applies cleanly lands
        # ENABLED (pending + enabled = the next reconcile applies it — the
        # same verdict the ADOPT path gives hand-patched trees). The old
        # flow left every fresh add disabled behind a manual Enable click.
        store.set_state(patch, "pending",
                        f"v{v} validated, awaiting {applies_phrase(patch)}")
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
                            f"v{v} validated, awaiting {applies_phrase(patch)}")
            patch["enabled"] = True
            patch["desired_version"] = v
    store.save(manifest)
    _log.info("patch %s stored as v%d state=%s (sha %s, reversal=%s)",
              patch_id, v, patch["state"], result["content_sha256"][:12],
              bool(patch.get("reversal")))
    return PatchOpResult(
        ok=True, stage="stored", v=v, state=patch["state"],
        reversal=bool(patch.get("reversal")), requires_approval=held,
        note=result.get("note"),
        extras={"advisories": result.get("advisories", []),
                "files": _ui_files(result),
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
    _prune_once(store, manifest)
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

_DEV_ROOT_DEFAULT = object()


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


# --------------------------------------------------------------------------
# BE-3 step 3: ONE safeguard-approval machine for enable and promote.
# Both entry points used to carry their own copy of {held? -> require
# approve once|always -> record safeguard_always/once}; the copies had
# DRIFTED: set_enabled re-checked coverage after recording ('codes raced'),
# promote did not, so a 'once' approval recorded from promote could silently
# leave codes uncovered (the exact 'once' is sha-bound security property
# STATE-GATE-1 made loud). Single-sourced: same validation, same recording,
# same post-check, same approved list.
# Returns (ok, approved_now, error_dict|None).
# --------------------------------------------------------------------------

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
                            f"enabled — applies on {applies_phrase(p)}")
    else:
        # a manual disable is a decision, not the kill switch's footprint:
        # drop any enabled_before_kill stamp so 'patch enable-all' cannot
        # resurrect what the user just switched off
        p.pop("enabled_before_kill", None)
        _ver = (store.get_version(p, p.get("desired_version")) or {})
        applied = bool(_ver.get("applied") or _ver.get("kegs")
                       or _ver.get("dev_applied"))
        # WHEN the restore happens is a scope fact (applies_phrase is the one
        # source): a build patch comes back only when omlx-dev is next
        # compiled, so telling its operator to restart the server was a lie
        # about the action that actually clears it.
        store.set_state(
            p, "disabled",
            "disabled — restores on %s" % applies_phrase(p) if applied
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
    manifest = store.load()
    p = store.find(manifest, patch_id)
    if p is None:
        return {"ok": False, "reason": f"unknown patch id: {patch_id}"}
    cur = _patches.patch_scope(p)
    if not runtime and not dev:
        # nothing selected: disable (the last scope stays recorded so
        # re-checking the same box returns the same context)
        res = set_enabled(store, patch_id, False)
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
    data = _read_patch_file(store, ver) if ver else None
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
            root = dev_build_root()
            if not root:
                return {"ok": False,
                        "reason": "omlx-dev is not set up on this machine — "
                                  "bootstrap it first (Manage shows how) "
                                  "before selecting the build surface"}
            def _dev_gate():
                # GATE-ROOT: the carrier holds the other build patches'
                # commits; gate against the clean build base
                with pristine_build_root(fetch=False) as clean:
                    return fetch_and_gate(
                        {"kind": "upload", "data": data}, clean or root,
                        reverse=bool(p.get("reversal")), tree_kind="src")
            gates.append(("the omlx-dev sources", _dev_gate))
        if newly_keg:
            if not tree_root or not os.path.isdir(tree_root):
                return {"ok": False,
                        "reason": "no omlx tree found — cannot re-gate the "
                                  "runtime surface"}
            gates.append(("the installed server",
                          lambda: fetch_and_gate(
                              {"kind": "upload", "data": data}, tree_root,
                              overrides=_pristine_overlay(store, p, tree_root),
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
                            f"{applies_phrase(p)}")
    store.save(manifest)
    res = set_enabled(store, patch_id, True,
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
                f"version target changed — applies on {applies_phrase(p)}")
    store.save(manifest)
    return {"ok": True, "pins": pins, "state": p.get("state")}


def set_auto_update(store, patch_id: str, enabled: bool) -> dict:
    """PAT-TABLE: per-patch AUTO UPDATE. On, a validated candidate from the
    source is promoted without a Promote click (check_all owns that), and
    the choice rides the manifest — CLI, boot and every browser see it.
    Turning it ON with a candidate already waiting adopts it right now;
    held safeguards still refuse (fail-safe rule: auto never approves)."""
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
        pr = promote(store, patch_id)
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
                    f"promoted to v{newest} — applies on {applies_phrase(p)}")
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
    res = add_patch(store, patch_id, source, tree_root, scope=scope,
                    build_root=build_root, quiet=True)
    if not res.get("ok") or res.get("obsolete"):
        # failure verdicts and all-already-obsolete pass through as-is:
        # nothing was stored that the user could adopt
        return res
    # add_patch saved its own reload — read the manifest FRESH (store-write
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
    out = promote(store, patch_id, approve=approve)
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
        r = update_patch(store, pid, tree_root, build_root=build_root)
        reports[pid] = r
        all_ok = all_ok and bool(r.get("ok"))
    return {"ok": all_ok, "reports": reports,
            "kill_switch_active": store.patches_disabled()}


def rollback(store, patch_id: str, to_v: int | None = None) -> dict:
    """Point desired_version at a previous stored version; reconcile will
    restore its backup and re-apply those bytes at next restart."""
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
                    f"rolled back to v{to_v} — applies on {applies_phrase(p)}")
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
    manifest = store.load()
    p = store.find(manifest, patch_id)
    if (p is not None and p.get("curated") and not p.get("curated_adopted")
            and not p.get("delisted")):
        res = set_enabled(store, patch_id, False)
        if not res.get("ok"):
            return res
        res["disabled_instead"] = True
        res["reason"] = ("this patch comes from the curated catalog, so it "
                         "was disabled, not removed — a removed catalog "
                         "entry is re-added by the next check; a disabled "
                         "one stays disabled. It drops out with "
                         f"{applies_phrase(p)} and remains listed. Use "
                         "Adopt if you want to own this patch and delete "
                         "it for good")
        return res
    return remove_patch(store, patch_id, tree_root)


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
    if not _patches.scope_touches_dev(_patches.patch_scope(p)):
        return set()
    vers = []
    for v in p.get("versions", []):
        if not (v.get("dev_applied") or {}).get("sha") or not v.get("patch_file"):
            continue
        data = _read_patch_file(store, v)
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


def test_dry_run(store, patch_id: str, tree_root: str,
                 v: int | None = None) -> dict:
    """Re-validate stored desired version against the live keg, no writes.
    Build-scope patches re-validate against the dev-src checkout UNPRUNED
    (their gate tree by contract — the same bytes, sha-consistency rule).
    PAT-TABLE: v overrides the tested version (a pinned surface's copy)."""
    manifest = store.load()
    p = store.find(manifest, patch_id)
    if p is None:
        return {"ok": False, "reason": f"unknown patch id: {patch_id}"}
    desired = store.get_version(p, v) if v else \
        _desired_version_entry(store, p)
    if desired is None:
        return {"ok": False,
                "reason": f"no stored version v{v}" if v
                          else "no desired version stored"}
    data = _read_patch_file(store, desired)
    if data is None:
        return {"ok": False, "reason": "stored patch file missing"}
    if _patches.scope_touches_dev(_patches.patch_scope(p)):
        # GATE-ROOT: 'would it apply on the next build' is asked of the
        # clean build base, not the carrier that already holds it
        with pristine_build_root(fetch=False) as clean:
            return _dry_run_on(store, manifest, p, tree_root, data,
                               dev_root=clean)
    return _dry_run_on(store, manifest, p, tree_root, data)


def _dry_run_on(store, manifest, p, tree_root, data,
                dev_root=_DEV_ROOT_DEFAULT) -> dict:
    root, overrides, skip, kind = _gate_root_selection(
        store, manifest, p, tree_root, dev_root=dev_root)
    if not root:
        return {"ok": False,
                "reason": "dev-src checkout not found — dev patch "
                          "cannot re-gate (omlx-uplift dev bootstrap)"}
    result = validate(data, root, overrides=overrides,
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
    return gate_all_already(result)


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
    ref = None
    if src.get("repo") and src.get("pr"):
        ref = (src["repo"], int(src["pr"]))
    elif src.get("url"):
        ref = parse_pr_ref(src["url"])
    if not ref or src.get("kind") != "github_pr":
        return None
    tls = bool(src.get("insecure_tls"))
    try:
        import subprocess
        api = fetch_bytes(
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
            res = fetch_and_gate({"kind": "upload", "data": diff_bytes}, wt,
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
        _log.warning("merged-into-base probe errored (treated as "
                     "inconclusive): %s", exc, exc_info=True)
        return None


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
    if dev_root is _DEV_ROOT_DEFAULT and any(
            (q.get("source") or {}).get("kind") in ("github_pr", "url")
            and _patches.scope_touches_dev(_patches.patch_scope(q))
            for q in store.load().get("patches", [])):
        with pristine_build_root() as clean:
            if clean and clean != dev_build_root():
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
        root, overrides, skip, kind = _gate_root_selection(
            store, manifest, p, tree_root, dev_root=dev_root)
        if not root:
            scope = _patches.patch_scope(p)
            reports[pid] = {
                "check": "error",
                "reason": ("dev-src checkout not found — cannot re-gate a "
                           "dev patch") if _patches.scope_touches_dev(scope)
                else "no omlx tree found — cannot re-gate a runtime patch"}
            continue
        result = fetch_and_gate(src, root, overrides=overrides,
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
                diff_b0 = _read_patch_file(store, cur_v0) if cur_v0 else None
                merged = _pr_merged_into_base(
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
                reports[pid] = {"check": "delisted",
                                "reason": "the catalog no longer serves this "
                                          "patch (HTTP 404) - disabled; the "
                                          "stored version stays until you "
                                          "remove it"}
                continue
            reports[pid] = {"check": "error", "reason": result.get("reason"),
                            "files": _ui_files(result)}
            continue
        sha = result["content_sha256"]
        newest = max((v.get("v", 0) for v in p["versions"]), default=0)
        latest = store.get_version(p, newest) if newest else None
        head = result.get("source_head_sha")
        drifted = (latest is not None and (
            (latest.get("content_sha256") != sha
             and not _same_route_noise_only(store, latest,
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
                    if dev_root is not _DEV_ROOT_DEFAULT \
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
                        diff_b = (_read_patch_file(store, cur_v)
                                  if cur_v else None)
                        verdict = _pr_merged_into_base(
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
                            _ov = _pristine_overlay(store, p, tree_root)
                            if _ov is None and _has_applied_record(p):
                                upstreamed = False
                            else:
                                keg_res = fetch_and_gate(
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
                                    % (newest_u, applies_phrase(p)))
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
            diff_b1 = _read_patch_file(store, cur_v1) if cur_v1 else None
            if _pr_merged_into_base(src, diff_b1,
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
            keg_res = fetch_and_gate(
                src, tree_root,
                overrides=_pristine_overlay(store, p, tree_root),
                reverse=bool(p.get("reversal")),
                skip_patterns=_patches.skip_patterns(manifest))
            keg_sg = keg_res.get("safeguards")
            if keg_sg is not None:
                result["safeguards"] = {
                    "problems": keg_sg.get("problems", []),
                    "codes": keg_sg.get("codes", []),
                    "advisories": (result.get("safeguards") or {}).get("advisories", []),
                    "truncated": keg_sg.get("truncated", False)}
        version = _store_version(store, p, result)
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
                            f"{applies_phrase(p)}")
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


def get_diff(store, patch_id: str, v: int) -> bytes | None:
    manifest = store.load()
    p = store.find(manifest, patch_id)
    if p is None:
        return None
    ver = store.get_version(p, v)
    if ver is None:
        return None
    return _read_patch_file(store, ver)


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
    live_paths = _live_patch_paths(manifest, store)
    for rec in manifest.get("retired") or []:
        for rv in rec.get("versions", []):
            _unlink_retired(store, rv, live_paths)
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
        diff_b = _read_patch_file(store, ver) if ver else None
        verdict = _pr_merged_into_base(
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
        data = _read_patch_file(store, ver)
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
    excl = {(p.get("id"), p.get("version")) for p in enabled}
    manifest = store.load()
    out: list[dict] = []
    # P3: tombstones of REMOVED build patches (remove_patch) explain branch
    # content too — until a tombstone's sha stops matching the file on disk
    # (a re-added patch under the same id reused the path), the bytes are
    # trustworthy residue, never a hand edit.
    for rec in manifest.get("retired") or []:
        for rv in rec.get("versions", []):
            data = _read_patch_file(store, rv)
            if (data is None or not rv.get("file_sha256")
                    or hashlib.sha256(data).hexdigest() != rv["file_sha256"]):
                continue
            out.append({"id": rec.get("id"), "version": rv.get("v", 0),
                        "diff_bytes": data, "retired": True})
    for p in manifest.get("patches", []):
        ver = _desired_version_entry(store, p)
        if ver is None:
            continue
        key = (p.get("id"), ver.get("v", 0))
        if key not in excl:
            data = _read_patch_file(store, ver)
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
            data = _read_patch_file(store, bv)
            if data is not None:
                out.append({"id": p.get("id"), "version": bkey[1],
                            "diff_bytes": data,
                            "alternate_version": p.get("id"),
                            "wanted_version": key[1]})
    return out


def set_order(store, patch_id: str, order) -> dict:
    """P4 (Apply priority, stress harness 2026-10-31): the apply engines
    (boot mount, build materialize) order patches by (order, id) — with the
    default 100 everywhere the tie-break is the patch id, so an overlapping
    pair silently picked an alphabetical winner the operator could not see
    or steer. This is the store-only verb behind the Manage control; the
    engines already honour the field, nothing else moves. Takes effect at
    the next restart (runtime) / Build (dev) via applies_phrase."""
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
            "note": f"apply order changes from {applies_phrase(p)}"}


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
