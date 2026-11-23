"""安装脚本命令构造/失败处理；全部模拟子进程，不下载或修改真实虚拟环境。"""
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import bootstrap_env as boot


@pytest.fixture
def install_root(tmp_path, monkeypatch):
    monkeypatch.setattr(boot, "ROOT", tmp_path)
    monkeypatch.setattr(boot, "ENV_PATH", tmp_path / ".env")
    monkeypatch.setattr(boot, "VENV_DIR", tmp_path / ".venv")
    (tmp_path / "pyproject.toml").write_text("[project]", encoding="utf-8")
    vpy = tmp_path / ".venv" / "python with spaces"
    vpy.parent.mkdir()
    vpy.touch()
    monkeypatch.setattr(boot, "_venv_python", lambda: vpy)
    return tmp_path, vpy


def test_mirror_failure_falls_back_sequentially_not_extra_index(monkeypatch):
    calls = []
    outcomes = iter([1, 0])

    def run(command, **kwargs):
        calls.append((command, kwargs))
        return SimpleNamespace(returncode=next(outcomes))

    monkeypatch.setattr(boot.subprocess, "run", run)
    monkeypatch.setenv("PIP_EXTRA_INDEX_URL", "https://unwanted.example/simple")
    boot._pip(Path("venv python"), "install", "pkg")
    assert len(calls) == 2
    assert calls[0][0][-1] == boot.PIP_INDEX_URL
    assert calls[1][0][-1] == boot.PYPI_INDEX_URL
    assert "PIP_EXTRA_INDEX_URL" not in calls[0][1]["env"]
    assert "--extra-index-url" not in calls[0][0]
    assert calls[0][1]["cwd"] == boot.ROOT


@pytest.mark.parametrize("source,fallback", [
    ("https://private.example/simple", True), (boot.PIP_INDEX_URL, False),
])
def test_explicit_source_or_no_fallback_stops_after_failure(monkeypatch, source, fallback):
    calls = []
    monkeypatch.setattr(boot.subprocess, "run", lambda *args, **kwargs: calls.append(args) or SimpleNamespace(returncode=1))
    with pytest.raises(RuntimeError, match="pip 安装失败"):
        boot._pip(Path("python"), "install", "pkg", index_url=source, fallback=fallback)
    assert len(calls) == 1


def test_index_credentials_not_in_own_errors(monkeypatch, capsys):
    monkeypatch.setattr(boot.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(returncode=1))
    with pytest.raises(RuntimeError) as error:
        boot._pip(Path("python"), "install", "pkg", index_url="https://user:secret@private.example/simple?token=hidden")
    assert "secret" not in str(error.value) + capsys.readouterr().out
    assert "hidden" not in str(error.value)


def test_install_once_from_absolute_project_path(install_root, monkeypatch):
    root, vpy = install_root
    calls = []
    monkeypatch.setattr(boot.subprocess, "run", lambda command, **kwargs: calls.append(command) or SimpleNamespace(returncode=0))
    boot.ensure_venv_and_deps()
    installs = [command for command in calls if "install" in command]
    assert len(installs) == 2  # 构建工具 + 项目依赖，不再 requirements 后重复 editable
    project = installs[1]
    assert project[project.index("-e") + 1] == str(root) + "[dev]"
    assert "-r" not in project
    assert "--upgrade" not in project
    assert "--prefer-binary" in project
    assert calls[-1] == [str(vpy), "-m", "pip", "check"]


def test_runtime_only_omits_dev_extra(install_root, monkeypatch):
    root, _ = install_root
    calls = []
    monkeypatch.setattr(boot.subprocess, "run", lambda command, **kwargs: calls.append(command) or SimpleNamespace(returncode=0))
    boot.ensure_venv_and_deps(dev=False)
    project = next(command for command in calls if "-e" in command)
    assert project[project.index("-e") + 1] == str(root)


def test_deps_only_never_prompts_or_writes_env(install_root, monkeypatch):
    root, _ = install_root
    (root / ".env").write_text("KEEP=secret", encoding="utf-8")
    monkeypatch.setattr(boot, "_input", lambda *args: pytest.fail("unexpected prompt"))
    monkeypatch.setattr(boot, "ensure_venv_and_deps", lambda **kwargs: None)
    monkeypatch.setattr(boot, "print_pycharm_tips", lambda: None)
    boot.main(["--deps-only"])
    assert (root / ".env").read_text(encoding="utf-8") == "KEEP=secret"


def test_setuptools_build_does_not_enter_interactive_bootstrap(monkeypatch):
    import runpy
    import sys
    import types

    calls = []
    monkeypatch.setitem(sys.modules, "setuptools", types.SimpleNamespace(setup=lambda: calls.append("setup")))
    monkeypatch.setattr(boot, "main", lambda *args: pytest.fail("build must not ask for API key"))
    monkeypatch.setattr(sys, "argv", ["setup.py", "dist_info", "--output-dir", "temp"])
    runpy.run_path(str(Path(__file__).resolve().parents[1] / "setup.py"), run_name="__main__")
    assert calls == ["setup"]


def test_failure_does_not_print_completion(install_root, monkeypatch):
    def fail(**kwargs):
        raise RuntimeError("installation failed")

    monkeypatch.setattr(boot, "ensure_venv_and_deps", fail)
    monkeypatch.setattr(boot, "print_pycharm_tips", lambda: pytest.fail("must not report success"))
    with pytest.raises(SystemExit) as error:
        boot.main(["--deps-only"])
    assert error.value.code == 1
