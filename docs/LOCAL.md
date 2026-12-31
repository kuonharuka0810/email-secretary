# 在自己的 Windows 電腦上執行（Claude 訂閱，不需 API 額度）

本機版由一個常駐程式在背景等待事件：

- **新信**：用 IMAP IDLE 和 Gmail 保持連線，信一到，幾秒內就會處理。
- **提醒時間到**：程式睡到下一個計時器到期才醒來。

有事件時才執行一次 `claude -p`，用你登入的 Claude 訂閱，不需要 Anthropic API 額度。Claude Code 在這裡拿不到殼層和檔案工具，只能用秘書的 8 個工具（寄信給你、計時器、記憶檔），由 `app/mcp_server.py` 提供。

資料存在專案資料夾的 `data\secretary.db`（SQLite），記錄檔是 `data\secretary.log`。

## 1. 安裝需要的程式

1. **Python 3.12 以上**：從 <https://www.python.org/downloads/> 安裝，安裝時勾選「Add python.exe to PATH」。
2. **Git for Windows**：從 <https://git-scm.com/download/win> 安裝。Claude Code 在 Windows 上也需要它。
3. **Claude Code**：在 PowerShell 執行

   ```powershell
   irm https://claude.ai/install.ps1 | iex
   ```

   裝好後關掉 PowerShell 再開一個新的，執行 `claude --version` 確認可以用。

4. **登入 Claude 訂閱**：執行 `claude`，依畫面用你的 Claude 帳號（Pro 或 Max）登入，看到對話畫面後輸入 `/exit` 離開。之後秘書會沿用這個登入。

## 2. 下載程式並安裝套件

```powershell
cd $HOME
git clone https://github.com/kuonharuka0810/email-secretary.git
cd email-secretary
py -3 -m venv .venv
.venv\Scripts\pip install -r requirements.txt
```

## 3. 填寫設定

```powershell
copy secretary.env.example secretary.env
notepad secretary.env
```

填入 `OWNER_EMAIL`（你的信箱）、`AGENT_EMAIL`（秘書 Gmail）、`MAIL_PASSWORD`（秘書 Gmail 的應用程式密碼，和雲端版用的是同一組）。其他值可以先不改。

## 4. 先停掉雲端版（沒用過雲端版就跳過）

雲端版和本機版會讀同一個信箱，同時開著會搶信。在 Cloud Shell 執行：

```bash
gcloud scheduler jobs pause secretary-tick --location asia-east1
```

之後想改回雲端版，把 `pause` 換成 `resume` 即可。

## 5. 試跑

在專案資料夾執行（會在前景執行，畫面上看得到記錄）：

```powershell
.venv\Scripts\python -m app.daemon
```

看到 `secretary started` 後，用你的信箱寄一封信給秘書，例如「10 分鐘後提醒我喝水」。幾秒內畫面會出現處理記錄，你會收到確認信，10 分鐘後收到提醒。確認沒問題後按 `Ctrl+C` 停止。

只想檢查設定、不想真的寄信時，把 `secretary.env` 的 `MAIL_TRANSPORT` 改成 `file`，信會寫進 `data\outbox.jsonl`。

## 6. 設定開機自動執行

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install-task.ps1
```

這會在「工作排程器」登記一個叫 `AlwaysOnSecretary` 的工作：

- 每次登入 Windows 後，自動在背景啟動，不會出現視窗。
- 程式若意外結束，每 5 分鐘會檢查一次並重新啟動。已經在跑時不會重複開。

要停用時執行 `scripts\uninstall-task.ps1`。

## 7. 讓電腦保持清醒

電腦睡眠時收不到信，也不會提醒。插電時不睡眠：

```powershell
powercfg /change standby-timeout-ac 0
powercfg /change hibernate-timeout-ac 0
```

螢幕可以照常關閉，不影響秘書。

**注意**：工作在「登入 Windows」後才會啟動。如果電腦重新開機後停在登入畫面，秘書不會執行。需要的話，可以把 Windows 設定成自動登入。

## 常見問題

- **找不到 claude**：在 `secretary.env` 設 `CLAUDE_BIN`，填 `claude.exe` 的完整路徑。可以在 PowerShell 用 `(Get-Command claude).Source` 查到。
- **Claude Code 回報錯誤**：多半是登入過期。在 PowerShell 執行 `claude` 重新登入。
- **看記錄**：`data\secretary.log`。
- **自己寄的信沒反應**：在記錄裡找 `did not confirm the sender`，後面會附上收信伺服器的驗證結果。用 `OWNER_EMAIL` 那個信箱本身的網站或 App 寄信就會通過；經由其他寄信伺服器、只把寄件人改成自己的信會被拒收。
- **用量**：每次處理事件都算在你的 Claude 訂閱用量內。沒有事件時不會呼叫 Claude。

## 選用：提醒也傳到 Telegram

秘書寄給你的每封信（確認信、提醒）都會同時傳一份到 Telegram，Email 照常寄。Telegram 失敗時只記一筆警告，不影響寄信。

1. 在 Telegram 對 `@BotFather` 傳 `/newbot` 建立 bot，記下它給的 token。
2. 對你的 bot 傳 `/start`。
3. 用瀏覽器開 `https://api.telegram.org/bot<token>/getUpdates`，找到 `"chat":{"id":...}` 的數字。
4. 在 `secretary.env` 填 `TELEGRAM_BOT_TOKEN` 和 `TELEGRAM_CHAT_ID`，然後重新啟動秘書（工作排程器裡結束再執行 `AlwaysOnSecretary`）。

