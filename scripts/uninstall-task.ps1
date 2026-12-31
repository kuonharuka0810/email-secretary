# 停止並移除秘書的自動啟動。
#
#   powershell -ExecutionPolicy Bypass -File scripts\uninstall-task.ps1

$TaskName = "AlwaysOnSecretary"
Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
Write-Host "已移除「$TaskName」。"
