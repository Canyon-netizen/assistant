<#
.SYNOPSIS
    Build a Windows MSI installer for Research Assistant using WiX Toolset v5.
.DESCRIPTION
    Packages dist\Assistant (built by packaging\windows\build_app.ps1) into a
    self-contained x64 MSI installer under dist\ResearchAssistant-<version>-windows-x64.msi.
.EXAMPLE
    .\packaging\windows\build_msi.ps1
    .\packaging\windows\build_msi.ps1 -Version 1.1.4
#>

param(
    [string]$Version = "",
    [string]$SourceDir = "",
    [string]$OutputDir = "",
    [switch]$SkipWixInstall
)

$ErrorActionPreference = "Stop"

$PROJECT_ROOT = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$WXS_FILE     = Join-Path $PSScriptRoot "installer.wxs"
$SPEC_FILE    = Join-Path $PSScriptRoot "pyinstaller.spec"
$ICON_FILE    = Join-Path $PSScriptRoot "icon.ico"

if (-not $SourceDir) {
    $SourceDir = Join-Path $PROJECT_ROOT "dist\Assistant"
}
if (-not $OutputDir) {
    $OutputDir = Join-Path $PROJECT_ROOT "dist"
}

if (-not $Version) {
    $specContent = Get-Content -LiteralPath $SPEC_FILE -Raw -Encoding UTF8
    if ($specContent -match 'APP_VERSION\s*=\s*["'']([0-9]+\.[0-9]+\.[0-9]+(?:\.[0-9]+)?)["'']') {
        $Version = $Matches[1]
    } else {
        throw "Could not determine APP_VERSION from $SPEC_FILE"
    }
}

$Version = $Version.TrimStart("v")
if ($Version -notmatch '^[0-9]+\.[0-9]+\.[0-9]+(\.[0-9]+)?$') {
    throw "MSI Version must be numeric (Major.Minor.Build[.Revision]), got: $Version"
}

if (-not (Test-Path -LiteralPath (Join-Path $SourceDir "Assistant.exe") -PathType Leaf)) {
    throw "PyInstaller output not found: $(Join-Path $SourceDir 'Assistant.exe'). Run packaging\windows\build_app.ps1 first."
}

if (-not (Test-Path -LiteralPath $ICON_FILE -PathType Leaf)) {
    Write-Host "Generating Windows icon: $ICON_FILE" -ForegroundColor Yellow
    python (Join-Path $PROJECT_ROOT "scripts\make_icon.py") (Join-Path $PROJECT_ROOT "app\assets\icon.svg") $ICON_FILE
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $ICON_FILE -PathType Leaf)) {
        throw "Failed to generate $ICON_FILE (exit code $LASTEXITCODE)"
    }
}

# Ensure dotnet global tools folder is searchable on PATH
$dotnetTools = Join-Path $env:USERPROFILE ".dotnet\tools"
if ((Test-Path -LiteralPath $dotnetTools) -and ($env:PATH -notlike "*$dotnetTools*")) {
    $env:PATH = "$dotnetTools;$env:PATH"
}

$wixCmd = Get-Command wix -ErrorAction SilentlyContinue
if (-not $wixCmd) {
    if ($SkipWixInstall) {
        throw "WiX CLI ('wix') not found on PATH and -SkipWixInstall was specified."
    }
    Write-Host "Installing WiX Toolset v5 via dotnet global tool..." -ForegroundColor Yellow
    dotnet tool install --global wix --version "5.*"
    if ($LASTEXITCODE -ne 0) {
        dotnet tool update --global wix --version "5.*"
        if ($LASTEXITCODE -ne 0) {
            throw "Failed to install WiX Toolset v5 (exit code $LASTEXITCODE)"
        }
    }
    if ((Test-Path -LiteralPath $dotnetTools) -and ($env:PATH -notlike "*$dotnetTools*")) {
        $env:PATH = "$dotnetTools;$env:PATH"
    }
    $wixCmd = Get-Command wix -ErrorAction SilentlyContinue
}
if (-not $wixCmd) {
    throw "Could not locate WiX CLI ('wix') after installation."
}

if (-not (Test-Path -LiteralPath $OutputDir)) {
    New-Item -ItemType Directory -Path $OutputDir -Force | Out-Null
}

$msiName = "ResearchAssistant-$Version-windows-x64.msi"
$msiPath = Join-Path $OutputDir $msiName
if (Test-Path -LiteralPath $msiPath) {
    Remove-Item -LiteralPath $msiPath -Force
}

Write-Host "==> Building Windows MSI: $msiPath (v$Version)" -ForegroundColor Cyan
& $wixCmd.Source build $WXS_FILE `
    -arch x64 `
    -d "SourceDir=$SourceDir" `
    -d "IconPath=$ICON_FILE" `
    -d "Version=$Version" `
    -o $msiPath

if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $msiPath -PathType Leaf)) {
    throw "WiX build failed to produce $msiPath (exit code $LASTEXITCODE)"
}

$item = Get-Item -LiteralPath $msiPath
if ($item.Length -le 0) {
    throw "Generated MSI is empty: $msiPath"
}

$hash = (Get-FileHash -LiteralPath $msiPath -Algorithm SHA256).Hash.ToLowerInvariant()
Write-Host "==> MSI created: $msiPath ($([math]::Round($item.Length / 1MB, 1)) MB)" -ForegroundColor Green
Write-Host "    SHA256: $hash" -ForegroundColor Gray
