# 部署到 Google Cloud

整套使用 Cloud Run、Firestore、Cloud Scheduler 和 Secret Manager，以個人用量來說應該都在免費額度內。額度以[官方頁面](https://cloud.google.com/free)為準。Claude API 的用量另外計費。

## 0. 準備

- 一個 Google Cloud 專案，並已綁定帳單帳戶（使用免費額度也需要綁定）。
- 已安裝並登入 [gcloud CLI](https://cloud.google.com/sdk/docs/install)。
- 一組 Anthropic API key。
- **秘書專用的 Gmail 帳號**（建議另外開一個，不要用你自己的信箱）：
  1. 開啟兩步驟驗證。
  2. 到 Google 帳戶的「應用程式密碼」建立一組密碼，這就是下面的 `MAIL_PASSWORD`。
  3. 確認 Gmail 設定裡的 IMAP 已啟用。

接著設定變數：

```bash
PROJECT=你的專案ID
REGION=asia-east1
OWNER_EMAIL=你自己的信箱
AGENT_EMAIL=秘書的Gmail
gcloud config set project $PROJECT
```

## 1. 啟用 API

```bash
gcloud services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com \
  firestore.googleapis.com secretmanager.googleapis.com cloudscheduler.googleapis.com
```

## 2. 建立 Firestore

免費額度只適用於名稱為 `(default)` 的資料庫。

```bash
gcloud firestore databases create --location=$REGION
```

## 3. 存放密鑰

```bash
printf %s "$ANTHROPIC_API_KEY" | gcloud secrets create anthropic-api-key --data-file=-
printf %s "Gmail應用程式密碼" | gcloud secrets create mail-password --data-file=-
```

## 4. 服務帳戶

```bash
gcloud iam service-accounts create secretary-run --display-name="secretary runtime"
gcloud iam service-accounts create secretary-scheduler --display-name="secretary scheduler"

RUN_SA=secretary-run@$PROJECT.iam.gserviceaccount.com
SCHED_SA=secretary-scheduler@$PROJECT.iam.gserviceaccount.com

gcloud projects add-iam-policy-binding $PROJECT --member=serviceAccount:$RUN_SA --role=roles/datastore.user
for s in anthropic-api-key mail-password; do
  gcloud secrets add-iam-policy-binding $s --member=serviceAccount:$RUN_SA --role=roles/secretmanager.secretAccessor
done
```

## 5. 部署 Cloud Run

服務設定為需要驗證，只有排程器能呼叫。`--max-instances 1` 是為了避免多個執行個體同時跑；就算同時跑，程式裡的鎖也只會讓一個 worker 執行。

```bash
gcloud run deploy secretary --source . --region $REGION \
  --service-account $RUN_SA --no-allow-unauthenticated \
  --max-instances 1 --timeout 600 \
  --set-env-vars OWNER_EMAIL=$OWNER_EMAIL,AGENT_EMAIL=$AGENT_EMAIL,TIMEZONE=Asia/Taipei \
  --set-secrets ANTHROPIC_API_KEY=anthropic-api-key:latest,MAIL_PASSWORD=mail-password:latest

URL=$(gcloud run services describe secretary --region $REGION --format='value(status.url)')
gcloud run services add-iam-policy-binding secretary --region $REGION \
  --member=serviceAccount:$SCHED_SA --role=roles/run.invoker
```

## 6. 每分鐘的排程

```bash
gcloud scheduler jobs create http secretary-tick --location $REGION \
  --schedule="* * * * *" --uri="$URL/tick" --http-method=POST \
  --oidc-service-account-email=$SCHED_SA --oidc-token-audience="$URL" \
  --attempt-deadline=600s
```

## 7. 試試看

用 `OWNER_EMAIL` 寄一封信給秘書，例如「明天早上九點提醒我繳電話費」，大約一分鐘內會收到確認信。

查看紀錄：

```bash
gcloud run services logs read secretary --region $REGION --limit 50
```

每次執行的結果、token 用量和錯誤，都記錄在 Firestore 的 `users/owner/runs`。

## 環境變數

| 變數 | 預設值 | 說明 |
| --- | --- | --- |
| `OWNER_EMAIL` | 必填 | 只接受這個信箱寄來的信 |
| `AGENT_EMAIL` | 必填 | 秘書的信箱 |
| `MAIL_PASSWORD` | 必填 | 秘書信箱的應用程式密碼 |
| `ANTHROPIC_API_KEY` | 必填 | |
| `TIMEZONE` | `Asia/Taipei` | |
| `MODEL` | `claude-opus-5-5` | |
| `EFFORT` | `medium` | `low` 可以再省一些 token |
| `IMAP_HOST`、`SMTP_HOST`、`SMTP_PORT` | Gmail | 其他信箱服務可以改這三個 |
| `REQUIRE_SENDER_AUTH` | `true` | 拒收收信伺服器沒有確認寄件網域屬實的信（看 DMARC；網域沒設 DMARC 時，看同網域的 SPF 或 DKIM） |
