"""dev-src branch materialization, expected-tip cache, build classification, status, and drift check."""

from __future__ import annotations

import copy
import hashlib
import os
import re
import shutil
import subprocess
import tempfile
import threading
from collections import OrderedDict

from . import patches as _patches

def _count_only_in(repo: str, ref: str, other: str) -> int | None:
    """Commits reachable from `ref` but not from `other` (`other..ref`).
    None when either side is unknown.

    git's default date-order walk mis-prunes when a child commit is dated
    OLDER than its parent: the materialize commits are epoch-pinned to
    2000-01-01 for deterministic rebuilds, so once the carrier branch
    carried 7+ patch commits, `tip..base_sha` counted the whole upstream
    history (observed 2026-11-21: dev status behind=3850 for a true 0).
    The ancestor test settles the re-cut case exactly (the carrier always
    contains its base); the fall-back count only runs on real divergence.
    """
    from . import devsrc as _ds
    anc = _ds._git(["merge-base", "--is-ancestor", ref, other], cwd=repo,
               check=False)
    if not anc.returncode:
        return 0
    proc = _ds._git(["rev-list", "--count", f"{other}..{ref}"], cwd=repo,
                check=False)
    if proc.returncode:
        return None
    try:
        return int(proc.stdout.strip() or 0)
    except ValueError:
        return None


def base_distance(repo: str, a: str | None, b: str | None) -> int | None:
    """VER-1: commit distance between two shas in one repo (ahead+behind,
    symmetric). None when either side is unknown (missing stamp, gc'd
    commit, shallow clone) — callers rank unknown as 'furthest', never
    as an error."""
    if not a or not b:
        return None
    if a == b:
        return 0
    d1 = _count_only_in(repo, b, a)
    d2 = _count_only_in(repo, a, b)
    if d1 is None or d2 is None:
        return None
    return d1 + d2


def gate_failure_detail(res: dict | None, limit: int = 3) -> str:
    """One line explaining a failed gate or re-gate, naming the files.

    `validate` answers {reason: "one or more files failed", files: [{path,
    status, reason}, ...]}, and every surface printed only the reason — the
    console said "source re-gate failed — one or more files failed" while the
    same dict already held 'omlx/api/audio_routes.py: context mismatch'
    (user-machine log 2026-10-29). UP-61 settled this rule for the dashboard: name the
    evidence instead of pointing at a log file."""
    if res is None:
        return ""
    reason = str(res.get("reason") or "").strip()
    files = res.get("files") or []
    fails = [f for f in files if f.get("status") == "fail"]
    if not fails:
        return reason or "gate failed"
    parts = ["%s: %s" % (f.get("path") or "?",
                         str(f.get("reason") or "mismatch").split(" — ")[0][:64])
             for f in fails[:limit]]
    more = "" if len(fails) <= limit else " (+%d more)" % (len(fails) - limit)
    # the count replaces the generic reason rather than prefixing it: "one or
    # more files failed: a.py: ..." says "one or more" twice over, and the
    # number here is the real one
    scope = "%d/%d files failed: " % (len(fails), len(files)) if len(files) > 1 else ""
    return scope + "; ".join(parts) + more


def _tested_phrase(cand: dict) -> str:
    """Why the ladder ranked THIS stored version next. A version with no
    tested_base stamp cannot have a distance either (base_distance needs both
    sides), so the two halves of this line can never contradict each other —
    which is exactly what the old inline format printed."""
    tb, dist = (cand.get("tested_base") or ""), cand.get("distance")
    if not tb:
        return "no tested base recorded"
    if dist is None:
        return "tested on %s" % tb[:12]
    return "tested on %s, %s commits from this base" % (tb[:12], dist)


def _alternate_versions(store, pid: str, wanted_v: int, base_sha: str,
                        repo: str) -> list[dict]:
    """VER-1 (user 2026-10-10): the versions to TRY when the desired one
    does not apply onto the current base — every OTHER stored version of
    this patch, ranked by commit distance from the base each was tested
    against (versions carry a tested_base stamp since VER-1; pre-VER-1
    versions rank last, by version number). Capped at MAX_ALTERNATES: the
    user asked for 'the two closest versions', not a full search.
    Returns [{v, diff_bytes, distance}] best-first; [] when nothing else
    is stored."""
    MAX_ALTERNATES = 2
    manifest = store.load()
    entry = store.find(manifest, pid)
    if not entry:
        return []
    from . import diffapply  # noqa: F401 — parity import guard (bytes shape)
    out = []
    for ver in entry.get("versions", []):
        v = ver.get("v")
        if v == wanted_v:
            continue
        data = _read_stored_diff(store, ver)
        if data is None:
            continue
        dist = base_distance(repo, base_sha, ver.get("tested_base"))
        # tested_base rides along for the report. VER-1 never copied it here,
        # so the ladder's log line has printed "(tested ?)" for EVERY version
        # since — including stamped ones (user-machine log 2026-10-29: "tested ?, 11
        # commits away": a real distance, measured from a base the same line
        # claimed not to know)
        out.append({"v": v, "diff_bytes": data, "distance": dist,
                    "tested_base": ver.get("tested_base")})
    # known distances first (nearest base), then untagged versions by
    # number (the newest older one is the likeliest fit); newest-first
    # inside each band
    def rank(c):
        d = c["distance"]
        return (0 if d is not None else 1,
                d if d is not None else 0,
                -c["v"])
    out.sort(key=rank)
    return out[:MAX_ALTERNATES]


