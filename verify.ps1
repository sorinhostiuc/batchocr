param(
    [switch]$SkipFrontendBuild
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path

function Invoke-Checked {
    param(
        [Parameter(Mandatory = $true)]
        [scriptblock]$Command,
        [Parameter(Mandatory = $true)]
        [string]$Label
    )

    & $Command
    if ($LASTEXITCODE -ne 0) {
        throw "$Label failed with exit code $LASTEXITCODE"
    }
}

Push-Location $root
try {
    $env:PYTHONDONTWRITEBYTECODE = "1"

    if (-not (Test-Path "common\tests\test_v4_engines.py")) {
        throw "Missing v4 engine contract test: common\tests\test_v4_engines.py"
    }
    Invoke-Checked { python -m pytest -p no:cacheprovider common\tests } "pytest"
    Invoke-Checked { node --check common\frontend\src\main.js } "node syntax check"
    Invoke-Checked { python -c "from pathlib import Path; files=['common/main.py','common/ocr_engines.py','common/api.py','common/batch_processor.py','BatchOCR_win/main.py','BatchOCR_mac/main.py']; [compile(Path(f).read_text(encoding='utf-8'), f, 'exec') for f in files]; print('compile ok')" } "python compile"

    # DOM regression tests use the locked development dependencies even when
    # the production frontend build is skipped.
    $viteCmd = "common\frontend\node_modules\.bin\vite.cmd"
    $viteUnix = "common/frontend/node_modules/.bin/vite"
    $domTestDependency = "common\frontend\node_modules\linkedom\package.json"
    if (((-not (Test-Path $viteCmd)) -and (-not (Test-Path $viteUnix))) -or (-not (Test-Path $domTestDependency))) {
        Invoke-Checked { npm --prefix common\frontend ci --no-audit --no-fund } "npm ci"
    }
    Invoke-Checked { npm --prefix common\frontend test } "frontend tests"
    if (-not $SkipFrontendBuild) {
        Invoke-Checked { npm --prefix common\frontend run build } "frontend build"
    }
} finally {
    Pop-Location
}
