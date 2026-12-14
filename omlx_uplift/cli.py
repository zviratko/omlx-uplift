"""omlx-uplift - Uplift dashboard, metrics and patch carrier for oMLX.

Slim help: `omlx-uplift help [COMMAND]` (or --help). Full documentation:
`omlx-uplift man` - install steps, config files, the patch state machine,
omlx-dev build-scope patches and the brew-upgrade workflow.
"""


from __future__ import annotations

import argparse
import logging
import os
import site
import subprocess
import sys
from pathlib import Path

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


def patch_preview(store, tree_root: str, keg: str | None) -> list[dict]:
    """Dry-run every ENABLED patch against the live tree (no writes).

    Returns [{id, verdict: success|warning|failure|applied|reversed,
              detail, reversal}] in manifest order:
      success   hunks apply cleanly (will land on next server start)
      applied   uplift already applied it to this keg and hashes match
      warning   hunks already present on disk, strictly reversible  - 
                upstream most likely picked the fix up
      failure   strict apply fails (drift or corrupt diff); next boot will
                mark needs_review and boot unpatched for this patch
      reversed  a REVERSAL patch: its un-apply verifies (cleanly, verified
                on this keg, or already reverted) - next boot reverts the
                merged change
    Reversal patches never take the success/applied/warning labels; their
    non-failure verdict is always 'reversed'. Never raises: classification
    errors surface as verdict=failure.
    """
    from . import diffapply
    from . import patches as _patches_mod

    # RUNTIME-MOUNT doctrine mirror (patchsync.reconcile): a dev-keg tree
    # mounts omlx-scope overlays only — dev/both diffs ride the uplift-dev
    # branch build. Previewing them as runtime overlays produced the
    # misleading 'reverts cleanly — upstream likely picked it up' warnings
    # on every dev box (the false-signal class the fire procedure spent a
    # refutation ritual on; 2026-11-05: the preview must not lie either).
    on_dev_tree = _patches_mod.detect_patch_target(
        os.path.join(tree_root, "omlx")) == "dev"

    out: list[dict] = []
    try:
        manifest = store.load()
    except Exception as exc:                       # unreadable manifest
        return [{"id": "(manifest)", "verdict": "failure",
                 "detail": f"cannot read patch list (patches.json): {exc}",
                 "reversal": False}]
    for patch in sorted(manifest.get("patches", []),
                        key=lambda p: (p.get("order", 100), p.get("id", ""))):
        pid = patch.get("id", "?")
        if not patch.get("enabled"):
            continue
        if not _patches_mod.scope_touches_keg(
                _patches_mod.patch_scope(patch)):
            continue  # dev-scope: never applied to a keg (DEV-1)
        rev = bool(patch.get("reversal"))
        if on_dev_tree and _patches_mod.patch_scope(patch) \
                == _patches_mod.SCOPE_BOTH:
            out.append({"id": pid, "verdict": "applied",
                        "detail": "built into the omlx-dev branch directly "
                                  "(no runtime patch needed on this install)",
                        "reversal": rev})
            continue
        # PAT-TABLE: preview what THIS keg will actually mount — a pinned
        # runtime surface re-checks its pinned copy, not the shared desired
        ver = store.get_version(
            patch, _patches_mod.version_target(patch, "runtime"))
        if ver is None:
            out.append({"id": pid, "verdict": "failure",
                        "detail": "no saved version selected",
                        "reversal": rev})
            continue
        # Fast happy path: applied on THIS keg and recorded files still have
        # the applied bytes -> nothing to do, verified.
        applied = _patches_mod.keg_record(ver, keg) or {}
        if (patch.get("state") == "applied"
                and applied.get("status") == "applied"):
            try:
                from . import patchsync
                if patchsync._files_match(tree_root, applied.get("files", [])):
                    out.append({"id": pid,
                                "verdict": "reversed" if rev else "applied",
                                "detail": ("already reverted on this install - "
                                           "verified" if rev else
                                           "already applied to this install - "
                                           "verified"),
                                "reversal": rev})
                    continue
            except Exception:
                _log.debug("fast verify failed, full check follows", exc_info=True)
        pf = ver.get("patch_file")
        data = None
        if pf:
            path = pf if os.path.isabs(pf) else os.path.join(store.base_dir, pf)
            try:
                with open(path, "rb") as fh:
                    data = fh.read()
            except OSError:
                data = None
        if data is None:
            out.append({"id": pid, "verdict": "failure",
                        "detail": "saved patch diff file is missing",
                        "reversal": rev})
            continue
        try:
            chk = diffapply.check_diff(data, tree_root, reverse=rev)
        except Exception as exc:
            out.append({"id": pid, "verdict": "failure",
                        "detail": f"patch check failed: {exc}",
                        "reversal": rev})
            continue
        files = chk.get("files", [])
        fails = [f for f in files if f["status"] == "fail"]
        alrdy = [f for f in files if f["status"] == "already"]
        if fails:
            why = "; ".join(f"{f['path']}: {f['reason']}" for f in fails[:2])
            out.append({"id": pid, "verdict": "failure",
                        "detail": (f"will NOT revert (flagged for review on "
                                   f"next start) - {why}" if rev else
                                   f"will NOT apply (flagged for review on "
                                   f"next start) - {why}"),
                        "reversal": rev})
        elif alrdy:
            if not rev and applied.get("status") == "applied":
                # The byte-hash check above could not pass, yet the
                # content is fully present and uplift recorded applying
                # it on THIS keg: another enabled patch applied AFTER
                # this one edits the same file (vlm-load +
                # warm-before-ready both touch vlm.py), so the recorded
                # bytes are a legitimate intermediate state. The tree
                # state is ours, verified — saying 'upstream likely
                # picked it up' here accused upstream of our own work
                # (user report 2026-10-20, user-machine install preview).
                out.append({"id": pid, "verdict": "applied",
                            "detail": ("already applied to this install - "
                                       "content verified in place"),
                            "reversal": rev})
                continue
            out.append({"id": pid,
                        "verdict": "reversed" if rev else "warning",
                        "detail": ("install is already reverted - "
                                   "nothing left to undo" if rev else
                                   # UP-50: 'already applied and reverts
                                   # cleanly' read as 'upstream contains
                                   # this' — but this tree may hold OUR
                                   # earlier sync's copy. The wording now
                                   # names the tested surface and the only
                                   # real proof (pristine-mirror reverse
                                   # apply). Behaviour unchanged.
                                   "changes are already present in THIS tree "
                                   "and revert cleanly - not proof upstream "
                                   "includes them; verify with "
                                   "`git apply -R --check <id>.diff` on a "
                                   "pristine omlx checkout before retiring"),
                        "reversal": rev})
        else:
            out.append({"id": pid,
                        "verdict": "reversed" if rev else "success",
                        "detail": ("reverts the merged change on next "
                                   "server start" if rev else
                                   "applies cleanly on next server start"),
                        "reversal": rev})
    return out


