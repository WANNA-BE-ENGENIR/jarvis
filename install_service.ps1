# Run this script from an elevated PowerShell (Run as Administrator)
# Usage: powershell -ExecutionPolicy Bypass -File C:\jarvis\install_service.ps1

$nssm   = "C:\Users\Uporabnik\AppData\Local\Microsoft\WinGet\Packages\NSSM.NSSM_Microsoft.Winget.Source_8wekyb3d8bbwe\nssm-2.24-101-g897c7ad\win64\nssm.exe"
$bat    = "C:\jarvis\start_task_runner.bat"
$svcName = "JARVIS-TaskRunner"

Write-Host "=== JARVIS Task Runner Service Installer ===" -ForegroundColor Cyan

# Install
Write-Host "`n[1/6] Installing service..." -ForegroundColor Yellow
& $nssm install $svcName $bat
if ($LASTEXITCODE -ne 0) {
    Write-Host "ERROR: install failed (exit $LASTEXITCODE). Is the service already installed?" -ForegroundColor Red
    Write-Host "To remove existing service first, run:  $nssm remove $svcName confirm" -ForegroundColor Yellow
}

# Auto-start
Write-Host "[2/6] Setting auto-start..." -ForegroundColor Yellow
& $nssm set $svcName Start SERVICE_AUTO_START

# Logs
Write-Host "[3/6] Configuring log files..." -ForegroundColor Yellow
& $nssm set $svcName AppStdout "C:\jarvis\task_runner.log"
& $nssm set $svcName AppStderr "C:\jarvis\task_runner_err.log"
& $nssm set $svcName AppRotateFiles 1
& $nssm set $svcName AppRotateBytes 10485760

# Run as your user account so claude CLI and API keys in %USERPROFILE%\.claude\ are accessible
Write-Host "[4/6] Configuring service account..." -ForegroundColor Yellow
Write-Host "      Enter your Windows login password for user 'Uporabnik':" -ForegroundColor Cyan
$pw = Read-Host -AsSecureString "Password"
$bstr = [System.Runtime.InteropServices.Marshal]::SecureStringToBSTR($pw)
$plainPw = [System.Runtime.InteropServices.Marshal]::PtrToStringAuto($bstr)
[System.Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
& $nssm set $svcName ObjectName ".\Uporabnik" $plainPw

# Working directory
& $nssm set $svcName AppDirectory "C:\jarvis"

# Start
Write-Host "[5/6] Starting service..." -ForegroundColor Yellow
& $nssm start $svcName

# Status
Write-Host "[6/6] Checking status..." -ForegroundColor Yellow
Start-Sleep -Seconds 2
& $nssm status $svcName

Write-Host "`nDone. Tail logs with:" -ForegroundColor Green
Write-Host "  Get-Content C:\jarvis\task_runner.log -Tail 20 -Wait" -ForegroundColor Gray
Write-Host "  Get-Content C:\jarvis\task_runner_err.log -Tail 20 -Wait" -ForegroundColor Gray