def _read_stored_diff(store, version: dict) -> bytes | None:
    pf = version.get("patch_file") or ""
    path = pf if os.path.isabs(pf) else os.path.join(store.base_dir, pf)
    try:
        with open(path, "rb") as fh:
            return fh.read()
    except OSError:
        return None


class _PatchSkip(Exception):
    """Internal control flow: the resolver said 'build without this
    patch'. Carries the honest record materialize() returns."""

    def __init__(self, record: dict):
        super().__init__(record.get("reason") or "")
        self.record = record


def _apply_with_ladder(path, store, pid, wanted_v, wanted_bytes, base_sha,
                       on_patch_failure):
    """VER-1 ladder for ONE patch onto the current base. Returns
    (v, diff_bytes, fallback_from, tried) — the applied version and, when
    an alternate carried the build, the version the user actually wanted
    (reported, never hidden). Raises _PatchSkip when the resolver chose
    to build without the patch, DevsrcError to abort the whole pass.

    Order: desired version first; then stored alternates ranked nearest-
    tested-base first (cap in _alternate_versions); then the resolver —
    no resolver (dashboard/dry-run/scripted) means abort, never a silent
    skip. A failed apply never writes (diffapply checks everything
    first), so each trial starts from the same clean tree."""
    from . import devsrc as _ds
    tried = [wanted_v]
    try:
        ares = _ds._apply_one(path, pid, wanted_v, wanted_bytes)
        return wanted_v, wanted_bytes, None, tried, ares
    except _ds.DevsrcError as exc:
        first_exc = exc
    for a in _alternate_versions(store, pid, wanted_v, base_sha, path):
        if a["v"] in tried:
            continue
        tried.append(a["v"])
        try:
            ares = _ds._apply_one(path, pid, a["v"], a["diff_bytes"])
        except _ds.DevsrcError:
            _ds._log.warning("devsrc: %s v%s also fails onto base %s",
                         pid, a["v"], base_sha[:12])
            continue
        _ds._log.warning(
            "devsrc: %s v%s does not apply onto base %s — building v%s "
            "instead (%s)", pid, wanted_v, base_sha[:12], a["v"],
            _tested_phrase(a))
        return a["v"], a["diff_bytes"], wanted_v, tried, ares
    # ladder exhausted: ask the human (CLI only), else abort the pass
    decision = None
    if on_patch_failure:
        decision = on_patch_failure(pid, str(first_exc), tried)
    if decision == "skip":
        _ds._log.warning("devsrc: %s SKIPPED this build — no stored version "
                     "applies onto base %s (tried %s)", pid, base_sha[:12],
                     ", ".join(f"v{t}" for t in tried))
        raise _PatchSkip({"id": pid, "reason": str(first_exc),
                          "tried": tried})
    if not on_patch_failure:
        # dashboard / scripted build: no prompt printed the way out, so the
        # abort reason carries it (PATCH-REBASE, user 2026-11-12)
        from . import patchsource
        hint = patchsource.fix_hint(store, pid)
        if hint:
            raise _ds.DevsrcError(f"{first_exc} - fix: {hint}") from first_exc
    raise first_exc


def _pass_collision_suffix(patches_to_apply, idx) -> str:
    """P2 (stress harness 2026-10-31): materialize applies in list order and
    an overlapping pair aborts blaming only the loser — 'does not apply onto
    the sync base: omlx/say.py' never said WHO moved the lines. When a patch
    fails, name the earlier patches of THIS pass that change the same files;
    they are the only explanation for lines that 'mysteriously' differ."""
    cur = patches_to_apply[idx]
    def paths(p):
        from . import diffapply
        parsed = diffapply.parse_diff(p.get("diff_bytes") or b"")
        if not parsed.get("ok"):
            return set()
        return {f.get("path") for f in parsed.get("files", [])}
    mine = paths(cur)
    if not mine:
        return ""
    hits = []
    for prior in patches_to_apply[:idx]:
        shared = sorted(mine & paths(prior))
        if shared:
            hits.append((prior.get("id", "?"), prior.get("version", 0),
                         shared))
    if not hits:
        return ""
    who = ", ".join(f"'{pid}' v{v} ({', '.join(files[:2])})"
                    for pid, v, files in hits[:2])
    return (f" — collides with {who}, applied earlier in this build; "
            "keep only one enabled or give this patch a lower Apply "
            "priority in Manage")


