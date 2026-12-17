"""PATCH-UI-3 (user 2026-12-17): the conflict pre-check at the click.

Two enabled patches that change the same lines used to look fine on the
dashboard and collide only at the next restart/Build. The pre-check names
the partner and the file before anything is written; the route answers a
200 {ok: False, conflicts} question and writes nothing unless the user
allows it."""
import asyncio
import difflib
import hashlib
import json
import os
import tempfile
import unittest
from unittest import mock

from omlx_uplift import patch_conflicts, patches, patchsource

BASE = "import os\nMODE = \"builtin\"\nTAIL = 1\n\n\n\n\nOTHER = 0\n"


def _diff(old, new, path="omlx/say.py"):
    body = "".join(difflib.unified_diff(old.splitlines(keepends=True),
                                        new.splitlines(keepends=True),
                                        fromfile=f"a/{path}", tofile=f"b/{path}", n=3))
    return f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n{body}".encode()


def mode(m):
    return _diff(BASE, BASE.replace('MODE = "builtin"', f'MODE = "{m}"'))


def other(v):
    return _diff(BASE, BASE.replace("OTHER = 0", f"OTHER = {v}"))


def make_keg(tmp):
    root = os.path.join(tmp, "site-packages")
    os.makedirs(os.path.join(root, "omlx"))
    with open(os.path.join(root, "omlx", "_version.py"), "w") as fh:
        fh.write('VERSION = "1.0.0"\n')
    with open(os.path.join(root, "omlx", "say.py"), "w") as fh:
        fh.write(BASE)
    return root


def entry(pid, data, enabled=True, order=100, scope="omlx"):
    e = {"id": pid, "enabled": enabled, "order": order, "desired_version": 1,
         "state": "pending" if enabled else "disabled",
         "source": {"kind": "upload", "data": "x"},
         "versions": [{"v": 1, "content_sha256": hashlib.sha256(data).hexdigest(),
                       "patch_file": f"patches/{pid}.v1.diff"}]}
    if scope != "omlx":
        e["scope"] = scope
    return e


def build_store(tmp, items):
    store = patches.PatchStore(os.path.join(tmp, "uplift"))
    os.makedirs(store.patches_dir, exist_ok=True)
    entries = []
    for pid, data, kw in items:
        with open(store.patch_file(pid, 1), "wb") as fh:
            fh.write(data)
        entries.append(entry(pid, data, **kw))
    store.save({"version": 2, "config": {}, "patches": entries})
    return store


class PreCheck(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = make_keg(self._tmp.name)

    def test_same_lines_collide_and_name_the_partner(self):
        store = build_store(self._tmp.name, [
            ("aaa-on", mode("A"), {}),
            ("zzz-new", mode("B"), {"enabled": False})])
        cs = patch_conflicts.find_conflicts(store, "zzz-new", {"runtime"}, self.root)
        self.assertEqual(len(cs), 1)
        self.assertEqual(cs[0]["with"], "aaa-on")
        self.assertEqual(cs[0]["path"], "omlx/say.py")
        self.assertEqual(cs[0]["first"], "aaa-on")
        msg = patch_conflicts.describe("zzz-new", cs)
        self.assertIn("'aaa-on'", msg)
        self.assertIn("say.py", msg)
        self.assertIn("'zzz-new' would fail to apply", msg)

    def test_same_file_other_lines_is_fine(self):
        store = build_store(self._tmp.name, [
            ("aaa-on", mode("A"), {}),
            ("zzz-new", other(7), {"enabled": False})])
        self.assertEqual(
            patch_conflicts.find_conflicts(store, "zzz-new", {"runtime"}, self.root), [])

    def test_disabled_peer_and_other_surface_do_not_count(self):
        store = build_store(self._tmp.name, [
            ("aaa-off", mode("A"), {"enabled": False}),
            ("bbb-dev", mode("C"), {"scope": "dev"}),
            ("zzz-new", mode("B"), {"enabled": False})])
        self.assertEqual(
            patch_conflicts.find_conflicts(store, "zzz-new", {"runtime"}, self.root), [])

    def test_build_surface_uses_the_given_clean_root(self):
        store = build_store(self._tmp.name, [
            ("bbb-dev", mode("C"), {"scope": "dev"}),
            ("zzz-new", mode("B"), {"enabled": False, "scope": "dev"})])
        cs = patch_conflicts.find_conflicts(
            store, "zzz-new", {"build"}, self.root,
            build_root_cm=lambda: patch_conflicts.fixed_root(self.root))
        self.assertEqual([(c["with"], c["surface"]) for c in cs], [("bbb-dev", "build")])

    def test_newly_used_surfaces(self):
        on = {"enabled": True}
        self.assertEqual(patch_conflicts.newly_used_surfaces(on, True, False), set())
        self.assertEqual(patch_conflicts.newly_used_surfaces(on, True, True), {"build"})
        self.assertEqual(patch_conflicts.newly_used_surfaces({"enabled": False}, True, True),
                         {"runtime", "build"})

    def test_never_raises(self):
        self.assertEqual(patch_conflicts.find_conflicts(object(), "x", {"runtime"}, ""), [])


class Routes(unittest.TestCase):
    """The route asks before it writes, and writes when the user allows."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = make_keg(self._tmp.name)
        self.store = build_store(self._tmp.name, [
            ("aaa-on", mode("A"), {}),
            ("zzz-new", mode("B"), {"enabled": False})])

    def _enabled(self, pid):
        return self.store.find(self.store.load(), pid).get("enabled")

    def test_targets_hold_then_allow(self):
        from omlx_uplift.routers import patches as pmod
        with mock.patch.object(pmod, "patch_store", return_value=self.store), \
             mock.patch.object(pmod, "_patch_tree_root", return_value=self.root):
            req = pmod.PatchTargetsRequest(id="zzz-new", runtime=True, dev=False)
            out = asyncio.run(pmod.patches_targets(req, is_admin=True))
            self.assertFalse(out["ok"])
            self.assertEqual(out["conflicts"][0]["with"], "aaa-on")
            self.assertFalse(self._enabled("zzz-new"), "nothing written on a hold")
            req = pmod.PatchTargetsRequest(id="zzz-new", runtime=True, dev=False,
                                           allow_conflict=True)
            with mock.patch.object(patchsource, "fetch_and_gate",
                                   return_value={"ok": True}):
                out = asyncio.run(pmod.patches_targets(req, is_admin=True))
            self.assertTrue(out["ok"])
            self.assertTrue(self._enabled("zzz-new"))

    def test_enable_hold_and_tree_missing_skips(self):
        from fastapi import HTTPException
        from omlx_uplift.routers import patches as pmod
        with mock.patch.object(pmod, "patch_store", return_value=self.store), \
             mock.patch.object(pmod, "_patch_tree_root", return_value=self.root):
            out = asyncio.run(pmod.patches_enable(
                pmod.PatchApproveRequest(id="zzz-new"), is_admin=True))
            self.assertEqual(out["conflicts"][0]["with"], "aaa-on")
            self.assertFalse(self._enabled("zzz-new"))

        def no_tree():
            raise HTTPException(status_code=503, detail="no tree")
        with mock.patch.object(pmod, "patch_store", return_value=self.store), \
             mock.patch.object(pmod, "_patch_tree_root", side_effect=no_tree):
            out = asyncio.run(pmod.patches_enable(
                pmod.PatchApproveRequest(id="zzz-new"), is_admin=True))
            self.assertTrue(out["ok"], "no tree: the advisory check steps aside")


if __name__ == "__main__":
    unittest.main()
