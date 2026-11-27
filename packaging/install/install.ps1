# install/install.ps1
# 用法: irm https://get.assistant.dev/win | iex
[CmdletBinding()]
param(
  [string]$Version = "",
  [string]$InstallDir = "$env:LOCALAPPDATA\Programs\Assistant",
  [switch]$AddToPath = $true,
  [switch]$StartupShortcut,
  [switch]$Uninstall
)
$ErrorActionPreference = "Stop"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$Repo = "assistant-labs/assistant"

function Write-Step { param($msg) Write-Host "==> $msg" -ForegroundColor Cyan }
function Write-Warn { param($msg) Write-Host "[!] $msg" -ForegroundColor Yellow }
function Die { param($msg) Write-Host "[x] $msg" -ForegroundColor Red; exit 1 }

function Get-LatestVersion {
  if ($Version) { return $Version }
  try {
    $rel = Invoke-RestMethod "https://api.github.com/repos/$Repo/releases/latest" -TimeoutSec 20
    return $rel.tag_name.TrimStart("v")
  } catch {
    return (Invoke-WebRequest "https://get.assistant.dev/latest.txt" -UseBasicParsing).Content.Trim()
  }
}

function Assert-Hash {
  param([string]$File, [string]$Url)
  $expected = (Invoke-WebRequest "$Url.sha256" -UseBasicParsing).Content.Split()[0]
  $actual = (Get-FileHash $File -Algorithm SHA256).Hash.ToLower()
  if ($actual -ne $expected.ToLower()) { Die "checksum mismatch: $actual != $expected" }
  Write-Step "checksum OK"
}

function Uninstall-Assistant {
  $exe = Join-Path $InstallDir "Assistant.exe"
  if (Test-Path $exe) {
    Get-Process Assistant -ErrorAction SilentlyContinue | Stop-Process -Force
    Start-Sleep 1
  }
  Remove-Item $InstallDir -Recurse -Force -ErrorAction SilentlyContinue
  $startup = Join-Path ([Environment]::GetFolderPath("Startup")) "Assistant.lnk"
  Remove-Item $startup -Force -ErrorAction SilentlyContinue
  $reg = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\Assistant"
  Remove-Item $reg -Recurse -Force -ErrorAction SilentlyContinue
  Write-Step "已卸载（用户数据保留在 $env:LOCALAPPDATA\Assistant）"
}

function Install-Assistant {
  $v = Get-LatestVersion
  if (-not $v) { Die "无法获取版本号" }
  Write-Step "installing Assistant $v"

  $tmp = Join-Path $env:TEMP ("assistant-install-" + [Guid]::NewGuid())
  New-Item -ItemType Directory $tmp | Out-Null
  try {
    $url = "https://github.com/$Repo/releases/download/v$v/Assistant-Setup-$v.exe"
    $setup = Join-Path $tmp "setup.exe"
    Write-Step "downloading $url"
    Invoke-WebRequest $url -OutFile $setup -UseBasicParsing
    Assert-Hash -File $setup -Url $url

    # 检查 Authenticode 签名，拒绝未签名的产物
    $sig = Get-AuthenticodeSignature $setup
    if ($sig.Status -ne "Valid") { Die "签名无效: $($sig.Status)" }
    if ($sig.SignerCertificate.Subject -notlike "*Assistant Labs*") {
      Die "签名者不符: $($sig.SignerCertificate.Subject)"
    }

    Write-Step "running silent installer"
    $p = Start-Process $setup -ArgumentList "/S", "/D=$InstallDir" -Wait -PassThru
    if ($p.ExitCode -ne 0) { Die "安装程序返回 $($p.ExitCode)" }
  } finally {
    Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue
  }

  if ($AddToPath) {
    $userPath = [Environment]::GetEnvironmentVariable("Path", "User")
    if ($userPath -notlike "*$InstallDir*") {
      [Environment]::SetEnvironmentVariable("Path", "$userPath;$InstallDir", "User")
      $env:Path += ";$InstallDir"
      Write-Step "已加入用户 PATH（新开的终端生效）"
    }
  }

  if ($StartupShortcut) {
    $ws = New-Object -ComObject WScript.Shell
    $lnk = $ws.CreateShortcut((Join-Path ([Environment]::GetFolderPath("Startup")) "Assistant.lnk"))
    $lnk.TargetPath = Join-Path $InstallDir "Assistant.exe"
    $lnk.Arguments = "--minimized"
    $lnk.Save()
    Write-Step "已创建开机启动快捷方式"
  }

  Write-Step "完成。运行 'Assistant.exe --version' 验证"
}

if ($Uninstall) { Uninstall-Assistant } else { Install-Assistant }
