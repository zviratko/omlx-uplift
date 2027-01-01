"""Curated patch catalog (zviratko/omlx-uplift @ curated_patches/).

The maintainer publishes ready-made patches under
``curated_patches/default/`` and ``curated_patches/optional/`` in the
public uplift repo. Every patch is ONE manifest file, ``<name>.json``,
shaped like a store patch entry so it merges into the local manifest
naturally:

    {
      "description": "short purpose of the patch",
      "source": {"kind": "github_pr", "repo": "jundot/omlx", "pr": 1234},
      "reversal": false,              // optional, default false
      "scope":    "omlx"              // optional: omlx|dev|both; omit = auto
    }

``source`` is whatever upstream exists: a github_pr link (preferred —
the catalog never duplicates content an open PR already owns), a plain
url, or ``{"kind": "file"}`` for a vendored ``<name>.diff`` sitting next
to the manifest — vendored diffs are the exception for features that
have no PR at all.

Policy (user spec 2026-09-27):
  * default tier  -> installed, ENABLED (reconcile applies it like any
                     enabled patch; on omlx-dev the dev materializer
                     picks it up through the shared store)
  * optional tier -> installed but NOT enabled (present, visible, one
                     click away)
  * re-sync never overwrites user decisions: an existing patch keeps its
    enabled flag and desired_version; the normal drift check keeps it
    fresh afterwards.

Everything network here is fail-safe: a failed fetch leaves the local
store exactly as it was (same rule as patchsource.check_all).
"""
from __future__ import annotations

import json
import logging
import os
import re
from datetime import datetime, timedelta, timezone

from . import patches, patchsource

_log = logging.getLogger("omlx_uplift.curated")

CURATED_REPO = "zviratko/omlx-uplift"
# The repository path is a PUBLISHED COORDINATE: every installed uplift and
# every stored catalog patch carries raw URLs built from it. Moving the
# directory broke re-gating on machines that had not updated yet (user-machine report,
# five HTTP 404s from `dev upgrade`), so the catalog stays where it always was
# and the wheel gets a copy of it at build time (see setup.py). What the copy
# buys is the seed: an installed uplift knows its own catalog without the
# GitHub contents API, which is capped at 60 requests/hour unauthenticated and
# whose refusal used to empty the catalog silently.
CURATED_DIR = "curated_patches"
TIERS = ("default", "optional")
INDEX_NAME = "index.json"
# CAT-TO (user 2026-11-02): catalog files are tiny; a stalled socket must
# not hold the sync worker (and the page's busy flag) until the OS gives up.
# Patch DIFF downloads keep the PAT-0 no-timeout default.
CATALOG_FETCH_TIMEOUT_S = 20.0

_PKG = os.path.dirname(os.path.abspath(__file__))
# first hit wins: the copy installed inside the package (wheel, keg), then the
# catalog next to the source tree — the latter is what a checkout-run uses,
# e.g. the nightly loop and `PYTHONPATH=repo python -m omlx_uplift.cli`
SEED_DIRS = [os.path.join(_PKG, "curated_patches"),
             os.path.join(os.path.dirname(_PKG), "curated_patches")]

_API = "https://api.github.com/repos/{repo}/contents/{dir}/{tier}"
_RAW = "https://raw.githubusercontent.com/{repo}/HEAD/{dir}/{tier}/{name}"


def _slug(filename: str) -> str | None:
    """manifest filename -> patch id (same charset the store enforces)."""
    base = re.sub(r"\.json$", "", filename or "")
    if re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,63}", base):
        return base
    return None


def _raw_url(tier: str, name: str) -> str:
    return _RAW.format(repo=CURATED_REPO, dir=CURATED_DIR, tier=tier,
                       name=name)


def norm_source(src) -> tuple | None:
    """Comparable identity of a patch source (None = nothing to match).
    Two sources are the SAME patch when they normalize equal — that is
    how the catalog recognizes a patch the user added by hand (same PR
    linked twice is one patch, under any id)."""
    src = src or {}
    kind = src.get("kind")
    if kind == "github_pr":
        repo = str(src.get("repo") or "").strip().lower()
        try:
            pr = int(src.get("pr"))
        except (TypeError, ValueError):
            return None
        return ("github_pr", repo.lstrip("/"), pr) if repo and pr else None
    if kind == "url":
        u = str(src.get("url") or "").strip().rstrip("/")
        return ("url", u) if u else None
    return None