def print_patch_preview(store, stream=None) -> None:
    """Visible banner after `install`. Advisory only - never fails install."""
    import sys
    stream = stream or sys.stdout
    try:
        from . import patches as _patches
        root = _patches._omlx_root()
        if not root:
            print("OMLX-UPLIFT PATCHES: omlx package tree not found - "
                  "preview skipped", file=stream)
            return
        tree_root = os.path.dirname(root)
        store = store or _patches.PatchStore()
        if store.patches_disabled():
            print(_paint(stream, "OMLX-UPLIFT PATCHES: DISABLED (kill-switch "
                         "sentinel is on) - oMLX will start unpatched", "33"),
                  file=stream)
            return
        keg = _patches.keg_id(root)
        rows = patch_preview(store, tree_root, keg)
        if not rows:
            return
        ids = ", ".join(r["id"] for r in rows)
        print(f"\n{_paint(stream, 'OMLX-UPLIFT PATCHES TO APPLY: ', '1;36')}"
              f"{ids}", file=stream)
        style = {"success": ("SUCCESS", "32"), "warning": ("WARNING", "33"),
                 "failure": ("FAILURE", "31"), "applied": ("APPLIED", "32"),
                 "reversed": ("REVERSED", "31")}
        for r in rows:
            word, code = style[r["verdict"]]
            print(f"  {_paint(stream, f'{word:8}', code)} {r['id']}"
                  f" - {r['detail']}", file=stream)
        # honest roll-up: forward vs reversal vs failed, counted from rows.
        # 'warning' (hunks already upstream) lands as a no-op APPLIED at
        # boot, so it counts as forward — it did not fail.
        n_fwd = sum(1 for r in rows
                    if r["verdict"] in ("success", "applied", "warning"))
        n_rev = sum(1 for r in rows if r["verdict"] == "reversed")
        n_fail = sum(1 for r in rows if r["verdict"] == "failure")
        summary = (f"SUMMARY: {n_fwd} forward, {n_rev} reversed, "
                   f"{n_fail} failed")
        print(_paint(stream, summary, "31" if n_fail else "1;36"),
              file=stream)
    except Exception as exc:                        # preview must never break install
        print(f"OMLX-UPLIFT PATCHES: preview unavailable ({exc})", file=stream)