def materialize(patches_to_apply: list[dict], cfg: dict,
                on_patch_failure=None) -> dict:
    """Re-cut the formula branch from the fetched sync ref and apply each
    enabled build-scope patch (stored UNPRUNED diff bytes) as one commit,
    in list order. patches_to_apply: [{"id", "version", "diff_bytes"}].

    All-or-nothing per PASS (not per patch): a patch that fails aborts the
    whole pass and the branch returns to its previous tip — brew never
    sees a half-applied branch. A patch whose hunks are already on the
    base commits nothing (the commit would be empty) and reports skipped.
    Push is NOT automatic.

    VER-1 (user 2026-10-10) graceful ladder when the DESIRED version does
    not apply onto the user's base:
      1. try up to MAX_ALTERNATES other stored versions, nearest-tested-
         base first — used only if one applies cleanly (a downgrade is
         reported honestly via commit['fallback_from']);
      2. still failing: ask on_patch_failure(pid, reason, tried_versions)
         — a CLI resolver returns 'skip' (build WITHOUT this patch; the
         honest record lands in result['skipped_patches']) or anything
         else aborts the pass. No resolver (dashboard, dry-run, scripted
         use) = abort: the pre-VER-1 behavior, never a silent skip.
    Returns {ok, tip, base, branch, commits:[{id,v,sha,fallback_from?}],
             skipped_patches?:[{id,reason,tried}], reason?, failed_patch?}.
    """
    from . import devsrc as _ds
    from . import patches as _patches_mod

    path = _ds.src_path(cfg)
    branch = cfg.get("formula_branch") or _ds.DEV_BRANCH_DEFAULT
    try:
        # DEV-7: base is the pin when set, else the sync-ref tip
        base_sha = _ds.base_sha_of(cfg)
    except _ds.DevsrcError as exc:
        return {"ok": False, "reason": str(exc)}
    if not base_sha:
        return {"ok": False,
                "reason": f"sync ref {cfg['sync_ref']} is not fetched — run "
                          "devsrc.fetch_sync_ref first"}
    prev_tip = _ds._rev_parse(branch, path)
    cur_branch = _ds._git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=path,
                      check=False).stdout.strip()

    _ds._git(["checkout", "-q", "-B", branch, base_sha], cwd=path)
    commits: list[dict] = []
    skipped: list[dict] = []
    failed_pid = None   # patch whose apply/commit aborted the pass
    store = _patches_mod.PatchStore()
    try:
        for pidx, p in enumerate(patches_to_apply):
            pid, v = p["id"], p.get("version", 0)
            failed_pid = pid
            try:
                v, diff_bytes, fallback_from, tried, ares = _apply_with_ladder(
                    path, store, pid, v, p["diff_bytes"], base_sha,
                    on_patch_failure)
            except _PatchSkip as sk:
                # P2: the skip record reads as the operator's decision only
                # in the resolver case — name the same-build collision when
                # an earlier patch already took these files
                sk.record["reason"] = (sk.record.get("reason") or "") + \
                    _pass_collision_suffix(patches_to_apply, pidx)
                skipped.append(sk.record)
                continue           # resolver said 'skip this build'
            except _ds.DevsrcError as exc:
                hint = _pass_collision_suffix(patches_to_apply, pidx)
                if hint:
                    raise _ds.DevsrcError(f"{exc}{hint}") from exc
                raise
            nfiles = len(ares.get("files") or [])
            _ds._git(["add", "-A"], cwd=path)
            if _ds._git(["diff", "--cached", "--quiet"], cwd=path,
                    check=False).returncode == 0:
                _ds._log.info("devsrc: patch %s already present on base — no commit",
                          pid)
                commits.append({"id": pid, "v": v, "sha": None,
                                "skipped": "already-present",
                                "files": nfiles})
                continue
            env = dict(os.environ, GIT_AUTHOR_DATE="946684800 +0000",
                       GIT_COMMITTER_DATE="946684800 +0000")
            proc = subprocess.run(
                ["git", "-c", "user.name=omlx-uplift", "-c",
                 "user.email=uplift@localhost", "commit", "-q",
                 "-m", _ds._commit_message(pid, v)],
                cwd=path, capture_output=True, text=True, env=env)
            if proc.returncode != 0:
                raise _ds.DevsrcError(f"git commit failed: "
                                  f"{proc.stderr.strip() or proc.stdout}")
            c = {"id": pid, "v": v, "files": nfiles,
                 "sha": _ds._git(["rev-parse", "HEAD"], cwd=path).stdout.strip()}
            if fallback_from is not None:
                c["fallback_from"] = fallback_from
                c["tried"] = tried
            commits.append(c)
        tip = _ds._git(["rev-parse", "HEAD"], cwd=path).stdout.strip()
    except _ds.DevsrcError as exc:
        # abort: restore the branch to its previous tip (or drop a fresh one)
        # LOG-2: the abort reason went only into the returned dict (console);
        # the dev-install.log the CLI points at for 'investigation' stayed
        # empty for the one failure class that matters most.
        _ds._log.warning("devsrc: materialize aborted: %s", exc)
        if prev_tip:
            _ds._git(["checkout", "-q", "-B", branch, prev_tip], cwd=path,
                 check=False)
        else:
            _ds._git(["checkout", "-q", "-B", branch, base_sha], cwd=path,
                 check=False)
        _ds._git(["clean", "-qffd"], cwd=path, check=False)
        _ds._git(["reset", "--hard", "-q"], cwd=path, check=False)
        if cur_branch and cur_branch != branch:
            _ds._git(["checkout", "-q", cur_branch], cwd=path, check=False)
        return {"ok": False, "reason": str(exc), "base": base_sha,
                "branch": branch, "failed_patch": failed_pid,
                "skipped_patches": skipped}
    return {"ok": True, "tip": tip, "base": base_sha, "branch": branch,
            "commits": commits,
            "skipped_patches": skipped}


