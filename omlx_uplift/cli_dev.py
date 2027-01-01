"""`dev` CLI subcommand family: setup, bootstrap, install, upgrade, reconfigure, and status."""

from __future__ import annotations

import os
import subprocess
import sys

def _dev11_disable_auto_update(via: str) -> bool:
    """DEV-11 invariant: any rollback/pin returns the dev keg to manual
    mode. Writes auto_update=False into dev.json; True when the flag was
    there and got flipped, False when absent/no config (idempotent)."""
    from . import devsrc

    cfg = devsrc.load_config()
    if not cfg or not cfg.get("auto_update"):
        return False
    cfg["auto_update"] = False
    devsrc.save_config(cfg)
    print(f"automatic rebuilds (TRACK HEAD) turned OFF ({via})",
          file=sys.stderr)
    return True


def _warn_link_sync(r: dict) -> None:
    """LINK-RECORD: activate() keeps brew's link state (var/homebrew/
    linked record + bin symlinks) in sync with the switched keg. When a
    sync edit failed, say so - the NEXT `omlx-uplift dev upgrade` would
    otherwise die in brew's link step with no connection to this run."""
    for p in (r.get("link_sync_problems") or []):
        print(f"WARNING: Homebrew link state is not fully synced ({p}) - "
              "future 'omlx-uplift dev upgrade' runs may fail until fixed",
              file=sys.stderr)


def _connect_switched_build(r: dict) -> None:
    """After `dev use` / `dev rollback`: a build on another python minor
    cannot load this uplift install, so rebuild uplift to match - the same
    carry a `dev install` python switch runs. Anything else that left the
    build unconnected keeps the warning."""
    from . import devsrc

    if r["pth"]:
        return
    if devsrc._uplift_carry_needed():
        print("this build runs another Python version - rebuilding Uplift "
              "to match", flush=True)
        if devsrc._carry_uplift_keg(
                lambda stream, text: print(
                    text, flush=True,
                    file=sys.stderr if stream == "err" else sys.stdout)):
            return
        print("WARNING: Uplift is not connected to this build - finish by "
              "hand: brew uninstall --force omlx-uplift; brew install --HEAD "
              "omlx-uplift && omlx-uplift install", file=sys.stderr)
        return
    print("WARNING: Uplift is not connected to this build - connect "
          "it with: omlx-uplift install --formula omlx-dev",
          file=sys.stderr)


def cmd_dev_setup(args) -> int:
    """omlx-uplift dev setup [--yes] - lane questionnaire + dev-src clone +
    dev.json + uplift-dev formula branch (aliases: dev bootstrap,
    dev configure). Re-runnable: an existing lane's values are the
    questionnaire defaults and reconfiguring asks first (E2E-4), so a
    second run REPAIRS (missing clone, unseeded branch) or adjusts - it
    never silently resets. `dev install` runs this itself when the lane
    does not exist yet: a fresh box needs ONE command (user 2026-11-05)."""
    from . import cli as _cli
    from . import devsrc

    print("Setting up omlx-dev (your local oMLX build for source/kernel "
          "patches).\n")
    cfg = devsrc.install_config(src_hint=args.src, yes=args.yes,
                                origin=args.origin,
                                sync_ref=args.sync_ref)
    path = devsrc.ensure_clone(cfg)
    print(f"[1/3] source checkout ready: {path}")
    # the formula branch must exist BEFORE any brew build (bare
    # `brew install omlx-dev` clones it by name — a missing branch is a
    # git-128 wall for people who skipped the CLI). Empty branch at the
    # sync tip: zero patch commits until dev install materializes them.
    try:
        devsrc.fetch_sync_ref(cfg)
        seeded = devsrc.ensure_formula_branch(cfg)
    except devsrc.DevsrcError as exc:
        print(f"[2/3] WARNING: could not create the "
              f"{cfg.get('formula_branch') or devsrc.DEV_BRANCH_DEFAULT}"
              f" branch: {exc}", file=sys.stderr)
        seeded = None
    branch = cfg.get("formula_branch") or devsrc.DEV_BRANCH_DEFAULT
    if seeded:
        print(f"[2/3] build branch {branch} created at "
              f"{cfg['sync_ref']} ({seeded[:12]})")
    print(f"[3/3] saved config: {devsrc.dev_json_path()}")
    # port is a user choice, not a constant: ask during the setup
    # questionnaire (dev often REPLACES vanilla and wants its port — the
    # service block injects OMLX_PORT, which overrides whatever
    # port the copied settings.json says). --yes keeps 8001.
    if not args.yes and args.port is None and sys.stdin.isatty():
        vp = devsrc.vanilla_port()
        ans = input(f"Port for omlx-dev "
                    f"[{devsrc.RUNTIME_DEFAULTS['port']}] "
                    f"(regular oMLX uses {vp}): ").strip()
        if ans:
            args.port = int(ans) if ans.isdigit() else None
            if args.port is None:
                print(f"that is not a number - keeping default port "
                      f"{devsrc.RUNTIME_DEFAULTS['port']}")
    # DEV-4 work item 3: runtime/sharing questionnaire lives in
    # reconfigure (one code path); setup runs it as a quiet
    # sub-step (sharing questionnaire + warnings, no duplicate JSON)
    rc = _cli.cmd_dev_reconfigure(args, cfg=cfg, quiet=True)
    if rc not in (0,):
        return rc
    _cli._dev_next_steps(cfg, fresh=True)
    return 0


