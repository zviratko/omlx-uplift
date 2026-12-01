#!/usr/bin/env python3
"""ENV-5: env-catalog drift gate (user 2026-11-28, standing rule SYNC-1 S2e).

Every name in omlx_uplift/env_tunables.py CATALOG must have a read site in
the upstream omlx tree, or be flagged `managed` (vanilla owns it / it aliases
a setting). Upstream 09d7e2d9 (#4396, 2026-10-09) deleted ~100 debug-switch
knobs and the tip-to-tip env diff never showed it, because the first logged
SYNC-1 run started after the drop. A catalog row whose knob is gone offers
the user a control that does nothing.

Resolution for a hit (ENV-5 fix 1): REMOVE the row (CATALOG + MANUAL + TYPES
+ TRUTHY_WORD), do not flag it dead. If the removal empties a whole group,
delete its uplift.envcat.group.* key from every locale file in the same
commit.

This gate FAILS (exit 2) when the classic checkout is missing - a skipping
drift guard is worse than none. Run it on every SYNC-1 run next to the
globalspec gate:

    OMLX_SRC=$HOME/git/omlx-upstream python3 scripts/env-catalog-drift.py
"""
import ast
import os
import re
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CAT = os.path.join(REPO, "omlx_uplift", "env_tunables.py")


def catalog_rows():
    """name -> set of flags, parsed from the CATALOG dict literal."""
    tree = ast.parse(open(CAT).read())
    for node in tree.body:
        target = (node.targets[0] if isinstance(node, ast.Assign)
                  else getattr(node, "target", None))
        if (isinstance(node, (ast.Assign, ast.AnnAssign))
                and isinstance(target, ast.Name) and target.id == "CATALOG"
                and isinstance(node.value, ast.Dict)):
            out = {}
            for k, v in zip(node.value.keys, node.value.values):
                flags = set()
                if isinstance(v, ast.Dict):
                    for kk, vv in zip(v.keys, v.values):
                        if (getattr(kk, "value", None) in ("managed", "dead", "secret")
                                and isinstance(vv, ast.Constant) and vv.value is True):
                            flags.add(kk.value)
                out[k.value] = flags
            return out
    raise SystemExit(f"env-catalog-drift: no CATALOG dict found in {CAT}")


def main():
    src = os.environ.get("OMLX_SRC") or os.path.expanduser("~/git/omlx-upstream")
    if not os.path.isdir(os.path.join(src, "omlx")):
        print(f"env-catalog-drift: FAIL - no omlx tree at OMLX_SRC={src!r} "
              "(clone or fetch the truth mirror; a skipping guard is worse "
              "than none)")
        return 2
    rows = catalog_rows()
    check = sorted(n for n, f in rows.items() if "managed" not in f)
    if not rows:
        print("env-catalog-drift: FAIL - CATALOG parsed empty")
        return 2
    # one git grep pass over the whole tree (all suffixes), word-matched
    args = ["git", "-C", src, "grep", "-h", "-o", "-w"]
    for n in check:
        args += ["-e", n]
    args += ["HEAD", "--", "omlx/"]
    r = subprocess.run(args, capture_output=True, text=True)
    if r.returncode not in (0, 1):  # 1 = no hits at all -> anti-vacuity below
        print(f"env-catalog-drift: FAIL - git grep errored: {r.stderr.strip()}")
        return 2
    hits = set(re.findall(r"[A-Z][A-Z0-9_]+", r.stdout))
    # anti-vacuity: the scan must see the tree, not silently match nothing
    files = subprocess.run(["git", "-C", src, "ls-files", "omlx/"],
                           capture_output=True, text=True).stdout.splitlines()
    if len(files) < 200:
        print(f"env-catalog-drift: FAIL - only {len(files)} files under "
              f"{src}/omlx - the mirror looks broken, refusing a vacuous pass")
        return 2
    if not hits:
        print("env-catalog-drift: FAIL - zero name hits over the whole tree: "
              "the scan is broken, not the catalog")
        return 2
    missing = [n for n in check if n not in hits]
    print(f"env-catalog-drift: {len(rows)} catalog rows, {len(check)} checked "
          f"({len(rows) - len(check)} managed exempt), "
          f"{len(hits)} names seen in {len(files)} files at {src}")
    if missing:
        print(f"env-catalog-drift: {len(missing)} row(s) have NO read site "
              "upstream - remove them (ENV-5 fix 1):")
        for n in missing:
            print(f"  {n}")
        return 1
    print("clean - every documented knob has a read site upstream")
    return 0


if __name__ == "__main__":
    sys.exit(main())
