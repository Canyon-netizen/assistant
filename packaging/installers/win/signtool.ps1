# installer/packaging/win/signtool.ps1 — Windows 代码签名（E-015）
$ErrorActionPreference = "Stop"

$ExePath = $args[0]
$CertPath = $env:SIGN_CERT_PATH
$Timestamp = "http://timestamp.digicert.com"

if (-not $ExePath) {
    Write-Error "usage: signtool.ps1 <exe_path>"
}

if (-not (Test-Path $ExePath)) {
    Write-Error "file not found: $ExePath"
}

Write-Host "Signing: $ExePath"
& signtool sign /f $CertPath /fd SHA256 /tr $Timestamp /td SHA256 $ExePath

Write-Host "Verifying..."
& signtool verify /pa $ExePath

Write-Host "Signed: $ExePath"