def _auto_bootstrap_for_install(args) -> int:
    """One-command dev lane (user 2026-11-05): `dev install` on a box that
    was never set up runs the setup itself instead of naming another
    command. TTY: the same questions `dev setup` asks. --yes: the
    documented defaults (custom Metal kernels + xgrammar, port 8001).
    Scripted without --yes: refuse - those defaults mean an Xcode-grade
    kernel build and ~2 GB of torch, and a surprise that big belongs to a
    human or to an explicit --yes, never to a typo."""
    from . import cli as _cli
    from . import devsrc

    if not sys.stdin.isatty():
        if not getattr(args, "yes", False):
            print("omlx-dev is not set up yet, and this is not an "
                  "interactive terminal - refusing to pick build options "
                  "silently.\n"
                  "  answer setup questions once:  omlx-uplift dev setup\n"
                  "  use default build options:    omlx-uplift dev install "
                  "--yes\n"
                  "                                (custom Metal kernels + "
                  "xgrammar, port 8001)\n"
                  "  use a plain build instead:    omlx-uplift dev setup "
                  "--yes, then clear\n"
                  "                                build_options in "
                  "~/.omlx/uplift/dev.json", file=sys.stderr)
            return 2
        print("omlx-dev is not set up yet - setting it up with default "
              "options (--yes): custom Metal kernels + xgrammar, port 8001.",
              file=sys.stderr)
    else:
        print("omlx-dev is not set up yet - let's answer a few setup "
              "questions first (same as 'omlx-uplift dev setup'):")
    rc = _cli.cmd_dev_setup(args)
    if rc:
        return rc
    cfg = devsrc.load_config() or {}
    port = devsrc.runtime_config(cfg)["port"]
    if port != devsrc.vanilla_port() and devsrc.port_in_use(port):
        print(f"ERROR: port {port} is already in use - pick another with: "
              "omlx-uplift dev setup --port N",
              file=sys.stderr)
        return 1
    return 0


