<#
.SYNOPSIS
    Code-signing script for Windows executables using signtool.exe.
.DESCRIPTION
    Signs .exe and .dll files in the build output directory.
    On non-Windows platforms, prints diagnostic info and exits 0 (dry-run).
    Supports: -Sign (default), -Verify, -DryRun
.PARAMETER Action
    Sign, Verify, or DryRun
.PARAMETER CertThumbprint
    SHA1 thumbprint of the code-signing certificate.
    Can also be set via $env:WIN_CERT_THUMBPRINT.
.PARAMETER TimestampServer
    RFC 3161 timestamp server URL.
.PARAMETER BuildDir
    Directory containing built executables. Defaults to dist\Assistant.
.EXAMPLE
    .\signtool.ps1 -Action Sign -CertThumbprint "a1b2c3d4e5f6..."
    .\signtool.ps1 -Verify -BuildDir "dist\Assistant"
    .\signtool.ps1 -DryRun
#>

param(
    [ValidateSet("Sign", "Verify", "DryRun")]
    [string]$Action = "Sign",

    [Parameter(Mandatory=$false)]
    [string]$CertThumbprint = "",

    [string]$TimestampServer = "http://timestamp.digicert.com",

    [string]$BuildDir = ""
)

# ─── Platform check ───────────────────────────────────────────────────────────
$IS_WINDOWS = $PSVersionTable.Platform -eq "Win32NT" -or $null -eq $PSVersionTable.Platform

if (-not $IS_WINDOWS) {
    Write-Host "[Non-Windows] Code-signing not available on this platform." -ForegroundColor Yellow
    Write-Host ""
    Write-Host "Diagnostic info (simulated):" -ForegroundColor Cyan
    Write-Host "  Action  : $Action"
    Write-Host "  Timestamp: $TimestampServer"
    Write-Host "  Thumbprint: $($CertThumbprint ? $CertThumbprint : '(set via `$env:WIN_CERT_THUMBPRINT)')"
    Write-Host ""
    Write-Host "On Windows, this script will:" -ForegroundColor Cyan
    Write-Host "  1. Locate signtool.exe from Windows SDK (10/11)" -ForegroundColor White
    Write-Host "  2. Sign all .exe files in `$BuildDir with SHA256 digest" -ForegroundColor White
    Write-Host "  3. Verify each signature with Authenticode" -ForegroundColor White
    Write-Host ""
    Write-Host "Expected signtool.exe locations:" -ForegroundColor Cyan
    @(
        "${env:ProgramFiles(x86)}\Windows Kits\10\bin\10.0.22621.0\x64\signtool.exe",
        "${env:ProgramFiles(x86)}\Windows Kits\10\bin\10.0.19041.0\x64\signtool.exe",
        "${env:ProgramFiles(x86)}\Windows Kits\10\bin\10.0.18362.0\x64\signtool.exe"
    ) | ForEach-Object { Write-Host "  $_" -ForegroundColor White }
    Write-Host ""
    exit 0
}

# ─── Config ───────────────────────────────────────────────────────────────────
if ([string]::IsNullOrWhiteSpace($CertThumbprint)) {
    $CertThumbprint = $env:WIN_CERT_THUMBPRINT
}
if ([string]::IsNullOrWhiteSpace($CertThumbprint)) {
    Write-Error "CertThumbprint not provided and `$env:WIN_CERT_THUMBPRINT is not set."
    exit 1
}

if ([string]::IsNullOrWhiteSpace($BuildDir)) {
    $PROJECT_ROOT = Split-Path (Split-Path $PSScriptRoot -Parent) -Parent
    $BuildDir = Join-Path $PROJECT_ROOT "dist\Assistant"
}

if (-not (Test-Path $BuildDir)) {
    Write-Error "Build directory not found: $BuildDir"
    exit 1
}

# ─── Find signtool.exe ─────────────────────────────────────────────────────────
function Find-SignTool {
    $possiblePaths = @(
        # Windows SDK 10/11 — latest first
        "${env:ProgramFiles(x86)}\Windows Kits\10\bin\10.0.22621.0\x64\signtool.exe",
        "${env:ProgramFiles(x86)}\Windows Kits\10\bin\10.0.19041.0\x64\signtool.exe",
        "${env:ProgramFiles(x86)}\Windows Kits\10\bin\10.0.18362.0\x64\signtool.exe",
        "${env:ProgramFiles(x86)}\Windows Kits\10\bin\10.0.17763.0\x64\signtool.exe",
        "${env:ProgramFiles(x86)}\Windows Kits\10\bin\10.0.17134.0\x64\signtool.exe",
        # 64-bit in PATH (some SDK versions)
        "${env:ProgramFiles(x86)}\Windows Kits\10\bin\x64\signtool.exe",
        # Direct PATH lookup
        "signtool.exe"
    )
    foreach ($path in $possiblePaths) {
        if ((Test-Path $path) -or ($path -eq "signtool.exe")) {
            if ($path -eq "signtool.exe") {
                $found = Get-Command signtool.exe -ErrorAction SilentlyContinue
                if ($found) { return $found.Source }
            } else {
                return $path
            }
        }
    }
    return $null
}

