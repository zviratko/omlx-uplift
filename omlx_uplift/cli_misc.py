"""`env` and `skin` CLI subcommands."""

from __future__ import annotations

import sys

def cmd_env(argv=None) -> int:
    """ENV-4: manage the omlx-dev environment overrides from the command line.

      env                       list what is stored (same as `env list`)
      env list [--json]         stored overrides + which are live in the store,
                                plus the master seeding switch
      env set NAME VALUE        store one override (validated like the API)
      env reset NAME            drop one stored override
      env disable-all           stop seeding ALL overrides at dev startup
      env enable-all            allow seeding again

    The store belongs to the DEV instance (~/.omlx-dev/uplift/env.json by
    default), resolved through dev.json - the CLI runs from the uplift keg, so
    it is never itself the dev runtime. Values take effect when omlx-dev
    starts; this command does not restart anything and says so.
    """
    from . import cli as _cli
    import json as _json

    ap = _cli._Parser(
        prog="omlx-uplift env",
        description="view and change omlx-dev environment variable overrides")
    ap.add_argument("action", nargs="?", default="list",
                    choices=["list", "set", "reset", "disable-all", "enable-all"])
    ap.add_argument("name", nargs="?",
                    help="environment variable name (used with set/reset)")
    ap.add_argument("value", nargs="?", help="new value to save (used with set)")
    ap.add_argument("--json", action="store_true",
                    help="print overrides as JSON")
    args = ap.parse_args(argv)

    from . import env_tunables as et

    path = et.dev_store_path()

    if args.action == "disable-all":
        et.set_seeding_enabled(False, path)
        print(f"env overrides paused: {path}")
        print("saved values stay on disk, but omlx-dev will not load them at "
              "startup.")
        print("restart omlx-dev to clear them from the running server: "
              "brew services restart omlx-dev")
        return 0
    if args.action == "enable-all":
        et.set_seeding_enabled(True, path)
        print(f"env overrides resumed: {path}")
        print("restart omlx-dev to apply them: brew services restart omlx-dev")
        return 0

    if args.action == "set":
        if not args.name or args.value is None:
            print("usage: omlx-uplift env set NAME VALUE", file=sys.stderr)
            return 2
        if args.name not in et.ALLOWED:
            why = et.not_editable_reason(args.name)
            if why is None:
                print(f"env set: unknown tunable {args.name!r} - only "
                      f"documented oMLX settings can be edited here "
                      f"(not a free-form env editor)",
                      file=sys.stderr)
            else:
                print(f"env set: {args.name} cannot be edited: {why}",
                      file=sys.stderr)
            return 2
        try:
            value = et.coerce(args.name, args.value)
        except ValueError as exc:
            print(f"env set: {exc}", file=sys.stderr)
            return 2
        if value == "":
            print(f"env set: {args.name}: to clear a value, run "
                  f"'omlx-uplift env reset {args.name}'", file=sys.stderr)
            return 2
        data = et.load_overrides(path)
        from datetime import datetime as _dt, timezone as _tz
        data[args.name] = {"value": value,
                           "set_at": _dt.now(_tz.utc).isoformat(timespec="seconds")}
        et.save_overrides(data, path)
        effect = et.ALLOWED[args.name]["effect"]
        print(f"saved {args.name}={value} -> {path}")
        print("takes effect on the next omlx-dev start "
              f"(scope: {effect}).")
        return 0

    if args.action == "reset":
        if not args.name:
            print("usage: omlx-uplift env reset NAME", file=sys.stderr)
            return 2
        data = et.load_overrides(path)
        if args.name not in data:
            print(f"no stored override for {args.name}")
            return 0
        data.pop(args.name)
        et.save_overrides(data, path)
        print(f"removed {args.name} from {path}")
        print("oMLX will use its default value on the next omlx-dev start.")
        return 0

    # -- list -----------------------------------------------------------------
    doc = et.load_doc(path)
    stored = doc[et.DOC_VARS_KEY]
    if args.json:
        print(_json.dumps({"path": str(path), "enabled": doc[et.DOC_ENABLED_KEY],
                           "vars": stored}, indent=2, sort_keys=True))
        return 0
    print(f"env file: {path}")
    print(f"seeding at dev startup: {'ON' if doc[et.DOC_ENABLED_KEY] else 'OFF'}")
    if not stored:
        print("no overrides stored yet.")
        print(f"{len(et.ALLOWED)} variables can be edited "
              f"({len(et.CATALOG) - len(et.ALLOWED)} more are read-only).")
        print("set one with: omlx-uplift env set NAME VALUE")
        return 0
    print()
    width = max(len(n) for n in stored)
    for name, entry in sorted(stored.items()):
        spec = et.ALLOWED.get(name, {})
        # No mask here, and no mask is needed: load_doc() keeps only names in
        # ALLOWED, and is_secret() names are excluded from ALLOWED by
        # construction — a credential can never reach this dict. Masking lives
        # in catalog(), which reads the real process env where secrets DO sit.
        val = entry["value"]
        # No "is it shadowed" column either: SHADOWED is recorded by the
        # autopatch hook inside the DEV SERVER's process. The CLI has its own
        # environment, so anything it read would describe this shell and not
        # the thing that matters — the dashboard shows the real answer.
        note = spec.get("effect", "?")
        print(f"  {name:<{width}}  {val:<22} [{note}]")
    print()
    print(f"{len(stored)} override(s) saved. They apply when omlx-dev starts; "
          f"variables already set in your launch environment take priority.")
    return 0


def cmd_skin(argv=None) -> int:
    """Skin crate <-> working-dir codecs (design section 8).

      compile <dir> [-o out.yml]   working dir -> canonical crate text
                                   (deterministic; resources byte-identical
                                   through decompile)
      decompile <yml> [-C dir]     crate -> <name>-<mtime>/ in the skins
                                   dir (default: the live uplift skins dir;
                                   never overwrites an existing dir)
    """
    from . import cli as _cli
    ap = _cli._Parser(prog="omlx-uplift skin")
    ap.add_argument("action", choices=["compile", "decompile"])
    ap.add_argument("path",
                    help="skin folder (compile) or skin .yml file (decompile)")
    ap.add_argument("-o", "--out", default=None,
                    help="output .yml file path (compile; default: print to "
                         "stdout)")
    ap.add_argument("-C", "--skins-dir", dest="skins_dir", default=None,
                    help="destination folder for decompile (default: "
                         "~/.omlx/uplift/skins)")
    args = ap.parse_args(argv)

    from pathlib import Path as _P
    from . import skins

    if args.action == "compile":
        try:
            text = skins.compile_dir(_P(args.path))
        except (ValueError, OSError) as exc:
            print(f"skin compile: {exc}", file=sys.stderr)
            return 1
        if args.out:
            _P(args.out).write_text(text, encoding="utf-8")
            print(f"wrote skin file: {args.out}")
        else:
            sys.stdout.write(text)
        return 0

    try:
        dir_name = skins.decompile_crate(
            _P(args.path), _P(args.skins_dir) if args.skins_dir else None)
    except (ValueError, OSError) as exc:
        print(f"skin decompile: {exc}", file=sys.stderr)
        return 1
    print(f"unpacked skin: {dir_name}")
    return 0

