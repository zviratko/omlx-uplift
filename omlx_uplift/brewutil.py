"""brew keg utilities: python paths, the .pth mount, brew build command
shape, INSTALL_RECEIPT introspection.

BE-1: cli.cmd_dev_install used to BE the omlx-dev build engine — the
dashboard ran its PRINT code in-process and scraped 'RESULT:' lines. The
engine moved to devsrc.run_dev_build; everything it needs from the CLI
world (brew command shape, receipt options, the dev-keg .pth mount) lives
here instead, so devsrc never imports cli and neither side reaches for
the other's private names. cli keeps thin aliases for its existing users.
"""

from __future__ import annotations

import os
import site
import subprocess
import sys
from pathlib import Path

PTH_NAME = "omlx_uplift.pth"


def resolve_site_packages(python: str | None) -> Path:
    code = (
        "import site,sys; ps=site.getsitepackages()"
        "if hasattr(site,'getsitepackages') and site.getsitepackages() "
        "else [site.getusersitepackages()]; print(ps[0])"
    )
    if python:
        out = subprocess.run(
            [python, "-c", code], capture_output=True, text=True, check=True
        )
        return Path(out.stdout.strip())
    # current interpreter: prefer the *real* install over user-site
    for p in site.getsitepackages():  # pragma: no cover (env-dependent)
        cand = Path(p)
        if cand.is_dir() and os.access(cand, os.W_OK):
            return cand
    user = Path(site.getusersitepackages())
    user.mkdir(parents=True, exist_ok=True)
    return user


def brew_formula_python(formula: str) -> Path | None:
    """Path to a Homebrew keg's libexec python for ANY formula (omlx,
    omlx-dev, ...), if brew + the keg exist."""
    import shutil

    brew = shutil.which("brew")
    if not brew:
        return None
    try:
        prefix = subprocess.run(
            [brew, "--prefix", formula], capture_output=True, text=True,
            timeout=15).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):  # pragma: no cover
        return None
    cand = Path(prefix) / "libexec" / "bin" / "python"
    return cand if prefix and cand.is_file() else None


def brew_omlx_python() -> Path | None:
    """Path to a Homebrew oMLX keg interpreter, if brew + omlx exist."""
    return brew_formula_python("omlx")


def pth_content(target: Path | None) -> str:
    """The .pth body: ALWAYS bootstrap sys.path with OUR package parent
    dir, then import autopatch — a .pth line starting with 'import ' is
    executed, any other line is appended to sys.path, so the keg needs
    exactly this ONE file, nothing else. Order matters: path line first.

    Do NOT probe the target for 'import omlx_uplift' to decide whether the
    path line is needed: a working .pth already in the target's
    site-packages makes that probe succeed BY BOOTSTRAPPING ITSELF, so the
    rewrite would drop the path line and break the mount we just proved
    (the run-1 404 / run-2 fixes-it sequence). A duplicated sys.path entry
    is harmless; the conditional was not."""
    lines: list[str] = []
    if target is not None:
        pkg_parent = str(Path(__file__).resolve().parent.parent)
        # brew kegs live under a VERSIONED Cellar dir; point the .pth at
        # the stable opt/ symlink instead so `brew upgrade omlx-uplift`
        # needs no remount.
        if "/Cellar/omlx-uplift/" in pkg_parent:
            base, rest = pkg_parent.split("/Cellar/omlx-uplift/", 1)
            rest = rest.split("/", 1)[1]  # drop the version directory
            pkg_parent = f"{base}/opt/omlx-uplift/{rest}"
        lines.append(pkg_parent)
    lines.append("import omlx_uplift.autopatch")
    return "\n".join(lines) + "\n"


def default_target_python(formula: str | None = None) -> str | None:
    """No --python given: prefer a Homebrew keg (the common case for tap
    users), else stay in the current interpreter. `formula` selects which
    keg (DEV-3: 'omlx-dev' mounts the dev keg too).

    DEC-1 (vanilla decoupling): with no explicit formula, the target is
    whichever omlx-family keg exists — vanilla first (historic default),
    else the omlx-dev keg. A dev-only machine mounts into dev; a machine
    with both keeps vanilla as primary and the DEV-9 co-mount still
    reaches dev right after."""
    if formula:
        keg = brew_formula_python(formula)
    else:
        keg = brew_formula_python("omlx") or brew_formula_python("omlx-dev")
    return str(keg) if keg else None


def python_minor(python: str) -> tuple | None:
    """(major, minor) of an interpreter PATH via a subprocess probe —
    never imports it in this process, never raises. The .pth mount shares
    site-packages with the target interpreter, so a differing minor means
    ABI-loaded deps (pydantic_core et al) can cross between trees; CLI
    and co-mount guard on this (2026-10-27, python312 trial)."""
    try:
        r = subprocess.run(
            [python, "-c", "import sys;print(sys.version_info[0],"
                           "sys.version_info[1])"],
            capture_output=True, text=True, timeout=15)
        if r.returncode:
            return None
        a, b = r.stdout.split()[:2]
        return (int(a), int(b))
    except Exception:
        return None


