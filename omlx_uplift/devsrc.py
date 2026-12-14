"""dev-src repository manager (DEV-2).

Uplift owns a local omlx clone at ``~/.omlx/uplift/dev-src`` plus config at
``~/.omlx/uplift/dev.json``. The ``uplift-dev`` branch carries the enabled
build-scope patch set as commits (one commit per patch) on top of the
configured ``sync_ref``; the omlx-dev Homebrew formula (DEV-3) builds from
that branch tip and nothing else — uncommitted changes are invisible to
brew by design (DEV-context decision 2).

Pure git + stdlib (subprocess), testable against tiny local fixture repos —
no Homebrew, no network needed by tests. Never fetch a URL not in config.
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path

from . import patches as _patches

_log = logging.getLogger("omlx_uplift.devsrc")

DEV_BRANCH_DEFAULT = "uplift-dev"
ATTRIBUTION_LINE = ("Made under human guidelines with free tokens from "
                    "local oMLX inference server")
_PATCH_SUBJECT_RE = re.compile(r"^patch\(([^)]+)\): v(\d+)")


# ---------------------------------------------------------------------------
# Config (~/.omlx/uplift/dev.json)
# ---------------------------------------------------------------------------

def dev_json_path(base_dir: str | None = None) -> str:
    base = base_dir or _patches.default_base_dir()
    return os.path.join(base, "dev.json")


def load_config(base_dir: str | None = None) -> dict | None:
    """dev.json contents, or None when absent/unreadable (never raises).

    With an explicit base_dir, reads exactly that dir. Without one, the
    env/canonical base is tried first, then the standard coexistence
    layout (~/.omlx-dev/uplift): bootstrap may have run in a shell whose
    OMLX_BASE_PATH differed from this process's — dev.json must still be
    found (user-machine split, 2026-09-24)."""
    if base_dir is not None:
        try:
            with open(dev_json_path(base_dir), "r", encoding="utf-8") as fh:
                data = json.load(fh)
            return data if isinstance(data, dict) else None
        except (OSError, ValueError):
            return None
    bases = [None]  # default: _patches.default_base_dir() (env-aware)
    env_base = os.environ.get("OMLX_BASE_PATH")
    if env_base:
        # a bare shell run wrote it under the canonical dir
        bases.append(os.path.expanduser(os.path.join("~", ".omlx", "uplift")))
    else:
        # a bootstrap inside the dev env wrote it under the dev base
        bases.append(os.path.join(
            os.path.expanduser(RUNTIME_DEFAULTS["base_path"]), "uplift"))
    for b in bases:
        try:
            with open(dev_json_path(b), "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                return data
        except (OSError, ValueError):
            continue
    return None


def save_config(cfg: dict, base_dir: str | None = None) -> str:
    """Atomic write; returns the path. Keys stay as given — DEV-3/DEV-4
    extend the same file (port, base_path, share, built_sha)."""
    base = base_dir or _patches.default_base_dir()
    os.makedirs(base, exist_ok=True)
    path = os.path.join(base, "dev.json")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, indent=2)
        fh.write("\n")
    os.replace(tmp, path)
    return path


# ---------------------------------------------------------------------------
# git plumbing (subprocess, stdlib-only)
# ---------------------------------------------------------------------------

class DevsrcError(RuntimeError):
    """A git operation failed or a safety guard refused to act."""


# GIT-1: git in a server-started process must NEVER wait on a human.
# A credential-protected origin whose agent can't answer makes git prompt
# (terminal or askpass), and in a daemon with no usable tty that hangs the
# calling thread indefinitely. GIT_TERMINAL_PROMPT=0 turns the prompt into
# an instant failure; GIT_ASKPASS=echo kills helper popups the same way.
# The timeout is generous — clone/fetch of the real omlx history is
# minutes on first bootstrap — but finite.
GIT_TIMEOUT_S = 900.0


def _git(args: list[str], cwd: str | None = None,
        check: bool = True,
        timeout: float | None = None) -> subprocess.CompletedProcess:
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_ASKPASS="echo")
    tmo = timeout if timeout is not None else GIT_TIMEOUT_S
    try:
        proc = subprocess.run(["git"] + args, cwd=cwd,
                              capture_output=True, text=True,
                              timeout=tmo, env=env)
    except subprocess.TimeoutExpired as exc:
        detail = f"git {' '.join(args)} timed out after {tmo:.0f}s"
        if check:
            raise DevsrcError(detail) from exc
        return subprocess.CompletedProcess(["git"] + args, returncode=124,
                                           stdout="", stderr=detail)
    if check and proc.returncode != 0:
        raise DevsrcError(
            f"git {' '.join(args)} failed ({proc.returncode}): "
            f"{proc.stderr.strip() or proc.stdout.strip()}")
    return proc


def _rev_parse(rev: str, cwd: str) -> str | None:
    proc = _git(["rev-parse", "--verify", "--quiet", rev], cwd=cwd,
                check=False)
    return proc.stdout.strip() or None


# ---------------------------------------------------------------------------
# Origin detection (DEV-context decision 5)
# ---------------------------------------------------------------------------

UPSTREAM_CANONICAL = "https://github.com/jundot/omlx.git"


def _normalize_git_url(url: str) -> str:
    url = url.strip()
    if url.endswith("/"):
        url = url[:-1]
    if not url.endswith(".git"):
        url += ".git"
    return url


def _same_url(a: str, b: str) -> bool:
    def canon(u: str) -> str:
        u = (u or "").strip().rstrip("/")
        if u.endswith(".git"):
            u = u[:-4]
        for prefix in ("https://", "http://", "ssh://", "git://", "git@"):
            if u.startswith(prefix):
                u = u[len(prefix):]
                break
        if u.startswith("github.com:"):
            u = "github.com/" + u[len("github.com:"):]
        return u.lower()
    return bool(a) and bool(b) and canon(a) == canon(b)


def _tap_abs_path(rel: str, tap: str) -> str | None:
    """ruby_source_path is relative to the tap clone — resolve it.
    'jundot/omlx' -> <brew --repository>/Library/Taps/jundot/homebrew-omlx"""
    if not rel or not tap or os.path.isabs(rel):
        return rel or None
    user, _, name = tap.partition("/")
    if not name:
        return None
    try:
        repo = subprocess.run(["brew", "--repository"], capture_output=True,
                              text=True, timeout=15).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return None
    if not repo:
        return None
    return os.path.join(repo, "Library", "Taps", user, f"homebrew-{name}", rel)


def _formula_head_url(formula: str = "omlx") -> tuple[str, str] | None:
    """head URL of an installed formula AS WRITTEN IN ITS TAP. This brew
    version's `info --json` omits the 'head' field entirely, so ask the
    JSON only WHERE the ruby source lives (ruby_source_path) and read the
    head line from the file — no shell, no eval of ruby."""
    try:
        proc = subprocess.run(
            ["brew", "info", "--json=v2", "--formula", formula],
            capture_output=True, text=True, timeout=60)
        if proc.returncode != 0:
            return None
        f = (json.loads(proc.stdout).get("formulae") or [{}])[0]
        src = f.get("ruby_source_path") or ""
        tap = f.get("tap") or "installed formula"
        src = _tap_abs_path(src, f.get("tap") or "")
        if not src or not os.path.isfile(src):
            return None
        with open(src, encoding="utf-8") as fh:
            for line in fh:
                m = re.match(r'\s*head\s+"([^"]+)"', line)
                if m:
                    return (m.group(1), f"installed formula {formula} "
                                        f"(tap {tap})")
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    return None


def detect_origin(src_hint: str | None = None) -> dict:
    """Best-effort origin URL, in priority order (user rule 2026-09-24):
    1. --src checkout, ONLY when explicitly given
    2. head URL of the installed omlx formula, read from its tap source
    3. canonical jundot/omlx
    A checkout in $HOME is deliberately NEVER probed implicitly: the tap
    is where omlx was installed FROM, random clones in the user's home are
    not the upstream default.
    Returns {origin, source} — the caller CONFIRMS before storing."""
    if src_hint and os.path.isdir(os.path.join(src_hint, ".git")):
        proc = _git(["remote", "get-url", "origin"], cwd=src_hint,
                    check=False)
        if proc.returncode == 0 and proc.stdout.strip():
            return {"origin": _normalize_git_url(proc.stdout.strip()),
                    "source": f"checkout {src_hint}"}
    found = _formula_head_url("omlx")
    if found:
        return {"origin": _normalize_git_url(found[0]), "source": found[1]}
    return {"origin": _normalize_git_url(UPSTREAM_CANONICAL),
            "source": "fallback (canonical upstream)"}


# ---------------------------------------------------------------------------
# Clone management
# ---------------------------------------------------------------------------

def src_path(cfg: dict) -> str:
    return os.path.expanduser(cfg.get("src_path")
                              or os.path.join(_patches.default_base_dir(),
                                              "dev-src"))


def ensure_clone(cfg: dict) -> str:
    """Create/validate the dev-src clone; remotes pinned to config.
    Drift guard: actual origin != config origin -> refuse (DEV-context 5).
    Returns the clone path."""
    path = src_path(cfg)
    if not os.path.isdir(os.path.join(path, ".git")):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        _log.info("devsrc: cloning %s -> %s", cfg["origin"], path)
        # FULL clone, deliberately NOT --filter=blob:none: brew clones
        # this repo over file:// and a local promisor cannot lazy-serve
        # missing blobs (git: 'lazy fetching disabled' -> clone exit 128).
        _git(["clone", cfg["origin"], path])
    # self-heal an earlier blobless clone in place (uplift <DEV-3 created
    # those): drop the filter, refetch complete objects, then brew can clone
    promisor = _git(["config", "--local", "remote.origin.promisor"],
                    cwd=path, check=False).stdout.strip()
    if promisor == "true":
        _log.info("devsrc: converting blobless clone to full clone")
        _git(["config", "--local", "--unset-all", "remote.origin.promisor"],
             cwd=path)
        _git(["config", "--local", "--unset-all",
              "remote.origin.partialclonefilter"], cwd=path)
        _git(["fetch", "--refetch", "origin"], cwd=path)
    # drift guard BEFORE touching remotes: never fetch a URL not in config
    actual = _git(["remote", "get-url", "origin"], cwd=path,
                  check=False).stdout.strip()
    if actual and not _same_url(actual, cfg["origin"]):
        raise DevsrcError(
            f"dev-src origin drifted: the clone says {actual!r} but "
            f"dev.json says {cfg['origin']!r} — fix one of them; uplift "
            "refuses to fetch either")
    if not actual:
        _git(["remote", "add", "origin", cfg["origin"]], cwd=path)
    elif not _same_url(actual, cfg["origin"]):
        _git(["remote", "set-url", "origin", cfg["origin"]], cwd=path)
    up = cfg.get("upstream")
    if up:
        cur_up = _git(["remote", "get-url", "upstream"], cwd=path,
                      check=False).stdout.strip()
        if not cur_up:
            _git(["remote", "add", "upstream", up], cwd=path)
        elif not _same_url(cur_up, up):
            _git(["remote", "set-url", "upstream", up], cwd=path)
    return path


def worktree_clean(path: str) -> bool:
    proc = _git(["status", "--porcelain"], cwd=path, check=False)
    return not proc.stdout.strip()


def _sync_parts(cfg: dict) -> tuple[str, str]:
    remote, _, ref = (cfg.get("sync_ref") or "").partition("/")
    if not remote or not ref:
        raise DevsrcError(f"sync_ref must be <remote>/<ref>: "
                          f"{cfg.get('sync_ref')!r}")
    return remote, ref


def fetch_sync_ref(cfg: dict) -> None:
    """Fetch ONLY the configured sync ref (never arbitrary URLs)."""
    path = src_path(cfg)
    remote, ref = _sync_parts(cfg)
    remotes = _git(["remote"], cwd=path, check=False).stdout.split()
    if remote not in remotes:
        raise DevsrcError(f"sync_ref remote {remote!r} is not configured in "
                          "dev-src — run omlx-uplift dev reconfigure")
    _git(["fetch", "--quiet", remote, f"+{ref}:refs/remotes/{remote}/{ref}"],
         cwd=path)


# ---------------------------------------------------------------------------
# Base pin (DEV-7): what omlx-dev re-cuts uplift-dev FROM
# ---------------------------------------------------------------------------

def base_sha_of(cfg: dict) -> str | None:
    """The commit the materializer must use as base. Default (no pin):
    tip of the sync ref — 'follow upstream HEAD' (DEC-1: this never
    consulted the vanilla keg and does not; a sync-ref fetch refreshes
    it). With cfg['base_pin'] set, that exact
    commit is the base until the pin is cleared."""
    pin = (cfg.get("base_pin") or "").strip()
    path = src_path(cfg)
    if pin:
        # ^{commit}: rev-parse of a well-formed but absent 40-char hex
        # returns the string itself — peel to a real commit object or fail
        sha = _rev_parse(pin + "^{commit}", path)
        if not sha:
            raise DevsrcError(
                f"base pin {pin!r} is not a commit in dev-src — fetch it "
                "(the dashboard commit list is bounded; older commits may "
                "need: git -C <dev-src> fetch)")
        return sha
    remote, ref = _sync_parts(cfg)
    return _rev_parse(f"refs/remotes/{remote}/{ref}", path)


def pin_regate_hint(cfg: dict, failed_pids: list) -> str | None:
    """One actionable line when catalog re-gates fail while the base is
    pinned (user report 2026-12-14). The catalog is global: once a patch is
    rebased onto a newer upstream it can NEVER land on an older pinned
    base, so the scary per-patch 'context mismatch' lines have one shared
    cause and one shared fix. None when the pin cannot explain it."""
    pin = (cfg.get("base_pin") or "").strip()
    if not pin or not failed_pids:
        return None
    return ("note: base is pinned to %s (dev.json base_pin) - %d catalog "
            "update(s) target a newer upstream and cannot land on a pinned "
            "base; adopt them with: omlx-uplift dev upgrade --unpin"
            % (pin[:12], len(failed_pids)))


def _drift_quiet_ids(manifest: dict) -> set:
    """Row ids whose re-gate FAILURE is steady state, not a build event:
    disabled rows (the user opted out) and retired/obsolete rows (a merged
    PR's live diff can never forward-gate onto a base that already carries
    it — an upstreamed row would reprint 'source re-gate failed' on every
    build until removed; user report 2026-12-14). Console-quiet; the file
    log keeps the detail, and the UPSTREAMED note stays the visible cue."""
    return {q.get("id") for q in (manifest.get("patches") or [])
            if not q.get("enabled") or q.get("state") == "obsolete"}


def recent_commits(cfg: dict, limit: int = 50) -> list[dict]:
    """Bounded `git log` for the base-root chooser (DEV-7): short hash +
    subject, newest first, from the sync ref (the line the user follows).
    Falls back to HEAD when the sync ref was never fetched so the chooser
    is never empty."""
    path = src_path(cfg)
    try:
        remote, ref = _sync_parts(cfg)
        refname = f"refs/remotes/{remote}/{ref}"
    except DevsrcError:
        refname = "HEAD"
    if not _rev_parse(refname, path):
        refname = "HEAD"
    proc = _git(["log", f"--max-count={max(1, min(int(limit), 200))}",
                 "--format=%H%x00%h%x00%s", refname], cwd=path, check=False)
    out = []
    for line in proc.stdout.splitlines():
        sha, _, rest = line.partition("\x00")
        short, _, subject = rest.partition("\x00")
        if sha:
            out.append({"sha": sha, "short": short, "subject": subject})
    return out


# ---------------------------------------------------------------------------
# Materialization — enabled build patches -> commits on uplift-dev
# ---------------------------------------------------------------------------

def _commit_message(pid: str, v: int) -> str:
    return (f"patch({pid}): v{v} — uplift build-scope patch\n\n"
            f"{ATTRIBUTION_LINE}\n")


def _apply_one(path: str, pid: str, v: int, diff_bytes: bytes) -> dict:
    """Apply one stored diff into the worktree (strict). Raises on failure;
    a throwaway backup dir keeps diffapply happy — git owns the originals.
    PROCESS-LOG-1: returns diffapply's result so materialize can record HOW
    the patch landed (files touched) — 'applied' with no evidence was the
    same blind spot as the keg-side log had."""
    from . import diffapply

    tmp = tempfile.mkdtemp(prefix="uplift-devsrc-bak-")
    try:
        res = diffapply.apply_diff(diff_bytes, path, tmp, reverse=False)
    finally:
        import shutil

        shutil.rmtree(tmp, ignore_errors=True)
    if not res.get("ok"):
        fails = [f for f in res.get("files", []) if f.get("status") == "fail"]
        detail = "; ".join(f"{f['path']}" for f in fails[:5]) or res.get("reason")
        raise DevsrcError(f"build patch {pid} v{v} does not apply onto the "
                          f"sync base: {detail}")
    return res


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
    anc = _git(["merge-base", "--is-ancestor", ref, other], cwd=repo,
               check=False)
    if not anc.returncode:
        return 0
    proc = _git(["rev-list", "--count", f"{other}..{ref}"], cwd=repo,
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
    tried = [wanted_v]
    try:
        ares = _apply_one(path, pid, wanted_v, wanted_bytes)
        return wanted_v, wanted_bytes, None, tried, ares
    except DevsrcError as exc:
        first_exc = exc
    for a in _alternate_versions(store, pid, wanted_v, base_sha, path):
        if a["v"] in tried:
            continue
        tried.append(a["v"])
        try:
            ares = _apply_one(path, pid, a["v"], a["diff_bytes"])
        except DevsrcError:
            _log.warning("devsrc: %s v%s also fails onto base %s",
                         pid, a["v"], base_sha[:12])
            continue
        _log.warning(
            "devsrc: %s v%s does not apply onto base %s — building v%s "
            "instead (%s)", pid, wanted_v, base_sha[:12], a["v"],
            _tested_phrase(a))
        return a["v"], a["diff_bytes"], wanted_v, tried, ares
    # ladder exhausted: ask the human (CLI only), else abort the pass
    decision = None
    if on_patch_failure:
        decision = on_patch_failure(pid, str(first_exc), tried)
    if decision == "skip":
        _log.warning("devsrc: %s SKIPPED this build — no stored version "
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
            raise DevsrcError(f"{first_exc} - fix: {hint}") from first_exc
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
    from . import patches as _patches_mod

    path = src_path(cfg)
    branch = cfg.get("formula_branch") or DEV_BRANCH_DEFAULT
    try:
        # DEV-7: base is the pin when set, else the sync-ref tip
        base_sha = base_sha_of(cfg)
    except DevsrcError as exc:
        return {"ok": False, "reason": str(exc)}
    if not base_sha:
        return {"ok": False,
                "reason": f"sync ref {cfg['sync_ref']} is not fetched — run "
                          "devsrc.fetch_sync_ref first"}
    prev_tip = _rev_parse(branch, path)
    cur_branch = _git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=path,
                      check=False).stdout.strip()

    _git(["checkout", "-q", "-B", branch, base_sha], cwd=path)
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
            except DevsrcError as exc:
                hint = _pass_collision_suffix(patches_to_apply, pidx)
                if hint:
                    raise DevsrcError(f"{exc}{hint}") from exc
                raise
            nfiles = len(ares.get("files") or [])
            _git(["add", "-A"], cwd=path)
            if _git(["diff", "--cached", "--quiet"], cwd=path,
                    check=False).returncode == 0:
                _log.info("devsrc: patch %s already present on base — no commit",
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
                 "-m", _commit_message(pid, v)],
                cwd=path, capture_output=True, text=True, env=env)
            if proc.returncode != 0:
                raise DevsrcError(f"git commit failed: "
                                  f"{proc.stderr.strip() or proc.stdout}")
            c = {"id": pid, "v": v, "files": nfiles,
                 "sha": _git(["rev-parse", "HEAD"], cwd=path).stdout.strip()}
            if fallback_from is not None:
                c["fallback_from"] = fallback_from
                c["tried"] = tried
            commits.append(c)
        tip = _git(["rev-parse", "HEAD"], cwd=path).stdout.strip()
    except DevsrcError as exc:
        # abort: restore the branch to its previous tip (or drop a fresh one)
        # LOG-2: the abort reason went only into the returned dict (console);
        # the dev-install.log the CLI points at for 'investigation' stayed
        # empty for the one failure class that matters most.
        _log.warning("devsrc: materialize aborted: %s", exc)
        if prev_tip:
            _git(["checkout", "-q", "-B", branch, prev_tip], cwd=path,
                 check=False)
        else:
            _git(["checkout", "-q", "-B", branch, base_sha], cwd=path,
                 check=False)
        _git(["clean", "-qffd"], cwd=path, check=False)
        _git(["reset", "--hard", "-q"], cwd=path, check=False)
        if cur_branch and cur_branch != branch:
            _git(["checkout", "-q", cur_branch], cwd=path, check=False)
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
    path = src_path(cfg)
    branch = cfg.get("formula_branch") or DEV_BRANCH_DEFAULT
    if _rev_parse(branch, path):
        return None
    # DEV-7: honor a base pin at bootstrap seed time too (materialize owns
    # every later re-cut)
    base_sha = base_sha_of(cfg)
    if not base_sha:
        raise DevsrcError(f"sync ref {cfg.get('sync_ref')!r} is not fetched")
    _git(["branch", branch, base_sha], cwd=path)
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
    r = _expected_tip_run(patches_to_apply, cfg)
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
    base = base_sha_of(cfg)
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
    return (os.path.realpath(src_path(cfg)), base, tuple(pats), store_fp)


def expected_tip_cache_clear() -> None:
    """Test seam: drop every memoised expected_tip answer."""
    with _EXP_LOCK:
        _EXP_CACHE.clear()


def _expected_tip_run(patches_to_apply: list[dict], cfg: dict) -> dict:
    path = src_path(cfg)
    tmp = tempfile.mkdtemp(prefix="uplift-devsrc-exp-")
    exp_branch = f"{DEV_BRANCH_DEFAULT}-exp-{os.path.basename(tmp)}"
    try:
        _git(["worktree", "add", "--detach", "-q", tmp], cwd=path)
        # distinct branch name + worktree path per invocation: the real
        # branch may be checked out in the main clone and concurrent
        # status polls must not collide on a shared temp branch name
        cfg2 = dict(cfg, src_path=tmp, formula_branch=exp_branch)
        r = materialize(patches_to_apply, cfg2)
        return r
    finally:
        _git(["worktree", "remove", "--force", tmp], cwd=path, check=False)
        _git(["branch", "-D", exp_branch], cwd=path, check=False)
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# Status + drift
# ---------------------------------------------------------------------------

def tree_of(path: str, ref: str) -> str | None:
    """The tree sha behind a commit ref (None for unknown/bad refs)."""
    if not ref:
        return None
    proc = _git(["rev-parse", "--verify", "--quiet", f"{ref}^{{tree}}"],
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
    if cfg is None:
        cfg = load_config()
    if not cfg:
        return {}
    path = src_path(cfg)
    if not os.path.isdir(os.path.join(path, ".git")):
        return {}
    branch = cfg.get("formula_branch") or DEV_BRANCH_DEFAULT
    tip = _rev_parse(branch, path)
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
            if _git(["cat-file", "-e", f"{sha}^{{commit}}"], cwd=path,
                    check=False).returncode != 0:
                gone = True                       # object pruned: not on it
            else:
                rc = _git(["merge-base", "--is-ancestor", sha, tip],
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
    path = src_path(cfg)
    branch = cfg.get("formula_branch") or DEV_BRANCH_DEFAULT
    if not os.path.isdir(os.path.join(path, ".git")):
        return {"installed": False,
                "reason": "dev-src clone missing — run omlx-uplift dev bootstrap"}
    try:
        base_sha = base_sha_of(cfg)   # DEV-7: pin-aware
    except DevsrcError as exc:
        return {"installed": True, "branch": branch, "reason": str(exc)}
    tip = _rev_parse(branch, path)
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
    proc = _git(["log", "--reverse", "--format=%H%x00%s",
                 f"{base_sha}..{tip}"], cwd=path)
    out = []
    for line in proc.stdout.splitlines():
        sha, _, subject = line.partition("\x00")
        m = _PATCH_SUBJECT_RE.match(subject or "")
        if m:
            out.append({"sha": sha, "id": m.group(1), "v": int(m.group(2))})
    return out


def _merge_base(a: str, b: str, cwd: str) -> str | None:
    proc = _git(["merge-base", a, b], cwd=cwd, check=False)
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
    cache: dict[str, set[str] | None] = {}
    any_file = False
    for fp in files:
        rel = fp["path"]
        if rel not in cache:
            proc = _git(["show", f"{cut}:{rel}"], cwd=path, check=False)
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
    from . import diffapply

    cut = _merge_base(base_sha, tip, path) or base_sha
    diff = _git(["diff", f"{cut}..{tip}"], cwd=path).stdout.encode()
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


# ---------------------------------------------------------------------------
# install questionnaire (DEV-2 CLI) — repo part only; DEV-4 owns runtime
# ---------------------------------------------------------------------------

# Metal toolchain probe timing (user laptop handoff 2026-11-21): the compiler
# ships as a lazily mounted cryptex disk image that idle-detaches. The
# first `xcrun metal` after a detach TRIGGERS the async mount but gives
# up in ~2 s; the mount itself took ~60 s to complete. The headless
# pre-flight polls within this budget so a dashboard build waits for
# the mount instead of dying on the formula guard 9 s into brew.
_METAL_PROBE_TIMEOUT_S = 20.0
_METAL_MOUNT_BUDGET_S = 90.0
_METAL_MOUNT_POLL_S = 5.0


def _metal_compiler_ok() -> bool:
    """Only RUNNING the compiler agrees with whether the build will work:
    since Xcode 26 `xcrun -f metal` finds a shim that lies (the tap
    formula says the same). Non-macOS boxes (CI) have nothing to check.
    Bounded: a stuck xcrun must never hang the build worker."""
    import subprocess
    import sys

    if sys.platform != "darwin":
        return True
    try:
        return subprocess.run(["/usr/bin/xcrun", "metal", "--version"],
                              capture_output=True,
                              timeout=_METAL_PROBE_TIMEOUT_S).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _xcode_usable() -> bool:
    import subprocess

    try:
        return subprocess.run(["xcodebuild", "-version"],
                              capture_output=True).returncode == 0
    except OSError:
        return False


def _offer_metal_toolchain() -> bool:
    """Custom kernels need the Metal compiler. When it is missing, help
    the user install it now instead of letting the build die on it minutes
    later. True = toolchain is ready (or nothing to do)."""
    print("note: custom kernels compile with the Metal toolchain: full "
          "Xcode plus the\nseparate component download "
          "'xcodebuild -downloadComponent MetalToolchain'.")
    if _metal_compiler_ok():
        print("      Metal compiler found on this Mac — kernels will "
              "build.")
        return True
    print("      The compiler is NOT working on this Mac yet.")
    ans = ask("      set it up now? [Y/n] ").strip().lower()
    if ans.startswith("n"):
        print("      OK — until the toolchain is in, the kernel build "
              "cannot succeed\n      (it needs several GB of Xcode "
              "download first).")
        return False
    import subprocess

    if _xcode_usable():
        print("      running: xcodebuild -downloadComponent "
              "MetalToolchain  (large download)")
        try:
            subprocess.run(["xcodebuild", "-downloadComponent",
                            "MetalToolchain"])
        except KeyboardInterrupt:
            print("      download interrupted — re-run the command or "
                  "answer here again later.")
            return False
        ready = _metal_compiler_ok()
        print("      Metal toolchain installed — kernels will build."
              if ready else
              "      toolchain still not answering 'xcrun metal "
              "--version' — clear a\n      stale lookup cache "
              "('rm -f \"${TMPDIR:-/tmp}/xcrun_db\"') or re-run the "
              "download.")
        return ready
    # no Xcode at all: it comes from the App Store, not from the CLI
    print("      Xcode itself must be installed first (free, large "
          "download) from\n      the App Store — the command line "
          "cannot fetch it.")
    ans = ask("      open the Xcode App Store page now? [Y/n] ") \
        .strip().lower()
    if not ans.startswith("n"):
        try:
            subprocess.run(["open", "macappstore://apps.apple.com/app/"
                            "xcode/id497799835"])
        except OSError:
            pass
    print("      after Xcode is installed: run 'xcodebuild "
          "-downloadComponent\n      MetalToolchain' (or re-answer this "
          "question) — then 'omlx-uplift\n      dev install' builds the "
          "kernels.")
    return False


def _await_metal_compiler(emit=None, budget_s=None, poll_s=None) -> bool:
    """Headless Metal pre-flight probe (user laptop handoff 2026-11-21).

    The dashboard/service build path has no TTY, so the interactive
    offer above never runs — but falling through to the brew guard is
    wrong too: when the MetalToolchain cryptex image is cold-mounted,
    the guard's own `xcrun` triggers the async mount, waits ~2 s and
    gives up, killing an otherwise healthy build 9 s in. This probe
    does the same trigger OUTSIDE the sandbox and then waits out the
    mount, so the build starts with the compiler answering. `emit` is
    an optional (stream, text) progress callback. True = compiler
    ready (or nothing to check, e.g. CI)."""
    import time

    budget_s = _METAL_MOUNT_BUDGET_S if budget_s is None else budget_s
    poll_s = _METAL_MOUNT_POLL_S if poll_s is None else poll_s
    if _metal_compiler_ok():
        return True
    if not _xcode_usable():
        # no Xcode at all: the cryptex will never mount, do not burn
        # the budget waiting for it
        if emit:
            emit("out", "Metal compiler missing and Xcode is not usable "
                        "on this Mac —\n      nothing to wait for.")
        return False
    if emit:
        emit("out", "Metal compiler not answering — it ships as a lazily "
                    "mounted disk\n      image that idle-detaches; this "
                    "probe just asked macOS to remount\n      it, waiting "
                    f"up to {int(budget_s)} s for the mount.")
    deadline = time.monotonic() + budget_s
    while time.monotonic() < deadline:
        time.sleep(poll_s)
        if _metal_compiler_ok():
            if emit:
                emit("out", "Metal compiler answering — mount completed, "
                            "proceeding to build.")
            return True
    return False


def _ask_build_options() -> list:
    """Build-options questionnaire (SYNC-1 2026-10-22). The formula
    compiles WITHOUT extras unless asked; on a box with no vanilla omlx
    there is no receipt to inherit from, so the bootstrap answer saved
    into dev.json ('build_options') is the fresh-machine path. Returns the
    flag list to store (possibly empty = explicit plain build)."""
    print("What should the omlx-dev engine build include? "
          "(numbers combine, e.g. 1,2)")
    print("  1  custom Metal kernels — RECOMMENDED, you almost certainly\n"
          "     want these: this is the fastest engine build. Skip them "
          "only if\n     this Mac cannot run Xcode (it needs Xcode plus "
          "the separate\n     'MetalToolchain' component download, "
          "several GB).")
    print("  2  xgrammar              — structured output; installs torch "
          "(~2 GB)")
    print("  0  plain build           — no extra formula options")
    print("     (other --with-* options of the formula can be typed too)")
    # 1,2 is the documented default (user 2026-11-05) — the same pair
    # --yes / auto-bootstrap stores (DEFAULT_BUILD_OPTIONS)
    ans = ask("Build options [1,2]: ").strip().lower() or "1,2"
    flags, unknown = [], []
    for tok in ans.replace(",", " ").split():
        if tok in ("0", "none"):
            flags = []
            break
        if tok == "1":
            flags.append("--with-custom-kernel")
        elif tok == "2":
            flags.append("--with-grammar")
        elif tok.startswith("--"):
            flags.append(tok)      # pass-through; brew validates at build
        else:
            unknown.append(tok)
    for tok in unknown:
        print(f"  ignoring '{tok}' — not an option number and not a --with-* "
              "flag")
    flags = sorted(set(flags))
    if "--with-custom-kernel" in flags:
        _offer_metal_toolchain()
    return flags


def ask(prompt: str) -> str:
    """input() that fails like a CLI, not like a crash (E2E-3, first-run
    test 2026-10-22): with piped/closed stdin the bare input() dumped a
    full EOFError traceback. One actionable line instead."""
    try:
        return input(prompt)
    except EOFError:
        raise SystemExit(
            "\nno terminal to read answers from (stdin closed) — run this "
            "in a terminal, or use --yes / the flags for non-interactive "
            "use") from None
    except KeyboardInterrupt:
        raise SystemExit("\ncancelled") from None


def install_config(src_hint: str | None = None, yes: bool = False,
                   origin: str | None = None, sync_ref: str | None = None,
                   base_dir: str | None = None) -> dict:
    """Interactive repo questionnaire + dev.json write (clone itself is
    ensure_clone's job). Plain stdin Q&A; --yes takes the defaults.

    E2E-4 (user decision 2026-10-22): an EXISTING dev.json is PRESERVED.
    Its origin/sync_ref are the defaults (re-running bootstrap after a
    hand-tuned lane config must not silently reset it to the detected
    formula origin — it cost two surprise resets during the restore),
    the questionnaire only runs when the user agrees to reconfigure, and
    keys bootstrap does not own (port, base_path, auto_update, build
    stamps, …) pass through untouched — the old full-replace dropped them
    and forced pointless rebuilds."""
    existing = load_config(base_dir=base_dir) or {}
    detected = detect_origin(src_hint=src_hint)
    chosen_origin = origin or existing.get("origin") or detected["origin"]
    chosen_sync = sync_ref or existing.get("sync_ref") or "origin/main"
    build_options = None
    if not yes and origin is None:
        keep = bool(existing.get("origin"))
        if keep:
            print(f"Existing dev lane: origin={existing['origin']} "
                  f"(sync ref: {existing.get('sync_ref', 'origin/main')})")
            keep = not ask("Reconfigure this lane instead? [y/N] ") \
                .strip().lower().startswith("y")
        if not keep:
            print(f"Detected omlx origin: {detected['origin']} "
                  f"(from: {detected['source']})")
            answer = ask("Use this as dev-src origin? [Y/n] ").strip().lower()
            if answer and not answer.startswith("y"):
                chosen_origin = ask("Origin URL: ").strip() or chosen_origin
            if sync_ref is None:
                chosen_sync = (ask("Sync ref to track [origin/main]: ").strip()
                               or "origin/main")
            build_options = _ask_build_options()
    base = base_dir or _patches.default_base_dir()
    cfg = dict(existing)
    cfg.update({
        "origin": _normalize_git_url(chosen_origin),
        "upstream": (UPSTREAM_CANONICAL if not _same_url(chosen_origin,
                                                         UPSTREAM_CANONICAL)
                     else _normalize_git_url(chosen_origin)),
        "sync_ref": chosen_sync,
        "formula_branch": DEV_BRANCH_DEFAULT,
        "src_path": os.path.join(base, "dev-src"),
    })
    if build_options is not None:
        # stored even when empty: [] = the user chose a plain build, which
        # is NOT the same as never being asked (that path keeps the pre-
        # 2026-10-22 receipt inheritance)
        cfg["build_options"] = build_options
    elif yes and cfg.get("build_options") is None:
        # one-command lane (user 2026-11-05): --yes TAKES the documented
        # defaults instead of leaving a fresh box on receipt inheritance —
        # with no receipt there is nothing to inherit but the slow plain
        # build. An existing stored answer is never overwritten.
        cfg["build_options"] = list(DEFAULT_BUILD_OPTIONS)
    save_config(cfg, base_dir=base)
    return cfg


# ---------------------------------------------------------------------------
# Coexistence config + sharing (DEV-4, DEV-context decision 6)
# ---------------------------------------------------------------------------

RUNTIME_DEFAULTS = {"port": 8001, "base_path": "~/.omlx-dev"}

# One-command dev lane (user 2026-11-05): what a scripted bootstrap
# (--yes, or `dev install` on a fresh box) stores when nobody was asked.
# Custom Metal kernels are the fastest engine build and omlx-dev users are
# expected to run Xcode; xgrammar joined the defaults by the same
# decision. Opt out with `dev setup`, or clear build_options in dev.json —
# a kernel build on a Mac without the toolchain fails fast at the
# pre-launch gate and restores the previous pin itself.
DEFAULT_BUILD_OPTIONS = ["--with-custom-kernel", "--with-grammar"]
SHARE_DEFAULTS = {"models": True, "settings": False,
                  "model_settings": False, "model_profiles": False}
# knob name -> path under the base dirs (knob names omit the .json suffix)
SHARE_FILENAMES = {"models": "models",
                   "settings": "settings.json",
                   "model_settings": "model_settings.json",
                   "model_profiles": "model_profiles.json"}
# never symlinked even if asked — the server would fight over live state.
# settings.json is NOT here: private = copied once from vanilla (the
# "dev replaces vanilla" setup); shared = symlink, safe for config values
# because each service block injects its own OMLX_PORT/OMLX_BASE_PATH,
# which override the file (verified omlx/config.py:204). Two running
# servers can still clobber each other's admin saves — symlink is opt-in.
NEVER_SHARE = ("usage.sqlite3", "cluster", "logs", "uplift")


def runtime_config(cfg: dict) -> dict:
    """port/base_path with defaults applied (dev.json may predate DEV-4)."""
    out = dict(RUNTIME_DEFAULTS)
    out.update({k: cfg[k] for k in RUNTIME_DEFAULTS if cfg.get(k)})
    return out


def share_map(cfg: dict) -> dict:
    out = dict(SHARE_DEFAULTS)
    out.update(cfg.get("share") or {})
    return out


def vanilla_base() -> str:
    return os.path.expanduser("~/.omlx")


def realize_share(cfg: dict, vanilla: str | None = None) -> list[dict]:
    """Make <base_path>/<name> match the share map. Shared: a symlink into
    the vanilla base. Unshared: a real file/dir seeded ONCE from vanilla
    (copy, never move; an existing real path is left alone — data safety).
    Returns per-name actions for CLI/JSON output."""
    import shutil

    vanilla = vanilla or vanilla_base()
    base = os.path.expanduser(runtime_config(cfg)["base_path"])
    os.makedirs(base, exist_ok=True)
    actions: list[dict] = []
    for name, shared in sorted(share_map(cfg).items()):
        if name in NEVER_SHARE:
            actions.append({"name": name, "action": "refused",
                            "reason": f"{name} is never shareable while "
                                      "both servers run (live write race)"})
            continue
        fname = SHARE_FILENAMES.get(name, name)
        target = os.path.join(base, fname)
        src = os.path.join(vanilla, fname)
        cur = None
        if os.path.islink(target):
            cur = "link"
        elif os.path.exists(target):
            cur = "real"
        if shared:
            if cur == "link" and os.path.realpath(target) == os.path.realpath(src):
                actions.append({"name": name, "action": "unchanged"})
                continue
            if cur == "real":
                # an EMPTY server-created dir is not data — safe to flip
                if (os.path.isdir(target)
                        and not os.listdir(target)
                        and os.path.isdir(src)):
                    os.rmdir(target)
                    cur = None
                else:
                    # flipping a private copy back to shared would hide
                    # dev-side data behind a symlink — keep the copy, say
                    # so (never destroy data)
                    actions.append({"name": name, "action": "kept-private",
                                    "reason": "dev copy exists; refusing to "
                                              "replace real data with a "
                                              "symlink"})
                    continue
            if not os.path.exists(src):
                actions.append({"name": name, "action": "skipped",
                                "reason": f"{src} does not exist yet"})
                continue
            if cur:
                os.unlink(target)
            os.symlink(src, target)
            actions.append({"name": name, "action": "shared"})
        else:
            if cur == "real":
                actions.append({"name": name, "action": "unchanged"})
                continue
            if not os.path.exists(src):
                # seed placeholder so the server starts with its own state
                if fname.endswith(".json"):
                    with open(target, "w") as fh:
                        fh.write("{}\n")
                else:
                    os.makedirs(target, exist_ok=True)
                actions.append({"name": name, "action": "seeded-empty"})
                continue
            if cur == "link":
                os.unlink(target)
            if os.path.isdir(src):
                shutil.copytree(src, target)
            else:
                shutil.copy2(src, target)
            actions.append({"name": name, "action": "seeded-from-vanilla"})
    return actions


def port_in_use(port: int, host: str = "127.0.0.1") -> bool:
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex((host, port)) == 0


def vanilla_port() -> int:
    """The port the vanilla server listens on, from its own settings.json.

    Classic stores it NESTED ({"server": {"port": ...}}) — every writer in
    this repo does the same (cli QA seeding, and the server itself).
    Reading a top-level "port"
    found nothing and printed the 8000 default for a server actually on a
    custom port (user 2026-10-27: 'the 8000 port number is a lie'). The
    nested key wins; a top-level "port" still answers for hand-written
    legacy files; 8000 remains only for a file that does not exist.
    """
    try:
        with open(os.path.join(vanilla_base(), "settings.json")) as fh:
            d = json.load(fh)
        server = d.get("server")
        if isinstance(server, dict) and server.get("port") is not None:
            return int(server["port"])
        return int(d.get("port", 8000))
    except (OSError, ValueError, TypeError):
        return 8000


# ---------------------------------------------------------------------------
# BE-1: the real dev-build engine (was cli.cmd_dev_install's body, which the
# dashboard executed in-process as print code + 'RESULT:' scraping). Pure
# data in/out: messages ride BuildResult.lines, callers decide what to
# print (CLI) or what to surface (dashboard). The patch FileHandler is
# added/removed around the whole pipeline in try/finally — the old early
# returns leaked a handler into the long-running server per failed build.
# ---------------------------------------------------------------------------

@dataclass
class BuildResult:
    ok: bool
    stage: str                       # config|clone|worktree|fetch|curated-
                                     # sync|log|materialize|dry-run|build|ok
    returncode: int
    lines: list = field(default_factory=list)   # [(out|err, text)]
    log_path: str | None = None
    materialize: dict | None = None  # materialize() result dict
    regate_failures: dict | None = None
    upstreamed: dict | None = None
    tip: str | None = None
    sync_ref: str | None = None
    base_sha: str | None = None
    n_applied: int = 0
    n_skipped: int = 0
    cfg: dict | None = None      # refreshed dev.json after a successful build
    on_line: object = None       # optional (stream, text) progress callback
    fh: object = None            # dev-install.log mirror writer (PROCESS-LOG-1)


def _emit(res: BuildResult, stream: str, text: str) -> None:
    res.lines.append((stream, text))
    # PROCESS-LOG-1 (user 2026-10-18: "the log holds only useless past
    # information"): the whole milestone stream — clone, fetch, every patch
    # commit, the exact brew command, stash lines, exit codes — belongs in
    # dev-install.log, not just on the console that scrolls away. Module
    # logging alone made the file a failure-only archive.
    fh = getattr(res, "fh", None)
    if fh:
        try:
            import time as _time
            fh.write(_time.strftime("[%H:%M:%S] ") + stream.upper()
                     + ": " + text + "\n")
            fh.flush()
        except OSError:
            pass
    if res.on_line:
        try:
            res.on_line(res, stream, text)
        except Exception:                        # noqa: BLE001 — progress only
            _log.debug("build progress callback failed", exc_info=True)


_ANSI_RE = re.compile(
    r"\x1b\[[0-9;:<=>?!\$]*[a-zA-Z]"        # CSI (incl. DEC private + $y)
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"    # OSC
    r"|\x1b[@-Z\\-_]"                        # other single-char ESC seqs
    r"|[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")    # stray control chars


def _sanitize(line: str) -> str:
    """PROCESS-LOG-1: brew probes the terminal even with stdout piped; the
    raw bytes (mode queries, pixel-report escapes) landed in the 'clean'
    log. A process log for investigation must be readable in a plain
    editor, so every escape sequence is stripped at the stream boundary."""
    return _ANSI_RE.sub("", line)


def _stream_build(res: BuildResult, cmd: list, env: dict | None = None) -> int:
    """BUILD-PROGRESS-1 (user 2026-10-10: "omlx-dev (re)build from the
    dashboard should log the progress"): run brew with its output piped
    and merged, forwarding every line through _emit as it arrives. The
    old subprocess.run inherited the SERVER's stdout — brew's output went
    to the omlx log, invisible to the dashboard, which sat on 'BUILDING'
    with an empty log for minutes. on_line (set by the CLI and the
    dashboard router) streams the same lines live.

    Lines carry a [mm:ss] elapsed stamp: brew's quiet-mode progress is
    sparse, and the timestamps are what make 'stuck' visible as such.
    A reader exception never kills the build — fall through to wait().
    Returns the process exit code."""
    import time as _time

    t0 = _time.monotonic()
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True,
                                errors="replace", bufsize=1, env=env)
    except OSError as exc:
        _emit(res, "err", f"brew could not start: {exc}")
        return 127
    try:
        for raw in proc.stdout:
            line = _sanitize(raw.rstrip("\r\n"))
            if not line.strip():
                continue
            el = int(_time.monotonic() - t0)
            _emit(res, "out", f"[{el // 60:02d}:{el % 60:02d}] {line}")
    except Exception as exc:                    # noqa: BLE001 — progress only
        _emit(res, "err", f"build output reader stopped: {exc}")
    return proc.wait()


def _explicit_flags(with_custom_kernel: bool, with_grammar: bool,
                    with_python312: bool = False) -> set:
    return ({"--with-custom-kernel"} if with_custom_kernel else set()) | \
           ({"--with-grammar"} if with_grammar else set()) | \
           ({"--with-python312"} if with_python312 else set())


def _effective_build_flags(cfg: dict | None, explicit: set,
                           brewutil) -> set:
    """Formula options for one build (SYNC-1 2026-10-22 resolution):
    explicit CLI/dashboard flag > saved bootstrap answer (dev.json
    'build_options'; [] means the user chose a plain build) > brew receipt
    inheritance (user decision 2026-09-24 — kept for configs that predate
    build_options: dev receipt first, else the vanilla omlx one, which is
    simply empty on a dev-only box)."""
    if explicit:
        return set(explicit)
    saved = (cfg or {}).get("build_options")
    if saved is not None:
        return set(saved)
    return (brewutil.receipt_used_options("omlx-dev")
            or brewutil.receipt_used_options("omlx"))


def _uplift_carry_needed(brewutil=None) -> tuple | None:
    """(engine_minor, uplift_minor) when BOTH are known and differ — the
    signal that a dev build just moved the engine python out from under
    the deployed uplift keg. None (skip) when either keg or its probe is
    absent: fresh machines install uplift after the engine anyway."""
    bu = brewutil or _brewutil_ref()
    eng_py = bu.default_target_python("omlx-dev")
    up_py = bu.brew_formula_python("omlx-uplift")
    if not eng_py or not up_py:
        return None
    eng = bu.python_minor(str(eng_py))
    up = bu.python_minor(str(up_py))
    if eng and up and eng != up:
        return (eng, up)
    return None


def _brewutil_ref():
    from . import brewutil as _bu
    return _bu


def _remount_cmd(runner=subprocess.run) -> list:
    """The remount must NOT go through PATH: the swap just unlinked and
    re-linked the bin shim, and brew re-installing the SAME HEAD sha can
    leave a dangling symlink (exec -> ENOENT, seen on a user machine 2026-10-27).
    Newest keg's own interpreter is the ground truth; fall back to PATH
    only if the cellar cannot be read."""
    try:
        r = runner(["brew", "--cellar", "omlx-uplift"],
                   capture_output=True, text=True, timeout=60)
        cellar = Path(r.stdout.strip()) if r.returncode == 0 else None
        if cellar and cellar.is_dir():
            cands = [p for p in cellar.glob("*/libexec/bin/python")
                     if p.exists()]
            if cands:
                newest = max(cands, key=lambda p: p.stat().st_mtime)
                return [str(newest), "-m", "omlx_uplift.cli", "install"]
    except Exception:
        _log.debug("brew cellar probe failed", exc_info=True)
    return ["omlx-uplift", "install"]


def _carry_steps(runner=subprocess.run) -> list:
    """The documented HEAD-lane uplift swap, in order. fetch first (stale
    cache-clone trap), uninstall before install (a same-sha HEAD install
    is a silent no-op), remount via the fresh keg (see _remount_cmd)."""
    return [
        (["brew", "fetch", "--HEAD", "omlx-uplift"], "refresh tap clone"),
        (["brew", "uninstall", "omlx-uplift"], "remove old keg"),
        (["brew", "install", "--HEAD", "--quiet", "omlx-uplift"],
         "rebuild following the engine"),
        (_remount_cmd(runner), "remount .pth (minor guard applies)"),
    ]


def _do_carry_uplift_keg(runner=subprocess.run) -> bool:
    """Worker: runs the swap sequentially; prints progress for the
    parent. THIS RUNS IN A CHILD INTERPRETER (see _carry_uplift_keg): the
    venv it lives in is the very keg being deleted mid-flight — imports
    must be complete before brew starts unlinking, and they are (this
    function's module graph loaded at child startup)."""
    import os

    env = dict(os.environ, HOMEBREW_NO_INSTALL_CLEANUP="1")
    for cmd, why in _carry_steps(runner):
        print(f"uplift carry: {' '.join(cmd[:3])} ({why})", flush=True)
        try:
            r = runner(cmd, capture_output=True, text=True, env=env,
                       timeout=900)
        except Exception as exc:
            print(f"uplift carry FAILED ({why}): {exc}", flush=True)
            return False
        if r.returncode != 0:
            blob = (getattr(r, "stdout", "") or "") + \
                   (getattr(r, "stderr", "") or "")
            # a never-installed uplift keg must not break the carry
            if cmd[1] == "uninstall" and "not installed" in blob:
                continue
            tail = blob.strip().splitlines()
            print("uplift carry FAILED: " + (tail[-1][:200] if tail
                                             else f"rc={r.returncode}"),
                  flush=True)
            return False
    print("uplift carry: done", flush=True)
    return True


def _carry_uplift_keg(emit, *, runner=subprocess.run) -> bool:
    """Parent: delegate the swap to a child interpreter so the running
    CLI (installed IN the keg brew is about to delete) never lazy-imports
    from under its own feet."""
    code = ("import sys; from omlx_uplift import devsrc; "
            "sys.exit(0 if devsrc._do_carry_uplift_keg() else 1)")
    try:
        r = runner([sys.executable, "-c", code], capture_output=True,
                   text=True, timeout=1800)
    except Exception as exc:
        emit("err", f"uplift carry: child failed: {exc}")
        return False
    for ln in (r.stdout or "").splitlines():
        emit("out", ln)
    for ln in (r.stderr or "").splitlines():
        emit("err", ln)
    return r.returncode == 0


def run_dev_build(*, with_custom_kernel: bool = False,
                  with_grammar: bool = False, dry_run: bool = False,
                  with_python312: bool = False,
                  conditional: bool = False,
                  skip_guard: bool = False,
                  warn=None, on_line=None, on_patch_failure=None,
                  trigger: str = "cli") -> BuildResult:
    """One rebuild path (DEV-context decision 3): re-cut uplift-dev from
    the synced base with one commit per enabled build patch, then the
    KEG-VERSIONED brew build (plain `install` of a freshly stamped fake
    version — never reinstall/--HEAD). Both always re-stage the branch
    tip (`brew upgrade` would no-op on a head).

    conditional: 'dev upgrade' semantics (user 2026-10-20) — after the
    deterministic materialize, skip the brew build entirely when the cut
    tip equals the last BUILT sha and that keg is still installed: omlx
    HEAD and the patch set both moved nothing, so the current keg IS
    this build. `dev install` (and --force on upgrade) stays the
    unconditional rebuild path.

    warn: optional callable printing the DEV-context-7 coexistence warning
    just before the brew subprocess (CLI passes its printer; the dashboard
    passes None — the service restart it manages itself).
    on_line: optional callback (result, stream, text) fired as each line
    is emitted — the CLI streams progress live instead of waiting for the
    engine to return. The result is the in-flight BuildResult (fields set
    so far).
    Returns BuildResult; never raises for expected failure stages."""
    import logging as _logging

    from . import brewutil, patchsource
    from . import patches as _patches_mod

    res = BuildResult(ok=False, stage="config", returncode=2, lines=[],
                      on_line=on_line)
    cfg = load_config()
    if not cfg:
        _emit(res, "err", "omlx-dev is not bootstrapped yet — run: "
                          "omlx-uplift dev bootstrap")
        return res
    path = src_path(cfg)
    # patch process log (PROCESS-LOG-1): opened BEFORE any guarded step so
    # even a clone-missing or fetch failure lands in the file the CLI
    # points at for 'investigation'. devsrc/patchsource/diffapply log their
    # decisions on the shared "omlx_uplift" logger via _ph; the milestone
    # stream (_emit) mirrors through res.fh into the same file. The previous
    # build moves to dev-install.log.1 — the CURRENT build is what an
    # investigation needs, and 'only useless past information' was the old
    # file's defining trait. try/finally: the OLD early returns skipped
    # removeHandler and leaked one handler per failed build into the
    # dashboard's process (LOG-1 family).
    #
    # LOG-2 (2026-10-09): the handler must be attached BEFORE the source
    # refresh, not after it. The refresh's curated sync + drift check are
    # exactly what emits the 'gate REJECTED' warning the user sees on the
    # console — attached late, that line printed to stderr, the log the
    # CLI points at for 'investigation' stayed empty, and a user who
    # disabled the offending patch saw the (now harmless) rejection echo
    # with no way to tell it apart from the failure that had stopped the
    # build. The printed hint stays truthful only if the log holds it.
    log_dir = os.path.join(_patches.default_base_dir(), "logs")
    os.makedirs(log_dir, exist_ok=True)
    res.log_path = os.path.join(log_dir, "dev-install.log")
    try:
        if os.path.exists(res.log_path):
            os.replace(res.log_path, res.log_path + ".1")
    except OSError:
        pass
    _ph = _logging.FileHandler(res.log_path)
    _ph.setFormatter(_logging.Formatter(
        "%(asctime)s - %(name)s - %(levelname)s - %(message)s"))
    _root = _logging.getLogger("omlx_uplift")
    _root.addHandler(_ph)
    _root.setLevel(min(_root.level or _logging.INFO, _logging.INFO))
    try:
        from . import __version__ as _uv
        res.fh = open(res.log_path, "a")
        _emit(res, "out", "=== omlx-uplift dev build %s — uplift %s, "
                          "trigger %s%s%s" % (
            _patches.now_iso(), _uv, trigger,
            ", --with-custom-kernel" if with_custom_kernel else "",
            ", --with-grammar" if with_grammar else ""))
        if not os.path.isdir(os.path.join(path, ".git")):
            _emit(res, "err", f"dev-src clone missing ({path}) — run: "
                              "omlx-uplift dev bootstrap")
            res.stage, res.returncode = "clone", 2
            return res
        _emit(res, "detail", f"dev-src clone: {path}  origin: "
                             f"{cfg.get('origin') or '?'}  sync ref: "
                             f"{cfg.get('sync_ref') or '?'}")
        try:
            ensure_clone(cfg)            # drift guard before any fetch
            if not worktree_clean(path):
                _emit(res, "err", f"dev-src worktree is dirty: {path}\n"
                                  "uplift refuses to re-cut the branch over "
                                  "local edits — commit or discard them "
                                  "first.")
                res.stage, res.returncode = "worktree", 1
                return res
            fetch_sync_ref(cfg)
            _emit(res, "detail", f"fetched {cfg.get('sync_ref')} -> "
                                 f"{(_rev_parse(cfg['sync_ref'], path) or '?')[:12]}")
        except DevsrcError as exc:
            _emit(res, "err", f"dev-src: {exc}")
            res.stage, res.returncode = "fetch", 1
            return res

        # UP-60 (2026-10-29): the tap formula and the source tree must agree on
        # the shared git-pinned dependencies BEFORE anything is built. The tap
        # checkout only moves with `brew update` while the source is re-fetched
        # every build, and the formula's pip step runs AFTER the package
        # install - so a lagging tap silently downgrades mlx-audio/mlx-lm and
        # the engine dies at import on a keg brew called healthy.
        guard_err = _prebuild_dependency_guard(
            cfg, path, res, skip_guard=skip_guard)
        if guard_err:
            res.stage, res.returncode = "guard", 2
            return res

        # source refresh BEFORE collecting build patches (user policy
        # 2026-10-09): curated catalog (every build, not only a first
        # one) + drift check; an auto-promoted curated candidate must
        # be part of THIS build. Best-effort: a dead network never
        # blocks a build.
        _refresh_patch_sources(cfg, res)

        build_patches = patchsource.enabled_build_patches(
            _patches_mod.PatchStore())
        return _run_dev_build_body(res, cfg, build_patches, patchsource,
                                   brewutil, with_custom_kernel,
                                   with_grammar, dry_run, warn,
                                   on_patch_failure, conditional=conditional,
                                   with_python312=with_python312,
                                   skip_guard=skip_guard)
    finally:
        _root.removeHandler(_ph)
        _ph.close()
        if res.fh:
            try:
                res.fh.close()
            except OSError:
                pass
            res.fh = None


def _base_pyproject(cfg: dict, path: str) -> tuple[str | None, str]:
    """(pyproject.toml text, label) AT THE SYNC REF the build cuts from.

    The working tree is useless here: it still sits on the previous uplift-dev
    tip, so its pins are one base behind (UP-60)."""
    ref = cfg.get("sync_ref") or "origin/main"
    try:
        pr = _git(["rev-parse", ref], cwd=path)
        sha = pr.stdout.strip() if pr.returncode == 0 else None
        if not sha:
            return None, f"{ref}:pyproject.toml"
        pr = _git(["show", f"{sha}:pyproject.toml"], cwd=path)
        if pr.returncode == 0:
            text = pr.stdout.decode("utf-8", "replace") if isinstance(
                pr.stdout, bytes) else str(pr.stdout)
            return text, f"{sha[:12]}:pyproject.toml"
    except Exception:
        _log.debug("pyproject read from git failed", exc_info=True)
    return None, f"{ref}:pyproject.toml"


def _prebuild_dependency_guard(cfg: dict, path: str, res, *,
                               skip_guard: bool = False) -> str | None:
    """UP-60 guard #1: refuse a build whose dependency coordinates disagree.

    Returns an error string when the build must stop, None to continue. Findings
    are printed as they are found (the caller only sets the stage), and
    `--force` downgrades them to warnings — an operator who knows better must
    still be able to build."""
    from . import devguard

    text, label = _base_pyproject(cfg, path)
    findings = devguard.pre_build_findings(text, source_label=label)
    # 'unverifiable' is a finding WITHOUT a contradiction: a box with no tap
    # checkout and no network (CI, a fresh machine) must still build — blocking
    # there would trade a rare skew for a permanently unusable install path.
    blockers = [fd for fd in findings if fd.kind != "unverifiable"]
    for fd in findings:
        if fd.kind == "unverifiable":
            for ln in fd.render().splitlines():
                _emit(res, "warn", ln)
    if not blockers:
        _emit(res, "detail",
              ("dependency guard: tap formula, parent formula and source pins "
               "agree") if not findings else
              "dependency guard: nothing contradicts, but not everything "
              "could be compared")
        return None
    head = ("dependency guard: SKIPPED on request (--force)" if skip_guard
            else "dependency guard: this build would install mismatched "
                 "dependencies - refusing")
    _emit(res, "warn" if skip_guard else "err", head)
    for fd in blockers:
        for ln in fd.render().splitlines():
            _emit(res, "warn" if skip_guard else "err", ln)
    if skip_guard:
        _emit(res, "detail", "dependency guard findings (forced): "
                              + "; ".join(fd.kind for fd in blockers))
        return None
    _emit(res, "err", f"  investigation: {res.log_path}")
    _emit(res, "err", "  build anyway with: omlx-uplift dev install --force")
    return ("dependency coordinates disagree between the tap formula and the "
            "source tree being built (UP-60)")


def _vanilla_keg_site_packages() -> str | None:
    """site-packages of the VANILLA omlx keg (the runtime overlay tree),
    or None. The dev-build paths run inside the omlx-dev interpreter,
    where importing omlx resolves to the dev keg — asking IT for a root
    would gate overlays against patched dev source. probe via subprocess
    so the current process never imports the wrong omlx; a machine with
    no vanilla keg gets None (the runtime half is simply skipped)."""
    import os as _os
    import subprocess

    from . import brewutil
    from . import patches as _patches_mod

    root = _patches_mod._omlx_root()
    if root and "omlx-dev" not in _os.path.normpath(root):
        return _os.path.dirname(root)
    py = brewutil.brew_formula_python("omlx")
    if not py:
        return None
    try:
        out = subprocess.run(
            [str(py), "-c",
             "import omlx, os; print(os.path.dirname(os.path.dirname(omlx.__file__)))"],
            capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    cand = out.stdout.strip()
    return cand if out.returncode == 0 and _os.path.isdir(cand) else None


def _ensure_versioned_formula() -> str | None:
    """KEG-VERSIONED guard: the per-build version is read by brew from the
    TAP CHECKOUT's omlx-dev.rb. A checkout older than the scheme would keep
    naming kegs HEAD-* and this build's plain `brew install` (no --HEAD)
    would fail cryptically. One tap pull is attempted (it is the same git
    repo the uplift formula ships from; --ff-only like `brew update` does);
    returns a human error when the tap still predates the scheme, None ok."""
    import subprocess

    from . import paths as _paths

    tap_root = os.path.join(_paths.brew_prefix(), "Library", "Taps",
                            "zviratko", "homebrew-uplift")
    formula = os.path.join(tap_root, "Formula", "omlx-dev.rb")

    def versioned() -> bool:
        try:
            with open(formula, encoding="utf-8") as fh:
                return "build_version" in fh.read()
        except OSError:
            return False

    if versioned():
        return None
    try:
        subprocess.run(["git", "-C", tap_root, "pull", "--ff-only"],
                       capture_output=True, timeout=90)
    except Exception:
        _log.debug("tap pull failed", exc_info=True)
    if versioned():
        return None
    return (f"the tap's omlx-dev formula at {formula} predates versioned "
            "kegs — update it (brew update, or git -C "
            f"{tap_root} pull --ff-only) and re-run; refusing a build "
            "brew would install under 'HEAD' again")


def _refresh_patch_sources(cfg: dict, res) -> dict:
    """One source refresh before a dev build (user policy 2026-10-09):

    1. curated catalog sync — previously ran only when the store carried
       ZERO curated patches, so a published NEW VERSION of a bundled patch
       never reached the machine ('already_present' forever). Now every
       build runs it (network best-effort: any failure logs and the build
       continues; the store stays authoritative).
    2. drift check over github_pr/url sources against the CLEAN base
       checkout. For catalog-owned (not adopted) patches a validated
       candidate with no new safeguard hold auto-promotes inside
       check_all; user patches only light the update_available chip.

    Without a vanilla keg the dev keg stands in as the gate tree (DEC-1):
    the omlx-scope mount lands on it at boot, so it is the honest target
    (an empty tree_root silently skipped every new catalog entry — user-machine
    live bug: `dev upgrade` never installed bench-force-tg)."""
    import tempfile

    from . import patchsource
    from . import patches as _patches_mod

    summary = {"catalog": None, "drift": None}
    store = _patches_mod.PatchStore()
    keg_sp = _vanilla_keg_site_packages() or ""
    if not keg_sp:
        # DEC-1 (2026-10-20): a machine may have NO vanilla keg — then the
        # DEV keg is the runtime tree the omlx-scope mount lands on
        # (RUNTIME-MOUNT), and gating catalog entries against '' could never
        # install one (user-machine live: `dev upgrade` silently skipped
        # bench-force-tg while the dashboard, gating against the serving
        # tree, installed it fine). Resolve the dev keg through its OWN
        # interpreter probe (brewutil) — never by importing omlx here.
        from . import brewutil

        keg_sp = brewutil.keg_site_packages("omlx-dev") or ""
    # VER-1's doctrine covers NEW entries too, not just re-gates: the
    # catalog add-gate must run against the PRISTINE sync base — the tree
    # materialize will cut from — and not the live dev-src checkout, which
    # sits on the uplift-dev branch at the PREVIOUS base. A fresh catalog
    # patch whose context includes upstream commits newer than that branch
    # was gate-rejected there (devbox 2026-10-29: the first dev-scope
    # vendor refused 'gate refused — one or more files failed' while the
    # same bytes gated clean at the sync ref), and the box would only
    # converge one build after its base moved. The console path
    # (`patch curated --sync`) still gates the live tree.
    tmp = None
    base_wt = None
    try:
        tmp = tempfile.mkdtemp(prefix="uplift-drift-")
        base_wt = detached_base_worktree(cfg, tmp)
    except Exception as exc:                    # noqa: BLE001 — best-effort
        _log.info("pristine base worktree unavailable (%s) — catalog gate "
                  "falls back to the live dev-src tree", exc)
        if tmp:
            import shutil

            shutil.rmtree(tmp, ignore_errors=True)
            tmp = None
    try:
        from . import curated as _curated

        cs = _curated.sync(store, keg_sp, build_root=base_wt or src_path(cfg))
        summary["catalog"] = cs
        changed = [k for k, v in cs["report"].items()
                   if not str(v.get("sync", "")).endswith("already_present")
                   and not str(v.get("sync", "")).startswith("skipped")]
        if changed:
            _emit(res, "out", "curated: " + ", ".join(sorted(changed))
                  + (" — store updated" if cs.get("ok") else " (sync had errors)"))
        for note in cs.get("notes", []):
            _log.info("curated sync note: %s", note)
    except Exception as exc:                    # noqa: BLE001 — best-effort
        _emit(res, "err", f"curated sync skipped: {exc}")
    if base_wt:
        try:
            dr = patchsource.check_all(store, keg_sp, dev_root=base_wt)
            summary["drift"] = dr
            # A row the user DISABLED already opted out of the build: a
            # re-gate that cannot land is its steady state, not a build
            # event (user report 2026-11-23: the retired specprefill-profile
            # printed 'source re-gate failed — 7/29 files' on every build
            # after `patch disable`). The same holds for a RETIRED (obsolete)
            # row: a merged PR's live diff can never forward-gate onto a
            # base that already carries it, so an upstreamed row would
            # reprint the failure line on EVERY build until removed
            # (user report 2026-12-14, oq-mem row after its graduation).
            # check_all still stores any candidate that validates — the
            # update_available announcement below is the cue to re-enable,
            # and that one stays on the console.
            quiet = set()
            try:
                quiet = _drift_quiet_ids(store.load())
            except (OSError, ValueError, AttributeError) as exc:
                # display-only info: a store we cannot read keeps every row
                # treated as enabled (the old console behaviour) — but the
                # reason lands in the log, never silently (HYGIENE-3)
                _log.info("patch store unreadable for the quiet check: %s", exc)
            regate_failed = []
            for pid, rep in (dr.get("reports") or {}).items():
                if rep.get("check") == "update_available" and rep.get("promoted"):
                    # "curated" only when it IS one of ours: a personal patch with
                    # AUTO UPDATE on used to be announced as a curated update
                    _emit(res, "out", "%s: %s update v%s auto-promoted — %s" % (
                        pid,
                        "catalog" if rep.get("curated") else "source",
                        rep["v"],
                        "materialized in this build" if not rep.get("adopted_stale")
                        else "a stored version the source stopped changing"))
                elif rep.get("check") == "update_available":
                    _emit(res, "out", f"{pid}: update v{rep['v']} available "
                                      "(Promote in the dashboard to adopt)")
                elif rep.get("check") == "obsolete":
                    _emit(res, "out", f"{pid}: upstream now carries the patch "
                                      "(marked obsolete)")
                elif rep.get("check") == "obsolete_reversed":
                    _emit(res, "out", f"{pid}: obsolete verdict REVERSED — the "
                                      "clean base re-gate still applies the "
                                      "diff, upstream does NOT carry it "
                                      "(restored to applied)")
                elif rep.get("check") == "delisted":
                    # a RETIRED catalog patch, not a failing source: say what
                    # happened to it and what is left for the operator (user
                    # report 2026-11-02 - this line used to read
                    # "source re-gate failed - HTTP 404")
                    _emit(res, "out", f"{pid}: retired from the patch catalog"
                                      f" - {rep.get('reason') or 'no longer published'}")
                elif rep.get("check") == "error":
                    # LOG-2: the drift gate's failure used to vanish here while
                    # fetch_and_gate printed an unattributed 'gate REJECTED' —
                    # users read it as the build failing (it was not; the
                    # candidate simply cannot be stored). Name the patch.
                    detail = gate_failure_detail(rep)[:200]
                    if pid in quiet:
                        _log.info("%s: source re-gate failed — %s "
                                  "(row disabled or retired — expected, not "
                                  "a build fault; stored version unchanged)",
                                  pid, detail)
                    else:
                        regate_failed.append(pid)
                        _emit(res, "out", f"{pid}: source re-gate failed — "
                                          f"{detail} (stored version unchanged)")
            hint = pin_regate_hint(cfg, regate_failed)
            if hint:
                _emit(res, "out", hint)
        except Exception as exc:                    # noqa: BLE001 — best-effort
            _emit(res, "err", f"drift check skipped: {exc}")
        finally:
            if tmp:
                import shutil

                try:
                    _git(["worktree", "remove", "--force", tmp],
                         cwd=src_path(cfg), check=False)
                except DevsrcError:
                    pass
                shutil.rmtree(tmp, ignore_errors=True)
    return summary


def _run_dev_build_body(res, cfg, build_patches, patchsource, brewutil,
                        with_custom_kernel, with_grammar, dry_run, warn,
                        on_patch_failure=None, conditional=False,
                        with_python312=False, skip_guard=False):
    import subprocess

    from . import devguard
    from . import patches as _patches_mod

    _emit(res, "out", f"patch process log: {res.log_path}")

    # PROCESS-LOG-1: say what is NOT in this build and why. The '+1 patch
    # commit(s)' line next to a 'patch status' showing three APPLIED rows
    # looked like two patches vanished — they did not: runtime-scope patches
    # mount on the live install at server start and never belong to the
    # branch. The log must answer that without a phone call.
    # UPSTREAMED honesty (user report 2026-10-19): an enabled build patch
    # that dropped out because upstream now carries it vanished WITHOUT a
    # console line — the note was stream 'detail' (file + dashboard only)
    # and covered just the 'both' scope. Every enabled patch the build set
    # left out now gets a visible line naming the reason.
    try:
        _store = _patches_mod.PatchStore()
        _build_ids = {p["id"] for p in build_patches}
        for _e in (_store.load().get("patches") or []):
            if not _e.get("enabled") or _e.get("id") in _build_ids:
                continue
            _sc = _patches_mod.patch_scope(_e)
            if _sc == _patches_mod.SCOPE_OMLX:
                # KEG-VERSIONED visibility (user 2026-10-20): the runtime
                # note must answer 'is it actually in the running code',
                # not just 'it mounts at some start'. The active tree's
                # content-hash id is the witness.
                _live = ""
                try:
                    from . import brewutil as _bu

                    _sp = _bu.keg_site_packages("omlx-dev")
                    _kid = (_patches_mod.keg_id(
                        os.path.join(_sp, "omlx")) if _sp else None)
                    if _kid and any(
                            (_v.get("kegs") or {}).get(_kid, {}).get("status")
                            == "applied"
                            for _v in (_e.get("versions") or [])):
                        _live = (" — APPLIED in the active keg "
                                 "(never part of the omlx-dev build)")
                    else:
                        _live = (" — not yet mounted; lands at the next "
                                 "server start (never part of the "
                                 "omlx-dev build)")
                except Exception:
                    _log.debug("runtime overlay status probe failed", exc_info=True)
                if not _live:
                    _live = (" — mounts onto the running install at server "
                             "start, NOT part of the omlx-dev build")
                _emit(res, "out", f"{_e['id']} [omlx]: runtime patch{_live}")
                continue
            if not _patches_mod.scope_touches_dev(_sc):
                continue
            if _e.get("state") == "obsolete":
                _emit(res, "out", f"{_e['id']} [{_sc}]: UPSTREAMED — "
                                  "upstream now carries this patch, it is "
                                  "marked obsolete and is deliberately NOT "
                                  "rebuilt into this branch (disable/remove "
                                  "to retire it; proof: `git apply -R "
                                  "--check <id>.diff` on the pristine "
                                  "upstream mirror)")
            else:
                _why = str((_e.get("dev_absent") or {}).get("reason")
                           or "no usable stored version")
                _emit(res, "out", f"{_e['id']} [{_sc}]: enabled build patch "
                                  f"absent from this build — {_why}")
    except Exception as exc:                    # noqa: BLE001 — note only
        _log.debug("devsrc: runtime-scope note skipped: %s", exc)

    res.stage = "materialize"
    mres = materialize(build_patches, cfg, on_patch_failure=on_patch_failure)
    res.materialize = mres
    # VER-1: the resolver said 'build without it' — loud, honest lines;
    # these patches are NOT in the keg this build ships.
    for sk in mres.get("skipped_patches") or []:
        _emit(res, "err", f"{sk['id']}: SKIPPED this build — no stored "
                          f"version applies (tried "
                          + ", ".join(f"v{t}" for t in sk.get("tried", [])) + ")")
    for c in mres.get("commits") or []:
        if c.get("fallback_from"):
            _emit(res, "out", f"{c['id']}: v{c['fallback_from']} does not "
                              f"apply onto this base — built v{c['v']} "
                              "(nearest tested version) instead")
    if not mres.get("ok"):
        _emit(res, "err", f"materialize FAILED: {mres.get('reason')}")
        for c in mres.get("commits", []):
            _emit(res, "err", f"  applied before failure: {c['id']} "
                              f"v{c.get('v')}")
        _emit(res, "err", "fix or disable the named patch, then re-run")
        if mres.get("failed_patch"):
            _emit(res, "err", "  one way out — disable it and re-run:")
            _emit(res, "err", f"    omlx-uplift patch disable "
                              f"{mres['failed_patch']}")
        _emit(res, "err", f"  investigation: {res.log_path}")
        res.ok, res.returncode = False, 1
        return res

    tip = mres["tip"]
    res.tip = tip
    res.sync_ref = cfg.get("sync_ref")
    res.base_sha = mres.get("base") or ""
    commits = mres.get("commits", [])
    # PROCESS-LOG-1: WHAT landed on the branch — per patch the apply
    # method, file count and resulting commit — so an investigation starts
    # with facts, not guesses.
    _emit(res, "detail", "branch %s re-cut from %s (git checkout -B; one "
                         "commit per patch, deterministic dates)"
          % (mres.get("branch"), str(mres.get("base"))[:12]))
    for c in commits:
        if c.get("sha"):
            _emit(res, "detail",
                  "APPLIED %s v%s — strict patch -p1-style apply "
                  "(uplift diffapply, pre-checked all-or-nothing), "
                  "%s file(s) -> commit %s"
                  % (c["id"], c.get("v"), c.get("files", "?"),
                     c["sha"][:12]))
        elif c.get("skipped") == "already-present":
            _emit(res, "detail", "%s v%s: base already carries the "
                                 "content — no commit"
                  % (c["id"], c.get("v")))
    res.n_applied = len([c for c in commits if c.get("sha")])
    res.n_skipped = len([c for c in commits
                         if c.get("skipped") == "already-present"])

    # CONDITIONAL UPGRADE (user 2026-10-20): materialize is deterministic —
    # the same base + the same patch set cut the SAME tip. If that tip is
    # what the last successful build already produced AND its keg is still
    # on disk, neither omlx HEAD nor the patches moved: nothing to rebuild.
    # Only 'dev upgrade' reaches this (install/--force/dry-run are always
    # full paths); the re-gate below already ran for that tip at its last
    # real build, so skipping it is safe here. The branch-truth stamp is
    # NOT: the same tip can be cut by NEW store entries (a patch removed and
    # re-added with identical bytes, e.g. an upload replaced by its catalog
    # twin), and without a stamp those cards read PENDING until a forced
    # rebuild although the running keg carries them.
    if conditional and not dry_run:
        built_sha = (cfg.get("built_sha") or "").strip()
        bver = (cfg.get("built_version") or "").strip()
        from . import kegstash as _ks
        if built_sha and tip == built_sha and bver and os.path.isdir(
                os.path.join(_ks.cellar_dir(), bver)):
            from . import patches as _patches_skip
            patchsource.mark_dev_applied(
                _patches_skip.PatchStore(), commits,
                skipped=mres.get("skipped_patches") or [])
            res.ok, res.returncode, res.stage = True, 0, "up-to-date"
            _emit(res, "out", "up to date — neither omlx HEAD nor the patch "
                              f"set moved; keg {bver} IS this build "
                              "(dev install or dev upgrade --force rebuilds "
                              "anyway)")
            active = _ks.active_keg()
            if active and active != bver:
                _emit(res, "out", f"note: the ACTIVE keg is '{active}' "
                                  "(a rollback) — 'omlx-uplift dev use "
                                  f"{bver}' switches back")
            return res

    # a materialize skip means the base already carries the patch — when
    # the patch is a since-MERGED PR that means it is no longer needed, so
    # stamp it obsolete NOW (best-effort network). Must run BEFORE
    # mark_dev_applied (which saves its own manifest reload — store-write
    # ordering rule).
    from . import patches as _patches_mod
    store = _patches_mod.PatchStore()
    res.upstreamed = patchsource.mark_upstreamed_if_merged(store, commits)
    # the branch IS the apply step for dev/both scopes — record it so the
    # dashboard stops showing 'pending' forever (reconcile never sees these)
    patchsource.mark_dev_applied(store, commits,
                                 skipped=mres.get("skipped_patches") or [])

    # re-gate BEFORE the rebuild (DEV-context decision 9) — failures mark
    # needs_review per patch, never silently skipped. VER-1: re-gate what
    # ACTUALLY got built (commits carry the fallback versions; resolver-
    # skipped patches built nothing and must not light a needs_review the
    # user already chose — they are reported via skipped_patches).
    built = [c for c in commits if c.get("sha") or c.get("skipped")]
    gated = _build_patches_from_commits(built, patchsource) if built else []
    res.regate_failures = recheck_build_patches(gated) if gated else {}
    for pid, why in (res.regate_failures or {}).items():
        _emit(res, "err", f"{pid}: RE-GATE FAILED (needs_review): {why}")
        _emit(res, "err", "  one way out — disable it and re-run:")
        _emit(res, "err", "    omlx-uplift patch disable " + pid)
        _emit(res, "err", f"  investigation: {res.log_path}")

    flags = _effective_build_flags(cfg, _explicit_flags(
        with_custom_kernel, with_grammar, with_python312), brewutil)
    explicit = bool(with_custom_kernel or with_grammar or with_python312)
    cmd = brewutil.brew_build_cmd(flags)
    if dry_run:
        res.ok, res.returncode, res.stage = True, 0, "dry-run"
        _emit(res, "out", "dry-run: would run: " + " ".join(cmd))
        return res

    # PREFLIGHT (user 2026-10-22): a custom-kernel build on a Mac without
    # the Metal toolchain dies minutes INTO brew (the formula guard is the
    # backstop). Ask interactively up front and offer the setup. The
    # headless path (service, dashboard trigger) cannot ask — but since
    # the 2026-11-21 user laptop handoff it must NOT fall through either: a cold
    # MetalToolchain cryptex mount fails the brew guard 9 s into an
    # otherwise healthy build, and only a pre-build probe can wait the
    # ~1 min the async remount takes.
    if "--with-custom-kernel" in flags:
        import sys as _sys

        if _sys.stdin is not None and _sys.stdin.isatty():
            if not _offer_metal_toolchain():
                _emit(res, "err", "Metal toolchain missing — stopped "
                                  "BEFORE the build: a kernel build "
                                  "cannot succeed without it. Install "
                                  "Xcode + MetalToolchain and re-run, or "
                                  "build plain: remove "
                                  "'--with-custom-kernel' from "
                                  "build_options in dev.json")
                res.ok, res.returncode, res.stage = False, 2, "toolchain"
                return res
        elif not _await_metal_compiler(
                emit=lambda stream, text: _emit(res, stream, text)):
            _emit(res, "err", "Metal compiler not answering — stopped "
                              "BEFORE the build (the formula guard would "
                              "fail the same way seconds in). If this Mac "
                              "has Xcode, the MetalToolchain disk image "
                              "may still be mounting: wait ~1 min and "
                              "press Build again. If it never had the "
                              "toolchain: install Xcode + 'xcodebuild "
                              "-downloadComponent MetalToolchain', or "
                              "build plain — remove "
                              "'--with-custom-kernel' from build_options "
                              "in dev.json")
            res.ok, res.returncode, res.stage = False, 2, "toolchain"
            return res

    # KEG-VERSIONED (user 2026-10-20): a unique fake version per build,
    # stamped right before brew runs so the formula (which reads dev.json)
    # and this build can never disagree. brew installs it into its OWN
    # Cellar directory while the live keg keeps serving — no `reinstall`,
    # no unlink/backup window, and the previous binaries stay in Cellar
    # as the rollback artifact ('same sha, different bytes' impossible).
    import datetime as _dtv

    build_version = (_dtv.datetime.now(_dtv.timezone.utc)
                     .strftime("%Y%m%d.%H%M%S") + "." + tip[:7])
    stale = _ensure_versioned_formula()
    if stale:
        _emit(res, "err", stale)
        _emit(res, "err", f"  investigation: {res.log_path}")
        res.ok, res.returncode, res.stage = False, 2, "formula"
        return res
    cfg = load_config() or cfg
    cfg["build_version"] = build_version
    cfg["build_commit"] = tip
    if explicit and sorted(flags) != sorted(cfg.get("build_options") or []):
        # an explicit CLI flag is STICKY: 'dev install --with-grammar' on a
        # box without vanilla must not undo itself on the next build
        cfg["build_options"] = sorted(flags)
    save_config(cfg)
    res.build_version = build_version

    if warn:
        warn()
    res.stage = "build"
    # U19: the legacy flow needed a stash because brew reinstall DESTROYS
    # the outgoing keg. KEG-VERSIONED: a versioned live keg is already an
    # immutable rollback artifact — stashing it would duplicate GiB for
    # nothing. Legacy HEAD-* live kegs (pre-scheme installs) still stash.
    try:
        from . import kegstash

        live = kegstash.active_keg()
        if live and not kegstash.is_versioned(live):
            r = kegstash.stash()
            _emit(res, "out", f"previous keg stashed: {r['name']} "
                              f"({r['method']}) — rollback: omlx-uplift "
                              f"dev use {r['name'][5:12]}")
            # DEV-13: retention is a policy, not a chore — best-effort
            # prune right after the build-path stash (dev.json
            # keg_stash_keep, default 5 builds; never prunes the slot
            # the active keg occupies). Failure here must never block the
            # rebuild.
            try:
                gone = kegstash.prune()
                if gone:
                    _emit(res, "out", f"keg stash pruned: {', '.join(gone)}")
            except Exception:
                _log.debug("keg stash prune failed", exc_info=True)
    except Exception as exc:
        _emit(res, "err", f"keg stash skipped: {exc}")
    # install owns the pin (decision 3): brew refuses to reinstall a pinned
    # formula, so lift it for this one rebuild and restore it afterwards —
    # on success AND on failure (the pin must never silently disappear)
    subprocess.run(["brew", "unpin", "omlx-dev"], capture_output=True)
    # LINK-RECORD: heal a brew linked-keg record left pointing at another
    # keg (stale after `dev use`/`rollback`, or dangling) — `brew
    # reinstall` aborts its link step on it and `brew unlink` cannot
    # clear it. Best-effort: must never block the rebuild.
    try:
        from . import kegstash

        healed = kegstash.repair_link_record()
        if healed:
            _emit(res, "out", f"self-heal: {healed}")
    except Exception as exc:
        _emit(res, "err", f"link-record repair skipped: {exc}")
    _emit(res, "out", "running: " + " ".join(cmd))
    # --quiet skips brew's caveats entirely (formula_installer: return if
    # quiet?) — the restart hint we print after RESULT replaces them.
    # KEG-VERSIONED: brew's install-time cleanup would prune the PREVIOUS
    # Cellar versions we keep as rollback artifacts — retention is ours
    # (prune_cellar below, keg_stash_keep), never brew's.
    import os as _os
    import time as _t
    _env = dict(_os.environ, HOMEBREW_NO_INSTALL_CLEANUP="1")
    _t0 = _t.monotonic()
    rc = _stream_build(res, [*cmd, "--quiet"], env=_env)
    _emit(res, "detail", "brew exited rc=%d after %ds (cwd %s)"
          % (rc, int(_t.monotonic() - _t0), os.getcwd()))
    if rc != 0:
        subprocess.run(["brew", "pin", "omlx-dev"], capture_output=True)
        _emit(res, "err", "brew build FAILED — the live keg was never "
                          "touched (pin restored)")
        _emit(res, "err", f"  investigation: {res.log_path}")
        res.ok, res.returncode = False, rc
        return res
    subprocess.run(["brew", "pin", "omlx-dev"], capture_output=True)
    # HARD VERIFICATION: brew can print Error and still exit 0 (observed
    # 2026-10-20 with the already-installed refusal) — the ONLY proof a
    # build happened is the keg directory our stamped version names.
    _expected_keg = os.path.join(kegstash.cellar_dir(), build_version)
    if not os.path.isdir(_expected_keg):
        _emit(res, "err", f"brew exited {rc} but no keg was installed at "
                          f"Cellar/omlx-dev/{build_version} — the build did "
                          "NOT happen (live keg untouched)")
        _emit(res, "err", f"  investigation: {res.log_path}")
        res.ok, res.returncode, res.stage = False, rc or 1, "verify"
        return res
    # UP-60 guard #2/#3: brew can exit 0 with a keg that cannot import its own
    # engine (observed 2026-10-29: mlx-lm downgraded to 0.31.1 by the formula's
    # late pip step, `from mlx_lm.generate import GenerationBatch` failed at
    # BOOT, and the build log said success). Probe the NEW keg's own interpreter
    # BEFORE the link switch, so a bad resolution fails the install and the
    # running board keeps the old keg instead of dying on restart.
    probes = devguard.post_build_probes(devguard.keg_python(_expected_keg))
    if probes and skip_guard:
        _emit(res, "warn", "post-build import probes FAILED but --force was "
                           "given — activating anyway; the board may not start")
        for label, err in probes:
            _emit(res, "warn", f"  [{label}] {err}")
        probes = []
    if probes:
        _emit(res, "err", "the freshly built keg CANNOT serve omlx - refusing "
                          "to activate it; the live keg is unchanged")
        for label, err in probes:
            _emit(res, "err", f"  import check failed [{label}]: {err}")
        _emit(res, "err", f"  keg: {_expected_keg}")
        _emit(res, "err", "  most likely a tap/source dependency skew "
                          "(UP-60): brew update, then rebuild; "
                          "`omlx-uplift dev install --force` skips this check")
        _emit(res, "err", f"  investigation: {res.log_path}")
        res.ok, res.returncode, res.stage = False, 1, "probe"
        return res
    _emit(res, "detail", "post-build import probes OK")

    # LINK SWITCH: brew ran --skip-link, so the live keg is still linked.
    # Flip opt/, brew's link record and the bin symlinks through our own
    # activate (same tested path as `dev use`). force=True is legitimate
    # here: the dev board by design still runs from the OLD keg.
    try:
        sw = kegstash.activate(build_version, force=True)
        _emit(res, "out", f"active keg switched to {sw['cellar_name']} "
                          "(the running server keeps the old code until "
                          "restart)")
    except Exception as exc:
        _emit(res, "err", f"build OK but the link switch FAILED: {exc} — "
                          "the live keg is UNCHANGED; retry the switch "
                          f"with: omlx-uplift dev use {build_version}")
        res.ok, res.returncode, res.stage = False, 1, "switch"
        return res
    cfg = load_config() or cfg
    cfg["built_sha"] = tip
    cfg["built_version"] = build_version
    # DEV-11: the base commit this keg was cut from — the boot hook
    # compares the CURRENT sync-ref tip against it to decide "HEAD moved"
    # without re-running materialize.
    cfg["built_base"] = res.base_sha
    # wall-clock build completion: the dashboard compares it against the
    # running service's start time to show RESTART NEEDED (DEV-6)
    cfg["built_at"] = _patches.now_iso()
    save_config(cfg)
    res.cfg = cfg
    mounted = brewutil.mount_into_dev_keg()
    _emit(res, "out", f"omlx-dev built from {tip[:12]}; .pth mount "
                      + ("refreshed" if mounted else
                         "skipped (python minor mismatch — the uplift "
                         "carry below may heal it; the mount proof is "
                         "the judge)"))
    # KEG-VERSIONED retention: newest keg_stash_keep build dirs plus the
    # active keg survive; older Cellar directories (and the legacy HEAD-*
    # one this scheme replaces) are dropped here, deliberately — brew's
    # own cleanup is disabled for our builds and knows no policy.
    # Best-effort: retention must never fail a good build.
    try:
        from . import kegstash as _ks

        gone = _ks.prune_cellar()
        if gone:
            _emit(res, "out", "cellar retention: removed " + ", ".join(gone))
    except Exception:
        _log.debug("cellar retention failed", exc_info=True)
    # UPLIFT CARRY (user 2026-10-27): one command must leave the BOARD
    # consistent. If the engine python minor just moved out from under
    # the deployed uplift keg (the .pth shares site-packages, minors must
    # match), rebuild the uplift HEAD keg now — its formula auto-follows
    # the engine. Runs in a child (the swap deletes THIS CLI's keg
    # mid-flight). Failure is loud but never fails the engine build: the
    # keg switch already happened; the emitted lines name the manual fix.
    try:
        need = _uplift_carry_needed(brewutil)
        if need:
            _emit(res, "out", f"engine python {need[0][0]}.{need[0][1]} != "
                              f"uplift keg {need[1][0]}.{need[1][1]} — "
                              "carrying the uplift keg over")
            if not _carry_uplift_keg(
                    lambda s, t: _emit(res, s, t)):
                _emit(res, "err", "uplift carry incomplete — finish by "
                                  "hand: brew uninstall omlx-uplift && "
                                  "HOMEBREW_NO_INSTALL_CLEANUP=1 brew "
                                  "install --HEAD omlx-uplift && "
                                  "omlx-uplift install")
    except Exception as exc:
        _emit(res, "err", f"uplift carry probe failed (engine build "
                          f"unaffected): {exc}")
    # MOUNT PROOF (one-command close, user 2026-11-05): the README and the
    # SYNC-1 fire stop at 'dev install' now, so the proof that used to
    # live in the trailing 'omlx-uplift install' runs here — after the
    # carry, which may just have healed a minor mismatch.
    if _mount_proof(brewutil, lambda s, t: _emit(res, s, t)) is False:
        res.ok, res.returncode, res.stage = False, 1, "mount"
        return res
    res.ok, res.returncode, res.stage = True, 0, "ok"
    return res


def _mount_proof(brewutil, emit) -> bool | None:
    """Mount retry + import proof at build close. True proved, None
    nothing to prove (no keg python resolvable — test/CI harnesses),
    False broken mount (emit names the fix). The .pth alone proves
    nothing: probe the target env the way the server boots it, same
    contract as cmd_install's mount check."""
    dtp = getattr(brewutil, "default_target_python", None)
    eng_py = dtp("omlx-dev") if dtp else None
    if eng_py is None:
        emit("warn", "mount proof skipped: no omlx-dev keg python "
                     "resolvable from this process")
        return None
    if not brewutil.mount_into_dev_keg():
        emit("err", "uplift .pth NOT mounted into the new keg (python "
                    "minor mismatch survived the carry) — connect Uplift "
                    "by hand: omlx-uplift install --formula omlx-dev")
        return False
    from .cli import _verify_mount
    ok, detail = _verify_mount(str(eng_py))
    if ok:
        emit("out", "mount check: OK (omlx.server imports with Uplift "
                    "mounted)")
        return True
    emit("err", "build OK and the keg is active, but the UPLIFT MOUNT "
                f"PROOF FAILED — /uplift/ will 404 until fixed:\n  "
                f"{detail}\n  retry by hand: omlx-uplift install "
                "--formula omlx-dev")
    return False


def _build_patches_from_commits(commits: list[dict], patchsource) -> list[dict]:
    """VER-1: the enabled_build_patches shape ({id, version, diff_bytes})
    for versions that ACTUALLY materialized (commits carry the fallback v
    when the desired one did not apply) — the re-gate must judge what the
    brew build sees, not what the store wanted. 'already-present' commits
    carry no new bytes (base has them); they gate from the stored file too
    so the loop keeps its per-patch order signal."""
    from . import patches as _patches_mod

    store = _patches_mod.PatchStore()
    manifest = store.load()
    out = []
    for c in commits:
        entry = store.find(manifest, c["id"])
        if not entry:
            continue
        ver = store.get_version(entry, c.get("v")) or {}
        data = _read_stored_diff(store, ver) if ver.get("patch_file") else None
        if data is None:
            continue
        out.append({"id": c["id"], "version": c.get("v"), "diff_bytes": data})
    return out


def recheck_build_patches(build_patches: list[dict]) -> dict:
    """BE-1(4): public re-gate of every enabled build patch against the
    freshly checked-out base — the loop that cli._regate_build_patches used
    to reimplement from devsrc PRIVATES. Gated against a detached worktree
    at the pristine base, each patch applied in materialization order so
    the next gates against the tree materialize actually built.
    Returns {patch_id: reason} for failures (state=needs_review stamped,
    store saved once, only on failures)."""
    from . import patchsource

    cfg = load_config() or {}
    from . import patches as _patches_mod
    store = _patches_mod.PatchStore()
    failures: dict[str, str] = {}
    if not build_patches or not cfg.get("src_path"):
        return failures
    path = src_path(cfg)
    tmp = tempfile.mkdtemp(prefix="uplift-regate-")
    try:
        wt = detached_base_worktree(cfg, tmp)
    except DevsrcError as exc:
        _log.warning("re-gate skipped (worktree at base failed): %s", exc)
        return failures
    try:
        manifest = store.load()
        for p in build_patches:
            # gate against the tree as the NEXT patch will find it: base +
            # all earlier patches in materialization order
            entry = store.find(manifest, p["id"])
            if entry is None:
                continue
            result = patchsource.validate(
                p["diff_bytes"], wt,
                reverse=bool(entry.get("reversal")), skip_patterns=None,
                tree_kind="src")     # detached base worktree, not a keg
            if not result["ok"]:
                entry["state"] = "needs_review"
                why = gate_failure_detail(result)
                entry["state_detail"] = "re-gate after dev install failed: " + why
                failures[p["id"]] = why
                # still apply so later patches gate against the same tree
                # materialize actually built (materialize committed them)
            try:
                apply_one(wt, p["id"], p.get("version", 0), p["diff_bytes"])
            except DevsrcError:
                pass
        if failures:
            store.save(manifest)
    finally:
        _git(["worktree", "remove", "--force", tmp], cwd=path, check=False)
    return failures


def detached_base_worktree(cfg: dict, target: str) -> str:
    """Public wrapper: detached git worktree of the pristine build base at
    `target` - the commit materialize() re-cuts uplift-dev from, so a base
    PIN counts too (it used to take the sync-ref tip unconditionally, which
    gated candidates against a tree the pinned build never uses)."""
    path = src_path(cfg)
    base = base_sha_of(cfg)
    if not base:
        remote, ref = _sync_parts(cfg)
        base = f"refs/remotes/{remote}/{ref}"
    _git(["worktree", "add", "--detach", "-q", target, base], cwd=path)
    return target


def apply_one(path: str, pid: str, v: int, diff_bytes: bytes) -> None:
    """Public alias of the materialize-internal single-patch apply (BE-1(4):
    cli must not call _apply_one)."""
    return _apply_one(path, pid, v, diff_bytes)


# ---------------------------------------------------------------------------
# PATCH-REBASE (user 2026-11-12): a user's own build patch that no longer
# applies onto a new base used to need five hand-typed git/CLI steps. The
# build prompt now names one command; this is it.
# ---------------------------------------------------------------------------

def rebase_dir(store, pid: str) -> str:
    """Where a rebase in progress lives (a detached worktree of dev-src at
    the build base). Kept OUTSIDE dev-src so a re-cut of uplift-dev never
    touches it, and per patch so two rebases cannot collide."""
    return os.path.join(store.base_dir, "rebase", pid)


def _rebase_drop(path: str, wt: str) -> None:
    _git(["worktree", "remove", "--force", wt], cwd=path, check=False)
    shutil.rmtree(wt, ignore_errors=True)
    _git(["worktree", "prune"], cwd=path, check=False)
    try:
        os.unlink(wt + ".base")
    except OSError:
        pass


def _diff_paths(diff_bytes: bytes) -> list[str]:
    from . import diffapply
    parsed = diffapply.parse_diff(diff_bytes or b"")
    if not parsed.get("ok"):
        return []
    return sorted({f.get("path") for f in parsed.get("files", [])
                   if f.get("path")})


def rebase_patch(store, pid: str, tree_root: str = "",
                 cont: bool = False, fetch: bool = True) -> dict:
    """`omlx-uplift patch rebase <id> [--continue]`: carry a user's own
    build patch (upload kind, scope dev/both) onto the base the next
    `dev install` will use, and store the result as the next version.

    1. fetch the sync ref, make a detached worktree of the build base;
    2. `git apply --3way` the DESIRED version (git uses the diff's blob ids
       to merge for real, so a context-only shift lands with no conflict);
    3. conflicts -> stop, keep the worktree, name the files; the operator
       edits them and runs `--continue`;
    4. clean -> regenerate the diff from the tree, compile-check every touched
       python file, reset the worktree to the base and hand the bytes to
       patchsource.update_patch with the worktree as build root: the SAME
       strict zero-fuzz gate as every other add, then promote.
    The gate is never loosened: the 3-way merge only produces candidate
    bytes, and those bytes must pass the normal strict gate."""
    from . import patchsource

    cfg = load_config()
    if not cfg:
        return {"ok": False, "reason": "omlx-dev is not set up on this "
                "machine - run 'omlx-uplift dev install' first"}
    manifest = store.load()
    p = store.find(manifest, pid)
    if p is None:
        return {"ok": False, "reason": f"unknown patch id: {pid}"}
    src = p.get("source") or {}
    if p.get("curated") and not p.get("curated_adopted"):
        return {"ok": False, "reason": (
            f"{pid} comes from the curated catalog: its new version arrives "
            "with the next 'omlx-uplift dev upgrade' when it is published. "
            f"To keep your own rebased copy instead, run 'omlx-uplift patch "
            f"adopt {pid}' first")}
    if src.get("kind") in ("github_pr", "url"):
        return {"ok": False, "reason": (
            f"{pid} follows an online source ({src.get('kind')}): update that "
            f"source, then run 'omlx-uplift patch update {pid}'")}
    if not _patches.scope_touches_dev(_patches.patch_scope(p)):
        return {"ok": False, "reason": (
            f"{pid} is a runtime patch (scope omlx); rebase works on build "
            "patches (scope dev or both)")}

    path = src_path(cfg)
    wt = rebase_dir(store, pid)
    old_v = p.get("desired_version")
    ver = store.get_version(p, old_v)
    old = patchsource._read_patch_file(store, ver) if ver else None
    if not old:
        return {"ok": False, "reason": f"{pid}: stored v{old_v} bytes are "
                "missing from the store"}

    if cont:
        try:
            with open(wt + ".base") as fh:
                base = fh.read().strip()
        except OSError:
            base = ""
        if not base or not os.path.isdir(wt):
            return {"ok": False, "reason": (
                f"no rebase of {pid} is in progress - run 'omlx-uplift patch "
                f"rebase {pid}' first")}
    else:
        if fetch:
            fetch_sync_ref(cfg)
        base = base_sha_of(cfg)
        if not base:
            return {"ok": False, "reason": f"sync ref {cfg.get('sync_ref')} "
                    "is not fetched"}
        _rebase_drop(path, wt)
        os.makedirs(os.path.dirname(wt), exist_ok=True)
        _git(["worktree", "add", "--detach", "-q", wt, base], cwd=path)
        # a version that still applies strictly needs no new version:
        # storing one anyway is churn the next build would not need
        from . import diffapply
        if diffapply.check_diff(old, wt).get("ok"):
            _rebase_drop(path, wt)
            return {"ok": True, "unchanged": True, "rebased_from": old_v,
                    "base": base, "note": (
                        f"v{old_v} still applies onto {base[:12]} - nothing "
                        "to rebase")}
        with open(wt + ".base", "w") as fh:
            fh.write(base + "\n")
        with tempfile.NamedTemporaryFile(suffix=".diff", delete=False) as tf:
            tf.write(old)
            tmpdiff = tf.name
        try:
            proc = _git(["apply", "--3way", "--whitespace=nowarn", tmpdiff],
                        cwd=wt, check=False)
        finally:
            os.unlink(tmpdiff)
        unmerged = _git(["diff", "--name-only", "--diff-filter=U"],
                        cwd=wt, check=False).stdout.split()
        if unmerged:
            return {"ok": False, "stage": "conflict", "worktree": wt,
                    "base": base, "conflicts": unmerged, "reason": (
                        f"{pid} v{old_v}: {len(unmerged)} file(s) need a "
                        f"human decision: {', '.join(unmerged)}. Edit them in "
                        f"{wt} (remove the <<<<<<< / >>>>>>> markers), then "
                        f"run 'omlx-uplift patch rebase {pid} --continue'")}
        if proc.returncode != 0:
            msg = (proc.stderr or proc.stdout or "").strip().splitlines()
            _rebase_drop(path, wt)
            return {"ok": False, "stage": "apply", "reason": (
                f"{pid} v{old_v}: git could not merge it onto "
                f"{base[:12]}: {msg[-1] if msg else proc.returncode}")}

    # finish: stage everything, refuse leftover markers, regenerate
    _git(["add", "-A"], cwd=wt)
    if _git(["diff", "--name-only", "--diff-filter=U"], cwd=wt,
            check=False).stdout.split():
        return {"ok": False, "stage": "conflict", "worktree": wt,
                "base": base, "reason": "unresolved files remain"}
    raw = subprocess.run(["git", "diff", "--cached", "--binary", base],
                         cwd=wt, capture_output=True)
    new = raw.stdout
    if raw.returncode != 0 or not new.strip():
        return {"ok": False, "worktree": wt, "reason": (
            "the rebased tree has no changes against the base - is the "
            "patch already upstream? check with 'omlx-uplift patch status'")}
    marked = [ln for ln in new.splitlines()
              if ln.startswith((b"+<<<<<<< ", b"+>>>>>>> "))
              or ln == b"+======="]
    if marked:
        return {"ok": False, "stage": "conflict", "worktree": wt,
                "base": base, "reason": (
                    f"conflict markers are still in the files under {wt} - "
                    f"remove them, then run 'omlx-uplift patch rebase {pid} "
                    "--continue'")}
    new_paths = _diff_paths(new)
    compile_errors = []
    for rel in new_paths:
        full = os.path.join(wt, rel)
        if rel.endswith(".py") and os.path.isfile(full):
            try:
                with open(full, "rb") as fh:
                    compile(fh.read(), rel, "exec", dont_inherit=True)
            except (SyntaxError, ValueError) as exc:
                compile_errors.append(f"{rel}: {exc}")
    if compile_errors:
        return {"ok": False, "stage": "compile", "worktree": wt,
                "base": base, "reason": "; ".join(compile_errors[:5])}

    # gate against the PRISTINE base: reset the worktree, then the normal
    # strict add/update lane decides (store vN+1, tested_base, promote)
    _git(["reset", "-q", "--hard", base], cwd=wt)
    _git(["clean", "-fdq"], cwd=wt)
    res = patchsource.update_patch(store, pid, tree_root,
                                   source={"kind": "upload", "data": new},
                                   build_root=wt)
    res = dict(res)
    res["rebased_from"] = old_v
    res["base"] = base
    old_paths = _diff_paths(old)
    if set(old_paths) != set(new_paths):
        res["file_set_changed"] = {
            "added": sorted(set(new_paths) - set(old_paths)),
            "dropped": sorted(set(old_paths) - set(new_paths))}
    _rebase_drop(path, wt)
    return res
