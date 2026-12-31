# 把 secretary.db（在 DATA_DIR，預設 data）安全地複製一份，上傳到 Cloud Storage（secretary.env 的 BACKUP_BUCKET）。
# 程式執行中也能備份：用 SQLite 的 backup API 取得一致的快照。
#
#   powershell -ExecutionPolicy Bypass -File scripts\backup-db.ps1

$ErrorActionPreference = "Stop"
$Repo = Split-Path -Parent $PSScriptRoot
$EnvFile = Join-Path $Repo "secretary.env"
$Python = Join-Path $Repo ".venv\Scripts\python.exe"
$Gcloud = Join-Path $env:LOCALAPPDATA "Google\Cloud SDK\google-cloud-sdk\bin\gcloud.cmd"
if (-not (Test-Path $Gcloud)) { $Gcloud = "gcloud" }

$Bucket = (Get-Content $EnvFile -Encoding utf8 | Where-Object { $_ -match '^BACKUP_BUCKET=' }) -replace '^BACKUP_BUCKET=', ''
$Bucket = "$Bucket".Trim()
if (-not $Bucket) { throw "secretary.env 沒有設定 BACKUP_BUCKET。" }

# 位置要和秘書用的一致（app\config.py）：先看環境變數，再看 secretary.env，都沒有就是 data。相對路徑從專案資料夾算起。
$DataDir = $env:DATA_DIR
if (-not $DataDir) {
    $DataDir = "data"
    $Line = Get-Content $EnvFile -Encoding utf8 | Where-Object { $_ -match '^\s*DATA_DIR\s*=' } | Select-Object -First 1
    if ($Line) { $DataDir = ($Line -replace '^\s*DATA_DIR\s*=', '').Trim().Trim('"').Trim("'") }
}
$Database = [System.IO.Path]::Combine($Repo, $DataDir, "secretary.db")
# SQLite 開不存在的檔案會自己建一個空的，備份看起來會像成功。
if (-not (Test-Path -LiteralPath $Database -PathType Leaf)) { throw "找不到資料庫 $Database，沒有備份。請檢查 secretary.env 的 DATA_DIR。" }

$BackupDir = Join-Path $Repo "data\backup"
New-Item -ItemType Directory -Force $BackupDir | Out-Null
$Stamp = Get-Date -Format "yyyyMMdd-HHmmss"
$Snapshot = Join-Path $BackupDir "secretary-$Stamp.db"

& $Python -c "import sqlite3,sys; s=sqlite3.connect(sys.argv[1]); d=sqlite3.connect(sys.argv[2]); s.backup(d); d.close(); s.close()" $Database $Snapshot
if ($LASTEXITCODE -ne 0) { throw "建立資料庫快照失敗。" }

& $Gcloud storage cp $Snapshot "gs://$Bucket/secretary-$Stamp.db" --quiet
if ($LASTEXITCODE -ne 0) { throw "上傳到 gs://$Bucket 失敗。" }

# 本機只留最近 7 份快照；雲端的舊備份由桶的生命週期規則刪除。
Get-ChildItem $BackupDir -Filter "secretary-*.db" | Sort-Object Name -Descending | Select-Object -Skip 7 | Remove-Item
Add-Content -Encoding utf8 (Join-Path $Repo "data\backup.log") "$(Get-Date -Format s) uploaded gs://$Bucket/secretary-$Stamp.db"