def ensure_formula_branch(cfg: dict) -> str | None:
    """Create the formula branch at the fetched sync-ref tip if it does not
    exist yet. bootstrap runs this so a bare `brew install omlx-dev` (which
    clones the branch by name straight from dev-src) works even before the
    first materialize. Returns the branch sha, or None when it already
    exists (never re-cut — that is materialize's job)."""
    from . import devsrc as _ds
    path = _ds.src_path(cfg)
    branch = cfg.get("formula_branch") or _ds.DEV_BRANCH_DEFAULT
    if _ds._rev_parse(branch, path):
        return None
    # DEV-7: honor a base pin at bootstrap seed time too (materialize owns
    # every later re-cut)
    base_sha = _ds.base_sha_of(cfg)
    if not base_sha:
        raise _ds.DevsrcError(f"sync ref {cfg.get('sync_ref')!r} is not fetched")
    _ds._git(["branch", branch, base_sha], cwd=path)
    return base_sha


def expected_tip(patches_to_apply: list[dict], cfg: dict) -> dict:
    """Dry-run materialize into a throwaway worktree sharing the clone's
    object store. Commits use a fixed --date + identical tree/parent/message,
    so shas match a real materialize: {ok, tip} or {ok: False, reason}.

    DEVSTAT-1 (user 2026-11-02): the dry run checks out the whole omlx tree
    (~1.7k files, ~130 MiB) and replays every build patch - ~2 s of the
    ~3 s /dev/status answer, paid on every patches-page open, after every
    patch action and every 5 s during a build. Its result is a pure
    function of the inputs (same base, same diffs, same stored versions
    -> same shas), so a SUCCESSFUL answer is memoised on exactly those
    inputs. Failures are never cached: they can be transient (a git lock
    held by a running build)."""
    from . import devsrc as _ds
    try:
        key = _expected_tip_key(patches_to_apply, cfg)
    except Exception:          # no base yet / unreadable input: just run
        key = None
    if key is not None:
        with _EXP_LOCK:
            hit = _EXP_CACHE.get(key)
            if hit is not None:
                _EXP_CACHE.move_to_end(key)
                return copy.deepcopy(hit)
    r = _ds._expected_tip_run(patches_to_apply, cfg)
    if key is not None and r.get("ok"):
        with _EXP_LOCK:
            _EXP_CACHE[key] = copy.deepcopy(r)
            while len(_EXP_CACHE) > _EXP_CACHE_MAX:
                _EXP_CACHE.popitem(last=False)
    return r


_EXP_CACHE: "OrderedDict[tuple, dict]" = OrderedDict()
_EXP_CACHE_MAX = 8
_EXP_LOCK = threading.Lock()


def _expected_tip_key(patches_to_apply: list[dict], cfg: dict) -> tuple | None:
    """Everything a dry-run materialize reads: the clone, the base commit,
    each patch's id/version/diff content in order, and the patch store
    manifest (the version ladder may fall back to other stored versions,
    and adding a version rewrites the manifest)."""
    from . import devsrc as _ds
    base = _ds.base_sha_of(cfg)
    if not base:
        return None
    try:
        st = os.stat(_patches.PatchStore().manifest_path)
        store_fp = (st.st_mtime_ns, st.st_size)
    except OSError:
        store_fp = None
    pats = []
    for p in patches_to_apply:
        raw = p.get("diff_bytes") or b""
        if isinstance(raw, str):
            raw = raw.encode("utf-8", "surrogateescape")
        pats.append((p["id"], p.get("version", 0),
                     hashlib.sha256(raw).hexdigest()))
    return (os.path.realpath(_ds.src_path(cfg)), base, tuple(pats), store_fp)


def expected_tip_cache_clear() -> None:
    """Test seam: drop every memoised expected_tip answer."""
    with _EXP_LOCK:
        _EXP_CACHE.clear()


