"""SOURCE BEHIND (user report 2026-12-22, mistral-open-think): the catalog
shipped a rebased copy of an upstream PR, then pointed the entry at the PR
itself. The PR branch still sat on an older base, so every dev build printed
'source re-gate failed ... context mismatch' although the stored copy built
fine. The check now says the bundled version is newer and the PR needs a
rebase, and keeps 'error' for a stored copy that does not apply either.

Real git fixtures (no network), reused from test_gate_root.
"""

from unittest import mock

from omlx_uplift import cliview, patchsource

from tests import test_gate_root
from tests.test_patch_rebase import RebaseFixture


class SourceBehindTests(RebaseFixture):
    def setUp(self):
        super().setUp()
        for target, value in (("dev_build_root", self.cfg["src_path"]),
                              ("_dev_cfg_for", self.cfg)):
            p = mock.patch.object(patchsource, target, return_value=value)
            p.start()
            self.addCleanup(p.stop)

    _carrier_with_v1_then_upstream_moves = \
        test_gate_root.GateRootTests._carrier_with_v1_then_upstream_moves

    def _stale_source(self, stored, served, **extra):
        store = self._store("own", stored,
                            source={"kind": "github_pr", "repo": "o/r",
                                    "pr": 7}, **extra)
        fake = mock.Mock(return_value={"ok": True, "data": served,
                                       "source_head_sha": None,
                                       "url": "http://x/7.diff"})
        with mock.patch.object(patchsource, "fetch_pr", fake), \
                mock.patch.object(patchsource, "_pr_merged_into_base",
                                  return_value=None):
            return store, patchsource.check_all(store, "")

    def test_bundled_newer_than_pr_is_not_an_error(self):
        v1, v2 = self._carrier_with_v1_then_upstream_moves()
        store, out = self._stale_source(v2, v1, curated="default")
        rep = out["reports"]["own"]
        self.assertEqual(rep.get("check"), "source_behind", rep)
        self.assertIn("bundled version is newer than PR o/r#7",
                      rep["reason"])
        self.assertIn("the PR needs a rebase, try checking later",
                      rep["reason"])
        p = store.find(store.load(), "own")
        self.assertEqual(p["desired_version"], 1)
        self.assertEqual(len(p["versions"]), 1)
        self.assertEqual(p["state"], "applied")

    def test_user_patch_says_stored(self):
        v1, v2 = self._carrier_with_v1_then_upstream_moves()
        _, out = self._stale_source(v2, v1)
        self.assertIn("stored version is newer than PR o/r#7",
                      out["reports"]["own"]["reason"])

    def test_stored_copy_also_stale_stays_error(self):
        """Control: when the stored copy fails too, the box really has a
        problem and the report stays 'error'."""
        v1, _ = self._carrier_with_v1_then_upstream_moves()
        _, out = self._stale_source(v1, v1, curated="default")
        self.assertEqual(out["reports"]["own"].get("check"), "error")

    def test_cli_word_and_exit_code(self):
        payload = {"reports": {"own": {"check": "source_behind",
                                       "reason": "bundled version is newer"}}}
        with mock.patch("sys.stdout") as st:
            st.isatty.return_value = False
            rc = cliview.check_reports("PATCH CHECK", payload)
        text = "".join(c.args[0] for c in st.write.call_args_list)
        self.assertEqual(rc, 0)
        self.assertIn("PR BEHIND", text)