def find_by_source(manifest: dict, src) -> dict | None:
    """The stored patch whose source matches `src` — by normalized
    identity, NOT by id: a patch the user added themselves under any
    name is still the same patch as the catalog entry."""
    nid = norm_source(src)
    if nid is None:
        return None
    for p in manifest.get("patches", []):
        if norm_source(p.get("source")) == nid:
            return p
    return None


def _source_label(src) -> str:
    src = src or {}
    if src.get("kind") == "github_pr":
        return f"{src.get('repo')}#{src.get('pr')}"
    url = str(src.get("url") or "")
    marker = f"/{CURATED_DIR}/"
    return url.split(marker, 1)[-1] if marker in url else url or "?"


def _catalog_gave(p: dict) -> bool:
    """Is the stored source still the one the catalog handed out? Only then
    may the catalog move it: a source the user re-pointed himself (patch
    update --pr/--url) stays his."""
    rec = p.get("curated_source")
    if rec:
        return norm_source(rec) == norm_source(p.get("source"))
    # Rows stored before curated_source existed: only the catalog itself
    # hands out the raw URL of its own vendored diff.
    src = p.get("source") or {}
    url = str(src.get("url") or "").strip().rstrip("/")
    return src.get("kind") == "url" and any(
        url == _raw_url(tier, f"{p.get('id')}.diff") for tier in TIERS)


def _only_name_matches(p: dict, src) -> bool:
    """The user's own patch that merely shares its name with a catalog
    entry. An upload never came from the catalog, also when an older uplift
    marked it as bundled: such a row got no catalog updates (its source is
    the user's) and could not be removed either."""
    if norm_source(p.get("source")) == norm_source(src):
        return False
    return ((p.get("source") or {}).get("kind") == "upload"
            or not p.get("curated"))


def _offer_catalog(p: dict, tier: str, entry: dict) -> None:
    """Keep the patch the user's and remember what the catalog has under
    the same name, so switching needs no second catalog lookup."""
    p.pop("curated", None)
    p.pop("curated_source", None)
    p["catalog_offer"] = {"tier": tier,
                          "source": patchsource.clean_source(entry["source"]),
                          "description": entry.get("description") or ""}


def use_catalog(store, patch_id: str, tree_root: str,
                build_root: str | None = None) -> dict:
    """Replace the user's own patch with the catalog's patch of the same
    name. The catalog diff is fetched and checked first; if it does not
    apply, the user's patch stays as it is. The old version stays stored."""
    p = store.find(store.load(), patch_id)
    if p is None:
        return {"ok": False, "reason": f"unknown patch id: {patch_id}"}
    offer = p.get("catalog_offer")
    if not offer:
        return {"ok": False, "reason": "the catalog has no other version of "
                                       "this patch"}
    res = patchsource.update_patch(store, patch_id, tree_root,
                                   source=dict(offer["source"]),
                                   build_root=build_root)
    manifest = store.load()
    p = store.find(manifest, patch_id)
    if p is not None and (norm_source(p.get("source"))
                          == norm_source(offer["source"])):
        p["curated"] = offer["tier"]
        p["curated_source"] = dict(offer["source"])
        if offer.get("description"):
            p["description"] = offer["description"]
        p.pop("catalog_offer", None)
        store.save(manifest)
    return res


def _follow_catalog_source(store, patch_id: str, entry: dict) -> dict | None:
    """SUPERSEDE: the catalog may publish a NEW source for a patch it owns:
    a vendored diff replaced by its upstream PR, one PR by another, or a
    PR by a vendored rebase. Re-point the stored row and leave everything
    else alone (id, enabled flag, versions, the applied bytes). The drift
    pass (patchsource.check_all) then fetches the new source, gates it on
    the clean tree and stores a version only if the content really
    differs, exactly as for any upstream PR update.

    Returns the report row when the source moved or was kept on purpose,
    None when the stored source already is the catalog's (that case only
    records curated_source, so a later move can be told apart from a
    user's own re-point)."""
    new = entry["source"]
    manifest = store.load()
    p = store.find(manifest, patch_id)
    if p is None or p.get("curated_adopted") or not p.get("curated"):
        return None
    if norm_source(p.get("source")) == norm_source(new):
        if norm_source(p.get("curated_source")) != norm_source(new):
            p["curated_source"] = patchsource.clean_source(new)
            store.save(manifest)
        return None
    if not _catalog_gave(p):
        return {"sync": "already_present", "under_id": patch_id,
                "source_kept": True,
                "reason": (f"the catalog now publishes {_source_label(new)}; "
                           f"kept your source {_source_label(p.get('source'))}")}
    old = p.get("source")
    p["source"] = patchsource.clean_source(new)
    p["curated_source"] = patchsource.clean_source(new)
    store.save(manifest)
    _log.info("patch %s now follows %s (was %s)", patch_id,
              _source_label(new), _source_label(old))
    return {"sync": "repointed", "under_id": patch_id,
            "reason": (f"now follows {_source_label(new)} "
                       f"(was {_source_label(old)})")}


