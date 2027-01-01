"""Engine python switch: the --with-python3XX flag
plumbing and the mount's python-minor guards. CI-safe: no omlx import
at module level (collection rule), no real kegs touched."""
import sys
from pathlib import Path

import pytest

from omlx_uplift import brewutil, cli, devsrc


def _flags(saved, *explicit, **kw):
    return devsrc._effective_build_flags(
        {"build_options": saved}, devsrc._explicit_flags(*explicit, **kw),
        brewutil)


@pytest.mark.parametrize("minor", ["3.12", "3.13", "3.14"])
def test_python_flag_keeps_saved_features(minor):
    want = "--with-python" + minor.replace(".", "")
    saved = ["--with-custom-kernel", "--with-grammar", "--with-python312"]
    assert _flags(saved, False, False, python_minor=minor) == {
        "--with-custom-kernel", "--with-grammar", want}


def test_python311_drops_the_saved_python_and_never_reaches_brew():
    assert _flags(["--with-grammar", "--with-python314"], False, False,
                  python_minor="3.11") == {"--with-grammar"}


def test_feature_flag_keeps_saved_python_and_replaces_features():
    assert _flags(["--with-custom-kernel", "--with-python313"],
                  False, True) == {"--with-grammar", "--with-python313"}


def test_both_groups_explicit_ignore_saved():
    assert _flags(["--with-grammar", "--with-python312"], True, False,
                  python_minor="3.14") == {"--with-custom-kernel",
                                           "--with-python314"}


def test_cli_python_flags_reach_the_build_and_exclude_each_other(
        monkeypatch, capsys):
    seen = []
    monkeypatch.setattr(cli, "cmd_dev_install",
                        lambda args: seen.append(args.python_minor) or 0)
    for flag in ("311", "312", "313", "314"):
        cli.cmd_dev(["install", "--with-python" + flag])
    assert seen == ["3.11", "3.12", "3.13", "3.14"]
    with pytest.raises(SystemExit):
        cli.cmd_dev(["install", "--with-python313", "--with-python314"])
    assert "not allowed with" in capsys.readouterr().err


