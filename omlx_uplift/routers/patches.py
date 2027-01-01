"""Patches API (SPLIT-1): the PATCHES card endpoints. patchsource /
curated / patches stay lazily imported inside handlers — deliberate:
boot cost AND the monkeypatch seams tests rely on."""

from __future__ import annotations

import asyncio
import os
import threading
from typing import Optional

from fastapi import Depends, HTTPException
from starlette.responses import Response
from pydantic import BaseModel

from .base import api_router, require_admin


def patch_store():
    """Indirection for tests: returns the active PatchStore."""
    from .. import patches as _patches

    return _patches.PatchStore()


def _patch_tree_root() -> str:
    from .. import patches as _patches

    root = _patches._omlx_root()
    if not root:
        raise HTTPException(status_code=503,
                            detail="omlx package tree not found")
    return os.path.dirname(root)  # safe_join roots at the site-packages level


# One manifest writer at a time in this process. Every mutating route below
# loads patches.json, changes it and saves it; two clicks (or two tabs)
# landing together used to interleave and the later save dropped the
# earlier change. The routes run in worker threads, so waiting here never
# blocks the event loop. Cross-process writers (CLI) are not covered.
_WRITE_LOCK = threading.RLock()


def _serial(fn, *args, **kwargs):
    with _WRITE_LOCK:
        return fn(*args, **kwargs)


@api_router.get("/patches")
async def patches_view(is_admin: bool = Depends(require_admin)):
    from .. import patchsource, patches as _patches

    def _sync():
        store = patch_store()
        keg = _patches.keg_id()
        return patchsource.view(store, _patch_tree_root(), keg)

    return await asyncio.to_thread(_sync)


@api_router.get("/doctor")
async def doctor_view(is_admin: bool = Depends(require_admin)):
    """KEGID-3: tree-drift verdict for the PATCHES card. ALWAYS a live
    census (~0.2 s of pure hashing) in a worker thread (PERF-1: never on
    the event loop) — the boot cache would answer 'clean' for tampering
    that happened after boot, and a chip that can lie is worse than no
    chip. Called once per patches-page open. Strictly read-only: repair
    stays `brew reinstall omlx`."""
    from .. import treedoctor

    rep = await asyncio.to_thread(treedoctor.run, patch_store(),
                                  _patch_tree_root())
    rep["source"] = "probe"
    return rep


class PatchAddRequest(BaseModel):
    id: str
    kind: str                      # github_pr | url | upload
    repo: Optional[str] = None
    pr: Optional[int] = None
    url: Optional[str] = None
    data: Optional[str] = None     # upload: the diff text
    insecure_tls: bool = False
    order: int = 100
    reversal: bool = False         # undo a merged change (apply in reverse)
    scope: Optional[str] = None    # DEV-1: runtime | build (None = auto-classify)


@api_router.post("/patches/add")
async def patches_add(req: PatchAddRequest, is_admin: bool = Depends(require_admin)):
    from .. import patchsource

    source = {"kind": req.kind, "repo": req.repo, "pr": req.pr,
              "url": req.url, "insecure_tls": req.insecure_tls}
    if req.kind == "upload":
        if req.data is None:
            raise HTTPException(status_code=400, detail="upload needs 'data'")
        source["data"] = req.data.encode("utf-8")
    def _add():
        # GATE-ROOT: dev/both gate against the clean build base, not the
        # uplift-dev carrier that holds every build patch as a commit
        with patchsource.pristine_build_root() as build_root:
            return patchsource.add_patch(
                patch_store(), req.id, source, _patch_tree_root(),
                order=req.order, reversal=req.reversal, scope=req.scope,
                build_root=build_root)
    res = await asyncio.to_thread(_serial, _add)
    if not res.get("ok") and res.get("stage") in ("fetch", "source"):
        raise HTTPException(status_code=422, detail=res.get("reason"))
    return res


@api_router.post("/patches/check")
async def patches_check(is_admin: bool = Depends(require_admin)):
    from .. import patchsource

    return await asyncio.to_thread(_serial, patchsource.check_all, patch_store(),
                                   _patch_tree_root())


@api_router.get("/patches/curated")
async def patches_curated(is_admin: bool = Depends(require_admin)):
    """Remote catalog preview: tiers + per-entry manifest descriptions,
    marked against what the local store already holds. Read-only."""
    from .. import curated

    res = await asyncio.to_thread(curated.list_remote)
    store = patch_store()
    manifest = store.load()
    for tier in res["tiers"].values():
        for e in tier:
            # installed is a SOURCE question, not an id question: the
            # user's own patch that links the same PR counts as installed
            p = curated.find_by_source(manifest, e.get("source")) \
                or store.find(manifest, e["id"])
            e["installed"] = p is not None
            if p is not None:
                e["under_id"] = p["id"]
                e["enabled"] = bool(p.get("enabled"))
                e["adopted"] = bool(p.get("curated_adopted"))
    return res


@api_router.post("/patches/curated/sync")
async def patches_curated_sync(is_admin: bool = Depends(require_admin)):
    from .. import curated, patchsource

    def _sync():
        with patchsource.pristine_build_root() as build_root:
            return curated.sync(patch_store(), _patch_tree_root(),
                                build_root=build_root)
    return await asyncio.to_thread(_serial, _sync)


