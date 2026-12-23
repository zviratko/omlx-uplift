"""PATCH-UI-3 (user 2026-12-17): conflict pre-check before a patch is
switched on.

Why: two enabled patches that change the same lines only showed their
collision at the next server restart (runtime overlay) or the next omlx-dev
Build - by then the dashboard had already told the user the click worked.
This check runs at the click, before anything is written, and names the
partner and the file.

How: pairwise, on the files both patches touch. For every enabled peer on
the same surface (runtime = the installed server, build = the omlx-dev
sources), the two diffs are applied in memory, in the engines' apply order
(order, id), to the pristine content of each shared file. When the first
applies and the second then does not, that file is a conflict. A pair whose
first patch does not apply on its own is not reported here: that is drift
of one patch, which its own gate already reports.

Read-only: no file is written, the manifest is not saved. Reversal patches
are skipped (their un-apply direction has its own gate)."""

from __future__ import annotations

import contextlib
import logging
import os

from . import diffapply
from . import patches as _patches

log = logging.getLogger("omlx_uplift.patch_conflicts")

RUNTIME = "runtime"
BUILD = "build"


def conflict_hint(paths, peers, *, build=False, reverse=False) -> str:
    """Name up to two colliding peers with up to two shared paths each.

    Callers select the witnesses: earlier build inputs or actual keg mounts.
    Each peer supplies a display label and one or more sets of changed files.
    """
    hits = []
    for label, changes in peers:
        for changed in changes:
            shared = sorted(paths & changed)
            if shared:
                hits.append(f"{label} ({', '.join(shared[:2])})")
                break
        if len(hits) == 2:
            break
    if not hits:
        return ""
    who = ", ".join(hits)
    if build:
        return (f" — collides with {who}, applied earlier in this build; "
                "keep only one enabled or give this patch a lower Apply "
                "priority in Manage")
    verb = "reversed" if reverse else "applied"
    return (f" — collides with enabled patch {who}, which {verb} there "
            "first; keep only one enabled or set a lower Apply priority "
            "in Manage")


def _version_entry(store, patch) -> dict | None:
    v = _patches.desired_or_latest(patch)
    return store.get_version(patch, v) if v else None


def _parsed(store, patch) -> dict | None:
    from . import patchsource as _ps
    ver = _version_entry(store, patch)
    if not ver:
        return None
    data = _ps._read_patch_file(store, ver)
    if not data:
        return None
    parsed = diffapply.parse_diff(data)
    if not parsed.get("ok"):
        return None
    return {fp["path"]: fp for fp in parsed["files"]
            if fp.get("action") in ("modify", "create", "delete")}


def _on_surface(patch, surface: str, on_dev_tree: bool) -> bool:
    scope = _patches.patch_scope(patch)
    if surface == BUILD:
        return _patches.scope_touches_dev(scope)
    if not _patches.scope_touches_keg(scope):
        return False
    # RUNTIME-MOUNT: a dev-keg tree mounts omlx-scope overlays only; 'both'
    # rides the build there
    return not (on_dev_tree and scope == _patches.SCOPE_BOTH)


def newly_used_surfaces(patch: dict, runtime: bool, dev: bool) -> set:
    """The surfaces this request starts using: every selected surface when
    the patch is off, else only the ones its current scope lacks."""
    want = set()
    if runtime:
        want.add(RUNTIME)
    if dev:
        want.add(BUILD)
    if not patch.get("enabled"):
        return want
    cur = _patches.patch_scope(patch)
    have = set()
    if _patches.scope_touches_keg(cur):
        have.add(RUNTIME)
    if _patches.scope_touches_dev(cur):
        have.add(BUILD)
    return want - have


def scope_surfaces(patch: dict) -> set:
    cur = _patches.patch_scope(patch)
    out = set()
    if _patches.scope_touches_keg(cur):
        out.add(RUNTIME)
    if _patches.scope_touches_dev(cur):
        out.add(BUILD)
    return out


def _pair_conflicts(first_fp: dict, second_fp: dict, base: bytes | None) -> bool:
    r1 = diffapply._apply_file(base, first_fp)
    if not r1.get("ok"):
        return False          # drift of the first patch alone, not a pair
    mid = r1["new_bytes"] if "new_bytes" in r1 else base
    if r1.get("delete_file"):
        mid = None
    r2 = diffapply._apply_file(mid, second_fp)
    return not r2.get("ok")


