"""BUG-11 - the dev-build failure path checks the real state.

brew's fix_dynamic_linkage RESCUES the HeaderPadError (ofail, no raise), so
finish() completes and optlink runs even when brew exits non-zero: opt/ can
MOVE to the new keg although the build 'failed'. The fixed 'never touched'
message lied in that case (a user machine, 2026-12-16): the .pth remount never ran and
the board came up without Uplift.

These tests run _failed_build_state against a FAKE HOMEBREW_PREFIX so
nothing on the real box is touched. The fake layout mirrors test_u19:
Cellar/omlx-dev/<build>/ with a bin/omlx-dev shebang pointing INSIDE that
cellar path, plus an opt/omlx-dev symlink.
"""
import json
import os
import shutil
import tempfile
import unittest
from types import SimpleNamespace

from omlx_uplift import devsrc_build, kegstash

OLD = "20260101.000000.aaaaaaa"
NEW = "20260102.000000.bbbbbbb"


def _make_keg(prefix, name):
    cellar = os.path.join(prefix, "Cellar", "omlx-dev", name)
    os.makedirs(os.path.join(cellar, "bin"), exist_ok=True)
    launcher = os.path.join(cellar, "bin", "omlx-dev")
    with open(launcher, "w", encoding="utf-8") as fh:
        fh.write(f"#!{cellar}/libexec/bin/python3.12\nprint('serving')\n")
    os.chmod(launcher, 0o755)
    return cellar


def _runner(rows):
    """A post_build_probes runner: the last stdout line is the JSON rows."""
    def run(cmd, **kw):
        return SimpleNamespace(stdout=json.dumps(rows) + "\n", returncode=0)
    return run


class FailedBuildStateTestCase(unittest.TestCase):
    def setUp(self):
        self.prefix = tempfile.mkdtemp(prefix="uplift-bug11-prefix-")
        self._old = os.environ.get("HOMEBREW_PREFIX")
        os.environ["HOMEBREW_PREFIX"] = self.prefix
        self.addCleanup(shutil.rmtree, self.prefix, ignore_errors=True)
        if self._old is None:
            self.addCleanup(os.environ.pop, "HOMEBREW_PREFIX", None)
        else:
            self.addCleanup(os.environ.__setitem__, "HOMEBREW_PREFIX",
                            self._old)

    def _link_opt(self, name):
        link = kegstash.opt_link()
        os.makedirs(os.path.dirname(link), exist_ok=True)
        if os.path.islink(link):
            os.unlink(link)
        os.symlink(os.path.join("..", "Cellar", "omlx-dev", name), link)

    def _res(self, log_text=""):
        log = os.path.join(self.prefix, "build.log")
        with open(log, "w", encoding="utf-8") as fh:
            fh.write(log_text)
        return SimpleNamespace(log_path=log)

    def _active(self):
        return os.path.basename(os.path.realpath(kegstash.opt_link()))


class TestNeverTouched(FailedBuildStateTestCase):
    def test_opt_unchanged_reports_untouched(self):
        # (a) rc=1 and opt/ unchanged -> the old message is true.
        _make_keg(self.prefix, OLD)
        self._link_opt(OLD)
        res = self._res()
        ok, note = devsrc_build._failed_build_state(
            res, NEW, OLD, probes_runner=_runner([]))
        self.assertTrue(ok)
        self.assertIn("never touched", note)
        self.assertEqual(self._active(), OLD)


class TestOptMoved(FailedBuildStateTestCase):
    def test_probes_pass_activates_and_warns(self):
        # (b) rc=1, opt/ on the new keg, probes pass -> activate runs and
        # the note WARNs, naming the file brew could not relink. res.ok
        # stays False at the call site (brew DID exit non-zero); the
        # recovery lives in the note.
        _make_keg(self.prefix, OLD)
        _make_keg(self.prefix, NEW)
        self._link_opt(NEW)  # opt/ MOVED although the build failed
        log = ("Error: Failed changing dylib ID of "
               "/x/site-packages/llguidance/_lib.abi3.so\n")
        res = self._res(log)
        ok, note = devsrc_build._failed_build_state(
            res, NEW, OLD, probes_runner=_runner([]))
        self.assertTrue(ok)
        self.assertIn("linkage fixup failed", note)
        self.assertIn("_lib.abi3.so", note)  # names the file
        self.assertEqual(self._active(), NEW)  # activation finished

    def test_probes_fail_restores_old_keg(self):
        # (c) rc=1, opt/ on the new keg, probes fail, old keg present ->
        # opt/ restored to the old keg.
        _make_keg(self.prefix, OLD)
        _make_keg(self.prefix, NEW)
        self._link_opt(NEW)
        res = self._res()
        ok, note = devsrc_build._failed_build_state(
            res, NEW, OLD, probes_runner=_runner([["import", "boom"]]))
        self.assertFalse(ok)
        self.assertIn("restored", note)
        self.assertEqual(self._active(), OLD)

    def test_probes_fail_no_old_keg_loud_error(self):
        _make_keg(self.prefix, NEW)
        self._link_opt(NEW)
        res = self._res()
        ok, note = devsrc_build._failed_build_state(
            res, NEW, None, probes_runner=_runner([["import", "boom"]]))
        self.assertFalse(ok)
        self.assertIn("no working keg", note)


class TestLinkageFile(FailedBuildStateTestCase):
    def test_names_the_last_failed_file(self):
        log = ("Error: Failed changing dylib ID of /a/one.so\n"
               "Error: Failed changing dylib ID of /b/two.so\n")
        res = self._res(log)
        self.assertEqual(devsrc_build._linkage_failure_file(res.log_path),
                         "two.so")

    def test_missing_log_returns_none(self):
        self.assertIsNone(
            devsrc_build._linkage_failure_file("/no/such.log"))


if __name__ == "__main__":
    unittest.main()