def _index_entries(tier: str, data) -> list | None:
    """index.json bytes -> entry list, or None when unusable. 'entries' is
    the manifest filename list; anything that is not a patch manifest is
    skipped rather than failing the tier."""
    try:
        obj = json.loads((data or b"").decode("utf-8", "replace"))
    except (ValueError, AttributeError, UnicodeDecodeError):
        return None
    names = obj.get("entries") if isinstance(obj, dict) else obj
    if not isinstance(names, list):
        return None
    out = []
    for name in names:
        if not isinstance(name, str) or not name.endswith(".json"):
            continue
        pid = _slug(name)
        if pid is None or pid == "index":
            continue
        out.append({"tier": tier, "id": pid, "name": name})
    return out


def _seed_file(rel: str) -> str | None:
    """First bundled location that has `rel` (tier/index.json, or a
    tier/manifest.json). None when no seed carries it."""
    for root in SEED_DIRS:
        path = os.path.join(root, rel)
        if os.path.isfile(path):
            return path
    return None


def _seed_entries(tier: str) -> list | None:
    """The index that shipped with this uplift. None = no seed for that tier,
    which is the only case where the API is still consulted."""
    path = _seed_file(os.path.join(tier, INDEX_NAME))
    if path is None:
        return None
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError:
        return None
    return _index_entries(tier, data)


