# install/uninstall.ps1
param([switch]$Purge, [switch]$DryRun, [switch]$Yes)
$ErrorActionPreference = "Stop"

$targets = @(
  "$env:LOCALAPPDATA\Programs\Assistant",
  (Join-Path ([Environment]::GetFolderPath("Startup")) "Assistant.lnk"),
  (Join-Path ([Environment]::GetFolderPath("Desktop")) "Assistant.lnk"),
  "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\Assistant",
  "HKCU:\Software\Assistant"
)
if ($Purge) { $targets += "$env:LOCALAPPDATA\Assistant" }

foreach ($t in $targets) {
  if (-not (Test-Path $t)) { continue }
  if ($DryRun) { Write-Host "[dry-run] would remove: $t"; continue }
  Remove-Item $t -Recurse -Force
  Write-Host "removed: $t"
}
if (-not $DryRun) {
  sc.exe delete AssistantService 2>$null | Out-Null
  Write-Host "已卸载。"
}
