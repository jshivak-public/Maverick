param(
    [switch]$RemoveDependencies
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $RepoRoot

$targets = @(
    ".test-deps-codex",
    ".uv-cache-codex",
    ".uv-cache-codex-intent",
    "dist",
    "architecture_benchmark_artifacts",
    "backend/.maverick_cache",
    "backend/.pytest_cache",
    "backend/audit_reports",
    "backend/uploads",
    "backend/architecture_benchmark/reports"
)

if ($RemoveDependencies) {
    $targets += "node_modules"
}

foreach ($target in $targets) {
    if (Test-Path $target) {
        Write-Host "Removing $target"
        Remove-Item -Recurse -Force $target
    }
}

Get-ChildItem -Path . -Directory -Recurse -Force -Filter "__pycache__" |
    ForEach-Object {
        Write-Host "Removing $($_.FullName)"
        Remove-Item -Recurse -Force $_.FullName
    }

Get-ChildItem -Path . -File -Recurse -Force -Include "*.pyc","*.pyo","*.log","*.tmp" |
    ForEach-Object {
        Remove-Item -Force $_.FullName
    }

Write-Host "Local generated artifacts removed."
if ($RemoveDependencies) {
    Write-Host "Run npm ci before starting the frontend."
}