def _expected_tip_run(patches_to_apply: list[dict], cfg: dict) -> dict:
    from . import devsrc as _ds
    path = _ds.src_path(cfg)
    tmp = tempfile.mkdtemp(prefix="uplift-devsrc-exp-")
    exp_branch = f"{_ds.DEV_BRANCH_DEFAULT}-exp-{os.path.basename(tmp)}"
    try:
        _ds._git(["worktree", "add", "--detach", "-q", tmp], cwd=path)
        # distinct branch name + worktree path per invocation: the real
        # branch may be checked out in the main clone and concurrent
        # status polls must not collide on a shared temp branch name
        cfg2 = dict(cfg, src_path=tmp, formula_branch=exp_branch)
        r = _ds.materialize(patches_to_apply, cfg2)
        return r
    finally:
        _ds._git(["worktree", "remove", "--force", tmp], cwd=path, check=False)
        _ds._git(["branch", "-D", exp_branch], cwd=path, check=False)
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# Status + drift
# ---------------------------------------------------------------------------

def tree_of(path: str, ref: str) -> str | None:
    """The tree sha behind a commit ref (None for unknown/bad refs)."""
    from . import devsrc as _ds
    if not ref:
        return None
    proc = _ds._git(["rev-parse", "--verify", "--quiet", f"{ref}^{{tree}}"],
                cwd=path, check=False)
    sha = (proc.stdout or "").strip()
    return sha if re.fullmatch(r"[0-9a-f]{40}", sha) else None


def classify_build(path: str, built_sha: str | None, built_base: str | None,
                   exp: dict, patches_to_apply: list[dict],
                   residue_patches: list[dict] | None = None) -> dict:
    """BUILD-ZONE chip honesty (user-machine report, 2026-10-18): a sha mismatch
    between the installed build and the replayed expected tip is NOT
    automatically an alarm. Classify by CONTENT:

      needs_rebuild  enabled patch content is missing from the installed
                     build, or unexplained (hand) content sits in it —
                     only this state deserves the warning chip.
      build_ahead    every enabled patch is fully present and the build
                     merely carries RESIDUE from patches that left the
                     build set (a rescope/disable). Pressing Build drops
                     the leftovers; nothing is missing. Quiet hint, no
                     warning.
      version-fallback  an enabled patch is present as an OLDER saved
                     version (its newest one does not apply to these
                     sources, so Build chose the older one). Not a hand
                     edit, and Build will not fix it — the reason names
                     the patch and both versions (user-machine report 2026-10-29).
      neither        content-current — a sha gap caused by the base
                     advancing alone (base_stale covers it informationally).

    A failed replay (exp.ok False) changes nothing here: the build-time
    ladder/failure path reports that honestly when Build is pressed.

    Every return carries a plain-language `reason` (what was measured and
    what it means) so the dashboard can show it WITHOUT a hover and the
    router can log a warning when the build first stops being current."""
    if not exp.get("ok"):
        return {"needs_rebuild": False, "build_ahead": False,
                "build_state": "replay-failed",
                "reason": "the enabled patches do not apply onto the current "
                          "sources — a Build would stop and explain"}
    if not built_sha:
        return {"needs_rebuild": True, "build_ahead": False,
                "build_state": "never-built",
                "reason": "omlx-dev has not been built on this machine yet"}
    bt = tree_of(path, built_sha)
    et = tree_of(path, exp.get("tip") or "")
    if bt and et and bt == et:
        return {"needs_rebuild": False, "build_ahead": False,
                "build_state": "current",
                "reason": "the installed build carries exactly the enabled "
                          "build patches"}
    if not built_base:
        # unknown built base: stay strict on the sha (pre-BUILD-ZONE cfg)
        return {"needs_rebuild": built_sha != exp.get("tip"),
                "build_ahead": False, "build_state": "unknown-base",
                "reason": "this build predates build tracking — press Build "
                          "once to re-cut it from the current patches"}
    verdict = drift_check(path, built_base, built_sha,
                          patches_to_apply, residue_patches)
    if verdict.get("stale_patches"):
        # The build ladder had to fall back: this patch's newest saved
        # version does not apply onto the current sources, so an older one
        # was used. Say so, name the patch and both versions, and do NOT
        # promise that Build fixes it — it repeats the same choice.
        return {"needs_rebuild": False, "build_ahead": False,
                "build_state": "version-fallback",
                "reason": "the installed build uses an older saved version of "
                          + ", ".join(verdict["stale_patches"])
                          + " — the newer version does not apply to the "
                            "current omlx sources, so Build makes the same "
                            "choice again. Update that patch to the current "
                            "sources, or keep the older version on purpose"}
    if not verdict.get("complete"):
        return {"needs_rebuild": True, "build_ahead": False,
                "build_state": "missing-content",
                "reason": verdict.get("detail")
                          or "one or more enabled patches are not in the "
                             "installed build yet — press Build"}
    if verdict.get("hand"):
        return {"needs_rebuild": True, "build_ahead": False,
                "build_state": "hand-content",
                "reason": "the omlx sources carry changes no enabled patch "
                          "explains: "
                          + ", ".join(verdict["hand"][:5])
                          + " — press Build to cut them out of the build"}
    if verdict.get("residue"):
        return {"needs_rebuild": False, "build_ahead": True,
                "build_state": "ahead",
                "reason": verdict.get("detail")
                          or "the build still carries a patch that left the "
                             "build set — harmless, the next Build drops it"}
    # trees differ but no patch-relevant content moved: base advanced
    return {"needs_rebuild": False, "build_ahead": False,
            "build_state": "base-moved",
            "reason": "the sources advanced since this build; the enabled "
                      "patches are all present"}