$signTool = Find-SignTool
if (-not $signTool) {
    Write-Error "signtool.exe not found. Install Windows SDK from https://developer.microsoft.com/windows/downloads/windows-sdk/"
    exit 1
}
Write-Host "Using signtool: $signTool" -ForegroundColor Green

# ─── Find files to sign ────────────────────────────────────────────────────────
$exeFiles = Get-ChildItem -Path $BuildDir -Filter "*.exe" -Recurse -File | Where-Object {
    $_.Name -ne "Uninstall.exe" -and $_.Name -ne "*.dll" -and $_.FullName -notmatch "\\Help\\"
}

if ($exeFiles.Count -eq 0) {
    Write-Warning "No .exe files found in $BuildDir"
    exit 0
}

Write-Host "Files to process ($($exeFiles.Count)):" -ForegroundColor Cyan
$exeFiles | ForEach-Object { Write-Host "  $($_.FullName)" -ForegroundColor White }

# ─── Sign ─────────────────────────────────────────────────────────────────────
function Invoke-SignFile {
    param([System.IO.FileInfo]$File)

    $args = @(
        "sign",
        "/sha1", $CertThumbprint,
        "/fd", "sha256",
        "/tr", $TimestampServer,
        "/td", "sha256",
        $File.FullName
    )

    Write-Host "Signing: $($File.Name)..." -ForegroundColor Yellow
    $result = & $signTool $args 2>&1
    if ($LASTEXITCODE -eq 0) {
        Write-Host "  OK: $result" -ForegroundColor Green
        return $true
    } else {
        Write-Warning "  Failed: $result"
        return $false
    }
}

function Invoke-VerifyFile {
    param([System.IO.FileInfo]$File)

    $args = @(
        "verify",
        "/pa",
        "/sha1", $CertThumbprint,
        $File.FullName
    )

    Write-Host "Verifying: $($File.Name)..." -ForegroundColor Yellow
    $result = & $signTool $args 2>&1
    if ($LASTEXITCODE -eq 0) {
        Write-Host "  VALID: $($result -join ' ')" -ForegroundColor Green
        return $true
    } else {
        # Also try without /pa for signed catalog lookups
        $result2 = & $signTool verify $File.FullName 2>&1
        if ($LASTEXITCODE -eq 0) {
            Write-Host "  VALID (catalog): $($result2 -join ' ')" -ForegroundColor Green
            return $true
        }
        Write-Warning "  INVALID: $result"
        return $false
    }
}

# ─── Main ─────────────────────────────────────────────────────────────────────
Write-Host ""
Write-Host "Action: $Action" -ForegroundColor Magenta
Write-Host "Thumbprint: $CertThumbprint" -ForegroundColor Magenta
Write-Host "Timestamp : $TimestampServer" -ForegroundColor Magenta
Write-Host ""

$successCount = 0
$failCount = 0

foreach ($file in $exeFiles) {
    switch ($Action) {
        "Sign" {
            if (Invoke-SignFile -File $file) { $successCount++ } else { $failCount++ }
            # Verify after signing
            if ($LASTEXITCODE -eq 0) {
                Start-Sleep -Milliseconds 500
                $null = Invoke-VerifyFile -File $file
            }
        }
        "Verify" {
            if (Invoke-VerifyFile -File $file) { $successCount++ } else { $failCount++ }
        }
        "DryRun" {
            Write-Host "[DryRun] Would sign: $($file.FullName)" -ForegroundColor Cyan
            $successCount++
        }
    }
}

Write-Host ""
Write-Host "========================================" -ForegroundColor Magenta
Write-Host "  Results: $successCount succeeded, $failCount failed" -ForegroundColor $(if ($failCount -eq 0) { "Green" } else { "Red" })
Write-Host "========================================" -ForegroundColor Magenta

if ($failCount -gt 0) {
    exit 1
}
exit 0