class PatchIdRequest(BaseModel):
    id: str


@api_router.post("/patches/curated/adopt")
async def patches_curated_adopt(req: PatchIdRequest,
                                is_admin: bool = Depends(require_admin)):
    """Adopt a catalog patch as local — unbundle it without deleting.
    The patch keeps id/state/files; future syncs ignore it."""
    from .. import curated

    res = await asyncio.to_thread(_serial, curated.adopt, patch_store(), req.id)
    if not res.get("ok"):
        raise HTTPException(status_code=404, detail=res.get("reason"))
    return res


@api_router.post("/patches/curated/use")
async def patches_curated_use(req: PatchIdRequest,
                              is_admin: bool = Depends(require_admin)):
    """Replace the user's own patch with the catalog patch of that name."""
    from .. import curated, patchsource

    def sync():
        with patchsource.pristine_build_root() as build_root:
            return curated.use_catalog(patch_store(), req.id,
                                       _patch_tree_root(),
                                       build_root=build_root)

    res = await asyncio.to_thread(_serial, sync)
    if not res.get("ok") and not res.get("requires_approval"):
        raise HTTPException(status_code=422, detail=res.get("reason"))
    return res


class PatchApproveRequest(BaseModel):
    id: str
    approve: Optional[str] = None    # "once" | "always" (safeguard codes)
    allow_conflict: bool = False     # PATCH-UI-3: enable despite a collision


def _conflict_hold(store, patch_id: str, surfaces_of, tree_root: str):
    """PATCH-UI-3: the pre-check answer, or None when nothing collides.
    surfaces_of(patch) -> the surfaces to check. Answered as 200
    {ok: False, conflicts, reason} - a question for the user, not an
    error - and NOTHING is written. Advisory: any failure here (no tree,
    an odd store) skips the check; the restart/Build still reports a real
    collision."""
    from .. import patch_conflicts

    try:
        p = store.find(store.load(), patch_id)
        if p is None:
            return None
        surfaces = surfaces_of(p)
        if not surfaces:
            return None
        cs = patch_conflicts.find_conflicts(store, patch_id, surfaces,
                                            tree_root)
    except Exception:                      # noqa: BLE001 - advisory check
        return None
    if not cs:
        return None
    return {"ok": False, "conflicts": cs,
            "reason": patch_conflicts.describe(patch_id, cs)}


def _tree_root_or_empty() -> str:
    try:
        return _patch_tree_root()
    except HTTPException:
        return ""


class PatchVersionRequest(BaseModel):
    id: str
    v: Optional[int] = None


@api_router.post("/patches/enable")
async def patches_enable(req: PatchApproveRequest,
                         is_admin: bool = Depends(require_admin)):
    from .. import patchsource, patch_conflicts

    def _enable():
        store = patch_store()
        if not req.allow_conflict:
            hold = _conflict_hold(
                store, req.id,
                lambda p: (set() if p.get("enabled")
                           else patch_conflicts.scope_surfaces(p)),
                _tree_root_or_empty())
            if hold:
                return hold
        return patchsource.set_enabled(store, req.id, True,
                                       approve=req.approve)

    res = await asyncio.to_thread(_serial, _enable)
    if res.get("conflicts"):
        return res
    if not res.get("ok"):
        raise HTTPException(status_code=409 if res.get("requires_approval")
                            else 422, detail=res.get("reason"))
    return res


@api_router.post("/patches/disable")
async def patches_disable(req: PatchIdRequest, is_admin: bool = Depends(require_admin)):
    from .. import patchsource

    res = await asyncio.to_thread(
        _serial,
        patchsource.set_enabled, patch_store(), req.id, False)
    if not res.get("ok"):
        raise HTTPException(status_code=422, detail=res.get("reason"))
    return res


class PatchTargetsRequest(BaseModel):
    id: str
    runtime: bool                  # VANILLA checkbox (keg overlay)
    dev: bool                      # DEV checkbox (uplift-dev branch)
    approve: Optional[str] = None  # "once" | "always" (safeguard codes)
    allow_conflict: bool = False   # PATCH-UI-3: select despite a collision


@api_router.post("/patches/targets")
async def patches_targets(req: PatchTargetsRequest,
                          is_admin: bool = Depends(require_admin)):
    """PAT-TABLE: the VANILLA/DEV checkbox pair in one act — scope AND
    enable together ((0,0) disables, keeping the last scope). A widening
    re-gates the newly used tree first; a held safeguard answers 409 with
    the codes, exactly like enable."""
    from .. import patchsource, patch_conflicts

    tree_root = _patch_tree_root()

    def _targets():
        store = patch_store()
        if not req.allow_conflict and (req.runtime or req.dev):
            hold = _conflict_hold(
                store, req.id,
                lambda p: patch_conflicts.newly_used_surfaces(
                    p, req.runtime, req.dev),
                tree_root)
            if hold:
                return hold
        return patchsource.set_targets(store, req.id, req.runtime, req.dev,
                                       req.approve, tree_root)

    res = await asyncio.to_thread(_serial, _targets)
    if res.get("conflicts"):
        return res
    if not res.get("ok"):
        raise HTTPException(status_code=409 if res.get("requires_approval")
                            else 422, detail=res.get("reason"))
    return res