def prune_stale_build_stamps(store=None, cfg: dict | None = None) -> dict:
    """BUILD-STAMP self-heal (user report 2026-10-19): the stamp an earlier
    build left in the store names a commit ON the uplift-dev branch, and a
    later build that cut the branch without that patch destroys the commit —
    but nothing rewrote the store until the next build ran, so the dashboard
    kept claiming 'applied to the omlx-dev build sources' for content the
    installed keg does not have. Verify every stamp against the branch at
    boot and record the honest absence, so a restart alone corrects the card
    (no rebuild, and never a rebuild started from here).

    Fail-safe in every unknown case: no dev.json, no clone, no branch, a git
    error it cannot classify -> change nothing. Returns {patch_id: action}.
    """
    from . import devsrc as _ds
    if cfg is None:
        cfg = _ds.load_config()
    if not cfg:
        return {}
    path = _ds.src_path(cfg)
    if not os.path.isdir(os.path.join(path, ".git")):
        return {}
    branch = cfg.get("formula_branch") or _ds.DEV_BRANCH_DEFAULT
    tip = _ds._rev_parse(branch, path)
    if not tip:
        return {}
    store = store or _patches.PatchStore()
    manifest = store.load()
    out: dict[str, str] = {}
    changed = False
    for p in manifest.get("patches", []):
        if not _patches.scope_touches_dev(_patches.patch_scope(p)):
            continue
        for ver in p.get("versions", []):
            rec = ver.get("dev_applied")
            sha = (rec or {}).get("sha")
            if not rec or not sha or sha == tip:
                continue     # never built here, or base-carried (no commit)
            if _ds._git(["cat-file", "-e", f"{sha}^{{commit}}"], cwd=path,
                    check=False).returncode != 0:
                gone = True                       # object pruned: not on it
            else:
                rc = _ds._git(["merge-base", "--is-ancestor", sha, tip],
                          cwd=path, check=False).returncode
                if rc == 0:
                    continue                      # the branch still carries it
                if rc != 1:
                    out[p.get("id", "?")] = "unknown"
                    continue                      # cannot prove — leave alone
                gone = True
            ver.pop("dev_applied", None)
            p["dev_absent"] = {
                "at": _patches.now_iso(), "kind": "stale",
                "reason": ("NOT in the current omlx-dev build — commit "
                           f"{sha[:12]} of the last recorded build is no "
                           "longer on this branch (a later build was cut "
                           "without this patch); the running server does "
                           "not contain it")}
            out[p.get("id", "?")] = "stale"
            changed = True
            break
    if changed:
        store.save(manifest)
    return out


def status(cfg: dict, patches_to_apply: list[dict] | None = None,
           residue_patches: list[dict] | None = None) -> dict:
    """Branch, tip, ahead/behind vs sync_ref, patch-commit list, and (when
    a patch set is given) materialization drift: someone committed to
    uplift-dev by hand, or the branch no longer matches the enabled set."""
    from . import devsrc as _ds
    path = _ds.src_path(cfg)
    branch = cfg.get("formula_branch") or _ds.DEV_BRANCH_DEFAULT
    if not os.path.isdir(os.path.join(path, ".git")):
        return {"installed": False,
                "reason": "dev-src clone missing — run omlx-uplift dev bootstrap"}
    try:
        base_sha = _ds.base_sha_of(cfg)   # DEV-7: pin-aware
    except _ds.DevsrcError as exc:
        return {"installed": True, "branch": branch, "reason": str(exc)}
    tip = _ds._rev_parse(branch, path)
    out = {"installed": True, "branch": branch, "tip": tip,
           "base": base_sha, "sync_ref": cfg["sync_ref"],
           "base_pin": (cfg.get("base_pin") or "").strip() or None}
    if tip and base_sha:
        out["ahead"] = _count_only_in(path, tip, base_sha) or 0
        out["behind"] = _count_only_in(path, base_sha, tip) or 0
        out["patch_commits"] = _patch_commits(path, base_sha, tip)
    if patches_to_apply is not None and tip and base_sha:
        out["drift"] = drift_check(path, base_sha, tip, patches_to_apply,
                                   residue_patches)
    return out


