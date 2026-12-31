"""One-time sign-in that lets the secretary use its own Google Calendar.

    .venv\\Scripts\\python scripts\\google_auth.py

Needs data\\google-oauth-client.json (an OAuth client of type "Desktop app"
downloaded from Google Cloud Console). A browser opens: sign in with the
secretary's Gmail account and allow access. The token is saved to
data\\google-token.json.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from google_auth_oauthlib.flow import InstalledAppFlow  # noqa: E402

from app.config import load_env_file, load_settings  # noqa: E402
from app.gcal import SCOPES, token_path  # noqa: E402


def main() -> None:
    load_env_file(str(ROOT / "secretary.env"))
    s = load_settings()
    data_dir = ROOT / s.data_dir
    client_file = data_dir / "google-oauth-client.json"
    if not client_file.exists():
        sys.exit(f"找不到 {client_file}，請先從 Google Cloud Console 下載 OAuth 用戶端 JSON 放在這裡。")
    flow = InstalledAppFlow.from_client_secrets_file(str(client_file), SCOPES)
    print(f"瀏覽器會開啟，請用秘書帳號 {s.agent_email} 登入並允許。")
    creds = flow.run_local_server(port=0, login_hint=s.agent_email, prompt="consent", access_type="offline")
    if not creds.refresh_token:
        sys.exit("沒有取得 refresh token，請重試一次。")
    out = token_path(str(data_dir))
    out.write_text(creds.to_json(), encoding="utf-8")

    from google.auth.transport.requests import AuthorizedSession

    resp = AuthorizedSession(creds).get(
        "https://www.googleapis.com/calendar/v3/calendars/primary/events", params={"maxResults": 1}, timeout=30
    )
    resp.raise_for_status()
    owner = resp.json().get("summary", "")
    print(f"完成：已連上 {owner} 的日曆，授權存在 {out}")
    if s.agent_email and owner.lower() != s.agent_email.lower():
        print(f"注意：登入的帳號不是秘書帳號 {s.agent_email}。若要改用秘書帳號，請刪除 {out} 後重跑。")


if __name__ == "__main__":
    main()
