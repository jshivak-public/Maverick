from pathlib import Path


def test_playwright_is_a_declared_backend_dependency():
    requirements = Path(__file__).with_name("requirements.txt").read_text(encoding="utf-8")
    assert any(line.strip().startswith("playwright>=") for line in requirements.splitlines())


def test_hardware_browser_installer_fails_closed_and_verifies_browser():
    script = (Path(__file__).parent.parent / "scripts" / "install_hardware_browser.ps1").read_text(encoding="utf-8")
    assert "Assert-LastExitCode" in script
    assert "from playwright.sync_api import sync_playwright" in script
    assert "p.chromium.launch(headless=True)" in script
    assert "installed and verified" in script
