"""omlx-uplift - Uplift dashboard, metrics and patch carrier for oMLX.

Slim help: `omlx-uplift help [COMMAND]` (or --help). Full documentation:
`omlx-uplift man` - install steps, config files, the patch state machine,
omlx-dev build-scope patches and the brew-upgrade workflow.
"""


from __future__ import annotations

import argparse
import logging
import os
import sys

# BE-1: keg/brew plumbing moved to brewutil (the dev-build engine needs it
# too and devsrc must not import cli). These aliases keep the public-ish
# names the CLI and its tests already use.
from . import brewutil as _brewutil

_log = logging.getLogger("omlx_uplift.cli")

PTH_NAME = _brewutil.PTH_NAME
_resolve_site_packages = _brewutil.resolve_site_packages
_brew_formula_python = _brewutil.brew_formula_python
_brew_omlx_python = _brewutil.brew_omlx_python
_pth_content = _brewutil.pth_content
_default_target_python = _brewutil.default_target_python
_mount_into_dev_keg = _brewutil.mount_into_dev_keg
_receipt_used_options = _brewutil.receipt_used_options
_brew_build_cmd = _brewutil.brew_build_cmd
_formula_keg_exists = _brewutil.formula_keg_exists



# ------------------------------------------------------------- patch preview
class _Parser(argparse.ArgumentParser):
    """argparse with a short error (CLI-REVIEW): a typo used to print the
    whole multi-line usage of every flag of every action before the one
    line that mattered. Now: what was wrong, and where the usage lives.
    Exit code 2 stays (argparse's contract)."""

    def error(self, message):
        import re as _re

        cmd = self.prog.split()[-1] if self.prog else ""
        m = _re.match(r"argument (\w+): invalid choice: '([^']*)' "
                      r"\(choose from (.*)\)$", message)
        if m and m.group(1) == "action":
            message = (f"unknown action '{m.group(2)}' - choose from: "
                       + m.group(3).replace("'", ""))
        print(f"{self.prog}: {message}", file=sys.stderr)
        print(f"see: omlx-uplift help {cmd}", file=sys.stderr)
        raise SystemExit(2)


def _color_enabled(stream) -> bool:
    return (getattr(stream, "isatty", lambda: False)()
            and not os.environ.get("NO_COLOR"))


def _paint(stream, text: str, code: str) -> str:
    return f"\033[{code}m{text}\033[0m" if _color_enabled(stream) else text


from .cli_install import (  # noqa: F401
    _install_default_target,
    _qa_seed_settings,
    _verify_mount,
    cmd_bench_env,
    cmd_doctor,
    cmd_install,
    cmd_serve,
    cmd_uninstall,
    cmd_view,
    install_example_skins,
)
from .cli_patches import (  # noqa: F401
    _TARGET_LABELS,
    _dev_keg_versions,
    _keg_tail,
    _kill_switch,
    _missing_target_error,
    _missing_target_note,
    _patch_add_update,
    _patch_targets,
    _print_patch_status,
    _repair_advice,
    _verb_out,
    cmd_patches,
    patch_preview,
    print_patch_preview,
)
from .cli_dev import (  # noqa: F401
    _apply_unpin,
    _auto_bootstrap_for_install,
    _coexistence_warnings,
    _dev11_disable_auto_update,
    _dev_next_steps,
    _dev_patch_table,
    _dev_restart,
    _patch_failure_prompt,
    _patches_store,
    _service_state,
    _share_answers,
    _uplift_restart_due,
    _warn_link_sync,
    cmd_dev,
    cmd_dev_install,
    cmd_dev_reconfigure,
    cmd_dev_setup,
)
from .cli_misc import (  # noqa: F401
    cmd_env,
    cmd_skin,
)

__all__ = [
    "PTH_NAME",
    "_Parser",
    "_TARGET_LABELS",
    "_apply_unpin",
    "_auto_bootstrap_for_install",
    "_brew_build_cmd",
    "_brew_formula_python",
    "_brew_omlx_python",
    "_coexistence_warnings",
    "_color_enabled",
    "_default_target_python",
    "_dev11_disable_auto_update",
    "_dev_keg_versions",
    "_dev_next_steps",
    "_dev_patch_table",
    "_dev_restart",
    "_formula_keg_exists",
    "_install_default_target",
    "_keg_tail",
    "_kill_switch",
    "_log",
    "_missing_target_error",
    "_missing_target_note",
    "_mount_into_dev_keg",
    "_paint",
    "_patch_add_update",
    "_patch_failure_prompt",
    "_patch_targets",
    "_patches_store",
    "_print_patch_status",
    "_pth_content",
    "_qa_seed_settings",
    "_receipt_used_options",
    "_repair_advice",
    "_resolve_site_packages",
    "_service_state",
    "_share_answers",
    "_uplift_restart_due",
    "_verb_out",
    "_verify_mount",
    "_warn_link_sync",
    "cmd_bench_env",
    "cmd_dev",
    "cmd_dev_install",
    "cmd_dev_reconfigure",
    "cmd_dev_setup",
    "cmd_doctor",
    "cmd_env",
    "cmd_install",
    "cmd_patches",
    "cmd_serve",
    "cmd_skin",
    "cmd_uninstall",
    "cmd_view",
    "install_example_skins",
    "main",
    "patch_preview",
    "print_patch_preview",
]

def main() -> int:
    if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help", "help"):
        # omlx-uplift [help] -> slim command list; `help <cmd>` -> usage
        rest = sys.argv[2:]
        from .help import print_help
        return print_help(rest[0] if rest else None)
    if sys.argv[1] == "man":
        from .help import show_man
        return show_man()
    if sys.argv[1] not in {
            "serve", "view", "install", "uninstall", "patch", "patches",
            "skin", "dev", "env", "doctor", "bench-env",
            "mteb-env"}:
        print(f"omlx-uplift: unknown command {sys.argv[1]!r}\n",
              file=sys.stderr)
        from .help import print_help
        print_help()
        return 1
    cmd = sys.argv[1]
    if cmd == "patches":
        # compatibility alias: the command renamed to singular 'patch'
        # (it always took one id at a time). Same handler, same flags.
        cmd = "patch"
    rest = sys.argv[2:]
    if cmd == "skin":
        # 'omlx-uplift skin compile …' — the action is rest[0], not rest itself
        if not rest or rest[0] not in ("compile", "decompile"):
            print("usage: omlx-uplift skin compile <dir> [-o out.yml]\n"
                  "       omlx-uplift skin decompile <yml> [-C skins-dir]")
            return 1
        return cmd_skin(rest)
    return {"serve": cmd_serve, "view": cmd_view, "install": cmd_install,
            "uninstall": cmd_uninstall, "patch": cmd_patches,
            "dev": cmd_dev, "env": cmd_env,
            "doctor": cmd_doctor, "bench-env": cmd_bench_env,
             # mteb-env shares the implementation; the leading marker arg
             # selects the env (REPL-4: second pinned venv, same discipline)
             "mteb-env": lambda rest: cmd_bench_env(["mteb", *rest])}[cmd](rest)


if __name__ == "__main__":
    sys.exit(main())
