<#
.SYNOPSIS
    Build script for Research Assistant on Windows.
.DESCRIPTION
    Creates a distributable Windows executable using PyInstaller.
    Run from the project root or packaging/windows directory.
.EXAMPLE
    .\build_app.ps1
    .\build_app.ps1 -Clean
#>

param(
    [switch]$Clean,        # Remove this build's work and output directories
    [switch]$Verbose,      # -Verbose: show pyinstaller output
    [switch]$DryRun       # Dry-run: show what would be done without executing
)

$ErrorActionPreference = "Stop"

# ─── Configuration ───────────────────────────────────────────────────────────
# $APP_NAME 是**产物目录名**，必须与 pyinstaller.spec 的 APP_NAME 一致
# （app.iss 的 `Source:` 也按这个名字找目录）。
# 一致性由 tests/e2/test_windows_packaging.py::TestDistDirConsistency 钉住。
$APP_NAME    = "Assistant"

$PROJECT_ROOT = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$SPEC_FILE   = Join-Path $PSScriptRoot "pyinstaller.spec"
$BUILD_DIR   = Join-Path $PSScriptRoot "build"
# ⚠ 2026-10-02 修：原来是 `Join-Path $PSScriptRoot "dist"`，
#   也就是 packaging\windows\dist —— 与另外两处对不上：
#     · app.iss:26  OutputDir=..\..\dist        （= <repo>\dist）
#     · app.iss:57  Source: "..\..\dist\Assistant\*.*"
#   而 release.yml 收集产物用的也是仓库根：
#     path: dist/*.dmg / dist/*.exe / dist/*.AppImage / …
#   所以产物落在 packaging\windows\dist 时，**CI 根本收不到**，
#   app.iss 也会去 <repo>\dist 找一份不存在的构建。
#   三个平台统一输出到 <repo>\dist，与 macOS 的 build_app.sh
#   （DIST_DIR="${PROJECT_ROOT}/dist"）一致。
$DIST_DIR    = Join-Path $PROJECT_ROOT "dist"
$PYINSTALLER = "pyinstaller"

# ─── Helpers ─────────────────────────────────────────────────────────────────
function Get-PythonVersion {
    $py = Get-Command python -ErrorAction SilentlyContinue
    if (-not $py) { return $null }
    try {
        $ver = & $py.Source -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')"
        if ($LASTEXITCODE -ne 0) { return $null }
        return [version]$ver
    } catch { return $null }
}

function Test-PythonVersion {
    param([version]$Version)
    $min = [version]"3.10"
    if ($Version -lt $min) {
        Write-Warning "Python $Version detected; Python 3.10+ is required."
        return $false
    }
    return $true
}

function Install-PyInstaller {
    if ($DryRun) {
        Write-Host "[DryRun] Would install: $PYINSTALLER" -ForegroundColor Cyan
        return $true
    }
    Write-Host "Installing PyInstaller..." -ForegroundColor Yellow
    python -m pip install --upgrade pyinstaller --quiet
    if ($LASTEXITCODE -ne 0) {
        Write-Error "Failed to install PyInstaller."
        return $false
    }
    Write-Host "PyInstaller installed." -ForegroundColor Green
    return $true
}

function Test-PyInstaller {
    try {
        $result = & python -m PyInstaller --version 2>$null
        if ($LASTEXITCODE -eq 0) {
            Write-Host "PyInstaller $($result.Trim()) detected." -ForegroundColor Green
            return $true
        }
    } catch {
        return $false
    }
    return $false
}

function Clean-BuildDirs {
    $appOutput = Join-Path $DIST_DIR $APP_NAME
    if ($DryRun) {
        Write-Host "[DryRun] Would remove: $BUILD_DIR, $appOutput" -ForegroundColor Cyan
        return
    }
    foreach ($path in @($BUILD_DIR, $appOutput)) {
        if (Test-Path -LiteralPath $path) {
            Remove-Item -LiteralPath $path -Recurse -Force
            Write-Host "Removed: $path" -ForegroundColor Green
        }
    }
}

# ─── Main ─────────────────────────────────────────────────────────────────────
Write-Host ""
Write-Host "========================================" -ForegroundColor Magenta
Write-Host "  Research Assistant - Windows Builder" -ForegroundColor Magenta
Write-Host "========================================" -ForegroundColor Magenta
Write-Host ""

Write-Host "Project root: $PROJECT_ROOT"
Write-Host "Spec file   : $SPEC_FILE"
Write-Host ""

# 1. Check Python
$pyVer = Get-PythonVersion
if (-not $pyVer) {
    Write-Error "Python not found. Please install Python 3.10+ from https://www.python.org/downloads/windows/"
    exit 1
}
Write-Host "Python version: $pyVer"
if (-not (Test-PythonVersion -Version $pyVer)) {
    Write-Error "Python version too old. Please upgrade to Python 3.10 or later."
    exit 1
}

# 2. Check / install PyInstaller
if (-not (Test-PyInstaller)) {
    if (-not (Install-PyInstaller)) {
        exit 1
    }
}

# 3. Check the spec and generate the icon if needed
if (-not (Test-Path $SPEC_FILE)) {
    Write-Error "Spec file not found: $SPEC_FILE"
    exit 1
}

$icon = Join-Path $PSScriptRoot "icon.ico"
$iconScript = Join-Path $PROJECT_ROOT "scripts\make_icon.py"
$iconSource = Join-Path $PROJECT_ROOT "app\assets\icon.svg"
if (-not (Test-Path $icon) -and (Test-Path $iconScript) -and (Test-Path $iconSource)) {
    if ($DryRun) {
        Write-Host "[DryRun] Would generate: $icon" -ForegroundColor Cyan
    } else {
        python $iconScript $iconSource $icon
        if ($LASTEXITCODE -ne 0 -or -not (Test-Path $icon -PathType Leaf)) {
            throw "Failed to generate $icon"
        }
    }
}

if ($Clean) {
    Clean-BuildDirs
}

# 4. Run PyInstaller
Write-Host ""
Write-Host "Running PyInstaller (onedir, windowed)..." -ForegroundColor Yellow
$pyArgs = @(
    "--noconfirm",
    "--distpath", $DIST_DIR,
    "--workpath", $BUILD_DIR,
    $SPEC_FILE
)

if ($Verbose) {
    Write-Host "Command: python -m PyInstaller $($pyArgs -join ' ')" -ForegroundColor Cyan
}

if ($DryRun) {
    Write-Host "[DryRun] Would run: python -m PyInstaller $($pyArgs -join ' ')" -ForegroundColor Cyan
} else {
    Push-Location $PROJECT_ROOT
    try {
        python -m PyInstaller @pyArgs
        if ($LASTEXITCODE -ne 0) {
            throw "PyInstaller failed with exit code $LASTEXITCODE"
        }
    } finally {
        Pop-Location
    }
    Write-Host ""
    Write-Host "========================================" -ForegroundColor Green
    Write-Host "  Build complete!" -ForegroundColor Green
    Write-Host "  Output: $DIST_DIR\$APP_NAME" -ForegroundColor Green
    Write-Host "========================================" -ForegroundColor Green
}

Write-Host ""
Write-Host "Next steps:" -ForegroundColor Cyan
Write-Host "  1. Run Inno Setup with: packaging\windows\app.iss" -ForegroundColor White
Write-Host "  2. This produces: dist\AssistantSetup.exe" -ForegroundColor White
Write-Host ""
