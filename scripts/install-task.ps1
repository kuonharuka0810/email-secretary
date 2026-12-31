# 在 Windows 工作排程器登記秘書：登入 Windows 後自動在背景啟動。
# 程式若結束，每 5 分鐘會檢查一次並重新啟動（已在執行時不會重複開）。
#
#   powershell -ExecutionPolicy Bypass -File scripts\install-task.ps1

$ErrorActionPreference = "Stop"
$TaskName = "AlwaysOnSecretary"
$Repo = Split-Path -Parent $PSScriptRoot
$Pythonw = Join-Path $Repo ".venv\Scripts\pythonw.exe"
$EnvFile = Join-Path $Repo "secretary.env"

if (-not (Test-Path $Pythonw)) { throw "找不到 $Pythonw，請先建立 .venv 並安裝套件。" }
if (-not (Test-Path $EnvFile)) { throw "找不到 $EnvFile，請先從 secretary.env.example 複製一份並填好。" }
if (-not (Get-Command claude -ErrorAction SilentlyContinue)) {
    Write-Warning "目前的 PATH 找不到 claude。請確認已安裝 Claude Code，或在 secretary.env 填 CLAUDE_BIN。"
}

$Action = New-ScheduledTaskAction -Execute $Pythonw `
    -Argument "-m app.daemon --env-file `"$EnvFile`"" -WorkingDirectory $Repo

$Trigger = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
# 登入後每 5 分鐘確認一次程式還在跑。
$Trigger.Repetition = (New-ScheduledTaskTrigger -Once -At (Get-Date) `
    -RepetitionInterval (New-TimeSpan -Minutes 5)).Repetition

$Settings = New-ScheduledTaskSettingsSet `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1)

$Principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger `
    -Settings $Settings -Principal $Principal -Force | Out-Null
Start-ScheduledTask -TaskName $TaskName

Write-Host "已登記並啟動「$TaskName」。記錄檔：$Repo\data\secretary.log"
