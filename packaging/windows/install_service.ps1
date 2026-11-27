# Windows Service Installation Script for Assistant
# Supports: install, uninstall, start, stop, status
# Requires: Administrator privileges for install/uninstall

param(
    [Parameter(Position=0)]
    [ValidateSet("install", "uninstall", "start", "stop", "status")]
    [string]$Action = "status"
)

$ErrorActionPreference = "Stop"

# Configuration
$ServiceName = "AssistantService"
$DisplayName = "Assistant Service"
$Description = "Assistant - Local AI Research Assistant Service"

# Try multiple possible exe paths
$PossiblePaths = @(
    "$env:LOCALAPPDATA\Programs\Assistant\AssistantService.exe",
    "$env:ProgramFiles\Assistant\AssistantService.exe",
    "$PSScriptRoot\AssistantService.exe"
)

$ExePath = $null
foreach ($path in $PossiblePaths) {
    if (Test-Path $path) {
        $ExePath = $path
        break
    }
}

# Graceful degradation on non-Windows
if ($IsMacOS -or $IsLinux) {
    Write-Host "==========================================="
    Write-Host "  Assistant Service Management (Info)"
    Write-Host "==========================================="
    Write-Host ""
    Write-Host "This script is designed for Windows."
    Write-Host "On macOS/Linux, the application runs as a desktop app."
    Write-Host ""
    Write-Host "To manage the service on Windows:"
    Write-Host "  ./install_service.ps1 install   - Install as Windows Service"
    Write-Host "  ./install_service.ps1 uninstall - Remove Windows Service"
    Write-Host "  ./install_service.ps1 start     - Start the service"
    Write-Host "  ./install_service.ps1 stop      - Stop the service"
    Write-Host "  ./install_service.ps1 status    - Check service status"
    Write-Host ""
    Write-Host "Service Name: $ServiceName"
    Write-Host "Expected Exe: $($PossiblePaths[0])"
    Write-Host ""
    exit 0
}

function Test-Admin {
    $currentUser = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($currentUser)
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Install-Service {
    if (-not (Test-Admin)) {
        Write-Error "Administrator privileges required. Please run as Administrator."
        exit 1
    }

    if ($null -eq $ExePath) {
        Write-Error "AssistantService.exe not found. Searched in:"
        foreach ($path in $PossiblePaths) {
            Write-Error "  - $path"
        }
        exit 1
    }

    # Check if service already exists
    $existingService = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
    if ($existingService) {
        Write-Host "Service '$ServiceName' already exists. Stopping and removing..."
        Stop-Service -Name $ServiceName -Force -ErrorAction SilentlyContinue
        sc.exe delete $ServiceName
        Start-Sleep -Seconds 2
    }

    # Create the service with auto start
    Write-Host "Creating service '$ServiceName'..."
    sc.exe create $ServiceName binPath= `"$ExePath`" start= auto

    # Set failure actions (restart/5000/restart/10000/restart/30000)
    Write-Host "Configuring failure actions..."
    sc.exe failure $ServiceName reset= 86400 actions= restart/5000/restart/10000/restart/30000

    # Set description
    Write-Host "Setting service description..."
    sc.exe description $ServiceName $Description

    # Set display name
    Write-Host "Setting display name..."
    sc.exe config $ServiceName DisplayName= $DisplayName

    # Start the service
    Write-Host "Starting service..."
    Start-Service -Name $ServiceName

    Write-Host ""
    Write-Host "Service '$ServiceName' installed and started successfully!" -ForegroundColor Green
}

function Uninstall-Service {
    if (-not (Test-Admin)) {
        Write-Error "Administrator privileges required. Please run as Administrator."
        exit 1
    }

    $service = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
    if (-not $service) {
        Write-Host "Service '$ServiceName' is not installed."
        exit 0
    }

    Write-Host "Stopping service..."
    Stop-Service -Name $ServiceName -Force -ErrorAction SilentlyContinue

    Write-Host "Deleting service..."
    sc.exe delete $ServiceName

    Write-Host ""
    Write-Host "Service '$ServiceName' uninstalled successfully!" -ForegroundColor Green
}

function Start-Service-Cmd {
    if (-not (Test-Admin)) {
        Write-Error "Administrator privileges required. Please run as Administrator."
        exit 1
    }

    $service = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
    if (-not $service) {
        Write-Error "Service '$ServiceName' is not installed."
        exit 1
    }

    Start-Service -Name $ServiceName
    Write-Host "Service '$ServiceName' started." -ForegroundColor Green
}

function Stop-Service-Cmd {
    if (-not (Test-Admin)) {
        Write-Error "Administrator privileges required. Please run as Administrator."
        exit 1
    }

    $service = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
    if (-not $service) {
        Write-Error "Service '$ServiceName' is not installed."
        exit 1
    }

    Stop-Service -Name $ServiceName -Force
    Write-Host "Service '$ServiceName' stopped." -ForegroundColor Green
}

function Get-Service-Status {
    $service = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue

    Write-Host "==========================================="
    Write-Host "  Assistant Service Status"
    Write-Host "==========================================="
    Write-Host ""

    if (-not $service) {
        Write-Host "Service Name: $ServiceName" -ForegroundColor Yellow
        Write-Host "Status: Not Installed"
        Write-Host ""
        Write-Host "To install: .\install_service.ps1 install"
        return
    }

    Write-Host "Service Name:  $ServiceName"
    Write-Host "Display Name:  $($service.DisplayName)"
    Write-Host "Status:        $($service.Status)"
    Write-Host "Start Type:    $($service.StartType)"
    Write-Host ""

    if ($null -ne $ExePath) {
        Write-Host "Executable:    $ExePath" -ForegroundColor Green
    } else {
        Write-Host "Executable:    Not found" -ForegroundColor Yellow
    }

    # Get more details via sc.exe
    $scQuery = sc.exe query $ServiceName
    if ($LASTEXITCODE -eq 0) {
        Write-Host ""
        Write-Host "Additional Info:"
        foreach ($line in $scQuery) {
            if ($line -match "^\s+(\S+)") {
                $key = $matches[1].TrimEnd(':')
                if ($key -and $key.Length -gt 0) {
                    Write-Host "  $key"
                }
            }
        }
    }
}

# Main execution
switch ($Action) {
    "install"   { Install-Service }
    "uninstall" { Uninstall-Service }
    "start"     { Start-Service-Cmd }
    "stop"      { Stop-Service-Cmd }
    "status"    { Get-Service-Status }
}
