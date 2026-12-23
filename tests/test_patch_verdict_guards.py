"""A refused state transition must never retire a live patch in the report."""
import pytest

from omlx_uplift import patches, patchsource


@pytest.mark.parametrize("scope", ["omlx", "dev"])
def test_drift_obsolete_refusal_keeps_stored_version(tmp_path, monkeypatch, scope):
    store = patches.PatchStore(str(tmp_path))
    manifest = patches.empty_manifest()
    entry = {"id": "local", "scope": scope, "source": {"kind": "github_pr"},
             "enabled": True, "state": "failed" if scope == "omlx" else "applied", "desired_version": 1,
             "versions": [{"v": 1, "content_sha256": "old"}]}
    manifest["patches"].append(entry)
    store.save(manifest)
    monkeypatch.setattr(patchsource, "fetch_and_gate", lambda *a, **kw: {
        "ok": True, "files": [{"status": "already"}], "content_sha256": "new"})
    monkeypatch.setattr(patchsource, "_pr_merged_into_base", lambda *a, **kw: True)
    if scope == "dev":
        monkeypatch.setattr(store, "set_state", lambda *a: False)
    row = patchsource.check_all(store, str(tmp_path), dev_root=str(tmp_path))["reports"]["local"]
    assert row["check"] == "error"
    assert "obsolete" in row["reason"] and entry["state"] in row["reason"]
    assert store.load()["patches"] == [entry]


def test_tap_timeout_is_inconclusive_and_noninteractive(monkeypatch):
    import subprocess
    from omlx_uplift import devsrc_carry

    def run(args, **kw):
        assert kw["timeout"] == 30
        assert kw["env"]["GIT_TERMINAL_PROMPT"] == "0"
        if "merge-base" in args:
            raise subprocess.TimeoutExpired(args, 30)
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(subprocess, "run", run)
    assert not devsrc_carry._tap_lags("tap", "abc")


def test_binary_git_timeout_returns_bytes(monkeypatch):
    import subprocess
    from omlx_uplift import devsrc

    def run(args, **kw):
        assert not kw["text"]
        assert kw["env"]["GIT_ASKPASS"] == "echo"
        raise subprocess.TimeoutExpired(args, 10)

    monkeypatch.setattr(subprocess, "run", run)
    proc = devsrc._git(["diff", "--binary"], text=False, check=False)
    assert proc.returncode == 124 and proc.stdout == b""
    assert b"timed out" in proc.stderr


def test_failed_regate_checkout_cleans_temp_dir(tmp_path, monkeypatch):
    from pathlib import Path
    from omlx_uplift import devsrc

    attempts = []

    def unavailable(cfg, target):
        attempts.append(Path(target))
        raise devsrc.DevsrcError("unavailable")

    monkeypatch.setenv("UPLIFT_HOME", str(tmp_path))
    monkeypatch.setattr(devsrc, "load_config", lambda: {"src_path": str(tmp_path)})
    monkeypatch.setattr(devsrc, "detached_base_worktree", unavailable)
    assert devsrc.recheck_build_patches([{"id": "local"}]) == {}
    assert attempts and not attempts[0].exists()


def test_selection_falls_back_to_latest_only_without_a_desired_version():
    patch = {"versions": [{"v": 4}, {"v": 1}], "pins": {"build": 1}}
    assert patches.desired_or_latest(patch) == 4
    patch["desired_version"] = 2
    assert patches.desired_or_latest(patch) == 2
    assert patches.version_target(patch, "build") == 1


def test_candidate_bases_keep_config_and_carrier_search_orders(monkeypatch, tmp_path):
    from omlx_uplift import devsrc
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("UPLIFT_HOME", str(tmp_path / "store"))
    monkeypatch.setenv("OMLX_BASE_PATH", str(tmp_path / "env"))
    canonical = str(tmp_path / ".omlx" / "uplift")
    assert devsrc.candidate_bases() == [str(tmp_path / "store"), canonical]
    assert devsrc.candidate_bases(carrier=True) == [
        str(tmp_path / "env" / "uplift"), canonical, str(tmp_path / ".omlx-dev" / "uplift")]
