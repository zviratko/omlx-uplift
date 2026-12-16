"""DEV-3 tests: OmlxDev formula contract + dev install wiring.

The formula file itself is pure Ruby — these tests pin the CONTRACT
uplift depends on (formula name, head URL source, service isolation,
option names, binary rename) by reading the formula text, plus Python-
side helpers: receipt option inheritance and the dev-keg .pth mount
(exercised against a fake keg with a real interpreter).

No Homebrew, no network.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

from omlx_uplift import cli, devsrc, devsrc_carry

# the guard tests replace _installed_uplift_rev; keep the real one to test it
REAL_INSTALLED_UPLIFT_REV = devsrc_carry._installed_uplift_rev

FORMULA_CANDIDATES = [
    # the repo clone's copy FIRST — it is the source of truth that ships
    # into the tap; a stale legacy clone must never satisfy the contract
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                 "Formula", "omlx-dev.rb"),
    os.path.expanduser("~/git/homebrew-uplift/Formula/omlx-dev.rb"),
    "/opt/homebrew/Library/Taps/zviratko/homebrew-uplift/Formula/omlx-dev.rb",
]


def _formula_text() -> str:
    for p in FORMULA_CANDIDATES:
        if os.path.isfile(p):
            with open(p) as fh:
                return fh.read()
    raise unittest.SkipTest("omlx-dev.rb formula not found")


class FormulaContract(unittest.TestCase):
    def setUp(self):
        self.src = _formula_text()

    def test_extends_omlx_inherits_methods(self):
        self.assertRegex(self.src, r"class\s+OmlxDev\s*<\s*Omlx\b")

    def test_versioned_stable_source_spec(self):
        # KEG-VERSIONED (2026-10-20): a per-build FAKE version + a git
        # stable url — a plain `brew install` builds the stamped commit
        # into its own Cellar dir beside the live keg (verified against
        # brew: newer formula version + existing keg = side-by-side
        # install + relink). The `head` line stays as the manual
        # `install --HEAD` escape hatch.
        body = "\n".join(l for l in self.src.splitlines()
                         if not l.strip().startswith("#"))
        self.assertRegex(self.src, r"def self\.build_version\(cfg\)")
        self.assertRegex(body, r"version\s+OmlxDevConstants\.build_version")
        self.assertIn("url _dev_url", body)
        self.assertIn("using: :git", self.src)
        self.assertRegex(body, r'head\s+"file://')
        self.assertIn("uplift-dev", self.src)

    def test_head_url_is_local_devsrc(self):
        self.assertRegex(self.src, r'head\s+"file://')
        # resolved through devsrc config, not a hard-coded clone path
        self.assertIn("OmlxDevConstants.src_path", self.src)

    def test_option_names_match_upstream(self):
        # brew DSL: option "with-x" -> CLI flag --with-x
        for opt in ("with-custom-kernel", "with-grammar"):
            self.assertIn(f'option "{opt}"', self.src)

    def test_binary_rename_avoids_link_collision(self):
        self.assertIn('File.rename(bin/"omlx", bin/"omlx-dev")', self.src)

    def test_service_is_isolated(self):
        # LOST-INTERPRETER GUARD (user report 2026-12-03): the service execs
        # the renamed binary through a /bin/sh wrapper that checks the
        # shebang interpreter FIRST, so a lost brew python is reported INTO
        # omlx-dev.log instead of only into macOS `log show`.
        self.assertIn('bin_path = opt_bin/"omlx-dev"', self.src)
        self.assertIn('exec "$BIN" serve', self.src)
        self.assertIn('"/bin/sh"', self.src)
        self.assertIn('[ ! -x "$IF" ]', self.src)
        self.assertIn("OMLX_PORT", self.src)
        self.assertIn("8001", self.src)
        self.assertIn(".omlx-dev", self.src)
        # own log path — var/ is shared with vanilla omlx
        self.assertIn("omlx-dev.log", self.src)

    def test_service_runs_as_interactive_process(self):
        # parity with upstream #5936 (tests/test_homebrew_formula.py
        # TestFormulaService): launchd must not throttle the board
        start = self.src.index("  service do")
        block = self.src[start:self.src.index("\n  end", start)]
        self.assertIn("process_type :interactive", block)

    def test_service_uses_renamed_binary(self):
        m = re.search(r'bin_path = opt_bin/"([^"]+)"', self.src)
        self.assertTrue(m, "service run command not found")
        self.assertEqual(m.group(1), "omlx-dev")

    def test_post_install_is_parity(self):
        # the tap's mount command must be mentioned in post_install so the
        # dev keg gets the .pth exactly like omlx-uplift install does
        self.assertIn("omlx-uplift", self.src)

    def test_ruby_syntax_valid(self):
        ruby = shutil.which("ruby")
        if not ruby:
            self.skipTest("no ruby")
        p = subprocess.run([ruby, "-c", FORMULA_CANDIDATES[0]],
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)


class ReceiptInheritance(unittest.TestCase):
    def _receipt(self, formula, used):
        prefix = self.prefix
        keg = os.path.join(prefix, "Cellar", formula, "1.0")
        os.makedirs(keg, exist_ok=True)
        with open(os.path.join(keg, "INSTALL_RECEIPT.json"), "w") as fh:
            json.dump({"used_options": used}, fh)

    def setUp(self):
        self.prefix = tempfile.mkdtemp(prefix="uplift-dev3-prefix-")
        self.addCleanup(shutil.rmtree, self.prefix, ignore_errors=True)
        self._env = os.environ.get("HOMEBREW_PREFIX")
        os.environ["HOMEBREW_PREFIX"] = self.prefix

    def tearDown(self):
        if self._env is None:
            os.environ.pop("HOMEBREW_PREFIX", None)
        else:
            os.environ["HOMEBREW_PREFIX"] = self._env

    def test_empty_when_not_installed(self):
        self.assertEqual(cli._receipt_used_options("nope"), set())

    def test_reads_used_options(self):
        self._receipt("omlx", ["--with-custom-kernel", "--HEAD"])
        self.assertEqual(cli._receipt_used_options("omlx"),
                         {"--with-custom-kernel", "--HEAD"})

    def test_dev_receipt_preferred_by_caller(self):
        # cmd_dev_upgrade order: dev receipt first, vanilla only as fallback
        self._receipt("omlx", ["--with-custom-kernel"])
        self.assertEqual(cli._receipt_used_options("omlx-dev"), set())
        self.assertEqual(cli._receipt_used_options("omlx-dev")
                         or cli._receipt_used_options("omlx"),
                         {"--with-custom-kernel"})
        self._receipt("omlx-dev", ["--with-grammar"])
        self.assertEqual(cli._receipt_used_options("omlx-dev")
                         or cli._receipt_used_options("omlx"),
                         {"--with-grammar"})


class BrewBuildCmd(unittest.TestCase):
    """KEG-VERSIONED (2026-10-20): every build carries its own fake
    version, so a rebuild is ALWAYS a plain `brew install` of a new
    version — never `reinstall` (which unlinks and moves the LIVE keg to
    a backup BEFORE the multi-minute build: downtime window, no rollback
    if the build dies) and never `--HEAD` (would name the keg HEAD-*
    again). History: brew 7.0.6 --HEAD asymmetry, both errors 2026-09-24,
    superseded by the versioned scheme."""

    def setUp(self):
        self.prefix = tempfile.mkdtemp(prefix="uplift-dev3-cmd-")
        self.addCleanup(shutil.rmtree, self.prefix, ignore_errors=True)
        self._env = os.environ.get("HOMEBREW_PREFIX")
        os.environ["HOMEBREW_PREFIX"] = self.prefix

    def tearDown(self):
        if self._env is None:
            os.environ.pop("HOMEBREW_PREFIX", None)
        else:
            os.environ["HOMEBREW_PREFIX"] = self._env

    def test_first_build_is_plain_install(self):
        cmd = cli._brew_build_cmd({"--with-grammar"})
        self.assertEqual(cmd, ["brew", "install", "--skip-link",
                               "--with-grammar", "omlx-dev"])

    def test_rebuild_never_reinstalls(self):
        os.makedirs(os.path.join(self.prefix, "Cellar", "omlx-dev",
                                 "20261019.075500.060846c"))
        cmd = cli._brew_build_cmd(set())
        self.assertEqual(cmd, ["brew", "install", "--skip-link",
                               "omlx-dev"])
        self.assertNotIn("reinstall", cmd)
        self.assertNotIn("--HEAD", cmd)


class VersionedFormulaGuard(unittest.TestCase):
    """Pre-build tap guard (_ensure_tap_formula): a tap checkout older than
    the versioned-keg scheme, or older than the installed uplift HEAD
    commit, gets one `brew update`; a tap still behind after it aborts the
    build with a clear message. A current tap costs no brew call."""

    def setUp(self):
        self.prefix = tempfile.mkdtemp(prefix="uplift-dev3-guard-")
        self.addCleanup(shutil.rmtree, self.prefix, ignore_errors=True)
        self._env = os.environ.get("HOMEBREW_PREFIX")
        os.environ["HOMEBREW_PREFIX"] = self.prefix
        self.tap = os.path.join(
            self.prefix, "Library", "Taps", "zviratko", "homebrew-uplift")
        self.formula = os.path.join(self.tap, "Formula", "omlx-dev.rb")
        os.makedirs(os.path.dirname(self.formula), exist_ok=True)
        self.updates = []
        self.on_update = None

        def fake_update():
            self.updates.append(1)
            if self.on_update:
                self.on_update()
            return 0, "Already up-to-date."
        for name, fn in (("_brew_update", fake_update),
                         ("_installed_uplift_rev", lambda: self.rev)):
            saved = getattr(devsrc_carry, name)
            setattr(devsrc_carry, name, fn)
            self.addCleanup(setattr, devsrc_carry, name, saved)
        self.rev = None

    def tearDown(self):
        if self._env is None:
            os.environ.pop("HOMEBREW_PREFIX", None)
        else:
            os.environ["HOMEBREW_PREFIX"] = self._env

    def git(self, *args):
        return subprocess.run(["git", "-C", self.tap, *args], check=True,
                              capture_output=True, text=True).stdout.strip()

    def write(self, text):
        with open(self.formula, "w") as fh:
            fh.write(text)

    def tap_repo(self):
        """Tap with the versioned formula committed on main and a newer
        uplift commit on a side branch; returns that newer commit."""
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "t@example.com")
        self.git("config", "user.name", "t")
        self.write("def self.build_version(cfg)\nend\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "tap")
        self.git("checkout", "-qb", "future")
        self.write("def self.build_version(cfg)\nend\n# newer\n")
        self.git("commit", "-qam", "uplift moved on")
        newer = self.git("rev-parse", "--short=7", "HEAD")
        self.git("checkout", "-q", "main")
        return newer

    def test_old_formula_is_reported(self):
        self.write('class OmlxDev < Omlx\n  head "file://x", '
                   'branch: "uplift-dev", using: :git\nend\n')
        msg = devsrc._ensure_tap_formula()
        self.assertIn("predates versioned kegs", msg)
        self.assertEqual(self.updates, [1], "one brew update was tried")

    def test_versioned_formula_passes(self):
        self.write("def self.build_version(cfg)\nend\n")
        self.assertIsNone(devsrc._ensure_tap_formula())
        self.assertEqual(self.updates, [], "a current tap costs no brew call")

    def test_tap_containing_the_installed_commit_passes(self):
        self.tap_repo()
        self.rev = self.git("rev-parse", "--short=7", "HEAD")
        self.assertIsNone(devsrc._ensure_tap_formula())
        self.assertEqual(self.updates, [])

    def test_tap_behind_the_installed_commit_is_updated(self):
        self.rev = self.tap_repo()
        self.on_update = lambda: self.git("merge", "-q", "--ff-only",
                                          "future")
        said = []
        self.assertIsNone(devsrc._ensure_tap_formula(emit=said.append))
        self.assertEqual(self.updates, [1])
        self.assertEqual(said, [
            "the tap's omlx-dev formula is older than the installed uplift "
            "(%s) - running brew update" % self.rev])

    def test_tap_still_behind_after_update_refuses_the_build(self):
        self.rev = self.tap_repo()
        msg = devsrc._ensure_tap_formula()
        self.assertIn("is older than the installed uplift (%s), also after "
                      "brew update (exit 0: Already up-to-date.)" % self.rev,
                      msg)
        self.assertIn("refusing a build that would mix two uplift versions",
                      msg)

    def test_unknown_commit_counts_as_behind(self):
        self.tap_repo()
        self.rev = "deadbee"
        self.assertIsNotNone(devsrc._ensure_tap_formula())

    def test_tap_that_is_no_git_checkout_is_not_judged(self):
        self.write("def self.build_version(cfg)\nend\n")
        self.rev = "deadbee"
        self.assertIsNone(devsrc._ensure_tap_formula())
        self.assertEqual(self.updates, [])

    def test_missing_tap_fails_without_brew_update(self):
        shutil.rmtree(self.tap)
        msg = devsrc._ensure_tap_formula()
        self.assertIn("brew tap zviratko/uplift", msg)
        self.assertEqual(self.updates, [])

    def test_installed_rev_reads_only_head_kegs(self):
        saved = devsrc_carry.__file__
        self.addCleanup(setattr, devsrc_carry, "__file__", saved)
        cases = {
            "/opt/homebrew/Cellar/omlx-uplift/HEAD-907683d/libexec/x.py":
                "907683d",
            "/opt/homebrew/Cellar/omlx-uplift/HEAD-907683d_1/libexec/x.py":
                "907683d",
            "/opt/homebrew/Cellar/omlx-uplift/4.0/libexec/x.py": None,
            "/tmp/clone/omlx_uplift/devsrc_carry.py": None,
        }
        for path, want in cases.items():
            devsrc_carry.__file__ = path
            self.assertEqual(REAL_INSTALLED_UPLIFT_REV(), want, path)


class MountIntoDevKeg(unittest.TestCase):
    """The .pth contract for the dev keg: one file, bootstrap line first,
    import autopatch last — identical body to `omlx-uplift install`.
    Fake keg wraps a throwaway venv so nothing touches the real system."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="uplift-dev3-keg-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        # fake keg: <prefix>/libexec/bin/python -> throwaway venv python
        venv = os.path.join(self.tmp, "venv")
        subprocess.run([sys.executable, "-m", "venv", "--copies", venv],
                       check=True, capture_output=True)
        bindir = os.path.join(self.tmp, "libexec", "bin")
        os.makedirs(bindir)
        os.symlink(os.path.join(venv, "bin", "python"),
                   os.path.join(bindir, "python"))
        # brew --prefix omlx-dev must resolve to our fake keg
        fake_brew = os.path.join(self.tmp, "brew")
        with open(fake_brew, "w") as fh:
            fh.write(f"#!/bin/sh\necho {self.tmp}\n")
        os.chmod(fake_brew, 0o755)
        self._orig_which = shutil.which

        def which(name):
            if name == "brew":
                return fake_brew
            return self._orig_which(name)

        shutil.which = which
        self.addCleanup(setattr, shutil, "which", self._orig_which)
        out = subprocess.run(
            [os.path.join(bindir, "python"), "-c",
             "import site;print(site.getsitepackages()[0])"],
            capture_output=True, text=True).stdout.strip()
        self.site_pkgs = out

    def test_mount_writes_single_pth(self):
        ok = cli._mount_into_dev_keg()
        self.assertTrue(ok)
        target = os.path.join(self.site_pkgs, cli.PTH_NAME)
        self.assertTrue(os.path.isfile(target), f"missing {target}")
        with open(target) as fh:
            body = fh.read()
        self.assertIn("import omlx_uplift.autopatch", body)
        # path/bootstrap line before the import line
        lines = [l for l in body.splitlines() if l.strip()]
        self.assertTrue(lines[0].startswith("/"),
                        f"first line not a path: {lines[:2]}")
        self.assertEqual(lines[-1], "import omlx_uplift.autopatch")

    def test_mount_is_idempotent(self):
        self.assertTrue(cli._mount_into_dev_keg())
        first = open(os.path.join(self.site_pkgs, cli.PTH_NAME)).read()
        self.assertTrue(cli._mount_into_dev_keg())
        second = open(os.path.join(self.site_pkgs, cli.PTH_NAME)).read()
        self.assertEqual(first, second)

    def test_missing_keg_is_not_fatal(self):
        os.remove(os.path.join(self.tmp, "libexec", "bin", "python"))
        self.assertFalse(cli._mount_into_dev_keg())


class UpgradeDryRun(unittest.TestCase):
    """dev install must refuse cleanly without a dev.json (exit 2) and the
    materialize path must precede any brew call (dry-run prints command)."""

    def test_missing_config_exit_2(self):
        base = tempfile.mkdtemp(prefix="uplift-dev3-nocfg-")
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        orig = devsrc.dev_json_path

        def fake_path(b=None):
            return os.path.join(base, "dev.json")

        devsrc.dev_json_path = fake_path
        self.addCleanup(setattr, devsrc, "dev_json_path", orig)

        class A:
            action = "install"
            with_custom_kernel = False
            with_grammar = False
            dry_run = True

        self.assertEqual(cli.cmd_dev_install(A()), 2)


if __name__ == "__main__":
    unittest.main()
