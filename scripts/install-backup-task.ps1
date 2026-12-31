# 在工作排程器登記每日備份（每天 20:30；電腦當時沒開，下次開機後補做）。
#
#   powershell -ExecutionPolicy Bypass -File scripts\install-backup-task.ps1

$ErrorActionPreference = "Stop"
$TaskName = "AlwaysOnSecretaryBackup"
$Script = Join-Path $PSScriptRoot "backup-db.ps1"

$Action = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$Script`""
$Trigger = New-ScheduledTaskTrigger -Daily -At "20:30"
$Settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 30)
$Principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger `
    -Settings $Settings -Principal $Principal -Force | Out-Null
Write-Host "已登記「$TaskName」，每天 20:30 備份。記錄：data\backup.log"
