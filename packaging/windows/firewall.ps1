# Firewall Rule Management Script for Assistant Local Server
# Manages inbound firewall rule for the local server port
# Requires: Administrator privileges

param(
    [Parameter(Position=0)]
    [ValidateSet("Add", "Remove", "Test")]
    [string]$Action = "Test",

    [Parameter(Position=1)]
    [int]$Port = 8765,

    [string]$RuleName = "Assistant Local Server"
)

$ErrorActionPreference = "Stop"

# Graceful degradation on non-Windows
if ($IsMacOS -or $IsLinux) {
    Write-Host "==========================================="
    Write-Host "  Assistant Firewall Management (Info)"
    Write-Host "==========================================="
    Write-Host ""
    Write-Host "This script is designed for Windows."
    Write-Host "On macOS/Linux, use the built-in firewall:"
    Write-Host "  macOS: sudo /usr/libexec/ApplicationFirewall/socketfilterfw"
    Write-Host "  Linux: sudo ufw allow $Port/tcp"
    Write-Host ""
    Write-Host "To manage firewall on Windows:"
    Write-Host "  ./firewall.ps1 -Action Add      - Add firewall rule"
    Write-Host "  ./firewall.ps1 -Action Remove  - Remove firewall rule"
    Write-Host "  ./firewall.ps1 -Action Test    - Check if rule exists"
    Write-Host "  ./firewall.ps1 -Action Add -Port 8080 - Use custom port"
    Write-Host ""
    Write-Host "Configuration:"
    Write-Host "  Rule Name: $RuleName"
    Write-Host "  Port: $Port"
    Write-Host "  Protocol: TCP"
    Write-Host "  Profile: Private"
    Write-Host ""
    exit 0
}

# Check for admin privileges using ctypes
function Test-Admin {
    try {
        $currentUser = [Security.Principal.WindowsIdentity]::GetCurrent()
        $principal = New-Object Security.Principal.WindowsPrincipal($currentUser)
        return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    }
    catch {
        # Fallback: try using net session
        $result = [System.Diagnostics.Process]::Start("cmd.exe", "/c net session 2>&1")
        if ($result -and $result.ExitCode -eq 0) {
            return $true
        }
        return $false
    }
}

function Test-RuleExists {
    $rule = Get-NetFirewallRule -DisplayName $RuleName -ErrorAction SilentlyContinue
    return $null -ne $rule
}

function Add-FirewallRule {
    if (-not (Test-Admin)) {
        Write-Error "Administrator privileges required. Please run as Administrator."
        exit 1
    }

    if (Test-RuleExists) {
        Write-Host "Firewall rule '$RuleName' already exists." -ForegroundColor Yellow
        Write-Host "Removing existing rule and recreating..."
        Remove-FirewallRule
    }

    Write-Host "Adding firewall rule '$RuleName'..."
    Write-Host "  Port: $Port"
    Write-Host "  Protocol: TCP"
    Write-Host "  Profile: Private"

    # Add the firewall rule
    New-NetFirewallRule -DisplayName $RuleName `
        -Direction Inbound `
        -Protocol TCP `
        -LocalPort $Port `
        -Profile Private `
        -Action Allow `
        -Description "Allow incoming connections for Assistant Local Server"

    Write-Host ""
    Write-Host "Firewall rule '$RuleName' added successfully!" -ForegroundColor Green
    Write-Host "  Port $Port is now open for Private networks."
}

function Remove-FirewallRule {
    if (-not (Test-Admin)) {
        Write-Error "Administrator privileges required. Please run as Administrator."
        exit 1
    }

    if (-not (Test-RuleExists)) {
        Write-Host "Firewall rule '$RuleName' does not exist." -ForegroundColor Yellow
        return
    }

    Write-Host "Removing firewall rule '$RuleName'..."
    Remove-NetFirewallRule -DisplayName $RuleName

    Write-Host "Firewall rule '$RuleName' removed successfully!" -ForegroundColor Green
}

function Test-FirewallRule {
    $exists = Test-RuleExists

    Write-Host "==========================================="
    Write-Host "  Assistant Firewall Rule Status"
    Write-Host "==========================================="
    Write-Host ""
    Write-Host "Rule Name: $RuleName"
    Write-Host "Port:      $Port"
    Write-Host "Protocol:  TCP"
    Write-Host "Profile:   Private"
    Write-Host ""

    if ($exists) {
        Write-Host "Status:    EXISTS" -ForegroundColor Green
        Write-Host ""

        # Show rule details
        $rule = Get-NetFirewallRule -DisplayName $RuleName
        $portFilter = Get-NetFirewallPortFilter -AssociatedNetFirewallRule $rule

        Write-Host "Rule Details:"
        Write-Host "  Enabled:    $($rule.Enabled)"
        Write-Host "  Direction:  $($rule.Direction)"
        Write-Host "  Action:     $($rule.Action)"
        Write-Host "  Local Port: $($portFilter.LocalPort)"
    }
    else {
        Write-Host "Status: NOT CONFIGURED" -ForegroundColor Yellow
        Write-Host ""
        Write-Host "To add the rule, run:"
        Write-Host "  .\firewall.ps1 -Action Add"
    }
}

# Main execution
switch ($Action) {
    "Add"   { Add-FirewallRule }
    "Remove" { Remove-FirewallRule }
    "Test"  { Test-FirewallRule }
}