def test_dev_setup_keeps_the_saved_python(tmp_path, monkeypatch):
    monkeypatch.setattr(devsrc, "_offer_metal_toolchain", lambda: True)
    monkeypatch.setattr(devsrc, "detect_origin",
                        lambda src_hint=None: {"origin": "https://x/omlx.git",
                                               "source": "test"})
    devsrc.save_config({"origin": "https://x/omlx.git",
                        "build_options": ["--with-grammar",
                                          "--with-python314"]},
                       base_dir=str(tmp_path))
    # reconfigure: yes; origin: default; sync ref: default; options: kernels
    seq = iter(["y", "", "", "1"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(seq))
    cfg = devsrc.install_config(base_dir=str(tmp_path))
    assert cfg["build_options"] == ["--with-custom-kernel",
                                    "--with-python314"]


def test_formula_declares_every_python_option():
    src = (Path(__file__).parent.parent / "Formula/omlx-dev.rb").read_text()
    for minor in devsrc.PYTHON_MINORS[1:]:
        opt = "python" + minor.replace(".", "")
        assert f'option "with-{opt}"' in src
        assert f'depends_on "python@{minor}" if build.with?("{opt}")' in src
    # the ceiling override is for one pinned package, never the whole resolve
    assert src.count('"--ignore-requires-python", "misaki==0.9.4"') == 1
    assert 'ENV["PIP_IGNORE_REQUIRES_PYTHON"]' not in src


def test_python_minor_probe():
    assert brewutil.python_minor(sys.executable) == (
        sys.version_info[0], sys.version_info[1])
    assert brewutil.python_minor("/nonexistent/python3.99") is None
    # a real binary that is NOT python: non-zero exit -> None, no raise
    assert brewutil.python_minor("/bin/pwd") is None


def test_cmd_install_refuses_minor_mismatch(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(brewutil, "python_minor",
                        lambda py: (3, 99))  # pretend engine is 3.99
    monkeypatch.setattr(cli, "_resolve_site_packages", lambda py: tmp_path)
    rc = cli.cmd_install(["--python", sys.executable])
    assert rc == 1
    err = capsys.readouterr().err
    assert "Python version mismatch" in err
    assert not (tmp_path / brewutil.PTH_NAME).exists()  # refused BEFORE write


def test_cmd_install_allows_matching_minor(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(brewutil, "python_minor",
                        lambda py: (sys.version_info[0], sys.version_info[1]))
    monkeypatch.setattr(cli, "_resolve_site_packages", lambda py: tmp_path)
    # stop after the mount write: proof-of-boot needs omlx, out of scope here
    monkeypatch.setattr(cli, "_verify_mount",
                        lambda py: (True, "stubbed"))
    monkeypatch.setattr(cli, "print_patch_preview", lambda _: None)
    monkeypatch.setattr(cli, "_install_default_target", lambda a: None)
    rc = cli.cmd_install(["--python", sys.executable])
    assert rc == 0
    assert (tmp_path / brewutil.PTH_NAME).exists()


def test_dev_comount_skips_across_minors(monkeypatch, capsys):
    monkeypatch.setattr(brewutil, "default_target_python",
                        lambda formula="/x": "/x")
    monkeypatch.setattr(brewutil, "python_minor", lambda py: (3, 42))
    assert brewutil.mount_into_dev_keg() is False
    assert "co-mount skipped" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# uplift carry (one-command dev install across engine python minors)

class _R:
    def __init__(self, rc=0, out="", err=""):
        self.returncode, self.stdout, self.stderr = rc, out, err


def test_carry_needed_only_on_known_mismatch(monkeypatch):
    calls = {"eng": "/eng/python", "up": "/up/python",
             "minors": {"/eng/python": (3, 12), "/up/python": (3, 11)}}
    stub = type("BU", (), {})()
    stub.default_target_python = lambda f: calls["eng"]
    stub.brew_formula_python = lambda f: calls["up"]
    stub.python_minor = lambda p: calls["minors"].get(p)
    assert devsrc._uplift_carry_needed(stub) == ((3, 12), (3, 11))
    calls["minors"]["/up/python"] = (3, 12)
    assert devsrc._uplift_carry_needed(stub) is None      # match: skip
    calls["up"] = None
    assert devsrc._uplift_carry_needed(stub) is None      # no keg: skip


def test_carry_steps_shape():
    flat = [" ".join(c) for c, _ in devsrc._carry_steps()]
    assert flat[0].startswith("brew fetch --HEAD")           # stale-clone trap
    # a leftover older keg turns `install --HEAD` into a silent no-op
    assert flat[1] == "brew uninstall --force omlx-uplift"
    assert "install --HEAD" in flat[2] and len(flat) == 3


def test_carry_picks_the_remount_interpreter_after_the_install():
    seen = []
    assert devsrc._do_carry_uplift_keg(
        runner=lambda cmd, **kw: seen.append(cmd[:2]) or _R(0, "")) is True
    assert seen.index(["brew", "--cellar"]) > seen.index(["brew", "install"])


def test_remount_prefers_keg_interpreter_over_path(tmp_path):
    import os
    import time
    old = tmp_path / "HEAD-aaa" / "libexec" / "bin"
    new = tmp_path / "HEAD-bbb" / "libexec" / "bin"
    old.mkdir(parents=True)
    new.mkdir(parents=True)
    (old / "python").write_text("")
    (new / "python").write_text("")
    os.utime(old / "python", (time.time() - 500, time.time() - 500))
    # a dangling symlink (uninstalled keg, stale cellar remnant) is skipped
    (tmp_path / "HEAD-ddd" / "libexec" / "bin").mkdir(parents=True)
    os.symlink(str(tmp_path / "gone"), tmp_path / "HEAD-ddd" / "libexec" / "bin" / "python")

    def runner(cmd, **kw):
        return _R(0, str(tmp_path) + "\n")

    assert devsrc._remount_cmd(runner=runner) == \
        [str(new / "python"), "-m", "omlx_uplift.cli", "install"]


def test_remount_falls_back_when_cellar_unreadable():
    assert devsrc._remount_cmd(
        runner=lambda cmd, **kw: _R(1, "", "err")) == ["omlx-uplift", "install"]


def test_carry_worker_ok_and_tolerates_not_installed():
    seen = []

    def runner(cmd, **kw):
        seen.append(cmd)
        if cmd[:2] == ["brew", "uninstall"]:
            return _R(1, "", "Error: No such keg: omlx-uplift not installed")
        return _R(0, "ok")

    assert devsrc._do_carry_uplift_keg(runner=runner) is True
    # 4 steps + the brew --cellar probe used to resolve the remount cmd
    assert len(seen) == 5  # uninstall failure with 'not installed' continues


def test_carry_worker_fails_loud_on_real_error():
    def runner(cmd, **kw):
        return _R(1, "", "boom: compile died") if "install" in cmd else _R(0)

    assert devsrc._do_carry_uplift_keg(runner=runner) is False


def test_carry_parent_delegates_to_child_interpreter():
    outs = []

    def runner(cmd, **kw):
        assert cmd[0] == sys.executable and "-c" in cmd[1:3]
        assert "_do_carry_uplift_keg" in cmd[2]  # swap runs in the CHILD
        return _R(0, "uplift carry: done")

    ok = devsrc._carry_uplift_keg(lambda s, t: outs.append((s, t)),
                                  runner=runner)
    assert ok and outs == [("out", "uplift carry: done")]


def test_switching_to_a_build_on_another_python_carries_uplift(
        monkeypatch, capsys):
    """dev use / dev rollback: the old advice (install --formula omlx-dev)
    is refused by the minor guard, so the switch must rebuild uplift."""
    from omlx_uplift import cli_dev

    carried = []
    monkeypatch.setattr(devsrc, "_carry_uplift_keg",
                        lambda emit: carried.append(1) or True)
    monkeypatch.setattr(devsrc, "_uplift_carry_needed",
                        lambda: ((3, 12), (3, 14)))
    cli_dev._connect_switched_build({"pth": True})
    assert not carried
    cli_dev._connect_switched_build({"pth": None})
    assert carried == [1] and "WARNING" not in capsys.readouterr().err
    monkeypatch.setattr(devsrc, "_uplift_carry_needed", lambda: None)
    cli_dev._connect_switched_build({"pth": None})
    assert carried == [1]
    assert "install --formula omlx-dev" in capsys.readouterr().err


def test_keg_python_reads_the_build_directory(tmp_path, monkeypatch):
    from omlx_uplift import kegstash

    monkeypatch.setattr(kegstash, "cellar_dir", lambda *a: str(tmp_path))
    (tmp_path / "b1" / "libexec" / "lib" / "python3.13").mkdir(parents=True)
    assert devsrc.keg_python("b1") == "3.13"
    assert devsrc.keg_python("gone") is None
    assert devsrc.keg_python(None) is None


def test_dashboard_python_setting_saves_the_build_option(monkeypatch):
    import asyncio

    from fastapi import HTTPException
    from omlx_uplift.routers import dev

    saved = {}
    monkeypatch.setattr(devsrc, "load_config", lambda *a, **k: {
        "build_options": ["--with-grammar", "--with-python312"]})
    monkeypatch.setattr(devsrc, "save_config",
                        lambda cfg, *a, **k: saved.update(cfg))
    monkeypatch.setattr(dev, "_dev_status_sync", dict)

    def post(version):
        return asyncio.run(dev.dev_python(
            dev.DevPythonRequest(version=version), is_admin=True))

    assert post("3.14")["ok"]
    assert saved["build_options"] == ["--with-grammar", "--with-python314"]
    assert devsrc.wanted_python(saved) == "3.14"
    post("3.11")
    assert saved["build_options"] == ["--with-grammar"]
    with pytest.raises(HTTPException):
        post("3.10")