def _print_patch_status(out: dict, stream=None) -> None:
    """Human view of `patch status`: ONE line per patch, colour on a TTY.

    Words mirror the dashboard chips (APPLIED / RE-APPLY / HELD / OFF /
    ERROR / REVIEW) - the same fact reads the same everywhere. The old
    JSON dump stays available verbatim via `patch status --json`.
    """
    import shutil
    import sys
    stream = stream or sys.stdout
    cols = shutil.get_terminal_size((100, 24)).columns
    target = str(out.get("target") or "omlx")
    label, tcode = _TARGET_LABELS.get(target, (target, "1;36"))
    tail = _keg_tail(out.get("tree") or "")
    # the Cellar path names the build; the content-hash id that used to
    # follow it meant nothing to a reader (CLI-REVIEW) - shown only when
    # there is no path, --json always keeps it
    ident = tail or str(out.get("keg_id") or "")
    print(_paint(stream, "OMLX-UPLIFT PATCHES · " + label, tcode)
          + ("   " + ident if ident else ""), file=stream)
    if out.get("kill_switch_active"):
        print(_paint(stream,
                     "KILL SWITCH ACTIVE - oMLX starts unpatched "
                     "(re-enable with: omlx-uplift patch enable-all)", "1;33"),
              file=stream)
    if out.get("warning"):
        print(_paint(stream, "WARNING: %s" % out["warning"], "33"),
              file=stream)
    if out.get("load_error"):
        print(_paint(stream, "PATCH STORE ERROR: %s" % out["load_error"],
                     "31"), file=stream)
    patches = out.get("patches") or []
    if not patches:
        print("  (no patches stored)", file=stream)
        return

    def verdict(p):
        # precedence is deliberate: a retired catalog patch first (it needs an
        # operator decision, and 'OFF' would hide why), then off, then a human
        # decision that blocks applying (HELD/REVIEW), then the keg-moved fact
        # (RE-APPLY) which outranks a stale 'applied' stamp, then state.
        if p.get("delisted"):
            return "RETIRED", "33"
        if not p.get("enabled"):
            return "OFF", "90"
        if p.get("requires_approval"):
            return "HELD", "33"
        if p.get("keg_changed"):
            return "RE-APPLY", "33"
        st = p.get("state") or ""
        if st == "applied":
            return "APPLIED", "32"
        if st == "error":
            return "ERROR", "31"
        if st == "needs_review":
            return "REVIEW", "33"
        if st == "obsolete":
            return "GONE", "90"
        if st == "pending":
            return "PENDING", "33"
        if st == "update_available":
            nv = p.get("latest_v")
            return ("UPDATE v%s" % nv if nv else "UPDATE"), "33"
        # the omlx-dev branch was re-cut WITHOUT this patch
        if st == "not_in_build":
            return "NOT IN BUILD", "31"
        return (st or "?").upper(), "36"

    idw = min(30, max(len(str(p.get("id", ""))) for p in patches) + 1)
    for p in patches:
        word, code = verdict(p)
        desc = " ".join(str(p.get("description") or "").split())
        if not desc:
            src = p.get("source") or {}
            kind = str(src.get("kind") or "?")
            if kind == "github_pr" and src.get("pr"):
                desc = "(PR %s#%s)" % (src.get("repo", "?"), src["pr"])
            else:
                u = str(src.get("url") or src.get("path")
                        or src.get("file") or "")
                tail = u.replace("\\", "/").rstrip("/").split("/")[-1]
                desc = "(from %s%s)" % (kind, ": " + tail if tail else "")
        scope = str(p.get("scope") or "")
        if p.get("desired_version"):
            scope += " v%s" % p["desired_version"]
        pid = str(p.get("id", ""))
        # The budget is this row's OWN visible prefix length: the scope tag
        # varies ([dev]=5, [omlx]=7) and ids may exceed the padded column —
        # one flat constant per row overflowed the terminal (user report:
        # wrapped 2 chars + ellipsis). Colour codes are invisible width, so
        # the measurement uses the plain head and painting rides along.
        head_plain = ("  " + "%12s" % word + "  "
                      + "%-*s" % (idw, pid) + " "
                      + "[%s]" % scope + "  ")
        budget = cols - len(head_plain)
        cont = ""
        if budget < 8:
            # the id alone (a command handle — never clipped or rewritten)
            # nearly fills the line: move the description to an indented
            # continuation row instead of letting the line wrap
            cont, desc, budget = desc, "", cols - 15
        elif len(desc) > budget:
            desc = desc[:budget - 1].rstrip() + "…"
        line = ("  " + _paint(stream, "%12s" % word, code) + "  "
                + "%-*s" % (idw, pid) + " "
                + _paint(stream, "[%s]" % scope, "90") + "  " + desc)
        print(line.rstrip(), file=stream)
        if cont:
            print("  " + " " * 13 + _paint(stream,
                  cont[:budget - 1] + ("…" if len(cont) > budget else ""),
                  "90"), file=stream)
        note = ""
        if word == "RE-APPLY":
            note = (f"{label} was updated - the patch is NOT in the "
                    "running code; restart the server to re-apply")
        elif word not in ("APPLIED", "OFF") and p.get("state_detail"):
            note = str(p["state_detail"])
        if note:
            # wrap, never truncate: the note is the WHOLE reason (why a
            # build skipped a patch, what a context mismatch means) and an
            # ellipsis mid-sentence left the operator guessing
            import textwrap as _tw

            for _ln in (_tw.wrap(note, width=max(20, cols - 16)) or [note]):
                print("  " + " " * 13 + _paint(stream, _ln, "90"),
                      file=stream)
    print(_paint(stream,
                 "details: omlx-uplift patch status --json", "90"),
          file=stream)


def _example_skins_dir() -> Path:
    """Deprecated alias kept for 3rd-party callers/tests; the package crate
    dir is the single source of bundled skins (see skins.bundled_package_dir)."""
    return Path(__file__).resolve().parent / "skins-example"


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
    import json as _json

    argv = list(argv or [])
    which = "mteb" if argv and argv[0] == "mteb" else "bench"
    if which == "mteb":
        argv = argv[1:]

    ap = _Parser(prog=f"omlx-uplift {which}-env")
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
    import json as _json

    ap = _Parser(prog="omlx-uplift doctor")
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
    ap = _Parser(prog="omlx-uplift install")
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
    target = args.python or _default_target_python(args.formula)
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
    sp = _resolve_site_packages(target)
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
              f"    brew uninstall omlx-uplift && "
              f"HOMEBREW_NO_INSTALL_CLEANUP=1 brew install --HEAD "
              f"omlx-uplift && omlx-uplift install",
              file=sys.stderr)
        return 1
    pth = sp / PTH_NAME
    body = _pth_content(Path(target) if target else None)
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
        if _mount_into_dev_keg():
            print("connected Uplift hook: omlx-dev Homebrew install (keg)")
    # mount proof: the .pth alone proves nothing — probe the target env the
    # same way the server will boot (import omlx.server, check the flag).
    ok, detail = _verify_mount(target or sys.executable)
    if ok:
        print("connection check: OK (omlx.server loads with Uplift attached)")
    else:
        print("WARNING: connection check FAILED - /uplift/ will return 404 "
              f"until you fix this:\n  {detail}", file=sys.stderr)
        return 1
    print_patch_preview(None)
    _install_default_target(args)
    return 0


def _install_default_target(args) -> None:
    """Persist the CLI default target (install --default-target, or one
    first-run question on a TTY - the choice is implied once, never asked
    again, and stays editable through the flag). Install is re-run after
    every uplift upgrade, so the prompt must fire only when nothing was
    ever chosen, and NOTHING here may ever fail the install."""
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
            label = _TARGET_LABELS[args.default_target][0]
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
            print("default CLI target: " + _TARGET_LABELS[choice][0]
                  + " (change anytime with: omlx-uplift install "
                  "--default-target omlx|dev)")
    except Exception as exc:                            # noqa: BLE001
        print(f"note: skipped default-target prompt ({exc})", file=sys.stderr)


