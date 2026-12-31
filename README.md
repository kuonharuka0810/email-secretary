# email-secretary

用 Email 溝通的個人待辦與提醒秘書。你寄信交代事情，它會記下來，到時間寄信提醒你；你沒回覆，它也會照約定追問。

> **English**: A personal reminder secretary you talk to by email. It stores what you ask, reminds you on time and follows up if you do not answer. Runs on Windows with a Claude subscription (Claude Code), or on Google Cloud with the Anthropic API. The docs and the messages it sends are in Traditional Chinese.

設計依照〈[Building always-on agents](https://claude.com/resources/articles/building-always-on-agents)〉的五個元件。有兩種執行方式：

| | 本機版 | 雲端版 |
| --- | --- | --- |
| 在哪裡跑 | 你的 Windows 電腦，開機登入後自動在背景執行 | Google Cloud（Cloud Run + Firestore + Cloud Scheduler） |
| 大腦 | Claude Code（`claude -p`），用你的 Claude 訂閱 | Messages API，需要 Anthropic API 額度 |
| 何時醒來 | 新信一到（IMAP IDLE）或計時器到期 | Cloud Scheduler 每分鐘 tick |
| 說明 | [docs/LOCAL.md](docs/LOCAL.md) | [docs/DEPLOY.md](docs/DEPLOY.md) |

兩種版本共用同一套事件收件匣、計時器、記憶與工具（`app/toolbox.py`）。

## 運作方式

每次 tick 依序做三件事（雲端版由 Cloud Scheduler 每分鐘呼叫 `POST /tick`；本機版由 `app/daemon.py` 在有新信或計時器到期時執行）：

1. **收信**：用 IMAP 讀取秘書信箱的新信，只收你本人寄來、而且收信伺服器確認寄件網域屬實（DMARC，或同網域的 SPF、DKIM）的信，寫進事件收件匣（依 Message-ID 去重），存好才標成已讀，所以途中斷線不會漏信。
2. **觸發計時器**：把到期的計時器變成收件匣事件。一次性的提醒標記為完成，週期性的排程推進到下一次。
3. **執行代理**：有待處理的事件才取得單一 worker 的鎖。同一封信件串的事件會合併成一次執行。

沒有事件時不會呼叫 Claude，也不會寫入資料庫。

| 文章的元件 | 這裡的實作 |
| --- | --- |
| 事件收件匣 | `events`（雲端用 Firestore，本機用 SQLite），以來源 ID 去重，狀態為 pending、processing、done、failed |
| 計時器 | `timers`，代理用 `set_timer` 設定一次性提醒（`at`）或週期排程（`cron`） |
| 記憶 | `memory`：`instructions.md`、`index.md`、`reported.md` 每次都會載入，`notes/` 與 `progress/` 視需要讀取 |
| 權限 | 代理只能用 8 個工具，信件只寄給你本人，每次執行最多寄 3 封 |
| 寄件匣 | `send_email` 工具，會回覆在同一個信件串 |

Session 依 Email 信件串對應：你回覆秘書的信時，會接續同一段對話（本機版用 `claude --resume` 接續 Claude Code 的 session）。對話太長時會改開新的 session，但仍回覆在同一個信件串。

雲端版模型預設為 `claude-opus-5-5`，effort 設為 `medium`，並開啟 prompt caching 和伺服器端的拒答備援（`fallbacks: "default"`）。

## 在本機試用

不需要 Google Cloud 或信箱。本機版的試跑方式見 [docs/LOCAL.md](docs/LOCAL.md) 第 5 步。用 Anthropic API key 也可以這樣試：

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
ANTHROPIC_API_KEY=... python -m app.local
```

直接輸入訊息就等於寄信給秘書。用 `/wait 60` 可以讓時間快轉 60 分鐘，藉此觸發計時器。

## 測試

```bash
python -m pytest -q
```

測試使用假的模型、假的 Claude Code、假的信箱，資料庫用記憶體和 SQLite 各跑一次，不會呼叫任何 API。

## 部署

- 本機（Windows）：見 [docs/LOCAL.md](docs/LOCAL.md)。
- Google Cloud：見 [docs/DEPLOY.md](docs/DEPLOY.md)。

## 尚未包含（後續階段）

- 外部 webhook 事件來源
- 憑證 proxy，以及需要核准才能執行的動作
- 用 eval 調整通知量
- 定期整理記憶（dreaming）

## 使用前要知道

- 這是個人專案，不保證回覆問題或持續更新，也和 Anthropic、Google、Telegram 沒有關係。
- 信件內容會送到 Claude 處理。開啟 Telegram 轉傳後，回覆和提醒也會經過 Telegram。
- 只有收信伺服器確認過寄件網域的信才會被接受，請不要關掉 `REQUIRE_SENDER_AUTH`。能用你信箱寄信的人，就能對秘書下指令。
- `secretary.env` 和 `data/` 含有密碼與信件內容，已列入 `.gitignore`，不要提交。
- 繳費通知、GitHub PR 監看、Telegram、雲端備份都是選用功能，不設定就不會啟動。

## 授權

[MIT](LICENSE)
