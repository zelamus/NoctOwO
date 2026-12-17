"""Tests for the installer parity fixes."""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _install_sh_text():
    return (ROOT / "install.sh").read_text(encoding="utf-8")


def _install_ps1_text():
    return (ROOT / "install.ps1").read_text(encoding="utf-8")


def test_installers_create_a_missing_dir_folder():
    """Each installer creates the target folder when the folder is absent."""
    assert 'mkdir -p "$ROOT"' in _install_sh_text()
    assert "New-Item -ItemType Directory -Path $Root -Force" in _install_ps1_text()
    assert "no such folder" not in _install_ps1_text()


def test_installers_do_not_upgrade_pip_without_a_pin():
    """Each installer installs requirements without an unpinned pip upgrade."""
    assert "Upgrading pip" not in _install_sh_text()
    assert "pip install --upgrade pip" not in _install_sh_text()
    assert "Upgrading pip" not in _install_ps1_text()
    assert '"--upgrade", "pip"' not in _install_ps1_text()
    assert 'pip install -r "$REQ_FILE"' in _install_sh_text()
    assert '"-m", "pip", "install", "-r", "requirements.txt"' in _install_ps1_text()


def test_no_browser_vote_install():
    """No installer installs a browser for the top.gg vote."""
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "playwright" not in dockerfile.lower()
    assert "playwright" not in _install_sh_text().lower()
    assert "playwright" not in _install_ps1_text().lower()
    assert "INSTALL_VOTE_BROWSER" not in dockerfile