def mount_into_dev_keg() -> bool:
    """Drop the uplift .pth into the omlx-dev keg's python (own keg, so
    unsandboxed; same single-file contract as
    `omlx-uplift install --formula omlx-dev`). Skips with a warning when
    the dev keg runs a different python minor than THIS uplift install —
    mounting across minors risks ABI-crossed imports (python312 trial)."""
    target = default_target_python("omlx-dev")
    if not target:
        return False
    eng = python_minor(str(target))
    ours = (sys.version_info[0], sys.version_info[1])
    if eng and eng != ours:
        print(f"  note: dev keg python {eng[0]}.{eng[1]} != uplift "
              f"{ours[0]}.{ours[1]} — DEV-9 co-mount skipped; rebuild "
              f"omlx-uplift against the dev keg or mount explicitly",
              file=sys.stderr)
        return False
    sp = resolve_site_packages(target)
    sp.mkdir(parents=True, exist_ok=True)
    (sp / PTH_NAME).write_text(pth_content(Path(target)), encoding="utf-8")
    return True


def keg_site_packages(formula: str) -> str | None:
    """site-packages of a formula keg's libexec python, or None when the
    keg/python is absent. Pure path resolution through the keg's own
    interpreter probe — never imports that keg in this process."""
    py = default_target_python(formula)
    if not py:
        return None
    try:
        sp = resolve_site_packages(py)
    except Exception:                       # broken keg python: honest None
        return None
    return str(sp) if sp.is_dir() else None


def formula_keg_exists(formula: str) -> bool:
    import glob

    from . import paths as _paths

    prefix = _paths.brew_prefix()
    return bool(glob.glob(f"{prefix}/Cellar/{formula}/*"))


def brew_build_cmd(flags) -> list:
    """The brew command that builds omlx-dev.

    KEG-VERSIONED (user 2026-10-20): the dev formula now declares a FAKE
    per-build version ("<utc date>.<utc time>.<sha7>" from dev.json
    build_version), so every rebuild is an `install` of a NEWER version:
    brew builds the new keg while the OLD one keeps serving, installs it
    into its own Cellar directory and switches the links at the end. The
    old `brew reinstall` path is gone — brew's reinstall unlinks and
    renames the LIVE keg away BEFORE the multi-minute build, dangling
    /opt/homebrew/opt/omlx-dev for the whole window (a crash in it could
    not start). `--skip-link` because brew REFUSES an install while the
    formula is LINKED even for a different version ("...is already
    installed; first run: brew unlink" — and with a legacy HEAD-* keg the
    version compare says NOT outdated, so no upgrade path exists; it also
    printed that Error while EXITING 0 — verified 2026-10-20) —
    skip_link bypasses that check (install/check.rb), brew builds and
    stages the new keg WITHOUT touching any link, and devsrc flips the
    switch afterwards through kegstash.activate (shebang-verified, link
    record + bin symlinks + .pth remount in one tested code path). Never
    `brew upgrade` — pinned, and the stamp only exists inside dev install."""
    return ["brew", "install", "--skip-link", *sorted(flags), "omlx-dev"]


def process_age_s(pid) -> int | None:
    """Seconds since process `pid` started, from `ps -o etime=` (locale-
    proof [[dd-]hh:]mm:ss). None when the pid is gone or the value does
    not parse: unknown, never a false 'fresh'."""
    try:
        if not pid:
            return None
        et = subprocess.run(["ps", "-o", "etime=", "-p", str(pid)],
                            capture_output=True, text=True,
                            timeout=10).stdout.strip()
        if not et:
            return None
        days, _, hms = et.rpartition("-")
        bits = [int(x) for x in hms.split(":")]
        while len(bits) < 3:
            bits.insert(0, 0)
        h, m, s = bits[-3:]
        return (int(days) if days else 0) * 86400 + h * 3600 + m * 60 + s
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def launchd_pid(label: str) -> int | None:
    """PID of a loaded launchd job in the user domain (`launchctl list
    <label>` prints `"PID" = N;` while it runs), else None."""
    import re

    try:
        out = subprocess.run(["launchctl", "list", label],
                             capture_output=True, text=True,
                             timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    m = re.search(r'"PID"\s*=\s*(\d+)', out or "")
    return int(m.group(1)) if m else None


def uplift_installed_at() -> float | None:
    """Epoch when THIS omlx-uplift install landed on disk. A brew keg
    answers from its INSTALL_RECEIPT.json 'time' (keg dir mtime as the
    fallback); any other install (pip, git checkout) answers with the
    newest .py mtime of the package. None when nothing can be read."""
    import json as _json

    pkg = Path(__file__).resolve().parent
    s = str(pkg)
    if "/Cellar/omlx-uplift/" in s:
        base, rest = s.split("/Cellar/omlx-uplift/", 1)
        keg = Path(base) / "Cellar" / "omlx-uplift" / rest.split("/", 1)[0]
        try:
            t = _json.loads((keg / "INSTALL_RECEIPT.json").read_text()
                            ).get("time")
            if t:
                return float(t)
        except (OSError, ValueError, TypeError, AttributeError):
            pass
        try:
            return keg.stat().st_mtime
        except OSError:
            return None
    try:
        return max(p.stat().st_mtime for p in pkg.rglob("*.py"))
    except (OSError, ValueError):
        return None


def receipt_used_options(formula: str) -> set:
    """used_options from the formula's own INSTALL_RECEIPT.json (empty when
    not installed)."""
    import glob
    import json as _json

    from . import paths as _paths

    prefix = _paths.brew_prefix()
    receipts = sorted(glob.glob(f"{prefix}/Cellar/{formula}/*/INSTALL_RECEIPT.json"))
    if not receipts:
        return set()
    try:
        with open(receipts[-1]) as fh:
            data = _json.load(fh)
    except (OSError, ValueError):
        return set()
    opts = set((data.get("used_options") or []))
    return opts