def _patch_commits(path: str, base_sha: str, tip: str) -> list[dict]:
    """The patch(id, v) set carried by base..tip (newest first)."""
    from . import devsrc as _ds
    proc = _ds._git(["log", "--reverse", "--format=%H%x00%s",
                 f"{base_sha}..{tip}"], cwd=path)
    out = []
    for line in proc.stdout.splitlines():
        sha, _, subject = line.partition("\x00")
        m = _ds._PATCH_SUBJECT_RE.match(subject or "")
        if m:
            out.append({"sha": sha, "id": m.group(1), "v": int(m.group(2))})
    return out


def _merge_base(a: str, b: str, cwd: str) -> str | None:
    from . import devsrc as _ds
    proc = _ds._git(["merge-base", a, b], cwd=cwd, check=False)
    sha = proc.stdout.strip()
    if proc.returncode == 0 and re.fullmatch(r"[0-9a-f]{40}", sha or ""):
        return sha
    return None


def _patch_in_base(path: str, cut: str, files: list[dict]) -> bool:
    """True when EVERY added line of the parsed patch already exists in
    the tree at `cut` — the content-level mirror of materialize's 'no
    diff after apply -> skip' (a since-merged patch). Deliberately
    conservative: any missing line or unreadable file -> False (expect it,
    keep drift honest)."""
    from . import devsrc as _ds
    cache: dict[str, set[str] | None] = {}
    any_file = False
    for fp in files:
        rel = fp["path"]
        if rel not in cache:
            proc = _ds._git(["show", f"{cut}:{rel}"], cwd=path, check=False)
            cache[rel] = (set(proc.stdout.splitlines())
                          if proc.returncode == 0 else None)
        base_lines = cache[rel]
        if base_lines is None:
            return False
        any_file = True
        added = _added_lines(fp)
        if not added or not added <= base_lines:
            return False
    return any_file