class PatchPinRequest(BaseModel):
    id: str
    target: str                    # "runtime" | "build"
    version: Optional[int] = None  # None = latest (follow desired/auto)


@api_router.post("/patches/pin")
async def patches_pin(req: PatchPinRequest,
                      is_admin: bool = Depends(require_admin)):
    """PAT-TABLE: Manage dialog's per-surface version choice — pin this
    surface at vN or release it back to latest. Lands at the next restart
    (runtime) / Build (dev), two-phase doctrine unchanged."""
    from .. import patchsource

    res = await asyncio.to_thread(
        _serial,
        patchsource.set_pin, patch_store(), req.id, req.target, req.version)
    if not res.get("ok"):
        raise HTTPException(status_code=422, detail=res.get("reason"))
    return res


class PatchAutoRequest(BaseModel):
    id: str
    enabled: bool


@api_router.post("/patches/auto")
async def patches_auto(req: PatchAutoRequest,
                       is_admin: bool = Depends(require_admin)):
    """PAT-TABLE: per-patch AUTO UPDATE — validated candidates promote
    without a Promote click; the choice lives in the manifest so CLI, boot
    and every browser honour it. Pinned surfaces keep their pin."""
    from .. import patchsource

    res = await asyncio.to_thread(
        _serial,
        patchsource.set_auto_update, patch_store(), req.id, req.enabled)
    if not res.get("ok"):
        raise HTTPException(status_code=422, detail=res.get("reason"))
    return res


class PatchOrderRequest(BaseModel):
    id: str
    order: int


@api_router.post("/patches/order")
async def patches_order(req: PatchOrderRequest,
                        is_admin: bool = Depends(require_admin)):
    """P4 (Apply priority): steer which of two conflicting enabled patches
    lands first — lower number applies first at the next restart (runtime
    scope) / Build (dev scope). Store-only: nothing moves on disk now."""
    from .. import patchsource

    res = await asyncio.to_thread(
        _serial,
        patchsource.set_order, patch_store(), req.id, req.order)
    if not res.get("ok"):
        raise HTTPException(status_code=422, detail=res.get("reason"))
    return res


@api_router.post("/patches/promote")
async def patches_promote(req: PatchApproveRequest,
                          is_admin: bool = Depends(require_admin)):
    from .. import patchsource

    res = await asyncio.to_thread(
        _serial,
        patchsource.promote, patch_store(), req.id, approve=req.approve)
    if not res.get("ok"):
        raise HTTPException(status_code=409 if res.get("requires_approval")
                            else 422, detail=res.get("reason"))
    return res


@api_router.post("/patches/rollback")
async def patches_rollback(req: PatchVersionRequest,
                           is_admin: bool = Depends(require_admin)):
    from .. import patchsource

    res = await asyncio.to_thread(
        _serial,
        patchsource.rollback, patch_store(), req.id, to_v=req.v)
    if not res.get("ok"):
        raise HTTPException(status_code=422, detail=res.get("reason"))
    return res


@api_router.post("/patches/remove")
async def patches_remove(req: PatchIdRequest, is_admin: bool = Depends(require_admin)):
    from .. import patchsource

    res = await asyncio.to_thread(
        _serial,
        patchsource.request_removal, patch_store(), req.id, _patch_tree_root())
    if not res.get("ok"):
        raise HTTPException(status_code=404, detail=res.get("reason"))
    return res


@api_router.post("/patches/test")
async def patches_test(req: PatchVersionRequest, is_admin: bool = Depends(require_admin)):
    from .. import patchsource

    # PAT-TABLE: optional v lets the Manage dialog dry-run the version a
    # surface actually tracks (a pin) — absent v keeps the old contract
    # (test the desired version).
    res = await asyncio.to_thread(
        _serial,
        patchsource.test_dry_run, patch_store(), req.id, _patch_tree_root(),
        v=req.v)
    if not res.get("ok") and not res.get("files"):
        raise HTTPException(status_code=422, detail=res.get("reason"))
    return res


@api_router.get("/patches/diff/{patch_id}/{version}")
async def patches_diff(patch_id: str, version: int,
                       is_admin: bool = Depends(require_admin)):
    from .. import patchsource

    data = await asyncio.to_thread(
        patchsource.get_diff, patch_store(), patch_id, version)
    if data is None:
        raise HTTPException(status_code=404, detail="patch version not found")
    return Response(content=data.decode("utf-8", "replace"),
                    media_type="text/plain; charset=utf-8")


class PatchConfigRequest(BaseModel):
    auto_update_check: Optional[bool] = None


@api_router.post("/patches/config")
async def patches_config(req: PatchConfigRequest,
                         is_admin: bool = Depends(require_admin)):
    from .. import patchsource

    return await asyncio.to_thread(
        _serial,
        patchsource.set_config, patch_store(), req.auto_update_check)
