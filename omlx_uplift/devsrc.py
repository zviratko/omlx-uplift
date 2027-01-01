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

import contextlib
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile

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


def candidate_bases(*, carrier: bool = False) -> list[str]:
    """Preserve distinct legacy carrier and shared-store config searches."""
    env = os.environ.get("OMLX_BASE_PATH")
    canonical = os.path.expanduser("~/.omlx/uplift")
    coexist = os.path.join(os.path.expanduser(RUNTIME_DEFAULTS["base_path"]), "uplift")
    if carrier:
        bases = [os.path.join(env, "uplift")] if env else []
        bases.extend((canonical, coexist))
    else:
        bases = [os.path.dirname(dev_json_path()), canonical if env else coexist]
    return list(dict.fromkeys(bases))


def load_config(base_dir: str | None = None) -> dict | None:
    """dev.json contents, or None when absent/unreadable (never raises).

    With an explicit base_dir, reads exactly that dir. Without one, the
    env/canonical base is tried first, then the standard coexistence
    layout (~/.omlx-dev/uplift): bootstrap may have run in a shell whose
    OMLX_BASE_PATH differed from this process's — dev.json must still be
    found (user-machine split, 2026-09-24)."""
    for base in [base_dir] if base_dir is not None else candidate_bases():
        try:
            with open(dev_json_path(base), "r", encoding="utf-8") as fh:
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
        timeout: float | None = None, *, text: bool = True,
        env_extra: dict | None = None) -> subprocess.CompletedProcess:
    env = dict(os.environ | (env_extra or {}), GIT_TERMINAL_PROMPT="0", GIT_ASKPASS="echo")
    tmo = timeout if timeout is not None else GIT_TIMEOUT_S
    try:
        proc = subprocess.run(["git"] + args, cwd=cwd,
                              capture_output=True, text=text,
                              timeout=tmo, env=env)
    except subprocess.TimeoutExpired as exc:
        detail = f"git {' '.join(args)} timed out after {tmo:.0f}s"
        if check:
            raise DevsrcError(detail) from exc
        return subprocess.CompletedProcess(["git"] + args, returncode=124,
                                           stdout="" if text else b"",
                                           stderr=detail if text else detail.encode())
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
        
        shutil.rmtree(tmp, ignore_errors=True)
    if not res.get("ok"):
        fails = [f for f in res.get("files", []) if f.get("status") == "fail"]
        detail = "; ".join(f"{f['path']}" for f in fails[:5]) or res.get("reason")
        raise DevsrcError(f"build patch {pid} v{v} does not apply onto the "
                          f"sync base: {detail}")
    return res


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
    return _add_worktree(path, target, base)


def _add_worktree(path: str, target: str, ref: str) -> str:
    proc = _git(["worktree", "add", "--detach", "-q", target, ref], cwd=path)
    if proc.returncode:
        raise DevsrcError(f"worktree add failed at {ref}")
    return target


def _remove_worktree(path: str, target: str) -> None:
    _git(["worktree", "remove", "--force", target], cwd=path, check=False)


@contextlib.contextmanager
def temporary_worktree(cfg: dict, prefix: str, *, ref: str | None = None):
    """Use the pinned build base unless a probe needs a specific revision.

    The directory belongs to this scope even if checkout fails. A rebase
    instead owns its persistent path across conflict and --continue.
    """
    path = src_path(cfg)
    with tempfile.TemporaryDirectory(prefix=prefix, ignore_cleanup_errors=True) as tmp:
        wt = (detached_base_worktree(cfg, tmp) if ref is None
              else _add_worktree(path, tmp, ref))
        try:
            yield wt
        finally:
            _remove_worktree(path, tmp)


def apply_one(path: str, pid: str, v: int, diff_bytes: bytes) -> None:
    """Public alias of the materialize-internal single-patch apply (BE-1(4):
    cli must not call _apply_one)."""
    return _apply_one(path, pid, v, diff_bytes)


