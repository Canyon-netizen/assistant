# install.ps1 — Windows 一键安装脚本（E-032）
# 用法：irm https://.../install.ps1 | iex
$ErrorActionPreference = "Stop"

$AppName = "research-assistant"
$AppVersion = if ($env:APP_VERSION) { $env:APP_VERSION } else { "1.0.0" }
$InstallDir = if ($env:INSTALL_DIR) { $env:INSTALL_DIR } else { "$env:LOCALAPPDATA\$AppName" }
$BinDir = if ($env:BIN_DIR) { $env:BIN_DIR } else { "$env:LOCALAPPDATA\Microsoft\WindowsApps" }
$LogFile = if ($env:LOG_FILE) { $env:LOG_FILE } else { "$env:TEMP\$AppName-install.log" }

function Write-Log {
    param([string]$Message)
    $ts = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
    "[$ts] $Message" | Tee-Object -FilePath $LogFile -Append
}

Write-Log "Starting $AppName $AppVersion installation on Windows"

# 检查 Python
try {
    $py = Get-Command python -ErrorAction Stop
    Write-Log "Found Python: $($py.Source)"
} catch {
    Write-Log "ERROR: Python not found. Please install Python 3.9+ first."
    exit 1
}

# 创建目录
New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null

# 安装 Python 包
Write-Log "Installing Python package..."
& python -m pip install --upgrade pip
& python -m pip install -e .

# 创建启动脚本
$wrapper = @"
@echo off
python -m app.app %*
"@
$wrapperPath = Join-Path $BinDir "$AppName.cmd"
Set-Content -Path $wrapperPath -Value $wrapper -Encoding ASCII

Write-Log "Installation complete."
Write-Log "Run: $wrapperPath"
Write-Log "Log: $LogFile"