def cmd_dev(argv=None) -> int:
    """omlx-dev management (DEV queue). Subcommands:
      setup       questionnaire + dev-src clone + dev.json + uplift-dev
                  branch (aliases: bootstrap, configure; `dev install`
                  runs it automatically on a fresh box)
      status      dev-src state as JSON (branch/tip/drift)
      install     materialize build patches + rebuild the keg - ALWAYS
                  rebuilds (DEV-3)
      upgrade     same pipeline, but CONDITIONAL (user 2026-10-20): rebuilds
                  only when omlx HEAD or the patch set moved; --force
                  rebuilds anyway
      both accept --restart (kickstart omlx-dev after an actual rebuild,
                  or when omlx-uplift was updated after omlx-dev started)
      reconfigure port/base-path/sharing (DEV-4)"""
    from . import cli as _cli
    import json as _json

    ap = _cli._Parser(prog="omlx-uplift dev")
    ap.add_argument("action", choices=["bootstrap", "setup", "configure",
                                       "install", "status",
                                       "reconfigure", "upgrade", "patches",
                                       "kegs", "stash-keg", "use", "prune",
                                       "rollback", "auto-build"])
    ap.add_argument("name", nargs="?",
                    help="build name or commit SHA prefix for 'dev use'")
    ap.add_argument("--keep", type=int, default=None,
                    help="prune: number of saved builds to keep (default: "
                         "keg_stash_keep in dev.json, else 5)")
    ap.add_argument("--force", action="store_true",
                    help="use: switch even if omlx-dev is running; upgrade: "
                         "rebuild even when already up to date; "
                         "install/upgrade: skip the dependency version check")
    ap.add_argument("--unpin", action="store_true",
                    help="install/upgrade: clear base_pin in dev.json first, "
                         "so the base tracks upstream HEAD again (adopts "
                         "catalog updates that target a newer upstream than "
                         "the pin)")
    ap.add_argument("--scope", choices=["omlx", "dev", "both",
                                        "runtime", "build"],
                    help="filter patches by scope for 'dev patches' "
                         "(default: dev and both)")
    ap.add_argument("--yes", action="store_true",
                    help="accept default answers without prompting")
    ap.add_argument("--src", help="existing oMLX git checkout to copy the "
                                  "origin URL from (setup)")
    ap.add_argument("--origin",
                    help="git remote URL for omlx-dev source (setup; skips "
                         "prompt)")
    ap.add_argument("--sync-ref",
                    help="git ref to track for upstream updates, e.g. "
                         "origin/main")
    ap.add_argument("--fetch", action="store_true",
                    help="status: fetch the latest upstream ref before "
                         "checking")
    ap.add_argument("--with-custom-kernel", action="store_true",
                    help="install: build custom Metal kernels (requires "
                         "Xcode + Metal toolchain). Saved to dev.json for "
                         "future builds.")
    ap.add_argument("--with-grammar", action="store_true",
                    help="install: include xgrammar support (saved to "
                         "dev.json for future builds)")
    from .devsrc_carry import PYTHON_MINORS
    py = ap.add_mutually_exclusive_group()
    for minor in PYTHON_MINORS:
        py.add_argument("--with-python" + minor.replace(".", ""),
                        action="store_const", const=minor,
                        dest="python_minor",
                        help=f"install: build omlx-dev with Python {minor}"
                             + (" (the upstream default)"
                                if minor == "3.11" else "")
                             + ". Saved to dev.json for future builds; your "
                               "other build options stay as they are. Uplift "
                               "follows automatically.")
    ap.add_argument("--dry-run", action="store_true",
                    help="install: check patches and print the brew command "
                         "without building")
    ap.add_argument("--restart", action="store_true",
                    help="install/upgrade: restart omlx-dev after a rebuild, "
                         "or when omlx-uplift is newer than the running "
                         "omlx-dev; use/rollback: "
                         "restart omlx-dev on the chosen build")
    ap.add_argument("--port", type=int,
                    help="reconfigure: port for omlx-dev (default: 8001)")
    ap.add_argument("--base-path", help="reconfigure: data directory for "
                    "omlx-dev (default: ~/.omlx-dev)")
    ap.add_argument("--share", action="append", default=[],
                    help="reconfigure: share data with regular ~/.omlx "
                         "(repeatable or comma-separated): models, "
                         "model_settings, model_profiles")
    ap.add_argument("--no-share", action="append", default=[],
                    help="reconfigure: keep private from ~/.omlx "
                         "(repeatable or comma-separated)")
    ap.add_argument("--interactive", action="store_true",
                    help="reconfigure: walk through the sharing questions "
                         "interactively")
    ap.add_argument("--json", action="store_true",
                    help="status/patches/kegs: print raw JSON output")
    args = ap.parse_args(argv)

    from . import devsrc, patchsource

    if args.action in ("bootstrap", "setup", "configure"):
        return _cli.cmd_dev_setup(args)

    if args.action in ("install", "upgrade"):
        # 'upgrade' stays accepted as a legacy alias — no note, the single
        # install path installs the first build too
        return _cli.cmd_dev_install(args)

    if args.action == "reconfigure":
        return _cli.cmd_dev_reconfigure(args)

    if args.action == "patches":
        # DEV-6: the dev view of the SAME manifest — dev/both by default
        # (--scope narrows)
        from . import patches as _patches_mod, patchsource as _ps
        store = _patches_store()
        root = _patches_mod._omlx_root()
        tree_root = os.path.dirname(root) if root else os.getcwd()
        out = _ps.view(store, tree_root, None)
        want = getattr(args, "scope", None)
        want = _patches_mod._LEGACY_SCOPE_NAMES.get(want, want)
        if want:
            out["patches"] = [p for p in out["patches"] if p["scope"] == want]
        else:
            out["patches"] = [p for p in out["patches"]
                              if _patches_mod.scope_touches_dev(p["scope"])]
        if args.json:
            print(_json.dumps(out, indent=2))
        else:
            out["target"] = "dev"
            out["tree"] = ""
            _cli._print_patch_status(out)
        return 0

    if args.action in ("kegs", "stash-keg", "use", "prune"):
        # U19 — binary rollback: stash/switch previous omlx-dev builds
        from . import kegstash

        if args.action == "stash-keg":
            try:
                r = kegstash.stash()
            except FileNotFoundError as exc:
                print(str(exc), file=sys.stderr)
                return 1
            print(f"saved build copy {r['name']} -> {r['path']} ({r['method']})")
            return 0
        if args.action == "kegs":
            rows = kegstash.list_builds()
            act = kegstash.active_keg()
            if not rows:
                print("no saved builds found yet - each 'omlx-uplift dev "
                      "install' keeps its own build in the Homebrew Cellar "
                      "so you can switch back later")
                return 0
            if args.json:
                for m in rows:
                    m["active"] = (m.get("cellar_name") or m.get("name")) == act
                print(_json.dumps(rows, indent=2))
                return 0
            namew = max(len(str(m.get("name"))) for m in rows)
            print(f"  {'build':<{namew}}  {'built (UTC)':<16}  {'size':>8}")
            for m in rows:
                size = m.get("bytes") or 0
                # DEV-13: the ACTIVE guard is the Cellar address — several
                # stash builds can share one address; only the installed
                # one is active. KEG-VERSIONED: cellar rows are the address.
                active = (m.get("cellar_name") or m.get("name")) == act
                at = str(m.get("stashed_at") or "")
                # no receipt = brew has not finished this build (or it
                # died): never offer it as a rollback target in silence
                when = (at[:16].replace("T", " ") if at
                        else "unfinished")
                mark = (_cli._paint(sys.stdout, "  <- running build", "1;32")
                        if active else "")
                if m.get("source") == "stash":
                    mark += "  (old stash copy)"
                print(f"  {str(m.get('name')):<{namew}}  {when:<16}  "
                      f"{size / 2**30:>6.1f} GiB{mark}")
            print(_cli._paint(sys.stdout, "switch to a build: omlx-uplift dev use "
                         "<build> --restart", "90"))
            return 0
        if args.action == "prune":
            # KEG-VERSIONED: retention covers the Cellar build dirs; the
            # legacy stash root is pruned by the same keep count.
            removed = kegstash.prune(keep=args.keep)
            removed += kegstash.prune_cellar(keep=args.keep)
            kept = args.keep if args.keep is not None else kegstash.stash_keep()
            print(f"kept the newest {kept} build(s); removed: "
                  + (", ".join(removed) if removed else "none"))
            return 0
        # use
        if not args.name:
            print("usage: omlx-uplift dev use <build|sha> [--restart] "
                  "(list builds with: omlx-uplift dev kegs)",
                  file=sys.stderr)
            return 2
        try:
            r = kegstash.activate(args.name, force=args.force)
        except (FileNotFoundError, RuntimeError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
        # DEV-11 invariant: switching to a specific (possibly older) keg is
        # going back to manual — auto-update must not undo it on next boot.
        _dev11_disable_auto_update("dev use")
        print(f"omlx-dev now uses build {r['name']}")
        _connect_switched_build(r)
        print("automatic rebuilds are now off (you chose a specific build)")
        _warn_link_sync(r)
        if args.restart:
            return _cli._dev_restart()
        print("the running server still uses the old build until you "
              "restart: brew services restart omlx-dev (or re-run with "
              "--restart)")
        return 0

    if args.action == "rollback":
        # DEV-11 add-on: one-command "back to manual" — the most recent
        # build that is not the active one + flag OFF. KEG-VERSIONED: the
        # newest Cellar build dir is the normal target (pure symlink
        # switch); legacy stash entries still resolve.
        from . import kegstash

        rows = kegstash.list_builds()
        act = kegstash.active_keg()
        # DEV-13: compare the CELLAR address — the active build's stash
        # name now carries a time suffix and would never equal `act`.
        rows = [m for m in rows
                if (m.get("cellar_name") or m.get("name")) != act]
        if not rows:
            print("nothing to roll back to - there is no older build besides "
                  "the active one (list builds with: omlx-uplift dev kegs)",
                  file=sys.stderr)
            return 1
        target = rows[0]
        try:
            r = kegstash.activate(target["name"], force=args.force)
        except (FileNotFoundError, RuntimeError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
        off = _dev11_disable_auto_update("dev rollback")
        # Ticket step 2: base goes back to tracking HEAD (un-pin). Safe
        # because auto_update is OFF now — and the boot hook independently
        # refuses to auto-build anything but an un-pinned HEAD anyway.
        try:
            from . import devsrc as _devsrc

            dcfg = _devsrc.load_config()
            if dcfg and dcfg.pop("base_pin", None) is not None:
                _devsrc.save_config(dcfg)
                print("base commit pin cleared - tracking upstream HEAD "
                      "again (manual rebuilds)",
                      file=sys.stderr)
        except Exception as exc:  # rollback itself succeeded — stay advisory
            # LOG-SILENT-1: used to pass silently, so a stale base_pin hid
            # inside a 'successful' rollback and the next boot refused to
            # auto-build with no paper trail.
            print(f"WARNING: could not clear base commit pin ({exc}) - "
                  "remove base_pin in dev.json",
                  file=sys.stderr)
        print(f"rolled back: omlx-dev now uses build {r['name']}")
        _connect_switched_build(r)
        print("automatic rebuilds: " + ("off" if off else
                                         "unchanged (no dev.json found)"))
        _warn_link_sync(r)
        if args.restart:
            return _cli._dev_restart()
        print("the running server still uses the old build until you "
              "restart: brew services restart omlx-dev (or re-run with "
              "--restart)")
        return 0

    if args.action == "auto-build":
        # DEV-11: the boot hook's detached worker. Same pipeline as the
        # manual build (KISS: one rebuild path, DEV-context decision 3),
        # then restart the service so the new keg actually loads. Output
        # goes to the dev-side log; nobody watches this process.
        import types

        rc = _cli.cmd_dev_install(types.SimpleNamespace(
            with_custom_kernel=False, with_grammar=False, dry_run=False))
        if rc == 0:
            rc = _cli._dev_restart()
        return rc

    if args.action == "status":
        cfg = devsrc.load_config()
        if not cfg:
            miss = {"installed": False,
                    "reason": "omlx-dev is not set up on this machine - run: "
                              "omlx-uplift dev install"}
            if args.json:
                print(_json.dumps(miss, indent=2))
                return 1
            from . import cliview
            return cliview.dev_status({}, miss, None)
        if args.fetch:
            try:
                devsrc.fetch_sync_ref(cfg)
            except devsrc.DevsrcError as exc:
                print(f"could not fetch upstream updates: {exc}",
                      file=sys.stderr)
        out = devsrc.status(cfg, patchsource.enabled_build_patches(
            _patches_store()), residue_patches=patchsource.build_residue_pool(
            _patches_store(), patchsource.enabled_build_patches(
                _patches_store(), with_bytes=False)))
        if args.json:
            print(_json.dumps(out, indent=2))
            return 0
        from . import cliview, kegstash
        try:
            act = kegstash.active_keg()
        except Exception as exc:         # noqa: BLE001 - display only
            act = f"unknown ({exc})"
        return cliview.dev_status(cfg, out, act)

    print(f"dev {args.action} is not implemented yet",
          file=sys.stderr)
    return 2


def _patches_store():
    from . import patches as _patches

    return _patches.PatchStore()


def _service_state(formula: str) -> str:
    """brew services state for a formula ('started', 'stopped', ... or '').
    NOTE: this brew's `services list` takes NO name argument - parse the
    full table."""
    try:
        out = subprocess.run(["brew", "services", "list"],
                             capture_output=True, text=True,
                             timeout=30).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""
    for line in out.splitlines():
        parts = line.split()
        if parts and parts[0] == formula:
            return parts[1] if len(parts) > 1 else ""
    return ""


def _coexistence_warnings() -> None:
    """DEV-context decision 7: if the vanilla omlx service runs, print the
    switch commands and the both-running warning; warn on a dev/vanilla
    port clash from ~/.omlx/settings.json."""
    from . import cli as _cli
    state = _cli._service_state("omlx")
    if state in ("started", "running"):
        print("WARNING: regular oMLX is currently running. Running oMLX and "
              "omlx-dev at the same time can cause conflicts if they share "
              "settings. To switch over:\n"
              "  brew services stop omlx\n"
              "  brew services start omlx-dev", file=sys.stderr)
    # port clash: dev port vs vanilla settings.json port — ONE reader
    # (devsrc.vanilla_port knows the nested server.port shape; the inline
    # top-level read that lived here printed 8000 for real custom ports)
    from . import devsrc

    cfg = devsrc.load_config() or {}
    dev_port = cfg.get("port", 8001)
    vanilla_port = devsrc.vanilla_port()
    if int(dev_port) == int(vanilla_port):
        print(f"WARNING: omlx-dev port {dev_port} matches your regular oMLX "
              "port - both servers cannot listen on the same port. Change it "
              "with: omlx-uplift dev reconfigure --port N", file=sys.stderr)


def _share_answers(args, cfg: dict, devsrc) -> dict:
    """Share map from --share/--no-share flags, an interactive
    questionnaire, or the config defaults (DEV-context 6 copy)."""
    share = devsrc.share_map(cfg)
    names = list(devsrc.SHARE_DEFAULTS)

    def _collect(values):
        out = set()
        for v in values or []:
            out.update(x.strip() for x in v.split(",") if x.strip())
        return out

    on = _collect(getattr(args, "share", None))
    off = _collect(getattr(args, "no_share", None))
    unknown = (on | off) - set(names)
    for name in sorted(unknown):
        print(f"WARNING: unknown share option {name!r} (choose from: "
              f"{', '.join(names)})", file=sys.stderr)
    if getattr(args, "interactive", False):
        print("What should omlx-dev share with regular ~/.omlx? "
              "(shared = symlink so both stay in sync; private = one-time "
              "copy that omlx-dev can change on its own)")
        for name in names:
            rec = "Y" if devsrc.SHARE_DEFAULTS[name] else "n"
            if name == "models":
                hint = ("recommended yes - models are large and rarely change")
            elif name == "settings":
                hint = ("yes if omlx-dev replaces regular oMLX (keeps "
                        "auth/API keys; dev.json still controls the dev "
                        "port); no if both servers will run so saves do not "
                        "overwrite each other")
            else:
                hint = ("recommended no if both servers will run - concurrent "
                        "writes can conflict")
            ans = devsrc.ask(f"  share {name}? [{rec}] ({hint}): ").strip().lower()
            share[name] = (ans.startswith("y") if ans
                           else devsrc.SHARE_DEFAULTS[name])
    share.update({n: True for n in on if n in names})
    share.update({n: False for n in off if n in names})
    return {k: bool(share[k]) for k in names}


def cmd_dev_reconfigure(args, cfg: dict | None = None,
                        quiet: bool = False) -> int:
    """DEV-4: port/base-path diversion + sharing map, realized as symlinks
    / seeded copies under the dev base path. The service picks port/base up
    on restart (brew regenerates the launchd plist from the formula block).
    quiet=True keeps only warnings and the share actions (bootstrap calls
    it as a sub-step and prints its own summary)."""
    from . import cli as _cli
    import json as _json

    from . import devsrc

    if cfg is None:
        cfg = devsrc.load_config()
        if not cfg:
            print("omlx-dev is not configured yet (dev.json missing) - run: "
                  "omlx-uplift dev bootstrap",
                  file=sys.stderr)
            return 2

    changed = False
    if getattr(args, "port", None):
        port = int(args.port)
        if not 1 <= port <= 65535:
            print(f"invalid port {port} - choose a number between 1 and 65535",
                  file=sys.stderr)
            return 2
        vp = devsrc.vanilla_port()
        if port == vp:
            print(f"WARNING: omlx-dev port {port} matches your regular oMLX "
                  f"port ({vp}) - both servers cannot listen on the same "
                  "port.",
                  file=sys.stderr)
        if port != vp and devsrc.port_in_use(port):
            print(f"port {port} is already in use - pick another port",
                  file=sys.stderr)
            return 1
        cfg["port"] = port
        changed = True
    if getattr(args, "base_path", None):
        cfg["base_path"] = os.path.expanduser(args.base_path)
        changed = True
    if (getattr(args, "share", None) or getattr(args, "no_share", None)
            or getattr(args, "interactive", False)
            or "share" not in cfg):
        cfg["share"] = _share_answers(args, cfg, devsrc)
        changed = True

    if changed:
        devsrc.save_config(cfg)
        if not quiet:
            print(f"saved config: {devsrc.dev_json_path()}")

    actions = devsrc.realize_share(cfg)
    for a in actions:
        line = f"  {a['name']}: {a['action']}"
        if a.get("reason"):
            line += f" - {a['reason']}"
        print(line)

    rt = devsrc.runtime_config(cfg)
    # service restart only when it's actually running (never start it here)
    if _cli._service_state("omlx-dev") in ("started", "running") and changed:
        subprocess.run(["brew", "services", "restart", "omlx-dev"])
        print(f"restarted omlx-dev (port {rt['port']}, data dir "
              f"{rt['base_path']})")
    elif changed and not quiet:
        print("NOTE: on the next 'brew services start/restart omlx-dev', "
              f"omlx-dev will use port {rt['port']} and data dir "
              f"{rt['base_path']}.")
    if not quiet:
        _cli._coexistence_warnings()
        print(_json.dumps({"port": rt["port"], "base_path": rt["base_path"],
                           "share": devsrc.share_map(cfg),
                           "actions": actions}, indent=2))
    return 0


def _patch_failure_prompt(pid: str, reason: str, tried: list) -> str:
    """VER-1 CLI resolver (dev install, tty only). The patch store has no
    version of this patch that applies onto the current base - the build
    stops HERE and asks the human. Returns 'skip' (build without it) or
    anything else ('abort' semantics: materialize re-raises and the pass
    restores the branch). The current keg stays installed either way on
    abort; on skip the build ships WITHOUT this patch's feature and the
    summary says so. Answering with the patch id disables it properly."""
    from . import cli as _cli
    print()
    print(_cli._paint(sys.stdout, "PATCH FAILED", "1;31")
          + f"  {pid}: no stored version applies to this oMLX version",
          flush=True)
    print(f"  tried: {', '.join('v' + str(t) for t in tried)}")
    for line in (reason or "").splitlines()[:6]:
        print(f"    {line}")
    try:
        from . import patchsource, patches as _patches
        hint = patchsource.fix_hint(_patches.PatchStore(), pid)
    except Exception:           # the prompt must always reach the question
        hint = ""
    if hint:
        print("  fix: " + hint)
    print("  [1] continue this build WITHOUT " + pid
          + "  (skip this patch for now)")
    print("  [2] cancel and keep your current omlx-dev build"
          + "  (wait for an updated patch)")
    try:
        ans = input("choice [2]: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        print()
        return "abort"
    if ans in ("1", "s", "skip", "continue", "y", "yes"):
        return "skip"
    return "abort"


def _dev_restart() -> int:
    """--restart: kickstart the omlx-dev launchd service in place. The
    KEG-VERSIONED switch only reaches the RUNNING server after a restart  - 
    until then the old process keeps the old code (every build note says
    so). launchd restarts it from the same plist, new keg picked up via the
    opt symlink. Falls back to a hint if the label isn't loaded."""
    import subprocess
    r = subprocess.run(["launchctl", "kickstart", "-k",
                        f"gui/{os.getuid()}/sh.brew.omlx-dev"],
                       capture_output=True, text=True)
    if r.returncode == 0:
        print("omlx-dev restarted - now running the active build",
              flush=True)
        return 0
    last = (r.stderr or r.stdout or "").strip().splitlines()
    print("could not restart omlx-dev via launchctl: "
          f"{last[-1] if last else r.returncode}",
          file=sys.stderr)
    print("make sure the service is installed, or run: "
          "brew services restart omlx-dev",
          file=sys.stderr)
    return r.returncode or 1


def _apply_unpin(devsrc) -> str:
    """Clear dev.json base_pin (DEV-7) and say what happened. Shared
    wording with 'dev rollback's un-pin."""
    dcfg = devsrc.load_config()
    if dcfg and dcfg.pop("base_pin", None) is not None:
        devsrc.save_config(dcfg)
        return ("base commit pin cleared - tracking upstream HEAD again")
    return "no base pin set - nothing to clear"


def _uplift_restart_due() -> str | None:
    """Reason to restart omlx-dev although no engine rebuild happened, or
    None. The running server imports omlx-uplift through the .pth mount
    ONCE at boot, so an omlx-uplift update after that boot is not live
    yet (and the old keg it booted from may be gone). Restart is due when
    this omlx-uplift install is newer than the service's start. Unknown
    on either side means no restart."""
    import time

    from . import brewutil
    pid = brewutil.launchd_pid("sh.brew.omlx-dev")
    age = brewutil.process_age_s(pid)
    installed = brewutil.uplift_installed_at()
    if age is None or installed is None:
        return None
    if installed > time.time() - age:
        return ("omlx-uplift was updated after omlx-dev started - "
                "restarting to load it")
    return None


def cmd_dev_install(args) -> int:
    """`omlx-uplift dev install|upgrade`: thin CLI skin over
    devsrc.run_dev_build (BE-1). The engine is pure data in/out; this
    function only decides what to print - the patch table, the colored
    header, the next-step hints - and (upgrade) whether a rebuild is even
    due. --restart kickstarts the service after an actual rebuild; a
    skipped upgrade leaves the running server alone.

    One-command lane (user 2026-11-05): on a box with no dev.json this
    runs the setup first (questions on a TTY, documented defaults with
    --yes, refusal when scripted without either)."""
    from . import cli as _cli
    from . import devsrc

    dcfg = devsrc.load_config()
    if not dcfg:
        rc = _auto_bootstrap_for_install(args)
        if rc:
            return rc
        dcfg = None  # a freshly bootstrapped lane cannot carry a pin

    # --unpin (user report 2026-12-14): a pinned base silently blocks
    # catalog updates that were rebased onto a newer upstream. Clearing the
    # pin is the operator's explicit call, so it lives behind a flag, but
    # it must be ONE command - not a hand-edit of dev.json.
    if getattr(args, "unpin", False):
        print(_apply_unpin(devsrc), file=sys.stderr)
        dcfg = None
    pinned = bool(((dcfg or {}).get("base_pin") or "").strip())

    def _print(stream, text):
        print(text, file=stream, flush=(stream is sys.stdout and False))

    # streaming printer (BE-1): lines print as the engine emits them,
    # exactly like the old inline prints did. The header+table block —
    # which sat right after a successful materialize — is inserted before
    # the first line that follows materialize (re-gate noise, stash, brew
    # chatter, dry-run); brew's own subprocess output interleaves live.
    state = {"header": False}

    def _header(res):
        print()
        print(_cli._paint(sys.stdout, "OMLX-DEV BUILD", "1;36")
              + f"  {res.sync_ref} @ {(res.base_sha or '')[:12]}"
              + ("  (pinned)" if pinned else "")
              + f"  +{res.n_applied} patch commit(s) -> tip {res.tip[:12]}")
        _dev_patch_table(res.materialize.get("commits", []),
                         res.upstreamed or {},
                         res.materialize.get("skipped_patches") or [])

    def _on_line(res, stream, text):
        # PROCESS-LOG-1: 'detail' lines are investigation depth for the
        # file and the dashboard box — the terminal keeps its old shape.
        if stream == "detail":
            return
        # trigger lines only ever appear after a SUCCESSFUL materialize,
        # so seeing one is the boundary signal; print the header first.
        if (not state["header"]
                and (text.startswith(("running: ", "dry-run: would run",
                                      "previous keg stashed", "up to date"))
                     or "RE-GATE FAILED" in text)):
            state["header"] = True
            _header(res)
        print(text, file=sys.stderr if stream == 'err' else sys.stdout,
              flush=True)

    # VER-1 (user 2026-10-10): when NO stored version of a patch applies
    # onto the current base, a terminal asks what to do; scripted/
    # non-tty runs keep the pre-VER-1 behavior (abort, change nothing).
    resolver = _patch_failure_prompt if sys.stdin.isatty() else None
    # 'dev upgrade' = conditional rebuild (user 2026-10-20): engine skips
    # the brew build when the cut tip equals the last built sha and its keg
    # exists. 'dev install' (and the auto-build hook's SimpleNamespace,
    # which carries no action) stays unconditional; --force overrides.
    conditional = (getattr(args, "action", "install") == "upgrade"
                   and not getattr(args, "force", False))
    res = devsrc.run_dev_build(
        with_custom_kernel=bool(getattr(args, 'with_custom_kernel', False)),
        with_grammar=bool(getattr(args, 'with_grammar', False)),
        python_minor=getattr(args, 'python_minor', None),
        dry_run=bool(getattr(args, 'dry_run', False)),
        conditional=conditional,
        skip_guard=bool(getattr(args, "force", False)),
        warn=_cli._coexistence_warnings, on_line=_on_line,
        on_patch_failure=resolver)
    # fallback: materialize succeeded but no trigger line came
    if (not state["header"] and res.materialize
            and res.materialize.get("ok")):
        _header(res)
    if res.ok and res.stage in ('ok', 'up-to-date'):
        if res.stage == 'ok':
            _cli._dev_next_steps(res.cfg or {}, fresh=False)
            if getattr(args, "restart", False):
                return _cli._dev_restart()
        elif getattr(args, "restart", False):
            # (user 2026-10-20) no rebuild -> the engine keg is already
            # loaded. Exception (user 2026-12-18): omlx-uplift itself was
            # updated after the service booted, so the running process
            # still holds the old uplift code -> restart for that.
            why = _cli._uplift_restart_due()
            if why:
                print(why, flush=True)
                return _cli._dev_restart()
            print("skipped restart - nothing needed a rebuild", flush=True)
        if res.stage == 'ok':
            # VERY LAST: the one command that matters now (brew's own
            # 'after an upgrade' caveat is skipped — the build runs
            # with --quiet)
            print("\nRestart omlx-dev to load the new build:\n"
                  "  brew services restart omlx-dev"
                  "\n(or pass --restart next time)", flush=True)
    return res.returncode


def _dev_patch_table(commits: list[dict], upstreamed: dict,
                     skipped: list[dict] | None = None) -> None:
    """Coloured per-patch table for `dev install` - one row per ENABLED
    dev/both patch in materialize order, plus every DISABLED dev/both patch
    shown explicitly as DISABLED (silent omission made people hunt for
    patches they had simply switched off). Verdicts stay single uppercase
    words: the dashboard tails this output (RESULT line + build log).
    VER-1 adds two honest verdicts: FALLBACK (the desired version did not
    apply, an older tested one carried the build) and SKIPPED (the human
    chose to build without the patch)."""
    from . import cli as _cli
    from . import patches as _patches

    out = sys.stdout
    style = {  # verdict -> (word, colour, extra)
        "APPLIED": ("APPLIED", "32", "commit {sha}"),
        "UPSTREAMED": ("UPSTREAMED", "31",
                       "PR merged upstream - no commit needed "
                       "(disable or remove to clean up)"),
        # an enabled build patch that dropped out BEFORE materialize: the
        # drift check proved the base carries it (user report 2026-10-19 —
        # this patch used to vanish from the table without a word)
        "OBSOLETE": ("UPSTREAMED", "31",
                     "upstream now includes this patch - marked obsolete and "
                     "skipped (disable or remove to clean up)"),
        "ALREADY PRESENT": ("SKIPPED", "33",
                            "already present in the current source - "
                            "no commit needed"),
        "DISABLED": ("DISABLED", "35", "not in this build"),
        # VER-1: built, but not the version you asked for
        "FALLBACK": ("FALLBACK", "33",
                     "v{from} did not apply to this base - built with "
                     "v{v} instead (nearest tested version)"),
        # VER-1: the resolver chose 'continue without it'
        "RESOLVER SKIP": ("SKIPPED", "31",
                          "no stored version applies - built WITHOUT this "
                          "patch (tried {tried})"),
        # enabled, dev/both scope, and nothing of it landed on the branch
        "UNBUILT": ("SKIPPED", "31",
                    "enabled but NOT in this build - {why}"),
    }
    rows = []
    for c in commits:
        if c.get("fallback_from"):
            rows.append((c["id"], "FALLBACK", style["FALLBACK"][2].format(
                **{"from": c["fallback_from"], "v": c.get("v")})))
        elif c.get("sha"):
            key, extra = "APPLIED", style["APPLIED"][2].format(
                sha=c["sha"][:12])
            rows.append((c["id"], key, extra))
        elif c.get("skipped") == "already-present":
            if c["id"] in upstreamed:
                key, extra = "UPSTREAMED", style["UPSTREAMED"][2]
            else:
                key, extra = "ALREADY PRESENT", style["ALREADY PRESENT"][2]
            rows.append((c["id"], key, extra))
        else:
            rows.append((c["id"], "APPLIED", ""))   # unreachable today
    for sk in skipped or []:
        rows.append((sk["id"], "RESOLVER SKIP", style["RESOLVER SKIP"][2].format(
            tried=", ".join(f"v{t}" for t in sk.get("tried", [])))))

    def _store_dev_rows(present):
        """Rows for dev/both patches the materialize report says nothing
        about: disabled (an omission used to read as a lost patch) and
        enabled-but-absent (obsolete upstreamed / never materialized)."""
        try:
            man = _patches_store().load()
        except Exception:                           # noqa: BLE001 — display
            return []
        extra_rows = []
        for p in man.get("patches", []):
            if not _patches.scope_touches_dev(_patches.patch_scope(p)):
                continue
            pid = p.get("id", "?")
            if pid in present:
                continue
            if not p.get("enabled"):
                extra_rows.append((pid, "DISABLED", style["DISABLED"][2]))
            elif p.get("state") == "obsolete":
                extra_rows.append((pid, "OBSOLETE", style["OBSOLETE"][2]))
            else:
                why = str((p.get("dev_absent") or {}).get("reason")
                          or "no usable stored version")
                extra_rows.append((pid, "UNBUILT",
                                   style["UNBUILT"][2].format(why=why)))
        return extra_rows

    rows += _store_dev_rows({r[0] for r in rows})
    if not rows:
        return
    width = max(len(r[0]) for r in rows)
    for pid, key, extra in rows:
        word, code, _ = style[key]
        line = f"  {_cli._paint(out, f'{word:11}', code)} {pid:<{width}}"
        print(f"{line}  {extra}" if extra else line, file=out)


def _dev_next_steps(cfg: dict, fresh: bool) -> None:
    """The ONE command that matters after a build. Bootstrap is already a
    done deal here (install refuses without it), so never mention it; the
    coexistence warning above already printed the switch commands. After a
    rebuild the only next step is the restart hint - printed by the caller
    as the very last output after RESULT."""
    from . import devsrc

    if not fresh:
        return
    rt = devsrc.runtime_config(cfg)
    print("\nNext steps:\n"
          "  build omlx-dev with patches:  omlx-uplift dev install\n"
          "  start the dev server:         brew services start omlx-dev\n"
          f"  open the dashboard:           http://127.0.0.1:{rt['port']}/uplift/  "
          f"(data dir: {rt['base_path']})")