## 選用：每日備份資料庫到 Cloud Storage

1. 安裝 Google Cloud CLI 並執行 `gcloud auth login`。
2. 建一個私人的桶，並設定 30 天後自動刪除舊備份：

   ```powershell
   gcloud storage buckets create gs://<桶名稱> --location asia-east1 --uniform-bucket-level-access --public-access-prevention
   gcloud storage buckets update gs://<桶名稱> --lifecycle-file scripts\backup-lifecycle.json
   ```

3. 在 `secretary.env` 填 `BACKUP_BUCKET=<桶名稱>`，先手動跑一次 `scripts\backup-db.ps1`，再執行 `scripts\install-backup-task.ps1` 登記每天 20:30 的備份。

**在新電腦還原**：照本文件 1 到 3 節裝好程式，然後

```powershell
gcloud storage ls gs://<桶名稱>/                       # 找最新的一份
mkdir data
gcloud storage cp gs://<桶名稱>/secretary-<時間>.db data\secretary.db
```

`secretary.env` 有改過 `DATA_DIR` 的話，把 `data` 換成那個資料夾。再照第 5、6 節試跑並登記自動執行。還原前請確認舊電腦的秘書已停止，避免兩台同時讀信。Claude Code 的對話不在備份裡，舊信件串會改開新對話繼續，記憶檔和提醒都還在。

## 選用：繳費通知登記到 Google 日曆

把繳費通知信轉寄給秘書，它會在秘書帳號的 Google 日曆上，於收到信的當天建一個私人全天事件（標題例如「繳費通知：電信公司 500元」），內容記下寄信者、繳費內容、正文寫明的金額和期限，以及原郵件的 Gmail 連結。同一天收到完全相同的通知不會重複登記。

有設定 Telegram 的話，每月 1 號 09:00 秘書會把上個月登記的繳費通知整理成一則訊息傳給你（依期限排序並加總金額，只加單純的台幣金額，外幣、退費等會註明幾筆未計入，不呼叫 Claude）。那天電腦沒開，就在下次啟動後補傳。

1. 在秘書用的 GCP 專案啟用 Calendar API：`gcloud services enable calendar-json.googleapis.com`
2. 在 Google Cloud Console 的「Google Auth Platform」設定同意畫面（目標對象選「外部」），並把應用程式發布為「正式版」，否則授權 7 天後失效。
3. 建立「電腦版應用程式」類型的 OAuth 用戶端，下載 JSON，存成 `data\google-oauth-client.json`。
4. 執行 `.venv\Scripts\python scripts\google_auth.py`，在瀏覽器用秘書的 Gmail 登入並允許（會看到「尚未驗證」，按「進階」繼續）。
5. 在秘書的 `instructions.md` 記憶檔寫下這個固定任務（說明轉寄的繳費通知要用 `add_payment_notice` 記錄），然後重新啟動秘書。

## 選用：監看 GitHub PR 並回報

秘書每 5 分鐘查一次指定 repo 的 PR，有變化時寄一封「GitHub PR 動態」給你（開了 Telegram 轉傳的話也會收到）：新 PR、CI 全部通過或失敗、新的審查或留言、合併、關閉、重新開啟。這部分不呼叫 Claude，不佔訂閱用量。第一次啟動只記錄現況，不會把舊動態全部寄來。

1. 確認 `gh auth status` 顯示已登入（或在 `secretary.env` 填一個只讀權限的 `GITHUB_TOKEN`）。
2. 在 `secretary.env` 填 `GITHUB_REPOS=owner/repo`，多個用逗號分隔；填 `*` 會監看你名下所有未封存的 repo（每輪重新查詢，新建的 repo 也會自動加入，加入後開的 PR 都會回報）。
3. 重新啟動秘書。記錄檔會出現 `GitHub watch started`。

## 選用：用 Telegram 對秘書下指令

設好 Telegram 轉傳（`TELEGRAM_BOT_TOKEN`、`TELEGRAM_CHAT_ID`）後，秘書也會收你傳給 bot 的訊息，當成指令處理，就像寄信給它一樣，例如「明天早上 9 點提醒我繳電費」。在 Telegram 下的指令，回覆也會傳回 Telegram，不寄信。

- 只接受 `TELEGRAM_CHAT_ID` 這個私人聊天傳來的文字訊息，其他人或群組的訊息一律忽略。
- 你轉傳給 bot 的別人的訊息只當資料讀，不會當成你的指令；要它做什麼，請自己再傳一則說明。
- 所有 Telegram 訊息屬於同一段持續的對話。
- 時間到的一般提醒仍照常寄信（並轉傳到 Telegram）。
