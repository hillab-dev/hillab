# Registers run-hillab.cmd, in this folder, as a scheduled task that starts at boot under your
# own account (S4U: no stored password, signed in or not). Run it from PowerShell in the folder
# that holds run-hillab.cmd, agent.env and lab\:
#
#   powershell -ExecutionPolicy Bypass -File .\install-task.ps1

param([string]$TaskName = "HIL Lab agent")
$dir = $PSScriptRoot
$action = New-ScheduledTaskAction -Execute $env:ComSpec -Argument "/c `"$dir\run-hillab.cmd`"" -WorkingDirectory $dir
$trigger = New-ScheduledTaskTrigger -AtStartup
$settings = New-ScheduledTaskSettingsSet -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
  -ExecutionTimeLimit ([TimeSpan]::Zero) -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
$principal = New-ScheduledTaskPrincipal -UserId (whoami) -LogonType S4U -RunLevel Limited
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger `
  -Settings $settings -Principal $principal
Start-ScheduledTask -TaskName $TaskName
