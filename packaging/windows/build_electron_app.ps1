[CmdletBinding()]
param([string]$Version)

$ErrorActionPreference = "Stop"
if (-not $IsWindows) { throw "Nexus Windows packaging requires PowerShell 7 on Windows" }

$repo = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$dist = Join-Path $repo "dist"
$backend = Join-Path $dist "Nexus"
$harness = Join-Path $repo "harness"
$artifacts = Join-Path $harness "apps\desktop\.desktop-build\targets\win-x64\unsigned-artifacts"
$excludedVariables = @("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NODE_EXTRA_CA_CERTS", "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE")
$buildVariables = @("NEXUS_WINDOWS_BACKEND_BUILD", "NEXUS_BACKEND_BUNDLE_DIR", "NEXUS_RELEASE_VERSION", "NEXUS_RELEASE_ARTIFACT_NAME")
$originalVariables = @(Get-ChildItem Env: | Where-Object { $_.Name -in ($excludedVariables + $buildVariables) })
foreach ($name in $excludedVariables) { Remove-Item -LiteralPath "Env:$name" -ErrorAction SilentlyContinue }

Push-Location $repo
try {
    $productVersion = python -c "from scripts.release.bump_version import read_current_version; print(read_current_version()[0])"
    if ($LASTEXITCODE -ne 0) { throw "Could not read the Nexus product version" }
    if ($Version -and $Version -ne $productVersion) { throw "Windows release $Version does not match Nexus $productVersion" }
    $artifactName = "Nexus-$productVersion-windows-x64.exe"
    $destination = Join-Path $dist $artifactName
    Remove-Item -LiteralPath $destination -Force -ErrorAction SilentlyContinue
    python scripts/make_icon.py app/assets/icon.svg packaging/windows/icon.ico
    if ($LASTEXITCODE -ne 0) { throw "Nexus icon generation failed" }

    $env:NEXUS_WINDOWS_BACKEND_BUILD = "1"
    if (Test-Path -LiteralPath $backend) { Remove-Item -LiteralPath $backend -Force -Recurse }
    python -m PyInstaller --noconfirm --clean --distpath $dist --workpath packaging/windows/build-electron packaging/windows/pyinstaller.spec
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath (Join-Path $backend "Nexus.exe") -PathType Leaf)) {
        throw "PyInstaller failed to freeze dist\Nexus\Nexus.exe"
    }
    python scripts/write_source_manifest.py $backend
    if ($LASTEXITCODE -ne 0) { throw "Nexus backend source manifest generation failed" }

    $env:NEXUS_BACKEND_BUNDLE_DIR = $backend
    $env:NEXUS_RELEASE_VERSION = $productVersion
    $env:NEXUS_RELEASE_ARTIFACT_NAME = $artifactName
    pnpm --dir $harness --filter "@deepseek-ai/dsh-desktop" run package:win:x64:unsigned
    if ($LASTEXITCODE -ne 0) { throw "Windows Electron packaging failed" }

    $application = Join-Path $artifacts "win-unpacked\Nexus.exe"
    $embedded = Join-Path $artifacts "win-unpacked\resources\nexus-backend\Nexus.exe"
    $installer = Join-Path $artifacts $artifactName
    foreach ($file in @($application, $embedded, $installer)) {
        if (-not (Test-Path -LiteralPath $file -PathType Leaf)) { throw "Missing Windows Electron output $file" }
    }
    $installedVersion = [Diagnostics.FileVersionInfo]::GetVersionInfo($application).ProductVersion
    # Electron Builder writes a fourth numeric component to the Windows version resource.
    if ($installedVersion -notin @($productVersion, "${productVersion}.0")) {
        throw "Nexus.exe reports $installedVersion, expected $productVersion"
    }

    $report = New-TemporaryFile
    try {
        & $embedded --verify-reading-bundle --report $report.FullName
        if ($LASTEXITCODE -ne 0) { throw "Embedded backend offline reading verification failed" }
        $reading = Get-Content -LiteralPath $report.FullName -Raw | ConvertFrom-Json
        if ($reading.state -ne "passed" -or -not $reading.data_isolated -or
            $reading.attempts.network -ne 0 -or $reading.attempts.subprocess -ne 0) {
            throw "Embedded backend reading report failed offline and isolation checks"
        }
    } finally {
        Remove-Item -LiteralPath $report.FullName -Force
    }
    Copy-Item -LiteralPath $installer -Destination $destination
    Get-FileHash -LiteralPath $destination -Algorithm SHA256
} finally {
    Pop-Location
    foreach ($name in $buildVariables) { Remove-Item -LiteralPath "Env:$name" -ErrorAction SilentlyContinue }
    foreach ($variable in $originalVariables) { Set-Item -LiteralPath "Env:$($variable.Name)" -Value $variable.Value }
}