def cmd_uninstall(argv=None) -> int:
    ap = _Parser(prog="omlx-uplift uninstall")
    ap.add_argument("--python", help="target Python interpreter "
                    "(default: Homebrew oMLX install if found, else this Python)")
    args = ap.parse_args(argv)
    target = args.python or _default_target_python()
    pth = _resolve_site_packages(target) / PTH_NAME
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
    import uvicorn

    ap = _Parser(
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


def _kill_switch(store, action: str) -> dict:
    """Arm or clear the boot kill switch.

    Deliberately reachable WITHOUT an importable omlx tree - these verbs touch
    only the manifest and the sentinel file, never tree bytes. The kill switch
    is the verb you reach for when the runtime patches are the problem, so
    'is omlx installed for this python?' must never stand between an operator
    and it. Split out of cmd_patches so that gate can stay where the tree-
    bound actions need it."""
    from . import patchsource  # store-only helper (applies_phrase); no tree
    if action == "disable-all":
        manifest = store.load()
        for patch in manifest.get("patches", []):
            if patch.get("enabled") and "enabled_before_kill" not in patch:
                # record ONLY what the kill switch itself turned off; a
                # patch the user had already disabled keeps its own truth
                # (first-armed wins: a re-arm over a manual state must not
                # resurrect what was off before)
                patch["enabled_before_kill"] = True
            patch["enabled"] = False
            store.set_state_if(patch, "disabled", "disabled by CLI")
        store.save(manifest)
        with open(store.sentinel_path, "w") as fh:
            fh.write("disabled via omlx-uplift patch disable-all\n")
        return {"ok": True, "sentinel": store.sentinel_path}
    # enable-all: the documented twin of disable-all — drop the kill switch
    # and put back exactly the enabled flags disable-all recorded. Patches the
    # user disabled by hand (no stamp) stay off: enable-all restores the kill
    # switch's own footprint, it does not overrule decisions.
    manifest = store.load()
    restored = []
    for patch in manifest.get("patches", []):
        if patch.pop("enabled_before_kill", False):
            patch["enabled"] = True
            if patch.get("state") == "disabled":
                store.set_state(patch, "pending",
                                f"enabled - applies on "
                                f"{patchsource.applies_phrase(patch)}")
            restored.append(patch.get("id"))
    store.save(manifest)
    try:
        os.remove(store.sentinel_path)
    except FileNotFoundError:
        pass
    except OSError as exc:
        return {"ok": False,
                "reason": f"could not remove kill-switch sentinel: {exc}"}
    return {"ok": True, "sentinel": store.sentinel_path,
            "restored": restored,
            "kill_switch_active": store.patches_disabled()}


def _verb_out(args, verb: str, out: dict, store=None) -> int:
    """Print one patch verb's result: the raw dict with --json (the old
    default, unchanged), plain words otherwise (cliview)."""
    import json as _json

    if getattr(args, "json", False):
        print(_json.dumps(out, indent=2))
        return 0 if out.get("ok") else 1
    from . import cliview
    return cliview.action(verb, getattr(args, "id", None) or "", out, store)


def _patch_add_update(args, store, source, tree_root, build_root,
                      patchsource, _json) -> int:
    """`patch add` / `patch update` once the gate root is chosen (split out
    so the caller can hold the pristine worktree open around it)."""
    if args.action == "update":
        # UPDATE-ADOPT: an update the human asked for must take effect —
        # re-fetch, gate, store AND promote (no source given = re-check
        # the stored online source). Plain add_patch semantics remain
        # for 'add'; check_all's enabled-only auto-promote lane is
        # untouched.
        out = patchsource.update_patch(store, args.id, tree_root,
                                       source=source, scope=args.scope,
                                       build_root=build_root,
                                       approve=args.approve)
        return _verb_out(args, "update", out, store)
    out = patchsource.add_patch(store, args.id, source, tree_root,
                                scope=args.scope, build_root=build_root)
    if not out.get("ok") and out.get("stage") == "classification":
        _verb_out(args, "add", out, store)
        print("hint: part of this diff edits files only present in oMLX "
              "source code; re-run with --scope both (build + running "
              "server) or --scope dev (build only)", file=sys.stderr)
        return 3
    return _verb_out(args, "add", out, store)


def cmd_patches(argv=None) -> int:
    """Out-of-band patch recovery (PAT-3). Subcommands:
      status       one line per patch, colour on a TTY: verdict word, id,
                   scope, short description (+ a note when action is
                   needed). --json prints the full technical dump instead
                   (the pre-2026 default, unchanged).
      apply        reconcile now against the live keg (no re-exec)
      check        re-fetch sources, report drift (JSON)
      disable-all  kill switch on (sentinel) + disable every patch. Twin:
                   enable-all. Both write only the manifest and the sentinel,
                   so they answer BEFORE the omlx-tree check below - the
                   runtime being unreachable is exactly when you need them.
      add          fetch -> gate -> store a patch (id + --pr/--url/--file)
      update       re-check a stored patch: online source (pr/url) or new
                   diff via --file (also accepts --pr/--url to re-point).
                   UPDATE-ADOPT: after storing, the newest version becomes
                   desired and the patch enables (safeguard holds still
                   need --approve) - an update you asked for takes effect.
      rebase       carry an own build patch (upload, scope dev/both) onto
                   the next build base: 3-way merge in a detached worktree,
                   then the normal strict gate stores + promotes vN+1.
                   Conflicts stop with the file list; --continue finishes.
      update-all   'update' over every re-fetchable source (github_pr +
                   url, enabled AND disabled; uploads skipped with a note;
                   one failing gate never stops the rest)
      enable|disable|remove   per-patch control (same paths as the dashboard)
      approve      record a safeguard approval (once|always) without enabling
      promote      accept the newest validated candidate as desired (and
                   enable) - the CLI twin of the dashboard's Promote button.
                   Without this a DISABLED patch whose source later gets a
                   fixed version had no CLI way to adopt it: the drift
                   check's auto-promote is enabled-only, so 'enable' would
                   re-apply the stale (broken) desired version.
      rollback     point desired_version at a previous stored version (--to-v
                   N, default: the one before). The CLI twin of the
                   dashboard's Roll back button, so undoing a bad promote
                   needs no browser.
    Also: 'disable-all' arms a sentinel file that makes every boot skip
    the runtime patch pass AND records which patches it switched off;
    'enable-all' is its twin - it removes the sentinel and restores
    exactly those recorded flags, leaving patches the user had disabled
    by hand off. PAT-3 shipped the promise of '--enable-sentinel-off' in
    this docstring with no code behind it - the only way out of the kill
    switch was rm(1) on a path the user had to find. Command name:
    'omlx-uplift patch' (singular); legacy 'patches' still dispatches
    here for compatibility.

    --target omlx|dev|both selects WHICH install the verb works on (the
    omlx server keg - vanilla or omlx-dev - or the omlx-dev build tree;
    'both' runs status/apply/check/
    update-all once per tree). Default: the choice persisted by
    'omlx-uplift install --default-target', else omlx. Store-only verbs
    (enable/disable/promote/rollback/approve/adopt/order/remove, kill
    switch) ignore it - the store is shared by both trees."""
    import json as _json

    ap = _Parser(prog="omlx-uplift patch")
    ap.add_argument("action", choices=["status", "apply", "check",
                                       "disable-all", "enable-all", "add",
                                       "update", "enable", "disable",
                                       "remove", "approve", "promote",
                                       "rollback", "update-all", "curated",
                                       "adopt", "order", "rebase"])
    ap.add_argument("id", nargs="?",
                    help="patch id (used by add, update, enable, disable, "
                         "remove, approve, order, promote, rollback, adopt, "
                         "rebase)")
    ap.add_argument("value", nargs="?",
                    help="order: apply priority 0-9999; lower numbers apply "
                         "first when two enabled patches edit the same lines")
    ap.add_argument("--continue", action="store_true", dest="cont",
                    help="rebase: continue after you resolve conflicts in "
                         "the rebase worktree")
    ap.add_argument("--to-v", type=int, dest="to_v", default=None,
                    help="rollback: version number to switch back to "
                         "(default: the previous saved version)")
    ap.add_argument("--sync", action="store_true",
                    help="curated: install patches from the catalog "
                         "(enables the default tier); omit to preview only")
    ap.add_argument("--approve", choices=["once", "always"],
                    help="approve this version's safety checks so Uplift can "
                         "apply it automatically (enable/update/approve/"
                         "promote)")
    ap.add_argument("--pr",
                    help="GitHub pull request as repo/N, e.g. jundot/omlx/123")
    ap.add_argument("--url", help="direct URL to a diff file")
    ap.add_argument("--file", help="path to a local diff file")
    ap.add_argument("--scope", choices=["omlx", "dev", "both",
                                        "runtime", "build"],
                    help="where this patch applies. 'omlx' patches your "
                         "running server on each restart (works on both "
                         "regular oMLX and omlx-dev, no rebuild needed, "
                         "Python files only). 'dev' patches oMLX source "
                         "before building omlx-dev (can edit compiled "
                         "kernels; takes effect on the next build). 'both' "
                         "does both. Omit to auto-detect. 'runtime' and "
                         "'build' still work as shortcuts for omlx and dev.")
    ap.add_argument("--build-root", help="oMLX source checkout used to test "
                                         "dev/both patches (default: a clean "
                                         "temporary worktree from dev-src)")
    ap.add_argument("--json", action="store_true",
                    help="print raw JSON output instead of plain text")
    ap.add_argument("--target", choices=["omlx", "dev", "both"],
                    default=None,
                    help="which oMLX install to target: omlx (regular "
                         "Homebrew install), dev (omlx-dev install), or both "
                         "(runs status/apply/check/update-all on each). "
                         "Defaults to the choice saved by 'omlx-uplift "
                         "install --default-target', or omlx. Ignored by "
                         "store-only commands (enable, disable, promote, "
                         "rollback, approve, adopt, order, remove, "
                         "disable-all, enable-all).")
    args = ap.parse_args(argv)

    from . import patchsource, patches as _patches, patchsync

    store = _patches.PatchStore()

    if args.action in ("disable-all", "enable-all"):
        # The kill switch answers before the tree check. These two
        # verbs write only the manifest and the sentinel — no tree bytes —
        # and the situation they exist for is 'the patched runtime is the
        # problem', where refusing with 'is omlx installed for this python?'
        # would lock the operator out of the one command that fixes it.
        out = _kill_switch(store, args.action)
        if args.json or not out.get("ok"):
            print(_json.dumps(out, indent=2))
        elif args.action == "disable-all":
            print("kill switch ON: all patches are off, and oMLX will start "
                  "unpatched")
            print("re-enable them with: omlx-uplift patch enable-all")
        else:
            back = out.get("restored") or []
            print("kill switch OFF: " + (
                "re-enabled " + ", ".join(back) if back
                else "no patches were turned off by the kill switch"))
            print("patches take effect on the next server restart or "
                  "omlx-dev build")
        return 0 if out.get("ok") else 1

    want, rows, missing = _patch_targets(store, args.target)
    # A tree that cannot be resolved is a FACT about the machine, never a
    # reason to lock the operator out of the commands that fix it. KILL-NOTREE
    # moved the kill switch above this check for exactly that reason and then
    # stopped one verb too early: enable, disable, promote, rollback, approve,
    # adopt, curated and the listing itself read and write only
    # ~/.omlx/uplift, yet every one of them refused on a box where
    # /opt/homebrew/opt/omlx-dev named a keg directory that no longer existed
    # (user-machine, 2026-10-29) - precisely the moment an operator has to see what is
    # applied and drop the patch that broke the build. Only verbs that touch
    # tree bytes, or gate a candidate against a tree, may require one.
    _NEEDS_TREE = ("apply", "check", "update-all", "add", "update")
    if not rows and args.action in _NEEDS_TREE:
        _missing_target_error(missing, action=args.action)
        return 2
    if missing:
        # Say what is absent; never fake the missing board's answer. This also
        # unblocks '--target both' on a machine that legitimately has one tree
        # (DEC-1 dev-only boxes), where a partial answer beats no answer.
        _missing_target_note(missing, treeless=not rows,
                             base_dir=getattr(store, "base_dir", None))
    if want == "both" and args.action in ("add", "update", "curated"):
        ap.error("--target both only works with status, apply, check, and "
                 "update-all; pass --target omlx or --target dev for "
                 "add/update/curated")
    root = rows[0][2] if rows else None
    tree_root = rows[0][1] if rows else ""

    if args.action in ("add", "update"):
        import re as _re

        if not args.id:
            ap.error(f"{args.action} requires a patch id")
        given = sum(bool(x) for x in (args.pr, args.url, args.file))
        if args.action == "add" and given != 1:
            ap.error("add requires exactly one of --pr repo/N, --url URL, "
                     "or --file FILE")
        if args.action == "update" and given > 1:
            ap.error("update accepts at most one of --pr repo/N, --url URL, "
                     "or --file FILE")
        source = None
        if args.pr:
            m = _re.fullmatch(r"([\w.-]+/[\w.-]+)/?(\d+)", args.pr.strip())
            if not m:
                ap.error("--pr must look like owner/repo/123 "
                         "(for example: jundot/omlx/123)")
            source = {"kind": "github_pr", "repo": m.group(1),
                      "pr": int(m.group(2))}
        elif args.url:
            source = {"kind": "url", "url": args.url}
        elif args.file:
            with open(args.file, "rb") as fh:
                source = {"kind": "upload", "data": fh.read()}
        if args.build_root:
            return _patch_add_update(args, store, source, tree_root,
                                     args.build_root, patchsource, _json)
        # GATE-ROOT: dev/both candidates gate against the clean build
        # base, never the uplift-dev carrier (it holds the old version)
        with patchsource.pristine_build_root() as build_root:
            return _patch_add_update(args, store, source, tree_root,
                                     build_root, patchsource, _json)

    if args.action == "rebase":
        # PATCH-REBASE: carry an own build patch onto the next build base
        if not args.id:
            ap.error("rebase requires a patch id")
        from . import devsrc
        try:
            out = devsrc.rebase_patch(store, args.id, tree_root,
                                      cont=args.cont)
        except devsrc.DevsrcError as exc:
            out = {"ok": False, "reason": str(exc)}
        return _verb_out(args, "rebase", out, store)

    if args.action == "approve":
        if not args.id:
            ap.error("approve requires a patch id")
        out = patchsource.approve(store, args.id,
                                  mode=args.approve or "once")
        return _verb_out(args, "approve", out, store)

    if args.action == "curated":
        from . import curated
        if args.sync:
            with patchsource.pristine_build_root() as build_root:
                out = curated.sync(store, tree_root, build_root=build_root)
        else:
            out = curated.list_remote()
            manifest = store.load()
            for tier in out["tiers"].values():
                for e in tier:
                    p = (curated.find_by_source(manifest, e.get("source"))
                         or store.find(manifest, e["id"]))
                    e["installed"] = p is not None
                    if p is not None:
                        e["under_id"] = p["id"]
                        e["adopted"] = bool(p.get("curated_adopted"))
        if args.json:
            print(_json.dumps(out, indent=2))
            return 0 if out.get("ok") else 1
        from . import cliview
        return (cliview.curated_sync(out) if args.sync
                else cliview.curated_list(out))

    if args.action == "adopt":
        from . import curated
        if not args.id:
            ap.error("adopt requires a patch id")
        out = curated.adopt(store, args.id)
        return _verb_out(args, "adopt", out, store)

    if args.action == "order":
        # P4 Apply priority: manifest-only (KILL-NOTREE lane — works with no
        # tree). Lower number applies first among enabled patches at the next
        # restart / build; the engines already sort by (order, id).
        if not args.id:
            ap.error("order requires <id> <priority>")
        out = patchsource.set_order(store, args.id, args.value)
        return _verb_out(args, "order", out, store)

    if args.action in ("enable", "disable", "remove", "promote", "rollback"):
        if not args.id:
            ap.error(f"{args.action} requires a patch id")
        if args.action == "remove":
            # operator verb: a catalog patch is disabled, not
            # forgotten (request_removal keeps the decision durable)
            out = patchsource.request_removal(store, args.id, tree_root)
        elif args.action == "promote":
            out = patchsource.promote(store, args.id, approve=args.approve)
        elif args.action == "rollback":
            out = patchsource.rollback(store, args.id, to_v=args.to_v)
        else:
            out = patchsource.set_enabled(store, args.id,
                                          args.action == "enable",
                                          approve=args.approve)
        return _verb_out(args, args.action, out, store)

    if args.action in ("status", "apply", "check", "update-all"):
        # PER-TARGET lane: one pass per selected tree. 'both' shows/acts on
        # vanilla AND dev — each section/entry carries its own target, tree
        # and keg id, mirroring what the two dashboards show.
        if args.action == "status" and not rows:
            # Tree-less view: view(store, "", "") is the documented store
            # answer (tests use it), and the renderer already carries a
            # WARNING line, so the operator gets the real manifest plus an
            # explicit statement that no disk tree was read.
            out = patchsource.view(store, "", "")
            out["target"] = "store"
            out["tree"] = ""
            out["keg_id"] = "no keg tree"
            out["tree_missing"] = missing or ["omlx"]
            out["warning"] = (
                "no omlx tree found (%s) - showing saved patch records only; "
                "nothing on disk was read or changed. Fix a broken link with: "
                "omlx-uplift dev use <version> (list builds with: "
                "omlx-uplift dev kegs)"
                % ", ".join(missing or ["omlx"]))
            if args.json:
                print(_json.dumps(out, indent=2))
            else:
                _print_patch_status(out)
            return 0
        outs = []
        for t, tr, troot in rows:
            if args.action == "status":
                out = patchsource.view(store, tr, _patches.keg_id(troot))
                # DEV-6: show ALL patches by default; --scope filters
                if args.scope:
                    want_scope = _patches._LEGACY_SCOPE_NAMES.get(
                        args.scope, args.scope)
                    out["patches"] = [p for p in out["patches"]
                                      if p["scope"] == want_scope]
            elif args.action == "apply":
                out = patchsync.reconcile(store, tr, allow_reexec=False)
                out["kill_switch_active"] = store.patches_disabled()
            elif args.action == "check":
                out = patchsource.check_all(store, tr)
            else:
                if args.build_root:
                    out = patchsource.update_all(store, tr,
                                                 build_root=args.build_root)
                else:
                    with patchsource.pristine_build_root() as build_root:
                        out = patchsource.update_all(store, tr,
                                                     build_root=build_root)
            out.setdefault("target", t)
            out.setdefault("tree", tr)
            outs.append(out)
        ok = all(o.get("ok", True) for o in outs)
        if args.action == "status" and not args.json:
            for out in outs:
                _print_patch_status(out)
            return 0
        payload = outs[0] if len(outs) == 1 else {"targets": outs}
        if args.json:
            print(_json.dumps(payload, indent=2))
            return 0 if ok else 1
        from . import cliview
        if args.action == "apply":
            return cliview.apply_report(payload) or (0 if ok else 1)
        return cliview.check_reports(
            "patch check" if args.action == "check" else "patch update-all",
            payload) or (0 if ok else 1)


# ------------------------------------------------------------- patch targets
# Two installs can share one uplift store: the vanilla omlx keg and the
# omlx-dev keg. Every tree-facing CLI verb must say WHICH one it acted on
# (user report 2026-10-19, user-machine: a dev-only box saw four RE-APPLY lines for
# a vanilla keg it never runs). 'omlx' resolves the way the process always
# has; 'dev' resolves through the keg's own python without importing it.
_TARGET_LABELS = {"omlx": ("omlx", "1;36"), "dev": ("omlx-dev", "1;33")}


def _keg_tail(tree_root: str) -> str:
    """Compact keg identity for headers: the Cellar/<formula>/<rev> part of
    a brew path, else the path verbatim."""
    if not tree_root:
        return ""
    parts = os.path.normpath(tree_root).split(os.sep)
    if "Cellar" in parts:
        i = parts.index("Cellar")
        return "/".join(parts[i:i + 3])
    return tree_root


def _patch_targets(store, requested):
    """Resolve a --target value (or the stored default, else 'omlx') to
    (want, rows, missing): rows are (target, tree_root, omlx_root) for every
    selected tree that exists; missing lists the targets whose tree was not
    found."""
    from . import brewutil
    from . import patches as _patches

    cfg = store.load().get("config") or {}
    want = requested or cfg.get("default_target") or "omlx"
    rows, missing = [], []
    for t in (["omlx", "dev"] if want == "both" else [want]):
        if t == "omlx":
            root = _patches._omlx_root()
        else:
            sp = brewutil.keg_site_packages("omlx-dev")
            root = (os.path.join(sp, "omlx")
                    if sp and os.path.isdir(os.path.join(sp, "omlx"))
                    else None)
        if root:
            rows.append((t, os.path.dirname(root), root))
        else:
            missing.append(t)
    return want, rows, missing


def _dev_keg_versions() -> list:
    """Cellar versions of omlx-dev, for repair advice. Best-effort: an
    unresolvable tree is exactly the case this runs in, so the helper that
    lists the survivors must never be the thing that raises."""
    try:
        from . import kegstash as _ks

        return list(_ks.cellar_versions("omlx-dev") or [])
    except Exception:
        return []


def _repair_advice(t: str) -> None:
    """How to get the tree back, in the order that actually applies. The old
    text jumped straight to 'run dev bootstrap', which is wrong - and reads as
    an insult - on a box that IS bootstrapped and merely has a dangling
    /opt/homebrew/opt/<keg> (a keg directory removed under the link). user-machine hit
    that on 2026-10-29 and 'dev bootstrap' correctly answered 'already
    bootstrapped', leaving no way out of the loop."""
    if t != "dev":
        print("omlx package tree not found - make sure omlx is installed for "
              "this Python (run 'brew install omlx' or 'omlx-uplift "
              "install')", file=sys.stderr)
        return
    kegs = _dev_keg_versions()
    print("omlx-dev Homebrew install (keg) not found - "
          "/opt/homebrew/opt/omlx-dev does not point to a working Python "
          "install.", file=sys.stderr)
    if kegs:
        print("  builds still in Homebrew Cellar: %s" % ", ".join(kegs[-4:]),
              file=sys.stderr)
        print("  to fix a broken link, switch to one: omlx-uplift dev use "
              "<version>   (list all: omlx-uplift dev kegs)", file=sys.stderr)
        print("  or rebuild from scratch: omlx-uplift dev install --yes",
              file=sys.stderr)
    else:
        print("  no omlx-dev keg found in Homebrew Cellar - build one with: "
              "omlx-uplift dev bootstrap && omlx-uplift install && "
              "omlx-uplift dev install",
              file=sys.stderr)
    print("  or target your regular install instead: --target omlx (set as "
          "default with: omlx-uplift install --default-target omlx)",
          file=sys.stderr)


def _missing_target_error(missing, action=None) -> None:
    verb = action or "this command"
    for t in missing or ["omlx"]:
        print("'%s' needs a real install tree to act on." % verb,
              file=sys.stderr)
        _repair_advice(t)


def _missing_target_note(missing, treeless=False, base_dir=None) -> None:
    """A tree is absent but the verb does not need one - say so on stderr and
    let the store answer. Silence here is what made the user-machine refusal look like
    a broken install rather than a missing directory."""
    what = ", ".join(missing or [])
    store_dir = os.path.expanduser("~/.omlx/uplift")
    if treeless:
        print("note: no omlx install tree found (%s) - reading saved records "
              "from %s; nothing on disk was read or changed"
              % (what, base_dir or store_dir), file=sys.stderr)
    else:
        print("note: target '%s' has no resolvable tree - showing the "
              "installs that do exist" % what, file=sys.stderr)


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


def cmd_dev_setup(args) -> int:
    """omlx-uplift dev setup [--yes] - lane questionnaire + dev-src clone +
    dev.json + uplift-dev formula branch (aliases: dev bootstrap,
    dev configure). Re-runnable: an existing lane's values are the
    questionnaire defaults and reconfiguring asks first (E2E-4), so a
    second run REPAIRS (missing clone, unseeded branch) or adjusts - it
    never silently resets. `dev install` runs this itself when the lane
    does not exist yet: a fresh box needs ONE command (user 2026-11-05)."""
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
    rc = cmd_dev_reconfigure(args, cfg=cfg, quiet=True)
    if rc not in (0,):
        return rc
    _dev_next_steps(cfg, fresh=True)
    return 0


def _auto_bootstrap_for_install(args) -> int:
    """One-command dev lane (user 2026-11-05): `dev install` on a box that
    was never set up runs the setup itself instead of naming another
    command. TTY: the same questions `dev setup` asks. --yes: the
    documented defaults (custom Metal kernels + xgrammar, port 8001).
    Scripted without --yes: refuse - those defaults mean an Xcode-grade
    kernel build and ~2 GB of torch, and a surprise that big belongs to a
    human or to an explicit --yes, never to a typo."""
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
    rc = cmd_dev_setup(args)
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
      both accept --restart (kickstart omlx-dev after an actual rebuild)
      reconfigure port/base-path/sharing (DEV-4)"""
    import json as _json

    ap = _Parser(prog="omlx-uplift dev")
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
    ap.add_argument("--with-python312", action="store_true",
                    help="install: experimental - build omlx-dev with Python "
                         "3.12 instead of 3.11 (Python 3.13+ is unsupported "
                         "by mlx-audio). Uplift follows the Python version "
                         "automatically; omit this flag to return to 3.11.")
    ap.add_argument("--dry-run", action="store_true",
                    help="install: check patches and print the brew command "
                         "without building")
    ap.add_argument("--restart", action="store_true",
                    help="install/upgrade: restart omlx-dev after a rebuild "
                         "(no restart if nothing rebuilt); use/rollback: "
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
        return cmd_dev_setup(args)

    if args.action in ("install", "upgrade"):
        # 'upgrade' stays accepted as a legacy alias — no note, the single
        # install path installs the first build too
        return cmd_dev_install(args)

    if args.action == "reconfigure":
        return cmd_dev_reconfigure(args)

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
            _print_patch_status(out)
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
                mark = (_paint(sys.stdout, "  <- running build", "1;32")
                        if active else "")
                if m.get("source") == "stash":
                    mark += "  (old stash copy)"
                print(f"  {str(m.get('name')):<{namew}}  {when:<16}  "
                      f"{size / 2**30:>6.1f} GiB{mark}")
            print(_paint(sys.stdout, "switch to a build: omlx-uplift dev use "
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
        if not r["pth"]:
            print("WARNING: Uplift is not connected to this build - connect "
                  "it with: omlx-uplift install --formula omlx-dev",
                  file=sys.stderr)
        print("automatic rebuilds are now off (you chose a specific build)")
        _warn_link_sync(r)
        if args.restart:
            return _dev_restart()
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
            from . import devsrc

            dcfg = devsrc.load_config()
            if dcfg and dcfg.pop("base_pin", None) is not None:
                devsrc.save_config(dcfg)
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
        if not r["pth"]:
            print("WARNING: Uplift is not connected to this build - connect "
                  "it with: omlx-uplift install --formula omlx-dev",
                  file=sys.stderr)
        print("automatic rebuilds: " + ("off" if off else
                                         "unchanged (no dev.json found)"))
        _warn_link_sync(r)
        if args.restart:
            return _dev_restart()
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

        rc = cmd_dev_install(types.SimpleNamespace(
            with_custom_kernel=False, with_grammar=False, dry_run=False))
        if rc == 0:
            rc = _dev_restart()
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
    state = _service_state("omlx")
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
    if _service_state("omlx-dev") in ("started", "running") and changed:
        subprocess.run(["brew", "services", "restart", "omlx-dev"])
        print(f"restarted omlx-dev (port {rt['port']}, data dir "
              f"{rt['base_path']})")
    elif changed and not quiet:
        print("NOTE: on the next 'brew services start/restart omlx-dev', "
              f"omlx-dev will use port {rt['port']} and data dir "
              f"{rt['base_path']}.")
    if not quiet:
        _coexistence_warnings()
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
    print()
    print(_paint(sys.stdout, "PATCH FAILED", "1;31")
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
        print(_paint(sys.stdout, "OMLX-DEV BUILD", "1;36")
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
        with_python312=bool(getattr(args, 'with_python312', False)),
        dry_run=bool(getattr(args, 'dry_run', False)),
        conditional=conditional,
        skip_guard=bool(getattr(args, "force", False)),
        warn=_coexistence_warnings, on_line=_on_line,
        on_patch_failure=resolver)
    # fallback: materialize succeeded but no trigger line came
    if (not state["header"] and res.materialize
            and res.materialize.get("ok")):
        _header(res)
    if res.ok and res.stage in ('ok', 'up-to-date'):
        if res.stage == 'ok':
            _dev_next_steps(res.cfg or {}, fresh=False)
            if getattr(args, "restart", False):
                return _dev_restart()
        elif getattr(args, "restart", False):
            # (user 2026-10-20) no rebuild -> nothing new to load -> the
            # running server is already right; do NOT bounce it.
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
        line = f"  {_paint(out, f'{word:11}', code)} {pid:<{width}}"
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
    import json as _json

    ap = _Parser(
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
    ap = _Parser(prog="omlx-uplift skin")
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
