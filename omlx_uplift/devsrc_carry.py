"""dev-src build result, log streaming, build flags, uplift keg carry, dep guard, and formula helpers."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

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
    from . import devsrc as _ds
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
            _ds._log.debug("build progress callback failed", exc_info=True)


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
    # brew runs the build in its own pseudo-terminal and sizes it with
    # `tput cols`. Behind our pipe that says 80, so brew cut every long
    # command line. COLUMNS overrides it; the real terminal wraps.
    env = dict(os.environ if env is None else env, COLUMNS="500")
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


# engine pythons the omlx-dev formula can build on. 3.11 is upstream's own
# default and NOT a formula option: its flag only exists here, to drop a
# saved newer choice.
PYTHON_MINORS = ("3.11", "3.12", "3.13", "3.14")
PYTHON_DEFAULT_FLAG = "--with-python311"
PYTHON_FLAGS = frozenset(
    "--with-python" + m.replace(".", "") for m in PYTHON_MINORS)


def _explicit_flags(with_custom_kernel: bool, with_grammar: bool,
                    python_minor: str | None = None) -> set:
    flags = set()
    if with_custom_kernel:
        flags.add("--with-custom-kernel")
    if with_grammar:
        flags.add("--with-grammar")
    if python_minor:
        flags.add("--with-python" + python_minor.replace(".", ""))
    return flags


def _effective_build_flags(cfg: dict | None, explicit: set,
                           brewutil) -> set:
    """Formula options for one build (SYNC-1 2026-10-22 resolution):
    explicit CLI/dashboard flag > saved bootstrap answer (dev.json
    'build_options'; [] means the user chose a plain build) > brew receipt
    inheritance (user decision 2026-09-24 — kept for configs that predate
    build_options: dev receipt first, else the vanilla omlx one, which is
    simply empty on a dev-only box).

    The engine python and the feature options (kernels, grammar) are two
    separate choices: a flag replaces only its own group, so
    `--with-python314` alone keeps the saved kernels and grammar, and
    `--with-grammar` alone keeps the saved python."""
    explicit = set(explicit)
    python, features = explicit & PYTHON_FLAGS, explicit - PYTHON_FLAGS
    if not (python and features):
        saved = (cfg or {}).get("build_options")
        if saved is None:
            saved = (brewutil.receipt_used_options("omlx-dev")
                     or brewutil.receipt_used_options("omlx"))
        saved = set(saved)
        python = python or saved & PYTHON_FLAGS
        features = features or saved - PYTHON_FLAGS
    return (features | python) - {PYTHON_DEFAULT_FLAG}


def python_of_flags(flags) -> str:
    """Python minor a set of build flags selects ("3.11" without one)."""
    for m in PYTHON_MINORS:
        if "--with-python" + m.replace(".", "") in flags:
            return m
    return PYTHON_MINORS[0]


def wanted_python(cfg: dict | None, explicit: set | None = None) -> str:
    """Python minor the next omlx-dev build will use."""
    return python_of_flags(
        _effective_build_flags(cfg, explicit or set(), _brewutil_ref()))


def keg_python(version: str | None) -> str | None:
    """Python minor an installed omlx-dev build runs on, read from its
    directory layout. None when the build or its venv is not there."""
    from . import kegstash
    if not version:
        return None
    lib = Path(kegstash.cellar_dir()) / version / "libexec" / "lib"
    for m in PYTHON_MINORS:
        if (lib / f"python{m}").is_dir():
            return m
    return None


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
    from . import devsrc as _ds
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
        _ds._log.debug("brew cellar probe failed", exc_info=True)
    return ["omlx-uplift", "install"]


def _carry_steps() -> list:
    """The documented HEAD-lane uplift swap, in order. fetch first (stale
    cache-clone trap), uninstall before install (a same-sha HEAD install
    is a silent no-op). --force removes EVERY version: with an older
    HEAD-* keg left over, `brew install --HEAD` installs nothing and still
    exits 0 (user machine 2027-01-01, reproduced on the devbox). The remount is
    not listed here: its interpreter exists only after these steps."""
    return [
        (["brew", "fetch", "--HEAD", "omlx-uplift"], "refresh tap clone"),
        (["brew", "uninstall", "--force", "omlx-uplift"], "remove old keg"),
        (["brew", "install", "--HEAD", "--quiet", "omlx-uplift"],
         "rebuild following the engine"),
    ]


def _do_carry_uplift_keg(runner=subprocess.run) -> bool:
    """Worker: runs the swap sequentially; prints progress for the
    parent. THIS RUNS IN A CHILD INTERPRETER (see _carry_uplift_keg): the
    venv it lives in is the very keg being deleted mid-flight — imports
    must be complete before brew starts unlinking, and they are (this
    function's module graph loaded at child startup)."""
    import os

    env = dict(os.environ, HOMEBREW_NO_INSTALL_CLEANUP="1")
    remount = (None, "remount .pth (minor guard applies)")
    for cmd, why in [*_carry_steps(), remount]:
        # resolved only now: before the swap it would name an old keg
        cmd = cmd or _remount_cmd(runner)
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


def _base_pyproject(cfg: dict, path: str) -> tuple[str | None, str]:
    """(pyproject.toml text, label) AT THE SYNC REF the build cuts from.

    The working tree is useless here: it still sits on the previous uplift-dev
    tip, so its pins are one base behind (UP-60)."""
    from . import devsrc as _ds
    ref = cfg.get("sync_ref") or "origin/main"
    try:
        pr = _ds._git(["rev-parse", ref], cwd=path)
        sha = pr.stdout.strip() if pr.returncode == 0 else None
        if not sha:
            return None, f"{ref}:pyproject.toml"
        pr = _ds._git(["show", f"{sha}:pyproject.toml"], cwd=path)
        if pr.returncode == 0:
            text = pr.stdout.decode("utf-8", "replace") if isinstance(
                pr.stdout, bytes) else str(pr.stdout)
            return text, f"{sha[:12]}:pyproject.toml"
    except Exception:
        _ds._log.debug("pyproject read from git failed", exc_info=True)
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


def _installed_uplift_rev() -> str | None:
    """Commit of the running uplift when it is a brew HEAD keg
    (Cellar/omlx-uplift/HEAD-<sha>[_N]), else None. A stable keg is never
    ahead of its tap: brew needs the newer tap before it installs a newer
    stable, so only HEAD kegs can outrun the tap formula."""
    m = re.search(r"/Cellar/omlx-uplift/HEAD-([0-9a-f]{7,40})(?:_\d+)?/",
                  str(Path(__file__).resolve()))
    return m.group(1) if m else None


def _brew_update() -> tuple[int, str]:
    """`brew update`: the documented way to refresh taps now. An explicit
    update ignores brew's auto-update timer (HOMEBREW_AUTO_UPDATE_SECS) by
    design. Returns (returncode, last output line)."""
    try:
        out = subprocess.run(["brew", "update"], capture_output=True,
                             text=True, timeout=300)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, str(exc)
    lines = (out.stdout + out.stderr).strip().splitlines()
    return out.returncode, (lines[-1] if lines else "")


def _tap_lags(tap_root: str, rev: str | None) -> bool:
    """True when the tap checkout does not contain the installed uplift
    commit `rev` (behind it, or the commit is unknown to the checkout).
    False when there is nothing to compare (no HEAD keg, or the tap is not
    a git checkout): never refuse a build on a question we cannot answer."""
    if not rev:
        return False
    from . import devsrc as _ds
    try:
        if _ds._git(["rev-parse", "--git-dir"], cwd=tap_root, check=False,
                    timeout=30, text=False).returncode:
            return False
        result = _ds._git(["merge-base", "--is-ancestor", rev, "HEAD"],
                          cwd=tap_root, check=False, timeout=30, text=False)
        # A missing commit means lag, but a timeout proves nothing.
        return result.returncode not in (0, 124)
    except OSError:
        return False


def _ensure_tap_formula(emit=None) -> str | None:
    """The omlx-dev build reads omlx-dev.rb from the TAP CHECKOUT, a second
    clone of the uplift repo that brew refreshes on its own timer (once per
    hour or day), while `brew upgrade --fetch-HEAD omlx-uplift` fetches the
    uplift source every time. So the installed uplift (the build code) can
    be newer than the formula it builds with - a mix of two versions.

    Checked before every build, no network when all is current:
      * KEG-VERSIONED: a formula older than the scheme keeps naming kegs
        HEAD-* and this build's plain `brew install` fails cryptically;
      * the tap must contain the installed uplift HEAD commit.
    When either fails, run `brew update` once (brew's own refresh, no
    writes into the tap behind brew's back), then check again. Returns a
    human error when the tap is still behind, None when the build may go."""
    from . import paths as _paths

    tap_root = os.path.join(_paths.brew_prefix(), "Library", "Taps",
                            "zviratko", "homebrew-uplift")
    formula = os.path.join(tap_root, "Formula", "omlx-dev.rb")
    rev = _installed_uplift_rev()

    def problem() -> str | None:
        try:
            with open(formula, encoding="utf-8") as fh:
                if "build_version" not in fh.read():
                    return "predates versioned kegs"
        except OSError:
            return "is missing"
        if _tap_lags(tap_root, rev):
            return "is older than the installed uplift (%s)" % rev
        return None

    why = problem()
    if why is None:
        return None
    if not os.path.isdir(tap_root):
        return (f"the uplift tap is not installed at {tap_root} - run "
                "brew tap zviratko/uplift and re-run")
    if emit:
        emit("the tap's omlx-dev formula %s - running brew update" % why)
    rc, last = _brew_update()
    why = problem()
    if why is None:
        return None
    return (f"the tap's omlx-dev formula at {formula} {why}, also after "
            f"brew update (exit {rc}: {last or 'no output'}). Check "
            f"`git -C {tap_root} status` for local edits, run brew update "
            "and re-run; refusing a build that would mix two uplift "
            "versions")


def _mount_proof(brewutil, emit, *, carried: bool = False) -> bool | None:
    """Mount retry + import proof at build close. True proved, None
    nothing to prove (no keg python resolvable — test/CI harnesses),
    False broken mount (emit names the fix). The .pth alone proves
    nothing: probe the target env the way the server boots it, same
    contract as cmd_install's mount check.

    carried: the uplift carry just rebuilt uplift on the engine's new
    python and its own install step wrote the .pth. THIS process still
    runs the old python, so a mount retry from here always reads as a
    minor mismatch - only the import proof can judge."""
    dtp = getattr(brewutil, "default_target_python", None)
    eng_py = dtp("omlx-dev") if dtp else None
    if eng_py is None:
        emit("warn", "mount proof skipped: no omlx-dev keg python "
                     "resolvable from this process")
        return None
    if not carried and not brewutil.mount_into_dev_keg():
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
    from . import devsrc as _ds
    from . import patches as _patches_mod

    store = _patches_mod.PatchStore()
    manifest = store.load()
    out = []
    for c in commits:
        entry = store.find(manifest, c["id"])
        if not entry:
            continue
        ver = store.get_version(entry, c.get("v")) or {}
        data = _ds._read_stored_diff(store, ver) if ver.get("patch_file") else None
        if data is None:
            continue
        out.append({"id": c["id"], "version": c.get("v"), "diff_bytes": data})
    return out