def find_conflicts(store, patch_id: str, surfaces, tree_root: str,
                   *, build_root_cm=None) -> list[dict]:
    """[{with, path, surface, first}] for patch_id against the enabled
    peers on `surfaces` ({'runtime', 'build'}). Never raises: an
    unreadable piece is skipped and logged (the restart/Build still
    reports a real collision)."""
    from . import patchsource as _ps
    surfaces = set(surfaces or ())
    if not surfaces:
        return []
    try:
        manifest = store.load()
        patch = store.find(manifest, patch_id)
        if patch is None or patch.get("reversal"):
            return []
        mine = _parsed(store, patch)
        if not mine:
            return []
        on_dev_tree = bool(tree_root) and _patches.detect_patch_target(
            os.path.join(tree_root, "omlx")) == "dev"
        out: list[dict] = []
        key_me = (patch.get("order", 100), patch.get("id", ""))
        for surface in sorted(surfaces):
            if surface == RUNTIME and on_dev_tree \
                    and _patches.patch_scope(patch) == _patches.SCOPE_BOTH:
                continue
            pairs = []
            for q in manifest.get("patches", []):
                if q is patch or not q.get("enabled") or q.get("reversal"):
                    continue
                if not _on_surface(q, surface, on_dev_tree):
                    continue
                theirs = _parsed(store, q)
                if not theirs:
                    continue
                shared = sorted(set(mine) & set(theirs))
                if shared:
                    pairs.append((q, theirs, shared))
            if not pairs:
                continue
            if surface == RUNTIME:
                out += _check_runtime(store, patch, mine, pairs, tree_root, key_me)
            else:
                cm = build_root_cm or (lambda: _ps.pristine_build_root(fetch=False))
                with cm() as root:
                    if not root:
                        continue
                    out += _check_tree(root, patch, mine, pairs, key_me, BUILD, {})
        return out
    except Exception as exc:                  # noqa: BLE001 - advisory check
        log.warning("%s: conflict pre-check skipped (%s)", patch_id, exc)
        return []


def _check_runtime(store, patch, mine, pairs, tree_root, key_me):
    from . import patchsource as _ps
    overlay: dict = {}
    # pristine bytes for files a patch already holds on the live keg (the
    # backups are byte-exact pre-apply state); the candidate first, then
    # each peer for its own files
    for p in [patch] + [q for q, _t, _s in pairs]:
        ov = _ps._pristine_overlay(store, p, tree_root) or {}
        for k, v in ov.items():
            overlay.setdefault(k, v)
    if not tree_root:
        return []
    return _check_tree(tree_root, patch, mine, pairs, key_me, RUNTIME, overlay)


def _check_tree(root, patch, mine, pairs, key_me, surface, overlay):
    out = []
    for q, theirs, shared in pairs:
        key_q = (q.get("order", 100), q.get("id", ""))
        for path in shared:
            if path in overlay:
                base = overlay[path]
            else:
                target, _why = diffapply.safe_join(root, path)
                if target is None:
                    continue
                try:
                    with open(target, "rb") as fh:
                        base = fh.read()
                except FileNotFoundError:
                    base = None
                except OSError:
                    continue
            if key_me <= key_q:
                first, second, first_id = mine[path], theirs[path], patch.get("id")
            else:
                first, second, first_id = theirs[path], mine[path], q.get("id")
            if _pair_conflicts(first, second, base):
                out.append({"with": q.get("id"), "path": path,
                            "surface": surface, "first": first_id})
    return out


def describe(patch_id: str, conflicts: list[dict]) -> str:
    """One plain sentence per partner for toasts, dialogs and the CLI."""
    by: dict = {}
    for c in conflicts:
        by.setdefault(c["with"], []).append(c)
    parts = []
    for other, cs in by.items():
        files = ", ".join(sorted({os.path.basename(c["path"]) for c in cs}))
        where = " and ".join(sorted({"the server" if c["surface"] == RUNTIME
                                     else "the omlx-dev build" for c in cs}))
        loser = other if cs[0]["first"] == patch_id else patch_id
        parts.append(f"'{patch_id}' and '{other}' change the same lines in "
                     f"{files} ({where}); '{loser}' would fail to apply")
    return "; ".join(parts)


@contextlib.contextmanager
def fixed_root(root):
    """Test seam: a build-root context that yields a given directory."""
    yield root
