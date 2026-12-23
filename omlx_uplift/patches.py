"""Patch manifest + state machine — the declarative desired state (PAT-1).

Storage: ``~/.omlx/uplift/patches.json`` (base dir overridable), written
atomically (tmp + rename) so a broken patch set stays editable by hand while
omlx is down. Diff bodies live under ``patches/``, pristine-original backups
under ``patches/backups/<id>.v<N>/<keg-id>/``.

State machine (PAT-0 design; WARNING badge lights for needs_review/failed):

    disabled  -> pending          (enable + validation gate passed)
    pending   -> applied          (reconcile wrote the files)
    pending   -> needs_review     (strict apply failed on live keg)
    applied   -> update_available (candidate version fetched + gated)
    update_available -> applied   (promote: desired_version swap + reconcile)
    applied   -> disabled         (disable; backup restore at next reconcile)
    applied   -> needs_review     (keg changed and re-validate failed)
    applied   -> obsolete         (dry-run: hunks already present upstream)
    *         -> failed           (post-check broke; auto-reverted)

Transitions never force a patch — a failed patch is MARKED, omlx stays vanilla.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from datetime import datetime, timezone
from .atomicio import write_text_atomic

_log = logging.getLogger("omlx_uplift.patches")

# v2 (DEV-1): per-patch 'scope' field. Absent == "runtime" — the same
# no-migration pattern as skip_path_prefixes, so v1 manifests load and
# behave byte-identically.
MANIFEST_VERSION = 2
KILL_SWITCH_ENV = "OMLX_UPLIFT_NO_PATCHES"

# Patch scopes (DEV-context decision 1). 'runtime' gates against the keg
# site-packages and is applied by the .pth reconcile. 'build' gates against
# a full source checkout (no skip-pruning), is NEVER applied to a keg and
# is materialized as commits on the omlx-dev branch instead. One patch =
# one scope, whole diff; no mixed-scope patches.
# DEV-6 scope model (renamed from runtime/build; legacy values normalize):
#   omlx — apply pruned overlay to the vanilla keg only
#   dev  — materialize on the uplift-dev branch only, never a keg
#   both — full diff (incl. tests/) to uplift-dev AND pruned overlay on the
#          vanilla keg; one stored byte string, pruning is per-target
SCOPE_OMLX = "omlx"
SCOPE_DEV = "dev"
SCOPE_BOTH = "both"
SCOPES = (SCOPE_OMLX, SCOPE_DEV, SCOPE_BOTH)
# legacy aliases (v1/v2 manifests): map old names onto the new canonicals
SCOPE_RUNTIME = SCOPE_OMLX     # was "runtime"
SCOPE_BUILD = SCOPE_DEV        # was "build"
_LEGACY_SCOPE_NAMES = {"runtime": SCOPE_OMLX, "build": SCOPE_DEV}
SENTINEL_FILENAME = "patches.disabled"


def patch_scope(patch: dict) -> str:
    """Effective scope of a manifest entry: absent/unknown == omlx, so v1/v2
    manifests and hand-edits keep their behaviour. Legacy runtime/build
    normalize to omlx/dev (DEV-6 rename)."""
    val = patch.get("scope")
    val = _LEGACY_SCOPE_NAMES.get(val, val)
    return val if val in SCOPES else SCOPE_OMLX


def scope_touches_keg(scope: str) -> bool:
    """Does this scope apply (pruned) to an omlx keg?"""
    return scope in (SCOPE_OMLX, SCOPE_BOTH)


def scope_touches_dev(scope: str) -> bool:
    """Does this scope materialize on the uplift-dev branch?"""
    return scope in (SCOPE_DEV, SCOPE_BOTH)


# --- PAT-TABLE: per-surface version targets --------------------------------
# The patches table shows ONE row per patch with a VANILLA and a DEV checkbox
# (scope + enabled in one act) and a Manage dialog that picks which stored
# version each surface tracks:
#   pins[target] = None  -> follow desired_version (latest, auto-promoted
#                           when the patch opted into auto update)
#   pins[target] = vN    -> frozen at vN; an auto-promote moves desired but
#                           can NEVER move a pinned surface (the pin IS the
#                           remembered user choice)
# Stored sparsely (all-None deletes the key) so pre-PAT-TABLE manifests keep
# their exact historical shape.
TARGET_SURFACES = ("runtime", "build")


def patch_pins(patch: dict) -> dict:
    """Normalized {'runtime': v|None, 'build': v|None} from a manifest entry."""
    pins = patch.get("pins") or {}
    out = {}
    for t in TARGET_SURFACES:
        v = pins.get(t)
        out[t] = v if isinstance(v, int) and not isinstance(v, bool) and v > 0 \
            else None
    return out


def newest_version(patch: dict) -> int:
    return max((v.get("v", 0) for v in patch.get("versions") or []), default=0)


def desired_or_latest(patch: dict) -> int:
    """For enable/approval and conflict checks only; never override a target pin."""
    return patch.get("desired_version") or newest_version(patch)


def version_target(patch: dict, target: str):
    """The stored version THIS surface must carry: its pin when pinned,
    else desired_version. Every apply/materialize path resolves its version
    through here so the two surfaces can sit on different copies."""
    pin = patch_pins(patch).get(target)
    return pin or patch.get("desired_version")


# --- per-keg apply records (RUNTIME-MOUNT doctrine, 2026-10-18) -----------
# An omlx-scope (runtime) overlay now mounts into EVERY keg it lands in —
# vanilla and omlx-dev alike — so one patch version can be live on two
# trees at the same time. version["kegs"][keg_id] is the per-tree truth;
# the legacy single-slot version["applied"]/["backup_dir"] stay mirrored
# from the most recent apply so pre-multi-keg code and stores keep working.
def keg_record(version: dict, keg: str | None) -> dict | None:
    """Apply record for ONE tree. Falls back to the legacy stamp when it
    points at this keg and no map entry exists yet (pre-migration stores)."""
    if not keg or not version:
        return None
    rec = (version.get("kegs") or {}).get(keg)
    if rec is not None:
        return rec
    applied = version.get("applied") or {}
    if applied.get("keg_id") == keg:
        return {"status": "applied", "at": applied.get("at"),
                "files": applied.get("files") or [],
                "backup_dir": version.get("backup_dir")}
    return None


def set_keg_record(version: dict, keg: str, *, at: str, files: list,
                   backup_dir: str | None = None,
                   tree_root: str | None = None,
                   status: str = "applied") -> None:
    recs = dict(version.get("kegs") or {})
    recs[keg] = {"status": status, "at": at, "files": files or [],
                 "backup_dir": backup_dir, "tree_root": tree_root}
    version["kegs"] = recs
    if status == "applied":
        # legacy mirror (last tree to apply wins) for older readers
        version["applied"] = {"keg_id": keg, "at": at, "files": files or []}
        if backup_dir is not None:
            version["backup_dir"] = backup_dir


def clear_keg_record(version: dict, keg: str) -> None:
    recs = version.get("kegs") or {}
    recs.pop(keg, None)
    if (version.get("applied") or {}).get("keg_id") == keg:
        version.pop("applied", None)
        version.pop("backup_dir", None)


def keg_applied_elsewhere(version: dict, except_keg: str | None = None) -> bool:
    """True when some tree holds this version applied (map or legacy stamp)."""
    for k, rec in (version.get("kegs") or {}).items():
        if k != except_keg and (rec or {}).get("status") == "applied":
            return True
    applied = version.get("applied") or {}
    return (bool(applied.get("keg_id")) and applied.get("keg_id") != except_keg
            and not (version.get("kegs") or {}))


def detect_patch_target(omlx_root: str | None = None) -> str:
    """Which product this process is patching: 'omlx' (vanilla keg) or
    'dev' (running from the omlx-dev keg). Brew layout puts the keg name in
    the path (Cellar/omlx-dev/...); a dev keg's source ALREADY carries its
    patches, so omlx-scope overlays must not mount there (DEV-6 decision 2)."""
    root = omlx_root or _omlx_root()
    if root and "omlx-dev" in os.path.normpath(root):
        return "dev"
    return "omlx"

STATES = (
    "applied", "pending", "update_available", "needs_review",
    "obsolete", "disabled", "failed",
)
WARNING_STATES = frozenset({"needs_review", "failed"})

# allowed (from -> to) transitions; enforced by set_state()
TRANSITIONS: dict[str, frozenset[str]] = {
    "pending": frozenset({"applied", "needs_review", "disabled", "obsolete",
                          "failed", "update_available"}),
    "applied": frozenset({"update_available", "disabled", "needs_review",
                          "obsolete", "failed", "pending"}),
    "needs_review": frozenset({"pending", "applied", "disabled", "obsolete",
                               # a patch that LOST a boot conflict must still
                               # be able to show that its source fixed itself
                               # (stress harness 2026-10-31: without this edge
                               # the drift check stored v2, the state update
                               # was refused, and the Manage candidate row —
                               # gated on update_available — never appeared)
                               "update_available"}),
    "update_available": frozenset({"applied", "pending", "disabled",
                                   "needs_review", "obsolete"}),
    # 'applied' back: a false-obsolete verdict (clean-base re-gate proves
    # upstream does NOT carry it) must be reversible without faking an
    # intermediate pending state (self-heal class, 2026-10-20).
    "obsolete": frozenset({"pending", "disabled", "applied",
                           "update_available"}),
    "failed": frozenset({"pending", "needs_review", "disabled",
                         "update_available"}),
    # disabled stays informational-visible: a drift check re-fetches the
    # source even while disabled (user disabled a broken patch; an upstream
    # fix must surface), so update_available/obsolete must be reachable.
    "disabled": frozenset({"pending", "applied", "update_available",
                           "obsolete"}),
}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# --------------------------------------------------------------------------
# Paths
# --------------------------------------------------------------------------

def default_base_dir() -> str:
    """THE one uplift data dir: ~/.omlx/uplift (override: UPLIFT_HOME).

    PATHS-1: policy lives in paths.uplift_store_dir (family B).
    Deliberately independent of OMLX_BASE_PATH: that env points the
    omlx-dev service at ~/.omlx-dev, and deriving the patch store from it
    split ONE patch set into two manifests (CLI+vanilla vs the dev
    dashboard) — patches visibly vanished/reappeared between the two.
    Every process shares this dir; per-target state keys the entries.
    """
    from . import paths as _paths

    return str(_paths.uplift_store_dir())


LEGACY_BASE_CANDIDATES = ("~/.omlx-dev",)


def merge_legacy_stores(base_dir: str | None = None) -> list[str]:
    """One-time merge of pre-DEV-6 split stores into the canonical dir.

    Any <legacy base>/uplift/patches.json whose entries are absent from
    the canonical manifest is merged (entry + its .diff files + backups),
    then renamed to patches.json.migrated-<ts> so it never re-merges.
    A canonical entry is NEVER overwritten — on an id clash the legacy
    entry is left in the renamed file for manual rescue. Returns merged
    patch ids."""
    import shutil
    import time

    canonical_dir = base_dir or default_base_dir()
    canonical_file = os.path.join(canonical_dir, "patches.json")
    merged: list[str] = []
    env_base = os.environ.get("OMLX_BASE_PATH")
    legacy_bases = [env_base] if env_base else []
    legacy_bases += [b for b in LEGACY_BASE_CANDIDATES]
    try:
        with open(canonical_file, encoding="utf-8") as fh:
            canonical = json.load(fh)
    except (OSError, ValueError):
        canonical = {}
    have = {p.get("id") for p in canonical.get("patches", []) or []}
    stamp = time.strftime("%Y%m%d-%H%M%S")
    for base in legacy_bases:
        legacy_dir = os.path.join(os.path.expanduser(base), "uplift")
        legacy_file = os.path.join(legacy_dir, "patches.json")
        if os.path.abspath(legacy_dir) == os.path.abspath(canonical_dir):
            continue
        try:
            with open(legacy_file, encoding="utf-8") as fh:
                legacy = json.load(fh)
        except (OSError, ValueError):
            continue
        entries = [p for p in (legacy.get("patches") or [])
                   if p.get("id") not in have]
        moved = []
        for p in entries:
            pid = p["id"]
            for v in p.get("versions", []) or []:
                diff = os.path.join(legacy_dir, "patches",
                                    f"{pid}.v{v.get('v')}.diff")
                if os.path.exists(diff):
                    os.makedirs(os.path.join(canonical_dir, "patches"),
                                exist_ok=True)
                    shutil.copy2(diff, os.path.join(
                        canonical_dir, "patches", os.path.basename(diff)))
            moved.append(pid)
            have.add(pid)
        if moved:
            canonical.setdefault("patches", []).extend(
                p for p in (legacy.get("patches") or [])
                if p.get("id") in moved)
            merged.extend(moved)
        # rename unconditionally when a file existed: even clash-leftovers
        # stop being a second live store (they stay readable in the file)
        try:
            os.replace(legacy_file, f"{legacy_file}.migrated-{stamp}")
        except OSError:
            pass
    if merged:
        os.makedirs(canonical_dir, exist_ok=True)
        canonical.setdefault("version", MANIFEST_VERSION)
        canonical.setdefault("config", {"auto_update_check": False})
        tmp = canonical_file + ".merge.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(canonical, fh, indent=2)
            fh.write("\n")
        os.replace(tmp, canonical_file)
    return merged


class PatchStore:
    """Manifest + file layout for one uplift data dir. Pure filesystem,
    stdlib only — safe to use from the .pth startup path and the router."""

    def __init__(self, base_dir: str | None = None):
        self.base_dir = base_dir or default_base_dir()

    # -- layout -------------------------------------------------------------
    @property
    def manifest_path(self) -> str:
        return os.path.join(self.base_dir, "patches.json")

    @property
    def patches_dir(self) -> str:
        return os.path.join(self.base_dir, "patches")

    @property
    def backups_dir(self) -> str:
        return os.path.join(self.patches_dir, "backups")

    @property
    def lock_path(self) -> str:
        return os.path.join(self.base_dir, "patches.lock")

    @property
    def sentinel_path(self) -> str:
        return os.path.join(self.base_dir, SENTINEL_FILENAME)

    def patch_file(self, patch_id: str, version: int) -> str:
        return os.path.join(self.patches_dir, f"{patch_id}.v{version}.diff")

    def backup_dir(self, patch_id: str, version: int, keg_id: str) -> str:
        return os.path.join(self.backups_dir, f"{patch_id}.v{version}", keg_id)

    # -- kill switches --------------------------------------------------------
    def patches_disabled(self) -> bool:
        """True when a kill switch is active: env OMLX_UPLIFT_NO_PATCHES=1 or
        the sentinel file. Callers must then verify-only, never write."""
        if os.environ.get(KILL_SWITCH_ENV, "").strip() not in ("", "0"):
            return True
        return os.path.exists(self.sentinel_path)

    # -- manifest I/O ---------------------------------------------------------
    _legacy_merged = False

    def load(self) -> dict:
        """Load the manifest; a missing/corrupt file yields a valid empty one
        (never raises — the .pth path and the UI both call this)."""
        if not PatchStore._legacy_merged:
            PatchStore._legacy_merged = True
            try:
                merge_legacy_stores(self.base_dir)
            except OSError:
                pass
        try:
            with open(self.manifest_path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if not isinstance(data, dict):
                raise ValueError("manifest root is not an object")
            data.setdefault("version", MANIFEST_VERSION)
            data.setdefault("config", {"auto_update_check": False})
            if not isinstance(data.get("patches"), list):
                data["patches"] = []
            return data
        except FileNotFoundError:
            return empty_manifest()
        except (OSError, ValueError):
            m = empty_manifest()
            m["load_error"] = "manifest unreadable or corrupt"
            return m

    def save(self, manifest: dict) -> None:
        """Atomic write: temp file in the same dir + rename, fsync first."""
        manifest.setdefault("version", MANIFEST_VERSION)
        write_text_atomic(self.manifest_path,
                          json.dumps(manifest, indent=2, sort_keys=False) + "\n",
                          fsync=True)

    # -- patch access -----------------------------------------------------------
    def find(self, manifest: dict, patch_id: str) -> dict | None:
        for p in manifest.get("patches", []):
            if p.get("id") == patch_id:
                return p
        return None

    def get_version(self, patch: dict, v: int) -> dict | None:
        for ver in patch.get("versions", []):
            if ver.get("v") == v:
                return ver
        return None

    def next_version(self, patch: dict) -> int:
        vs = [ver.get("v", 0) for ver in patch.get("versions", [])]
        return (max(vs) + 1) if vs else 1

    def set_state(self, patch: dict, new_state: str, detail: str = "") -> bool:
        """State machine gate. Returns False (and does not change) on an
        illegal transition; legal transitions stamp state_detail.

        STATE-GATE-1: most callers ignore the return, so a rejected
        transition used to be a silent no-op while the HTTP/CLI response
        still reported the new state — UI and manifest permanently
        disagreed. Rejection is now loud at the single choke point; the
        return contract is unchanged."""
        cur = patch.get("state", "pending")
        if new_state not in STATES:
            _log.warning("set_state %s: unknown state %r (kept %r)",
                         patch.get("id"), new_state, cur)
            return False
        if cur == new_state:
            patch["state_detail"] = detail
            return True
        if new_state not in TRANSITIONS.get(cur, frozenset()):
            _log.warning("set_state %s: illegal transition %r -> %r "
                         "(ignored; state unchanged)",
                         patch.get("id"), cur, new_state)
            return False
        patch["state"] = new_state
        patch["state_detail"] = detail
        patch["state_changed_at"] = now_iso()
        return True

    def set_state_if(self, patch: dict, new_state: str, detail: str = "") -> None:
        """Forced transition used by the reconcile engine only: the startup
        sync is the authoritative writer (e.g. needs_review -> applied after
        a keg upgrade fixes the conflict) and may bypass the UI gate."""
        patch["state"] = new_state
        patch["state_detail"] = detail
        patch["state_changed_at"] = now_iso()

    def warning_active(self, manifest: dict) -> bool:
        return any(p.get("state") in WARNING_STATES
                   for p in manifest.get("patches", []))


def empty_manifest() -> dict:
    return {
        "version": MANIFEST_VERSION,
        "config": {"auto_update_check": False},
        "patches": [],
    }


# Whole-repo PRs touch files a site-packages install never has (tests, CI,
# docs, the Swift app, kernel C++ sources). A diff whose gate must apply
# EVERY hunk therefore fails on noise. These patterns prune those sections
# from the diff before gate/store/apply. 'dir/' = prefix match; anything
# else is fnmatch against the path. Manifest config key
# 'skip_path_prefixes' overrides this list (set [] to disable pruning).
DEFAULT_SKIP_PATTERNS = (
    "tests/",
    "test/",
    "docs/",
    "apps/",
    "benchmarks/",
    "scripts/",
    "examples/",
    ".github/",
    ".gitignore",
    ".gitattributes",
    "omlx/custom_kernels/*/csrc/",
)


def skip_patterns(manifest: dict) -> list[str]:
    """Effective skip patterns for this manifest: config override when the
    key is present (may be [] to disable pruning), defaults otherwise —
    so existing manifests get the behaviour without a migration."""
    cfg = manifest.get("config") or {}
    val = cfg.get("skip_path_prefixes")
    if isinstance(val, list):
        return [str(p) for p in val if isinstance(p, str) and p.strip()]
    return list(DEFAULT_SKIP_PATTERNS)


# --------------------------------------------------------------------------
# Keg identity
# --------------------------------------------------------------------------

def keg_id(omlx_root: str | None = None) -> str | None:
    """Identity of the target tree. A `brew upgrade` builds a fresh keg ->
    new id -> every applied patch must re-validate (PAT-0 groundwork).

    Identity sources, strongest first (KEGID-1, 2026-10-04):
    1. The wheel's dist-info RECORD, sibling of the package dir
       (`site-packages/omlx-<ver>.dist-info/RECORD`). It is a
       content-addressed manifest written at install time, untouched by
       uplift's own edits to the tree — exactly "which build is this".
       A HEAD rebuild whose _version.py string did not change still
       moves RECORD, which the version file alone could never catch.
    2. The installed version file. Real wheels ship `omlx/_version.py`;
       the old code read only `omlx/version.py` — a file that has NEVER
       existed in the installed layout — so every production keg hashed
       the `unversioned` fallback: one constant id across all keg
       revisions. Pre-upgrade first-touch backups then survived
       reinstall keyed to that constant and a later patch removal
       restored stale pre-upgrade bytes into the newer keg, mixing
       files from five upstream commits (model loading broke entirely
       from 2026-10-01 until the tree was reinstalled). Tests wrote the
       fake `version.py`, so the guarantee only ever held in tests.
    3. `unversioned` last resort only when neither exists (dev trees
       without a wheel); it can no longer silently mask a real install.

    Never imports omlx (safe at .pth time). Returns None when unresolvable.
    """
    root = omlx_root or _omlx_root()
    if not root:
        return None
    parent_name = os.path.basename(os.path.dirname(root)) or "tree"
    digest = hashlib.sha256()
    changed = False
    import glob as _glob

    for rec in sorted(_glob.glob(os.path.join(
            os.path.dirname(root), "omlx-*.dist-info", "RECORD"))):
        try:
            with open(rec, "rb") as fh:
                digest.update(fh.read())
            changed = True
            break
        except OSError:
            continue
    if not changed:
        for name in ("_version.py", "version.py"):
            ver = os.path.join(root, name)
            try:
                with open(ver, "rb") as fh:
                    digest.update(fh.read())
                changed = True
                break
            except OSError:
                continue
    if not changed:
        digest.update(b"unversioned")
    return f"{parent_name}:{digest.hexdigest()[:16]}"


def is_source_checkout(omlx_root: str | None) -> bool:
    """True when ``omlx_root`` is the omlx package of a git source checkout.

    An installed omlx lives in a site-packages dir, which never holds a
    ``.git`` entry. A checkout (or a git worktree, where ``.git`` is a file)
    does. ``_omlx_root()`` resolves through ``find_spec``, so any interpreter
    started inside a checkout finds the CHECKOUT first; boot-time writers
    must not treat that as an install (measured: the boot sync wrote every
    omlx/both-scope patch into PR worktrees during their test runs).
    """
    if not omlx_root:
        return False
    parent = os.path.dirname(os.path.realpath(omlx_root))
    return os.path.lexists(os.path.join(parent, ".git"))


def _omlx_root() -> str | None:
    """Locate the installed omlx package dir without importing it."""
    import importlib.util

    try:
        spec = importlib.util.find_spec("omlx")
    except (ImportError, ValueError):
        spec = None
    if spec is not None and spec.submodule_search_locations:
        try:
            return os.path.realpath(list(spec.submodule_search_locations)[0])
        except OSError:
            return None
    # The uplift CLI runs in its OWN venv (tap install) where omlx is not
    # importable — probe the standard Homebrew keg layout as a fallback so
    # `omlx-uplift patch` still reaches the live tree for recovery.
    import glob

    from . import paths as _paths

    prefixes = _paths.brew_prefix_candidates()
    layouts = (("opt", "omlx", "libexec", "lib", "python3.*",
                "site-packages", "omlx"),      # brew formula with libexec venv
               ("opt", "omlx", "lib", "python3.*",
                "site-packages", "omlx"),      # plain site-packages formula
               # DEC-1 (vanilla decoupling): a dev-only machine has no
               # vanilla keg — the live tree is the omlx-dev keg (identical
               # layout, it builds from jundot's install logic). Vanilla
               # stays first so both-keg machines resolve exactly as before.
               ("opt", "omlx-dev", "libexec", "lib", "python3.*",
                "site-packages", "omlx"),
               ("opt", "omlx-dev", "lib", "python3.*",
                "site-packages", "omlx"))
    for pref in prefixes:
        for layout in layouts:
            hits = sorted(glob.glob(os.path.join(pref, *layout)))
            hits = [h for h in hits
                    if os.path.isfile(os.path.join(h, "__init__.py"))]
            if hits:
                return os.path.realpath(hits[-1])
    return None


# --------------------------------------------------------------------------
# Version retention (PAT-5 out-of-scope rule: keep newest 100, applied always)
# --------------------------------------------------------------------------

MAX_VERSIONS_PER_PATCH = 100


def prune_versions(manifest: dict, store: PatchStore) -> list[str]:
    """Drop each patch's versions beyond the newest MAX_VERSIONS_PER_PATCH,
    never the applied/desired one. Returns removed patch_file paths (already
    unlinked). Called ONCE when uplift starts work, not on every write."""
    removed: list[str] = []
    for patch in manifest.get("patches", []):
        versions = sorted(patch.get("versions", []),
                          key=lambda v: v.get("v", 0), reverse=True)
        keep_ids = {patch.get("desired_version")}
        keep_ids.update(
            v.get("v") for v in versions
            if (v.get("applied") or {}).get("keg_id") or (v.get("kegs") or {})
        )
        kept = versions[:MAX_VERSIONS_PER_PATCH]
        kept_ids = {v.get("v") for v in kept} | {i for i in keep_ids if i is not None}
        kept_set = {v.get("v"): v for v in versions if v.get("v") in kept_ids}
        for v in versions:
            if v.get("v") not in kept_set:
                pf = v.get("patch_file")
                if pf:
                    path = os.path.join(store.base_dir, pf)
                    try:
                        os.remove(path)
                        removed.append(path)
                    except OSError:
                        pass
                bd = v.get("backup_dir")
                if bd:
                    import shutil

                    path = os.path.join(store.base_dir, bd)
                    # the version is applied on NO tree: sweep every keg's
                    # backup leaf under backups/<id>.v<N>/
                    shutil.rmtree(os.path.dirname(path), ignore_errors=True)
        patch["versions"] = sorted(kept_set.values(), key=lambda v: v.get("v", 0))
    return removed


def read_stored_diff(store, version: dict) -> bytes | None:
    """Read a manifest diff. An absolute path replaces the base in os.path.join."""
    path = os.path.join(store.base_dir, version.get("patch_file") or "")
    try:
        with open(path, "rb") as fh:
            return fh.read()
    except OSError:
        return None


def rel(path: str, base_dir: str) -> str:
    """Store manifest paths relative to base dir when possible."""
    try:
        r = os.path.relpath(path, base_dir)
        return r if not r.startswith("..") else path
    except ValueError:
        return path
