"""Patch preview, status table, kill-switch, target discovery, and `patch` CLI subcommand."""

from __future__ import annotations

import os
import sys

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
    from . import cli as _cli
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
                _cli._log.debug("fast verify failed, full check follows", exc_info=True)
        pf = ver.get("patch_file")
        data = None
        if pf:
            path = os.path.join(store.base_dir, pf)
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
    from . import cli as _cli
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
            print(_cli._paint(stream, "OMLX-UPLIFT PATCHES: DISABLED (kill-switch "
                         "sentinel is on) - oMLX will start unpatched", "33"),
                  file=stream)
            return
        keg = _patches.keg_id(root)
        rows = patch_preview(store, tree_root, keg)
        if not rows:
            return
        ids = ", ".join(r["id"] for r in rows)
        print(f"\n{_cli._paint(stream, 'OMLX-UPLIFT PATCHES TO APPLY: ', '1;36')}"
              f"{ids}", file=stream)
        style = {"success": ("SUCCESS", "32"), "warning": ("WARNING", "33"),
                 "failure": ("FAILURE", "31"), "applied": ("APPLIED", "32"),
                 "reversed": ("REVERSED", "31")}
        for r in rows:
            word, code = style[r["verdict"]]
            print(f"  {_cli._paint(stream, f'{word:8}', code)} {r['id']}"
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
        print(_cli._paint(stream, summary, "31" if n_fail else "1;36"),
              file=stream)
    except Exception as exc:                        # preview must never break install
        print(f"OMLX-UPLIFT PATCHES: preview unavailable ({exc})", file=stream)


def _print_patch_status(out: dict, stream=None) -> None:
    """Human view of `patch status`: ONE line per patch, colour on a TTY.

    Words mirror the dashboard chips (APPLIED / RE-APPLY / HELD / OFF /
    ERROR / REVIEW) - the same fact reads the same everywhere. The old
    JSON dump stays available verbatim via `patch status --json`.
    """
    from . import cli as _cli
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
    print(_cli._paint(stream, "OMLX-UPLIFT PATCHES · " + label, tcode)
          + ("   " + ident if ident else ""), file=stream)
    if out.get("kill_switch_active"):
        print(_cli._paint(stream,
                     "KILL SWITCH ACTIVE - oMLX starts unpatched "
                     "(re-enable with: omlx-uplift patch enable-all)", "1;33"),
              file=stream)
    if out.get("warning"):
        print(_cli._paint(stream, "WARNING: %s" % out["warning"], "33"),
              file=stream)
    if out.get("load_error"):
        print(_cli._paint(stream, "PATCH STORE ERROR: %s" % out["load_error"],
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
        line = ("  " + _cli._paint(stream, "%12s" % word, code) + "  "
                + "%-*s" % (idw, pid) + " "
                + _cli._paint(stream, "[%s]" % scope, "90") + "  " + desc)
        print(line.rstrip(), file=stream)
        if cont:
            print("  " + " " * 13 + _cli._paint(stream,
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
                print("  " + " " * 13 + _cli._paint(stream, _ln, "90"),
                      file=stream)
    print(_cli._paint(stream,
                 "details: omlx-uplift patch status --json", "90"),
          file=stream)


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
    from . import cli as _cli
    import json as _json

    ap = _cli._Parser(prog="omlx-uplift patch")
    ap.add_argument("action", choices=["status", "apply", "check",
                                       "disable-all", "enable-all", "add",
                                       "update", "enable", "disable",
                                       "remove", "approve", "promote",
                                       "rollback", "update-all", "curated",
                                       "adopt", "use-catalog", "order",
                                       "rebase"])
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

    want, rows, missing = _cli._patch_targets(store, args.target)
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

    if args.action == "use-catalog":
        from . import curated
        if not args.id:
            ap.error("use-catalog requires a patch id")
        with patchsource.pristine_build_root() as build_root:
            out = curated.use_catalog(store, args.id, tree_root,
                                      build_root=build_root)
        return _verb_out(args, "use-catalog", out, store)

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
    from . import cli as _cli
    if t != "dev":
        print("omlx package tree not found - make sure omlx is installed for "
              "this Python (run 'brew install omlx' or 'omlx-uplift "
              "install')", file=sys.stderr)
        return
    kegs = _cli._dev_keg_versions()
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
