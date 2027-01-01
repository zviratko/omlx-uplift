"""dev-src interactive setup, Metal toolchain probing, runtime config, and vanilla symlink sharing."""

from __future__ import annotations

import json
import os

from . import patches as _patches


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
    from . import devsrc as _ds
    print("note: custom kernels compile with the Metal toolchain: full "
          "Xcode plus the\nseparate component download "
          "'xcodebuild -downloadComponent MetalToolchain'.")
    if _ds._metal_compiler_ok():
        print("      Metal compiler found on this Mac — kernels will "
              "build.")
        return True
    print("      The compiler is NOT working on this Mac yet.")
    ans = _ds.ask("      set it up now? [Y/n] ").strip().lower()
    if ans.startswith("n"):
        print("      OK — until the toolchain is in, the kernel build "
              "cannot succeed\n      (it needs several GB of Xcode "
              "download first).")
        return False
    import subprocess

    if _ds._xcode_usable():
        print("      running: xcodebuild -downloadComponent "
              "MetalToolchain  (large download)")
        try:
            subprocess.run(["xcodebuild", "-downloadComponent",
                            "MetalToolchain"])
        except KeyboardInterrupt:
            print("      download interrupted — re-run the command or "
                  "answer here again later.")
            return False
        ready = _ds._metal_compiler_ok()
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
    ans = _ds.ask("      open the Xcode App Store page now? [Y/n] ") \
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
    from . import devsrc as _ds
    import time

    budget_s = _METAL_MOUNT_BUDGET_S if budget_s is None else budget_s
    poll_s = _METAL_MOUNT_POLL_S if poll_s is None else poll_s
    if _ds._metal_compiler_ok():
        return True
    if not _ds._xcode_usable():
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
        if _ds._metal_compiler_ok():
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
    from . import devsrc as _ds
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
    ans = _ds.ask("Build options [1,2]: ").strip().lower() or "1,2"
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
        _ds._offer_metal_toolchain()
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
    from . import devsrc as _ds
    existing = _ds.load_config(base_dir=base_dir) or {}
    detected = _ds.detect_origin(src_hint=src_hint)
    chosen_origin = origin or existing.get("origin") or detected["origin"]
    chosen_sync = sync_ref or existing.get("sync_ref") or "origin/main"
    build_options = None
    if not yes and origin is None:
        keep = bool(existing.get("origin"))
        if keep:
            print(f"Existing dev lane: origin={existing['origin']} "
                  f"(sync ref: {existing.get('sync_ref', 'origin/main')})")
            keep = not _ds.ask("Reconfigure this lane instead? [y/N] ") \
                .strip().lower().startswith("y")
        if not keep:
            print(f"Detected omlx origin: {detected['origin']} "
                  f"(from: {detected['source']})")
            answer = _ds.ask("Use this as dev-src origin? [Y/n] ").strip().lower()
            if answer and not answer.startswith("y"):
                chosen_origin = _ds.ask("Origin URL: ").strip() or chosen_origin
            if sync_ref is None:
                chosen_sync = (_ds.ask("Sync ref to track [origin/main]: ").strip()
                               or "origin/main")
            build_options = _ask_build_options()
    base = base_dir or _patches.default_base_dir()
    cfg = dict(existing)
    cfg.update({
        "origin": _ds._normalize_git_url(chosen_origin),
        "upstream": (_ds.UPSTREAM_CANONICAL if not _ds._same_url(chosen_origin,
                                                         _ds.UPSTREAM_CANONICAL)
                     else _ds._normalize_git_url(chosen_origin)),
        "sync_ref": chosen_sync,
        "formula_branch": _ds.DEV_BRANCH_DEFAULT,
        "src_path": os.path.join(base, "dev-src"),
    })
    if build_options is not None:
        # stored even when empty: [] = the user chose a plain build, which
        # is NOT the same as never being asked (that path keeps the pre-
        # 2026-10-22 receipt inheritance)
        # the questionnaire does not ask about the engine python: keep a
        # saved --with-python3XX unless the answer typed another one
        if not _ds.PYTHON_FLAGS & set(build_options):
            build_options = build_options + sorted(
                _ds.PYTHON_FLAGS & set(existing.get("build_options") or []))
        cfg["build_options"] = sorted(
            set(build_options) - {"--with-python311"})
    elif yes and cfg.get("build_options") is None:
        # one-command lane (user 2026-11-05): --yes TAKES the documented
        # defaults instead of leaving a fresh box on receipt inheritance —
        # with no receipt there is nothing to inherit but the slow plain
        # build. An existing stored answer is never overwritten.
        cfg["build_options"] = list(DEFAULT_BUILD_OPTIONS)
    _ds.save_config(cfg, base_dir=base)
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
    from . import devsrc as _ds
    import shutil

    vanilla = vanilla or _ds.vanilla_base()
    base = os.path.expanduser(_ds.runtime_config(cfg)["base_path"])
    os.makedirs(base, exist_ok=True)
    actions: list[dict] = []
    for name, shared in sorted(_ds.share_map(cfg).items()):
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
    from . import devsrc as _ds
    try:
        with open(os.path.join(_ds.vanilla_base(), "settings.json")) as fh:
            d = json.load(fh)
        server = d.get("server")
        if isinstance(server, dict) and server.get("port") is not None:
            return int(server["port"])
        return int(d.get("port", 8000))
    except (OSError, ValueError, TypeError):
        return 8000