def _seed_manifest(entry: dict) -> dict:
    path = _seed_file(os.path.join(entry["tier"], entry["name"]))
    if path is None:
        return {}
    try:
        with open(path, "rb") as fh:
            data = json.loads(fh.read().decode("utf-8", "replace"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _list_tier_api(tier: str, fetch) -> dict:
    """LEGACY listing: the rate-limited contents API. Only reached when
    neither the raw index nor the bundled seed answered, e.g. an uplift
    build older than index.json."""
    url = _API.format(repo=CURATED_REPO, dir=CURATED_DIR, tier=tier)
    r = fetch(url)
    if not r.get("ok"):
        if r.get("status") == 404:
            return {"ok": True, "entries": []}
        return {"ok": False, "reason": r.get("reason") or "listing failed"}
    try:
        items = json.loads(r["data"])
    except ValueError:
        return {"ok": False, "reason": "corrupt listing response"}
    if not isinstance(items, list):
        return {"ok": False, "reason": "unexpected listing shape"}
    entries = []
    for it in items:
        name = it.get("name") or ""
        if not name.endswith(".json"):
            continue
        pid = _slug(name)
        if pid is None:
            continue
        entries.append({"tier": tier, "id": pid, "name": name})
    return {"ok": True, "entries": entries}


def _list_tier(tier: str, fetch) -> dict:
    """Tier listing, cheapest and least rate-limited source first:
    remote index.json (CDN) -> the copy bundled in this uplift -> legacy API.
    'origin' says which one answered and 'reason' why the first choice did
    not, so the caller can tell a degraded-but-correct listing from a
    failure. An absent remote index (404) is not an empty tier when a seed
    exists: the seed is what this version knows it should ship."""
    r = fetch(_raw_url(tier, INDEX_NAME))
    if r.get("ok"):
        entries = _index_entries(tier, r.get("data"))
        if entries is not None:
            return {"ok": True, "entries": entries, "origin": "remote"}
        why = "corrupt catalog index"
    elif r.get("status") == 404:
        why = "no %s in the repository for tier %s" % (INDEX_NAME, tier)
    else:
        why = r.get("reason") or "index fetch failed"
    seed = _seed_entries(tier)
    if seed is not None:
        return {"ok": True, "entries": seed, "origin": "bundled",
                "reason": why}
    api = _list_tier_api(tier, fetch)
    if api.get("ok"):
        api["origin"] = "api"
    else:
        api["reason"] = "%s (and the bundled seed had none either: %s)" % (
            api.get("reason") or "listing failed", why)
    return api


def _fetch_manifest(entry: dict, fetch) -> dict:
    """Fetch + parse one <name>.json. Returns {} on any failure — the
    entry then comes back without metadata (listed, never installed)."""
    r = fetch(_raw_url(entry["tier"], entry["name"]))
    if not r.get("ok"):
        return {}
    try:
        data = json.loads(r["data"].decode("utf-8", "replace"))
    except (ValueError, AttributeError, UnicodeDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _entry_source(entry: dict):
    """catalog source field -> (add_patch source dict | None).
    'file' resolves to the vendored <name>.diff sitting next to the
    manifest; anything already shaped for add_patch passes through."""
    src = entry.get("source") or {}
    kind = src.get("kind")
    if kind == "file":
        return {"kind": "url",
                "url": _raw_url(entry["tier"],
                                re.sub(r"\.json$", ".diff", entry["name"]))}
    if kind in ("github_pr", "url"):
        return dict(src)
    return None


def list_remote(fetch=None) -> dict:
    """All curated entries across both tiers: {ok, tiers: {tier: [entries]},
    errors: {tier: reason}}. A tier that fails to list does not poison the
    other one. Each entry carries its manifest fields (description,
    source, reversal, scope); 'source_ok' marks whether the source is
    installable at all."""
    if fetch is None:
        from .patchsource import fetch_bytes as _fb

        def fetch(url):
            return _fb(url, timeout=CATALOG_FETCH_TIMEOUT_S)
    out, errors, origins, degraded = {}, {}, {}, {}
    for tier in TIERS:
        r = _list_tier(tier, fetch)
        if not r["ok"]:
            errors[tier] = r["reason"]
            continue
        origins[tier] = r.get("origin") or "remote"
        if origins[tier] != "remote":
            degraded[tier] = r.get("reason") or "remote index unavailable"
        for e in r["entries"]:
            meta = _fetch_manifest(e, fetch)
            if not meta:
                # Nothing came back for this manifest — either the whole
                # listing came from the seed, or the index answered remotely
                # and this one file did not. The copy bundled with this
                # version is still the truth about what it ships, so use it
                # rather than dropping the row: a listed entry without
                # metadata is skipped as incomplete.
                meta = _seed_manifest(e)
                if meta:
                    e["metadata_from"] = "bundled"
            d = str(meta.get("description") or "").strip()
            if len(d) > 300:
                # word-boundary cut — a description ending "...fed a repetiti"
                # reads as corruption (user-machine store, 2026-10-18)
                cut = d[:300]
                sp = cut.rfind(" ")
                d = (cut[:sp] if sp > 200 else cut).rstrip(" ,;:") + "…"
            e["description"] = d
            e["reversal"] = bool(meta.get("reversal"))
            e["scope"] = meta.get("scope")
            src = _entry_source(dict(meta, tier=tier, name=e["name"]))
            e["source"] = src
            e["source_ok"] = src is not None and bool(e["description"])
        out[tier] = r["entries"]
    ok = len(errors) < len(TIERS)
    return {"ok": ok, "tiers": out, "errors": errors,
            "origins": origins, "degraded": degraded}


def sync(store, tree_root: str, fetch=None, build_root: str | None = None) -> dict:
    """Install/surface the curated catalog. Idempotent: re-running after
    user edits changes nothing about their decisions.

    Per entry the report says: added_enabled | added_disabled |
    added_pending_approval | already_present | repointed |
    skipped_incomplete | skipped_obsolete | failed.
    """
    def _f(url):
        if fetch is not None:
            return fetch(url)
        from .patchsource import fetch_bytes
        return fetch_bytes(url, timeout=CATALOG_FETCH_TIMEOUT_S)

    listing = list_remote(_f)
    report, notes = {}, []
    manifest = store.load()
    for tier in TIERS:
        for e in listing["tiers"].get(tier, []):
            pid = e["id"]
            add_id = pid          # rescope re-adds keep the existing store id
            was_enabled = False   # survives a remove/re-add rescope
            if not e.get("source_ok"):
                # manifest missing/unparsable, no usable source, or no
                # description — never install half-declared work
                why = ("manifest missing or unreadable"
                       if not e.get("source") else "description missing")
                report[pid] = {"sync": "skipped_incomplete", "reason": why}
                notes.append(f"{pid}: {why}")
                continue
            # identity is the SOURCE, not the id: a patch the user added
            # themselves (same PR link under any name) is the same patch
            # — never install a second copy of it
            p = (find_by_source(manifest, e["source"])
                 or store.find(manifest, pid))
            if p is not None:
                if p.get("curated_adopted"):
                    # the user adopted it — it is theirs, the catalog
                    # lists but no longer claims it
                    report[pid] = {"sync": "already_present",
                                   "under_id": p["id"], "adopted": True}
                    continue
                if _only_name_matches(p, e["source"]):
                    _offer_catalog(p, tier, e)
                    store.save(manifest)
                    report[pid] = {"sync": "already_present",
                                   "under_id": p["id"], "yours": True}
                    notes.append(f"{pid}: you have your own patch with this "
                                 "name - kept; 'omlx-uplift patch "
                                 f"use-catalog {pid}' switches to the "
                                 "catalog version")
                    continue
                if p.get("id") != pid or not p.get("curated"):
                    # user-added match: keep their id/decisions, mark it
                    # as a catalog patch (BUNDLED badge lights)
                    p["curated"] = tier
                    if not p.get("description") and e.get("description"):
                        p["description"] = e["description"]
                    store.save(manifest)
                moved = _follow_catalog_source(store, p["id"], e)
                # it saved its own reload: a later save of this copy would
                # drop the stamp (store-write ordering rule)
                manifest = store.load()
                p = store.find(manifest, p["id"])
                if moved is not None:
                    report[pid] = moved
                    notes.append(f"{pid}: {moved['reason']}")
                    continue
                # scope migration — sync follows the catalog ONLY TOWARD
                # THE BUILD (user veto 2026-10-18, same day as PATCH-ZONES:
                # I narrowed ctx-probe + voice14 both->omlx because "runtime
                # overlays mount every keg now, both is unnecessary" and
                # their next dev upgrade silently dropped them from the
                # build — "I expect all patches that I scoped for omlx-dev
                # build to be applied there, not to end up in runtime just
                # because they can"). Rule: the catalog may WIDEN omlx->both
                # (more of the user's patch lands in the build), never
                # narrow. Removing a patch from the build is a user
                # decision (scope picker / disable / adopt), not a sync
                # side effect. Scope is fixed per patch inside patchsource
                # (stored bytes differ: omlx keeps the pruned diff, both
                # stores the FULL diff), so a widen re-materializes:
                # remove restores vanilla bytes NOW, the re-add gates the
                # catalog bytes and reconcile re-applies at next boot.
                # Never touch a scope on a patch the user adopted.
                cur = patches.patch_scope(p)
                was_enabled = bool(p.get("enabled"))
                owned = (p.get("curated") and not p.get("curated_adopted"))
                want = e.get("scope")
                widen = (owned and want == patches.SCOPE_BOTH
                         and cur == patches.SCOPE_OMLX
                         # widening needs a dev carrier to gate the FULL
                         # diff; a refused full diff is not retried every
                         # sync — only once the patch content changed
                         # again (the stamp rides version numbers, which
                         # bump per new stored version; same-sha re-syncs
                         # stay quiet)
                         and build_root
                         and p.get("both_refused_v")
                         != p.get("desired_version"))
                if widen:
                    res = patchsource.remove_patch(store, p["id"], tree_root)
                    if not res.get("ok"):
                        report[pid] = {"sync": "already_present",
                                       "under_id": p["id"],
                                       "rescope_failed": res.get("reason")}
                        notes.append(f"{pid}: rescope to {want} failed "
                                     f"({res.get('reason')}) — kept {cur}")
                        continue
                    # remove_patch saved its own reload — the loop's
                    # manifest copy is stale; re-read so add_patch's
                    # already-taken guard cannot reject the re-add
                    manifest = store.load()
                    add_id = p["id"]   # keep the user/store id stable
                    p = None   # fall through to the add path with scope=both
                else:
                    report[pid] = {"sync": "already_present",
                                   "under_id": p["id"]}
                    continue
            scope_try = e.get("scope")
            if scope_try == patches.SCOPE_BOTH and not build_root:
                # no omlx-dev carrier on this machine — the runtime side
                # alone covers what exists here (notes keep it honest)
                scope_try = None
                notes.append(f"{pid}: scope both requested, omlx-dev not "
                             f"bootstrapped — installed runtime-only")
            res = patchsource.add_patch(store, add_id, dict(e["source"]),
                                        tree_root, scope=scope_try,
                                        reversal=bool(e.get("reversal")),
                                        build_root=build_root,
                                        quiet=True)
            both_refused = None
            if (not res.get("ok") and not res.get("obsolete")
                    and scope_try == patches.SCOPE_BOTH):
                # the dev side refuses the full diff (context drifted from
                # the sync ref, kernel-only paths...) — the runtime side is
                # still valuable; fall back instead of losing the patch
                notes.append(f"{pid}: both refused ({res.get('reason')}) — "
                             f"fell back to runtime scope")
                both_refused = str(res.get("reason") or "")[:200]
                res = patchsource.add_patch(store, pid, dict(e["source"]),
                                            tree_root,
                                            scope=patches.SCOPE_OMLX,
                                            reversal=bool(e.get("reversal")))
            if res.get("obsolete"):
                # upstream already carries it on this machine — not an
                # error; nothing stored, nothing to enable
                report[pid] = {"sync": "skipped_obsolete"}
                continue
            if not res.get("ok"):
                report[pid] = {"sync": "failed", "stage": res.get("stage"),
                               "reason": res.get("reason")}
                notes.append(f"{pid}: gate refused ({res.get('reason')})")
                continue
            manifest = store.load()
            p = store.find(manifest, add_id)
            if p is not None and (tier == "default" or was_enabled):
                # re-scoped patches keep the user's enabled flag (a remove/
                # re-add would otherwise silently reset optional-tier ones)
                en = patchsource.set_enabled(store, add_id, True)
                if en.get("ok"):
                    report[pid] = {"sync": "added_enabled"}
                else:
                    # safeguard approval pending is NOT a failure — the
                    # patch is installed, the dashboard asks to approve
                    report[pid] = {"sync": "added_pending_approval",
                                   "reason": en.get("reason")}
                    notes.append(f"{pid}: {en.get('reason')}")
            else:
                # optional tier (and a re-scoped patch the user had
                # disabled): a clean new add now lands ENABLED by default
                # (user policy 2026-10-09) — the catalog contract says
                # optional installs DISABLED, so put it back with an
                # honest detail (never applied -> 'restores' wording from
                # set_enabled would lie). add_patch saved already; reload,
                # mutate, save (store-write ordering rule).
                if p is not None and p.get("enabled"):
                    manifest = store.load()
                    q = store.find(manifest, add_id)
                    if q is not None:
                        q["enabled"] = False
                        q["state"] = "disabled"
                        q["state_detail"] = ("installed from catalog "
                                             "(optional tier) — not enabled")
                        store.save(manifest)
                report[pid] = {"sync": "added_disabled"}
            # annotation LAST: set_enabled saves its own manifest reload —
            # writing description/curated before it would be lost
            manifest = store.load()
            p = store.find(manifest, add_id)
            if p is not None:
                if e.get("description"):
                    p["description"] = e["description"]
                p["curated"] = tier
                p["curated_source"] = patchsource.clean_source(e["source"])
                if both_refused is not None:
                    # remember WHICH content the dev side refused; re-scope
                    # attempts resume only when a new version lands
                    p["both_refused_v"] = p.get("desired_version")
                    p["both_refused_reason"] = both_refused
                store.save(manifest)
    for tier, reason in listing["errors"].items():
        notes.append(f"tier {tier}: {reason}")
    # RETIRED ENTRIES (user report 2026-11-02): a patch we deleted from the
    # catalog keeps its store row on every machine that installed it, and its
    # source starts 404ing. Decide it here, where the listing proves what is
    # published, and only when BOTH tiers answered - a tier that failed to
    # list would make its patches look retired. Never a delete.
    if _listing_trustworthy(listing):
        listed = {e["id"] for t in TIERS for e in listing["tiers"].get(t, [])}
        manifest = store.load()
        stale = [q for q in manifest.get("patches", [])
                 if q.get("catalog_offer") and q.get("id") not in listed]
        for q in stale:
            q.pop("catalog_offer")
        if stale:
            store.save(manifest)
        for pid in sweep_delisted(store, listing):
            report[pid] = {"sync": "delisted", "disabled": True}
            notes.append(f"{pid}: retired from the catalog - disabled; "
                         f"deleted after {PRUNE_AFTER_DAYS} days unless you "
                         "enable it")
        for pid, stamp in prune_retired(store, tree_root):
            report[pid] = {"sync": "pruned", "retired": stamp}
            notes.append(f"{pid}: retired on {stamp[:10]} and still off "
                         f"after {PRUNE_AFTER_DAYS} days - deleted")
    for tier, reason in (listing.get("degraded") or {}).items():
        # served, just not from the repository: the operator must be able to
        # tell "older than upstream" from "catalog unavailable" (user-machine
        # 2026-10-29: the refusal printed like a quiet no-op)
        notes.append("tier %s: served from the catalog bundled with this "
                     "uplift version (%s); a patch added upstream since then "
                     "is not listed - update uplift to see it"
                     % (tier, reason))
    # Structured form for the card (user-machine report 2026-10-29): a tier that
    # could not be listed is a FAILURE the operator must see — it used to
    # arrive in the same muted note line as the informational per-patch
    # chatter, which read as "nothing happened".
    return {"ok": listing["ok"], "report": report, "notes": notes,
            "tier_errors": dict(listing["errors"]),
            "tier_error_text": "; ".join(
                "tier %s: %s" % (t, r)
                for t, r in sorted(listing["errors"].items()))}


def adopt(store, patch_id: str) -> dict:
    """Adopt the patch as local: unbundle it from the curated catalog.
    The patch keeps its id, state, enabled flag and every version record
    — it simply stops being a catalog patch: no BUNDLED badge, future
    syncs never touch it again. This is the graceful alternative to
    Remove (user decision 2026-09-27: the catalog must not silently
    delete work the user relies on)."""
    manifest = store.load()
    p = store.find(manifest, patch_id)
    if p is None:
        return {"ok": False, "reason": f"unknown patch id: {patch_id}"}
    p.pop("curated", None)
    p.pop("catalog_offer", None)
    p["curated_adopted"] = True
    store.save(manifest)
    return {"ok": True, "id": patch_id}


# ------------------------------------------------------- retired (delisted)
# Retiring a curated patch means deleting its manifest from the catalog.
# That does NOT uninstall it anywhere: every machine that installed it keeps
# its own store row, still enabled, and its source URL starts answering
# 404. The drift pass then printed "source re-gate failed - HTTP 404 ...
# (stored version unchanged)" (user report 2026-11-02, audio-deps-in-base):
# true, but it reads as a gate fault, and the card stayed green 'applied'
# forever because a patch superseded by a DIFFERENT upstream fix (that one
# landed in the formula, not in pyproject) can never gate 'already'.
# Retiring now also DISABLES the entry, which is the only honest automatic
# consequence of a source the catalog no longer publishes. Deleting it is
# never immediate: the row, its stored diff bytes and its backups stay, the
# operator can remove it in the dashboard at any time.
#
# PRUNE (owner decision D6, 2026-12-16, replaces "never automatic"): a retired
# row that is still OFF PRUNE_AFTER_DAYS after its retirement is deleted by
# the first trustworthy catalog sync after that date (dev upgrade/install,
# `patch curated --sync`, the dashboard sync). Switching it back on is the
# opt-in that keeps it; Adopt keeps it too (it is the user's patch then).
PRUNE_AFTER_DAYS = 14
DELISTED_DETAIL = ("retired from the patch catalog - disabled; deleted by the "
                   "first catalog sync %d days after retirement unless you "
                   "enable it" % PRUNE_AFTER_DAYS)


def prune_at(p: dict):
    """Earliest prune time of a retired row (aware datetime), or None when
    the row is not retired or its stamp is unreadable - an unreadable stamp
    is never a reason to delete."""
    stamp = p.get("delisted")
    if not isinstance(stamp, str):
        return None
    try:
        t = datetime.fromisoformat(stamp)
    except ValueError:
        return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    return t + timedelta(days=PRUNE_AFTER_DAYS)


def prune_retired(store, tree_root: str, now=None) -> list:
    """Delete retired rows that are still off past their prune time (D6).
    Uses the normal remove (restores pristine files, leaves the build
    tombstone). Returns [(id, retired_iso)] of the deleted rows."""
    now = now or datetime.now(timezone.utc)
    due = []
    for p in store.load().get("patches", []):
        at = prune_at(p)
        if (at is None or p.get("enabled") or p.get("curated_adopted")
                or now < at):
            continue
        due.append((p["id"], p["delisted"]))
    out = []
    for pid, stamp in due:
        res = patchsource.remove_patch(store, pid, tree_root)
        if res.get("ok"):
            _log.info("patch %s pruned: retired %s and still off after %d "
                      "days", pid, stamp, PRUNE_AFTER_DAYS)
            out.append((pid, stamp))
        else:
            _log.warning("patch %s: prune failed: %s", pid,
                         res.get("reason"))
    return out


def _listed_keys(listing: dict) -> tuple:
    """(ids, normalized sources) of everything the catalog currently lists."""
    ids, srcs = set(), set()
    for tier in TIERS:
        for e in listing.get("tiers", {}).get(tier, []):
            if e.get("id"):
                ids.add(e["id"])
            n = norm_source(e.get("source"))
            if n:
                srcs.add(n)
    return ids, srcs


def _listing_trustworthy(listing: dict) -> bool:
    """May a sweep act on this listing? Only when BOTH tiers actually
    enumerated the catalog through a source that distinguishes 'empty' from
    'unknown': the remote index or this version's bundled seed. The legacy
    contents API answers a 404 with an EMPTY tier, so a catalog that moved
    (the published-coordinate incident) would read as 'every curated patch is
    retired' and switch the machine's whole patch set off. Absence of
    evidence is not evidence of retirement."""
    if listing.get("errors"):
        return False
    origins = listing.get("origins") or {}
    return all(origins.get(t) in ("remote", "bundled") for t in TIERS)


def retire(store, patch_id: str, reason: str = "") -> dict:
    """Mark a catalog patch as no longer published and switch it off.
    Idempotent, and it never deletes anything (see the block comment)."""
    manifest = store.load()
    p = store.find(manifest, patch_id)
    if p is None:
        return {"ok": False, "reason": f"unknown patch id: {patch_id}"}
    if p.get("delisted"):
        return {"ok": True, "id": patch_id, "already": True}
    # disable FIRST: set_enabled saves its own reload, so anything stamped on
    # this copy afterwards would be discarded (store-write ordering rule)
    if p.get("enabled"):
        patchsource.set_enabled(store, patch_id, False)
    manifest = store.load()
    p = store.find(manifest, patch_id)
    if p is None:
        return {"ok": False, "reason": f"unknown patch id: {patch_id}"}
    p["delisted"] = patches.now_iso()
    p["delisted_reason"] = reason or "the catalog no longer lists this patch"
    p["state"] = "disabled"
    p["state_detail"] = DELISTED_DETAIL
    store.save(manifest)
    _log.info("patch %s retired from the catalog: %s", patch_id,
              p["delisted_reason"])
    return {"ok": True, "id": patch_id, "disabled": True}


def unretire(store, patch_id: str) -> dict:
    """The entry is back in the catalog: drop the retirement stamp so sync
    and the drift check treat it as an ordinary catalog patch again. The
    enabled flag is NOT touched - re-enabling is the operator's call."""
    manifest = store.load()
    p = store.find(manifest, patch_id)
    if p is None or not p.get("delisted"):
        return {"ok": True, "id": patch_id, "changed": False}
    p.pop("delisted", None)
    p.pop("delisted_reason", None)
    store.save(manifest)
    return {"ok": True, "id": patch_id, "changed": True}


def sweep_delisted(store, listing: dict) -> list:
    """Retire catalog patches a SUCCESSFUL listing no longer names.

    Identity is id OR source (a renamed entry with the same source is still
    published). Only `curated` rows the user has not adopted are candidates,
    and only when the tier listing actually answered: a failed or degraded
    listing must never switch anything off. Returns the retired ids."""
    ids, srcs = _listed_keys(listing)
    manifest = store.load()
    out = []
    for p in manifest.get("patches", []):
        pid = p.get("id")
        if not pid or p.get("curated_adopted"):
            continue
        n = norm_source(p.get("source"))
        listed = pid in ids or (n is not None and n in srcs)
        if listed:
            if p.get("delisted") and unretire(store, pid).get("changed"):
                _log.info("patch %s is back in the catalog - retirement stamp "
                          "cleared; it stays %s until you enable it",
                          pid,
                          "enabled" if p.get("enabled") else "disabled")
            continue
        if not p.get("curated"):
            continue          # the user's own patch: the catalog says nothing
        res = retire(store, pid, "removed from the curated catalog")
        # 'already' = retired on an earlier pass and the operator has since
        # made their own choice about it (maybe they re-enabled it). Saying
        # 'delisted' again would re-read as a fresh act every sync.
        if res.get("ok") and not res.get("already"):
            out.append(pid)
    return out
