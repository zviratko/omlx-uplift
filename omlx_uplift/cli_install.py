"""Install, uninstall, doctor, bench-env, serve, and view CLI subcommands."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from . import brewutil as _brewutil


# Bundled skins are NO LONGER copied into ~/.omlx/uplift/skins by install.
# The crates stay in the keg; the server unpacks working copies into
# ~/.omlx{,-dev}/uplift/skins/ at startup (skins.sync_bundled) and prunes
# the ones its update superseded. install_example_skins below is a no-op
# shim so an old call site (or script) does not break.


def install_example_skins(stream=None, force: str = "ask") -> None:
    """Deprecated no-op (2026-09-25 skins rework)."""
    out = stream or sys.stdout
    print("bundled skins: oMLX now unpacks them automatically at startup "
          "instead of installing .yml files (see 'omlx-uplift skin' or "
          "~/.omlx/uplift/skins)",
          file=out)


def _verify_mount(python: str, *, timeout: int = 120) -> tuple[bool, str]:
    """Import omlx.server in a throwaway subprocess and check the mount
    flag autopatch/register sets. The 404-after-upgrade reports all came
    from a server whose mount never happened; this turns 'install printed
    success' into 'mount actually works' (or names the failure).

    VERIFY-MOUNT-DEADLOCK (user-machine 2026-10-18): the old shape used
    subprocess.run(capture_output=True, timeout=...). 'import omlx.server'
    can leave helper children/grandchildren that INHERIT the capture
    pipes; when the probe then timed out, run()'s kill + second
    communicate() blocked on those pipes forever - an unctrl-C-able hang
    that made a SUCCESSFUL install look fatal. Fix: no pipes at all - the
    verdict rides a result file the probe child writes itself, stdout/
    stderr go to DEVNULL, and the timeout kills the child's whole process
    group (start_new_session + killpg), which can no longer wedge the
    parent because nobody shares its stdio.
    """
    import os
    import signal
    import subprocess
    import tempfile
    import contextlib

    fd, res_path = tempfile.mkstemp(prefix="uplift-mount-probe.")
    os.close(fd)
    os.unlink(res_path)  # the child creates it; absence == no verdict
    code = (
        "import os\n"
        "try:\n"
        "    import omlx.server as _s\n"
        "    _ok = bool(getattr(_s.app, '_omlx_uplift_mounted', False))\n"
        "    _out = '1' if _ok else '0'\n"
        "except BaseException as _e:  # import blew up: name it, still file it\n"
        "    _out = 'E' + repr(_e)[:600]\n"
        "try:\n"
        "    open(os.environ['UPLIFT_PROBE_FILE'], 'w').write(_out)\n"
        "except OSError:\n"
        "    pass\n"
    )
    env = dict(os.environ, UPLIFT_PROBE_FILE=res_path)
    try:
        p = subprocess.Popen([python, "-c", code], env=env,
                             stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL,
                             start_new_session=True)
    except OSError as exc:
        return False, f"connection check failed: {exc}"
    try:
        p.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(OSError):
            os.killpg(os.getpgid(p.pid), signal.SIGKILL)
        with contextlib.suppress(Exception):
            p.wait(timeout=5)
        return False, (f"connection check timed out after {timeout}s "
                       "(importing omlx.server took too long - Uplift may "
                       "still be connected; open /uplift/ in your browser "
                       "to check)")
    finally:
        try:
            with open(res_path) as f:
                verdict = f.read().strip()
            os.unlink(res_path)
        except OSError:
            verdict = ""
    if verdict == "1":
        return True, ""
    if verdict == "0":
        return False, ("omlx.server loaded without Uplift attached - "
                       "/uplift/ will return 404")
    if verdict.startswith("E"):
        return False, verdict[1:]
    return False, f"connection check exited without a result (exit {p.returncode})"


def cmd_bench_env(argv=None) -> int:
    """REPL-2b: manage the pinned lm-evaluation-harness venv.

      bench-env status [--json]   missing | ready | stale (+digests, +MB
                                  on disk: venv_bytes/cache_bytes)
      bench-env create [--reinstall]  build the pinned venv (~30 s first;
                                  a STALE env is wiped and rebuilt by a
                                  plain create - ACC-2e, no flag needed)

    The venv lives under the shared uplift store, NEVER inside a keg:
    harness pulls ~70 packages and the card forbids torch anywhere near
    omlx/uplift. Accuracy benchmark runs that choose the harness engine
    refuse to start when this is missing or stale."""
    from . import cli as _cli
    import json as _json

    argv = list(argv or [])
    which = "mteb" if argv and argv[0] == "mteb" else "bench"
    if which == "mteb":
        argv = argv[1:]

    ap = _cli._Parser(prog=f"omlx-uplift {which}-env")
    ap.add_argument("action", nargs="?", default="status",
                    choices=["status", "create"])
    ap.add_argument("--reinstall", action="store_true",
                    help="delete and rebuild an existing Python environment")
    ap.add_argument("--json", action="store_true",
                    help="print status as JSON")
    args = ap.parse_args(argv)

    from . import mteb_env as _me
    if which == "mteb":
        status_fn, create_fn = _me.mteb_status, _me.mteb_create
    else:
        from . import bench_env
        status_fn, create_fn = bench_env.status, bench_env.create

    if args.action == "create":
        try:
            st = create_fn(reinstall=args.reinstall)
        except Exception as e:
            print(f"could not create {which}-env: {e}", file=sys.stderr)
            return 1
        if args.json:
            print(_json.dumps(st))
        return 0
    st = status_fn()
    rc = 0 if st["state"] == "ready" else 1
    if args.json:
        print(_json.dumps(st))
        return rc

    def _mb(v) -> str:
        # status() sizes are apparent bytes walked in-process (not du
        # blocks); None = walk exceeded its budget
        return f"{v / 1e6:.0f} MB" if isinstance(v, (int, float)) else " - "

    disk = f"\n  on disk: venv {_mb(st.get('venv_bytes'))}, " \
           f"dataset cache {_mb(st.get('cache_bytes'))}"
    if st["state"] == "ready":
        print(f"ready: {st['path']}{disk}")
    elif st["state"] == "stale":
        print(f"stale: {st['path']}{disk}\n  built from {st['built_from']}, "
              f"requirements now {st['wants']}\n  "
              # ACC-2e: a plain create wipes + rebuilds a stale env; the
              # flag is now only for forcing a rebuild of a 'ready' one
              f"rebuild with: omlx-uplift {which}-env create "
              f"(wipes and rebuilds cleanly)")
    else:
        print(f"missing: {st['path']}\n  create it with: "
              f"omlx-uplift {which}-env create")
    return 0 if st["state"] == "ready" else 1


def cmd_doctor(argv=None) -> int:
    """KEGID-2: READ-ONLY census of the installed omlx tree against its
    wheel RECORD. Exit 0 clean/expected-only, 1 unexpected drift,
    2 census impossible. Repair stays manual (`brew reinstall omlx`)  - 
    auto-restoring from backups is exactly what corrupted the tree once."""
    from . import cli as _cli
    import json as _json

    ap = _cli._Parser(prog="omlx-uplift doctor")
    ap.add_argument("--json", action="store_true",
                    help="print the report as JSON")
    args = ap.parse_args(argv)

    from . import treedoctor

    rep = treedoctor.run()
    if args.json:
        print(_json.dumps(rep, indent=2))
    else:
        print(treedoctor.format_report(rep))
    if rep.get("skipped_reason"):
        return 2
    return 0 if rep["ok"] else 1


def cmd_install(argv=None) -> int:
    from . import cli as _cli
    ap = _cli._Parser(prog="omlx-uplift install")
    ap.add_argument("--python", help="target Python interpreter "
                    "(default: Homebrew oMLX install if found, else this Python)")
    ap.add_argument("--yes", action="store_true",
                    help="deprecated no-op (oMLX now unpacks bundled skins "
                    "automatically at startup)")
    ap.add_argument("--keep-skins", action="store_true",
                    help="deprecated no-op (same as --yes)")
    ap.add_argument("--formula", help="connect to a different Homebrew "
                    "formula install (keg) instead of omlx, e.g. omlx-dev; "
                    "ignored with --python")
    ap.add_argument("--default-target", choices=["omlx", "dev"],
                    dest="default_target", default=None,
                    help="choose which install 'omlx-uplift patch ...' "
                         "targets by default (saved to your config; "
                         "interactive install also asks once). Using 'dev' "
                         "requires setting up omlx-dev first.")
    args = ap.parse_args(argv)
    target = args.python or _cli._default_target_python(args.formula)
    # E2E-1 (first-run test 2026-10-22): with no omlx-family keg the old path
    # self-mounted into our own venv and died on verify as a cryptic
    # ModuleNotFoundError. Name the fix instead — this is the exact spot a
    # README-skipping newcomer lands.
    if not target:
        print("ERROR: no omlx install found. Uplift adds a dashboard to an "
              "existing oMLX server - it is not a server on its own.\n"
              "  regular oMLX:  brew install omlx, then re-run 'omlx-uplift "
              "install'\n"
              "  dev build:     omlx-uplift dev install   (sets up omlx-dev, "
              "builds it, and connects Uplift in one command)",
              file=sys.stderr)
        return 1
    sp = _cli._resolve_site_packages(target)
    # python312-trial guard: uplift's libexec site-packages joins the
    # TARGET interpreter's sys.path via the .pth. Differing python minors
    # mean compiled deps can resolve across trees (cpXY .so in a cpZW
    # interpreter) — refuse instead of half-mounting.
    eng = _brewutil.python_minor(str(target))
    ours = (sys.version_info[0], sys.version_info[1])
    if eng and eng != ours:
        print(f"ERROR: Python version mismatch. Uplift uses Python "
              f"{ours[0]}.{ours[1]}, but your omlx Homebrew install (keg) "
              f"uses Python {eng[0]}.{eng[1]}, and both need the same minor "
              f"version.\n"
              f"  fix: reinstall Uplift so Homebrew builds it against omlx's "
              f"Python:\n"
              f"    brew uninstall --force omlx-uplift; "
              f"HOMEBREW_NO_INSTALL_CLEANUP=1 brew install --HEAD "
              f"omlx-uplift && omlx-uplift install",
              file=sys.stderr)
        return 1
    pth = sp / _cli.PTH_NAME
    body = _cli._pth_content(Path(target) if target else None)
    pth.write_text(body)
    print(f"connected Uplift hook: {pth}")
    if "\nimport " in "\n" + body and body.count("\n") > 1:
        print("  (loads Uplift from this package without copying files into "
              "your Homebrew install)")
    # DEV-9: an omlx-dev keg is a SEPARATE keg — a `brew reinstall/upgrade
    # omlx-dev` wipes its site-packages and the plain install would leave
    # dev unmounted until `dev install` runs. Hook it here too,
    # idempotently, whenever it exists (no-op when there is no dev keg).
    # Skipped when --python/--formula explicitly names another target.
    if not args.python and not args.formula:
        if _cli._mount_into_dev_keg():
            print("connected Uplift hook: omlx-dev Homebrew install (keg)")
    # mount proof: the .pth alone proves nothing — probe the target env the
    # same way the server will boot (import omlx.server, check the flag).
    ok, detail = _cli._verify_mount(target or sys.executable)
    if ok:
        print("connection check: OK (omlx.server loads with Uplift attached)")
    else:
        print("WARNING: connection check FAILED - /uplift/ will return 404 "
              f"until you fix this:\n  {detail}", file=sys.stderr)
        return 1
    _cli.print_patch_preview(None)
    _cli._install_default_target(args)
    return 0


def _install_default_target(args) -> None:
    """Persist the CLI default target (install --default-target, or one
    first-run question on a TTY - the choice is implied once, never asked
    again, and stays editable through the flag). Install is re-run after
    every uplift upgrade, so the prompt must fire only when nothing was
    ever chosen, and NOTHING here may ever fail the install."""
    from . import cli as _cli
    try:
        from . import brewutil, patchsource
        from . import patches as _patches

        if not args.default_target and not sys.stdin.isatty():
            return   # scripted install without a choice: never nag, no store
        store = _patches.PatchStore()
        cfg = store.load().get("config") or {}
        if args.default_target:
            r = patchsource.set_config(store,
                                       default_target=args.default_target)
            if r.get("ok") is False:
                print("WARNING: default target not stored: "
                      + str(r.get("reason")), file=sys.stderr)
                return
            label = _cli._TARGET_LABELS[args.default_target][0]
            if (args.default_target == "dev"
                    and not brewutil.keg_site_packages("omlx-dev")):
                print("  note: no omlx-dev keg installed yet - this choice "
                      "takes effect after you run 'omlx-uplift dev bootstrap'")
            print(f"default CLI target: {label} (change anytime with: "
                  "omlx-uplift install --default-target omlx|dev)")
            return
        if cfg.get("default_target") or not sys.stdin.isatty():
            return   # chosen once before, or scripted: never nag, never hang
        dev_here = bool(brewutil.keg_site_packages("omlx-dev"))
        print("\nWhich oMLX install should 'omlx-uplift' commands target by "
              "default?")
        print("  [1] omlx       regular oMLX install (runtime patches only)")
        print("  [2] omlx-dev   dev build install (build + runtime patches)"
              + ("" if dev_here else " - not installed yet, applies after "
                                     "'omlx-uplift dev bootstrap'"))
        try:
            ans = input("Choice [1]: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return
        choice = {"": "omlx", "1": "omlx", "2": "dev"}.get(ans)
        if choice is None:
            print("  (invalid choice - keeping default: omlx)")
            return
        r = patchsource.set_config(store, default_target=choice)
        if r.get("ok") is not False:
            print("default CLI target: " + _cli._TARGET_LABELS[choice][0]
                  + " (change anytime with: omlx-uplift install "
                  "--default-target omlx|dev)")
    except Exception as exc:                            # noqa: BLE001
        print(f"note: skipped default-target prompt ({exc})", file=sys.stderr)


def cmd_uninstall(argv=None) -> int:
    from . import cli as _cli
    ap = _cli._Parser(prog="omlx-uplift uninstall")
    ap.add_argument("--python", help="target Python interpreter "
                    "(default: Homebrew oMLX install if found, else this Python)")
    args = ap.parse_args(argv)
    target = args.python or _cli._default_target_python()
    pth = _cli._resolve_site_packages(target) / _cli.PTH_NAME
    if pth.exists():
        pth.unlink()
        print(f"removed Uplift hook: {pth}")
    else:
        print("Uplift is not connected here - nothing to remove")
    return 0


def _qa_seed_settings(real_path: Path, qa_path: Path, port: int,
                      key: str | None = None) -> dict:
    """QA-2: seed the QA instance's settings.json from the real one.

    Model definitions are copied verbatim so the editor has real content
    to measure; server.port is replaced. auth.api_key is replaced with a
    FRESH RANDOM key: the QA instance is a full inference server on
    0.0.0.0 with the user's real model definitions, so it must not share
    the production credential (a leaked QA page could not touch prod)
    and must not carry a well-known one either. QA tooling reads the key
    from the seeded file locally - it never belongs in a transcript.
    Pure file function; never writes real_path."""
    import json
    import secrets
    settings = json.loads(real_path.read_text(encoding="utf-8"))
    settings.setdefault("server", {})["port"] = port
    settings.setdefault("auth", {})["api_key"] = key or secrets.token_hex(16)
    qa_path.parent.mkdir(parents=True, exist_ok=True)
    qa_path.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    return {"models": len(settings.get("models", {})), "port": port}


def cmd_serve(argv=None) -> int:
    """Delegate everything to omlx.cli - same args, same startup order,
    same settings resolution (drift-proof by construction).

    QA-2: `--qa` runs a fully isolated instance: base path ~/.omlx-qa
    (override --qa-base), settings seeded once from the real one with
    the port replaced (--port, default 8099). All runtime persistence  - 
    port writes, models.json, metrics store, skins - lands in the QA
    base, so a QA server can never rewrite production settings (the
    port-persistence incident of 2026-10-03). The SHARED uplift store
    (patch manifest, family B in paths.py) stays shared by design."""
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--qa" in argv:
        argv.remove("--qa")
        qa_base = Path.home() / ".omlx-qa"
        if "--qa-base" in argv:
            i = argv.index("--qa-base")
            if i + 1 >= len(argv):
                print("omlx-uplift serve --qa: --qa-base requires a directory "
                      "path",
                      file=sys.stderr)
                return 2
            qa_base = Path(argv[i + 1]).expanduser()
            del argv[i:i + 2]
        qa_base = qa_base.resolve()
        prod_base = Path.home() / ".omlx"
        if qa_base == prod_base.resolve():
            print("omlx-uplift serve --qa: --qa-base cannot be your "
                  f"production directory ({prod_base})", file=sys.stderr)
            return 2
        port = 8099
        if "--port" in argv:
            port = int(argv[argv.index("--port") + 1])
        real_settings = prod_base / "settings.json"
        qa_settings = qa_base / "settings.json"
        if real_settings.is_file() and not qa_settings.exists():
            info = _qa_seed_settings(real_settings, qa_settings, port)
            print(f"qa: copied settings to {qa_settings} from "
                  f"{real_settings} (models={info['models']}, "
                  f"port {info['port']})")
        elif not qa_settings.exists():
            print(f"omlx-uplift serve --qa: no settings found at "
                  f"{real_settings} or {qa_settings} - start oMLX once or "
                  "pass --qa-base DIR",
                  file=sys.stderr)
            return 2
        os.environ["OMLX_BASE_PATH"] = str(qa_base)
        if "--port" not in argv:
            argv += ["--port", str(port)]
        print(f"qa: starting isolated test server - base {qa_base}, "
              f"port {port}")

    sys.argv = ["omlx", "serve", *argv]
    import omlx.cli as cli

    orig_serve = cli.serve_command

    def serve_with_uplift(args):
        # Fallback mount for environments without the .pth: omlx imports
        # its server lazily, so wrapping serve_command pre-import is the
        # one seam guaranteed to run before uvicorn.Config is built.
        # register() itself starts the collector via the app lifespan.
        import omlx.server as server  # noqa: F401 (import is the point)

        from . import register

        register(server.app)
        return orig_serve(args)

    cli.serve_command = serve_with_uplift
    return cli.main()


def cmd_view(argv=None) -> int:
    from . import cli as _cli
    import uvicorn

    ap = _cli._Parser(
        prog="omlx-uplift view",
        description="open the Uplift dashboard for an oMLX app (DMG) or "
                    "remote oMLX server over HTTP",
    )
    ap.add_argument("--api", default="",
                    help="running oMLX server URL, e.g. http://host:8000")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=11436)
    args = ap.parse_args(argv)

    from .viewer import build_viewer_app

    app = build_viewer_app(api_base=args.api)
    print(f"Uplift dashboard: http://{args.host}:{args.port}/uplift/")
    if args.api:
        print(f"  connected to oMLX: {args.api}")
    uvicorn.run(app, host=args.host, port=args.port)
    return 0

