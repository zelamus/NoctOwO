"""Tests for the one-line installer scripts."""

import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _run(arguments, env=None):
    return subprocess.run(
        arguments,
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )


def test_every_shell_script_parses():
    for name in ("get.sh", "install.sh", "start.sh", "docker-entrypoint.sh"):
        result = _run(["sh", "-n", str(ROOT / name)])
        assert result.returncode == 0, f"{name}: {result.stderr}"


def test_install_help_lists_the_flags():
    result = _run(["sh", str(ROOT / "install.sh"), "--help"])
    assert result.returncode == 0
    assert "--no-setup" in result.stdout
    assert "--start" in result.stdout
    assert "--terminal-setup" in result.stdout
    assert "--dir" in result.stdout


def test_install_sh_has_a_termux_path():
    text = (ROOT / "install.sh").read_text(encoding="utf-8")
    assert "TERMUX_VERSION" in text
    assert "/data/data/com.termux" in text
    assert "--system-site-packages" in text
    assert "requirements-termux.txt" in text
    assert "onnxruntime" in text


def test_termux_without_the_python_packages_names_the_pkg_command(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    body = (
        "#!/bin/sh\n"
        "case \"$*\" in\n"
        "  *numpy*) exit 1 ;;\n"
        "  *version_info*) exit 0 ;;\n"
        "esac\n"
        "printf 'Python 3.14.10\\n'\n"
    )
    for name in ("python3.13", "python3.12", "python3.11", "python3", "python"):
        fake = bindir / name
        fake.write_text(body, encoding="utf-8")
        fake.chmod(0o755)
    project = tmp_path / "project"
    project.mkdir()
    (project / "requirements.txt").write_text("", encoding="utf-8")
    env = os.environ.copy()
    env["PATH"] = str(bindir) + os.pathsep + env["PATH"]
    env["TERMUX_VERSION"] = "0.118.3"
    result = _run(
        ["sh", str(ROOT / "install.sh"), "--no-setup", "--dir", str(project)],
        env=env,
    )
    assert result.returncode == 1
    assert "pkg install python-numpy python-pillow" in result.stderr


def test_get_sh_clones_then_delegates():
    text = (ROOT / "get.sh").read_text(encoding="utf-8")
    assert "OWOSELF_DIR" in text
    assert "OWOSELF_REPO" in text
    assert "git clone" in text
    assert "install.sh" in text
    assert "bootstrap.py" not in text


def test_get_ps1_clones_then_delegates():
    text = (ROOT / "get.ps1").read_text(encoding="utf-8")
    assert "OWOSELF_DIR" in text
    assert "OWOSELF_REPO" in text
    assert "git clone" in text
    assert "install.ps1" in text


def test_install_ps1_starts_the_launcher():
    text = (ROOT / "install.ps1").read_text(encoding="utf-8")
    assert "bootstrap.py" in text
    assert "-NoSetup" in text
    assert "TerminalSetup" in text


def test_start_scripts_default_to_the_launcher():
    shell = (ROOT / "start.sh").read_text(encoding="utf-8")
    powershell = (ROOT / "start.ps1").read_text(encoding="utf-8")
    assert "bootstrap.py" in shell
    assert "bootstrap.py" in powershell


def test_install_sh_tries_versioned_python_names():
    for name in ("install.sh", "get.sh"):
        text = (ROOT / name).read_text(encoding="utf-8")
        assert "python3.13 python3.12 python3.11 python3 python" in text


def test_install_sh_rejects_a_dir_without_requirements(tmp_path):
    result = _run(
        ["sh", str(ROOT / "install.sh"), "--no-setup", "--dir", str(tmp_path)]
    )
    assert result.returncode == 1
    assert "requirements.txt is missing" in result.stderr


def test_install_sh_runs_playwright_deps_under_sudo():
    text = (ROOT / "install.sh").read_text(encoding="utf-8")
    assert "sudo .venv/bin/python -m playwright install --with-deps chromium ||" in text


def test_install_ps1_checks_requirements_and_tolerates_missing_py():
    text = (ROOT / "install.ps1").read_text(encoding="utf-8")
    assert "requirements.txt is missing" in text
    assert '$ErrorActionPreference = "Continue"' in text
    assert "$PreviousPreference" in text


def test_get_ps1_quotes_paths_and_tolerates_missing_py():
    text = (ROOT / "get.ps1").read_text(encoding="utf-8")
    assert '"$Target"' in text
    assert '"$Installer"' in text
    assert '$ErrorActionPreference = "Continue"' in text


def test_install_refuses_conflicting_setup_flags():
    result = _run(
        ["sh", str(ROOT / "install.sh"), "--no-setup", "--start"]
    )
    assert result.returncode == 1
    assert "--start cannot be combined with --no-setup" in result.stderr

    result = _run(
        ["sh", str(ROOT / "install.sh"), "--terminal-setup", "--no-setup"]
    )
    assert result.returncode == 1
    assert "--no-setup cannot be combined with --terminal-setup" in result.stderr
