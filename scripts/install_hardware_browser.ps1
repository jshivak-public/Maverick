$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$Requirements = Join-Path $RepoRoot "backend\requirements.txt"

function Assert-LastExitCode([string]$Step) {
    if ($LASTEXITCODE -ne 0) {
        throw "$Step failed with exit code $LASTEXITCODE."
    }
}

Write-Host "Installing Maverick backend Python dependencies..."
python -m pip install -r $Requirements
Assert-LastExitCode "Backend dependency installation"

Write-Host "Verifying the Playwright Python package..."
python -c "from playwright.sync_api import sync_playwright; print('Playwright Python package OK')"
Assert-LastExitCode "Playwright Python package verification"

Write-Host "Installing Chromium for Playwright hardware-evidence rendering..."
python -m playwright install chromium
Assert-LastExitCode "Playwright Chromium installation"

Write-Host "Launching a bounded headless Chromium capability check..."
python -c "from playwright.sync_api import sync_playwright; p=sync_playwright().start(); b=p.chromium.launch(headless=True); print('Playwright Chromium launch OK'); b.close(); p.stop()"
Assert-LastExitCode "Playwright Chromium launch verification"

Write-Host "Hardware evidence browser dependencies installed and verified."