from .devsrc_materialize import (  # noqa: E402, F401
    _count_only_in,
    base_distance,
    gate_failure_detail,
    _tested_phrase,
    _alternate_versions,
    _read_stored_diff,
    _PatchSkip,
    _apply_with_ladder,
    _pass_collision_suffix,
    materialize,
    ensure_formula_branch,
    expected_tip,
    _EXP_CACHE,
    _EXP_CACHE_MAX,
    _EXP_LOCK,
    _expected_tip_key,
    expected_tip_cache_clear,
    _expected_tip_run,
    tree_of,
    classify_build,
    prune_stale_build_stamps,
    status,
    _patch_commits,
    _merge_base,
    _patch_in_base,
    drift_check,
    _added_lines,
)
from .devsrc_setup import (  # noqa: E402, F401
    _METAL_PROBE_TIMEOUT_S,
    _METAL_MOUNT_BUDGET_S,
    _METAL_MOUNT_POLL_S,
    _metal_compiler_ok,
    _xcode_usable,
    _offer_metal_toolchain,
    _await_metal_compiler,
    _ask_build_options,
    ask,
    install_config,
    RUNTIME_DEFAULTS,
    DEFAULT_BUILD_OPTIONS,
    SHARE_DEFAULTS,
    SHARE_FILENAMES,
    NEVER_SHARE,
    runtime_config,
    share_map,
    vanilla_base,
    realize_share,
    port_in_use,
    vanilla_port,
)
from .devsrc_carry import (  # noqa: E402, F401
    BuildResult,
    _emit,
    _ANSI_RE,
    _sanitize,
    _stream_build,
    PYTHON_FLAGS,
    PYTHON_MINORS,
    _explicit_flags,
    keg_python,
    wanted_python,
    _effective_build_flags,
    _uplift_carry_needed,
    _brewutil_ref,
    _remount_cmd,
    _carry_steps,
    _do_carry_uplift_keg,
    _carry_uplift_keg,
    _base_pyproject,
    _prebuild_dependency_guard,
    _vanilla_keg_site_packages,
    _ensure_tap_formula,
    _mount_proof,
    _build_patches_from_commits,
)
from .devsrc_build import (  # noqa: E402, F401
    run_dev_build,
    _refresh_patch_sources,
    _run_dev_build_body,
    recheck_build_patches,
)
from .devsrc_rebase import (  # noqa: E402, F401
    rebase_dir,
    _rebase_drop,
    _diff_paths,
    rebase_patch,
)

__all__ = [
    "ATTRIBUTION_LINE",
    "BuildResult",
    "DEFAULT_BUILD_OPTIONS",
    "DEV_BRANCH_DEFAULT",
    "DevsrcError",
    "GIT_TIMEOUT_S",
    "NEVER_SHARE",
    "RUNTIME_DEFAULTS",
    "SHARE_DEFAULTS",
    "SHARE_FILENAMES",
    "UPSTREAM_CANONICAL",
    "_ANSI_RE",
    "_EXP_CACHE",
    "_EXP_CACHE_MAX",
    "_EXP_LOCK",
    "_METAL_MOUNT_BUDGET_S",
    "_METAL_MOUNT_POLL_S",
    "_METAL_PROBE_TIMEOUT_S",
    "_PATCH_SUBJECT_RE",
    "_PatchSkip",
    "_added_lines",
    "_alternate_versions",
    "_apply_one",
    "_apply_with_ladder",
    "_ask_build_options",
    "_await_metal_compiler",
    "_base_pyproject",
    "_brewutil_ref",
    "_build_patches_from_commits",
    "_carry_steps",
    "_carry_uplift_keg",
    "_commit_message",
    "_count_only_in",
    "_diff_paths",
    "_do_carry_uplift_keg",
    "_drift_quiet_ids",
    "_effective_build_flags",
    "_emit",
    "_ensure_tap_formula",
    "_expected_tip_key",
    "_expected_tip_run",
    "_explicit_flags",
    "_formula_head_url",
    "_git",
    "_log",
    "_merge_base",
    "_metal_compiler_ok",
    "_mount_proof",
    "_normalize_git_url",
    "_offer_metal_toolchain",
    "_pass_collision_suffix",
    "_patch_commits",
    "_patch_in_base",
    "_prebuild_dependency_guard",
    "_read_stored_diff",
    "_rebase_drop",
    "_refresh_patch_sources",
    "_remount_cmd",
    "_rev_parse",
    "_run_dev_build_body",
    "_same_url",
    "_sanitize",
    "_stream_build",
    "_sync_parts",
    "_tap_abs_path",
    "_tested_phrase",
    "_uplift_carry_needed",
    "_vanilla_keg_site_packages",
    "_xcode_usable",
    "apply_one",
    "ask",
    "base_distance",
    "base_sha_of",
    "classify_build",
    "detached_base_worktree",
    "detect_origin",
    "dev_json_path",
    "drift_check",
    "ensure_clone",
    "ensure_formula_branch",
    "expected_tip",
    "expected_tip_cache_clear",
    "fetch_sync_ref",
    "gate_failure_detail",
    "install_config",
    "load_config",
    "materialize",
    "pin_regate_hint",
    "port_in_use",
    "prune_stale_build_stamps",
    "realize_share",
    "rebase_dir",
    "rebase_patch",
    "recent_commits",
    "recheck_build_patches",
    "run_dev_build",
    "runtime_config",
    "save_config",
    "share_map",
    "src_path",
    "status",
    "tree_of",
    "vanilla_base",
    "vanilla_port",
    "worktree_clean",
]