def drift_check(path: str, base_sha: str, tip: str,
                patches_to_apply: list[dict],
                residue_patches: list[dict] | None = None) -> dict:
    """Compare the branch content (base..tip) against the expected patch
    set. Content-level, so commit-date noise never false-alarms: a file or
    added-line the patches do not account for -> drift.

    The diff base is merge-base(base, tip), NOT base itself: once the sync
    ref moves past the commit the branch was cut from (auto-update pulled,
    or just time passing before a rebuild), diffing the NEW tip against the
    OLD branch tip shows every upstream commit in between as 'touched
    outside the patch set' — a false DRIFT on a perfectly clean branch.
    merge-base IS the commit the branch actually grew from, so the diff
    contains exactly the patch commits + any hand commits.

    A patch whose ADDED lines already exist in the cut base is also excluded
    from the expectation: materialize commits nothing for it (an upstream-
    merged patch lands as skipped/already-present), so expecting its lines
    on the branch would false-alarm 'expected content missing'.

    BUILD-ZONE honesty (user-machine report, 2026-10-18): residue_patches are the
    stored diffs of patches NOT in the enabled build set (disabled, retired,
    or rescoped away — e.g. a curated 'both' patch that became runtime).
    Extra content they explain is RESIDUE: the next Build drops it, nothing
    is broken, so it must not light the DRIFT 'edited by hand?' warning.
    Only unexplained extras are hand content -> real drift. The structured
    lists (missing/changed/extra/residue/hand/complete) drive the
    needs_rebuild vs build_ahead classification in classify_build()."""
    from . import devsrc as _ds
    from . import diffapply

    cut = _merge_base(base_sha, tip, path) or base_sha
    diff = _ds._git(["diff", f"{cut}..{tip}"], cwd=path).stdout.encode()
    expected: dict[str, set[str]] = {}
    owner: dict[str, set[str]] = {}        # path -> ids of patches adding to it
    patch_paths: dict[str, set[str]] = {}  # patch id -> its expected paths
    for p in patches_to_apply:
        ep = diffapply.parse_diff(p["diff_bytes"])
        if not ep["ok"]:
            return {"drift": True, "complete": False,
                    "detail": f"stored diff of {p['id']} is "
                             "unparseable"}
        if _patch_in_base(path, cut, ep["files"]):
            continue
        for fp in ep["files"]:
            expected.setdefault(fp["path"], set()).update(_added_lines(fp))
            owner.setdefault(fp["path"], set()).add(p["id"])
            patch_paths.setdefault(p["id"], set()).add(fp["path"])
    vocab: dict[str, set[str]] = {}
    alt: dict[str, set[str]] = {}          # lines of a non-wanted VERSION
    alt_names: dict[str, str] = {}         # path -> "id (built vN, vM wanted)"
    alt_lines: dict[str, dict[str, set[str]]] = {}   # patch id -> path -> lines
    alt_label: dict[str, str] = {}         # patch id -> the same label
    for rp in residue_patches or []:
        try:
            ep = diffapply.parse_diff(rp.get("diff_bytes") or b"")
        except Exception:
            continue
        if not ep.get("ok"):
            continue
        is_alt = bool(rp.get("alternate_version"))
        if is_alt:
            label = ("%s (built v%s, v%s enabled)"
                     % (rp.get("id"), rp.get("version"),
                        rp.get("wanted_version")))
            alt_label[rp.get("id")] = label
        for fp in ep["files"]:
            (alt if is_alt else vocab).setdefault(
                fp["path"], set()).update(_added_lines(fp))
            if is_alt:
                alt_names.setdefault(fp["path"], label)
                alt_lines.setdefault(rp.get("id"), {}).setdefault(
                    fp["path"], set()).update(_added_lines(fp))
    actual = diffapply.parse_diff(diff) if diff.strip() else {"ok": True, "files": []}
    if not actual.get("ok"):
        return {"drift": True, "complete": False,
                "detail": f"branch diff unparseable: {actual.get('reason')}"}
    actual_map = {fp["path"]: set(_added_lines(fp)) for fp in actual["files"]}
    missing = sorted(set(expected) - set(actual_map))
    changed = sorted(p for p in set(expected) & set(actual_map)
                     if expected[p] - actual_map[p])
    extra = sorted(p for p in set(actual_map) - set(expected))
    # an unpatch commit that only DELETES adds no lines -> catch via paths too
    residue, hand, stale = [], [], []
    stale_labels: dict[str, None] = {}

    # WHICH VERSION IS THE TREE ACTUALLY CARRYING? A version fallback explains
    # the wanted version's ABSENCE, not only its surplus: v2 is enabled but only
    # v1 applies onto these sources, so the branch carries v1 and v2's added
    # lines are missing by the ladder's own choice. Listing those files as
    # "branch content differs from stored patches" blames the operator for it
    # (user-machine report 2026-10-29: five i18n files appeared that way inside the very
    # same verdict that said "built from an older saved version"). The excuse is
    # only granted once the older version is PROVEN to be what the tree holds —
    # every line it adds must be present — so a patch that merely has a newer
    # candidate stored cannot hide genuinely missing content behind this.
    fell_back: set[str] = set()
    for pid, files in alt_lines.items():
        if pid not in patch_paths:
            continue
        if any(not (lines - actual_map.get(fp_path, set()))
               for fp_path, lines in files.items()):
            fell_back.add(pid)
    if fell_back:
        fb = {q for q in missing + changed if owner.get(q, set()) & fell_back}
        if fb:
            missing = [q for q in missing if q not in fb]
            changed = [q for q in changed if q not in fb]
            stale.extend(sorted(fb))
            for q in sorted(fb):
                for pid in sorted(owner.get(q, set()) & fell_back):
                    stale_labels.setdefault(alt_label.get(pid, pid), None)

    def _bucket(p: str, beyond: set[str]) -> None:
        """Sort content the enabled set does not explain into the three
        honest causes: another patch left behind (residue), an older saved
        version of a patch that IS enabled (stale version), or nothing at
        all (hand edit)."""
        covered = vocab.get(p, set())
        if not beyond - covered:
            residue.append(p)
        elif not beyond - covered - alt.get(p, set()):
            stale.append(p)
            if p in alt_names:
                stale_labels.setdefault(alt_names[p], None)
        else:
            hand.append(p)

    for p in extra:
        _bucket(p, actual_map[p])
    # SURPLUS lines on paths an enabled patch also touches: residue from a
    # rescoped patch sharing files with an enabled one must not hide behind
    # the per-path expectation (user-machine shape), and anything on those files
    # explained by neither is hand content.
    for p in set(expected) & set(actual_map):
        beyond = actual_map[p] - expected[p]
        if not beyond:
            continue
        _bucket(p, beyond)
    residue.sort()
    hand.sort()
    stale.sort()
    drift = bool(missing or changed or hand)
    complete = not missing and not changed
    detail = []
    if missing:
        detail.append("enabled patch content missing from branch: "
                      + ", ".join(missing[:5]))
    if changed:
        detail.append("branch content differs from stored patches: "
                      + ", ".join(changed[:5]))
    if hand:
        detail.append("touched outside the patch set (hand commit?): "
                      + ", ".join(hand[:5]))
    if stale_labels:
        detail.append("built from an older saved version: "
                      + ", ".join(list(stale_labels)[:5]))
    if residue:
        detail.append("still carries retired patch content (next Build "
                      "drops it): " + ", ".join(residue[:5]))
    return {"drift": drift, "complete": complete, "detail": "; ".join(detail) or "clean",
            "missing": missing, "changed": changed, "extra": extra,
            "residue": residue, "hand": hand, "stale": stale,
            "stale_patches": sorted(stale_labels)}


def _added_lines(filepatch: dict) -> set[str]:
    lines: set[str] = set()
    for hunk in filepatch.get("hunks", []):
        for op, text, _eol in hunk.get("lines", []):
            if op == "+":
                lines.add(text.strip())
    return lines

