"""The patch gate rejects a diff that makes a global name undefined.

Live case (2026-12-21): upstream renamed WINDOW_MAX_ROWS to
VERIFY_MAX_ROWS (jundot/omlx#6761). The curated qwen4-wide-verify-ctxcopy
hunk still applied and compiled, so the gate let it through, and every
wide verify window then failed with a NameError in the engine loop.
py_compile does not see undefined names; the gate now checks them in
every Python file that had no unbound global names before the patch (a
file that already has some, such as runtime-injected globals or test
fixtures, gives no trustworthy verdict and is not checked)."""
import os
import tempfile
import unittest

from omlx_uplift import patchgate

BASE = (
    "from .router import VERIFY_MAX_ROWS\n"
    "\n"
    "\n"
    "def window(x):\n"
    "    return x <= VERIFY_MAX_ROWS\n"
)


def _diff(new_line: str) -> bytes:
    return (
        "diff --git a/pkg/mod.py b/pkg/mod.py\n"
        "--- a/pkg/mod.py\n"
        "+++ b/pkg/mod.py\n"
        "@@ -3,3 +3,4 @@\n"
        " \n"
        " def window(x):\n"
        "     return x <= VERIFY_MAX_ROWS\n"
        f"+{new_line}\n"
    ).encode()


class UndefinedGlobals(unittest.TestCase):
    def test_reports_unbound_name(self):
        src = b"def f():\n    return WINDOW_MAX_ROWS + len([])\n"
        self.assertEqual(patchgate._undefined_globals(src), {"WINDOW_MAX_ROWS"})

    def test_bound_imported_builtin_and_dunder_names_are_fine(self):
        src = (b"import os\nfrom a import b as c\nX = 1\n"
               b"def f():\n    global Y\n    Y = 2\n"
               b"    return os, c, X, Y, len, __name__, __file__\n"
               b"class K(dict):\n    def g(self):\n"
               b"        return super().get(1), [X for _ in ()]\n")
        self.assertEqual(patchgate._undefined_globals(src), set())

    def test_unknowable_sources_return_none(self):
        self.assertIsNone(patchgate._undefined_globals(b"from a import *\nb\n"))
        self.assertIsNone(patchgate._undefined_globals(
            b"def __getattr__(n):\n    return n\nZ\n"))
        self.assertIsNone(patchgate._undefined_globals(b"def (\n"))


class CompileGateUndefinedNames(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.makedirs(os.path.join(self.tmp.name, "pkg"))
        with open(os.path.join(self.tmp.name, "pkg", "mod.py"), "w") as fh:
            fh.write(BASE)

    def tearDown(self):
        self.tmp.cleanup()

    def _gate(self, diff: bytes) -> dict:
        return patchgate.validate(diff, self.tmp.name, tree_kind="src")

    def test_stale_name_is_rejected(self):
        res = self._gate(_diff("WIDE = WINDOW_MAX_ROWS"))
        self.assertFalse(res["ok"])
        self.assertEqual(len(res["compile_problems"]), 1)
        self.assertIn("WINDOW_MAX_ROWS", res["compile_problems"][0])
        self.assertIn("pkg/mod.py", res["compile_problems"][0])

    def test_current_name_passes(self):
        res = self._gate(_diff("WIDE = VERIFY_MAX_ROWS"))
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["compile_problems"], [])

    def test_undefined_name_already_in_base_does_not_block(self):
        with open(os.path.join(self.tmp.name, "pkg", "mod.py"), "a") as fh:
            fh.write("OLD = INJECTED_AT_RUNTIME\n")
        res = self._gate(_diff("WIDE = VERIFY_MAX_ROWS"))
        self.assertEqual(res["compile_problems"], [])


if __name__ == "__main__":
    unittest.main()
