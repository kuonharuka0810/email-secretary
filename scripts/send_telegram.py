"""Send one text message to the owner's Telegram chat (for scheduled reports).

Usage:  python -I scripts/send_telegram.py message.txt   (UTF-8 file, preferred)
        python -I scripts/send_telegram.py < message.txt

Reads the text from the file argument, else stdin (UTF-8). Token and chat id come from secretary.env
in the repo root, never from the command line. Prints OK or FAILED (with only
the exception type, since urllib errors can contain the token URL).
Exit code 0 on success, 1 on failure.
"""

import json
import sys
import urllib.request
from pathlib import Path

MAX_CHARS = 4000  # Telegram limit is 4096


def read_env(path: Path) -> dict:
    env = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        env[key.strip()] = value.strip().strip('"').strip("'")
    return env


def main() -> int:
    env = read_env(Path(__file__).resolve().parent.parent / "secretary.env")
    token, chat_id = env.get("TELEGRAM_BOT_TOKEN", ""), env.get("TELEGRAM_CHAT_ID", "")
    if not token or not chat_id:
        print("FAILED: TELEGRAM_BOT_TOKEN/CHAT_ID not set")
        return 1
    # Prefer a UTF-8 file path argument: piping through PowerShell 5.1 can mangle Chinese.
    raw = Path(sys.argv[1]).read_bytes() if len(sys.argv) > 1 else sys.stdin.buffer.read()
    text = raw.decode("utf-8", errors="replace").strip()
    if not text:
        print("FAILED: empty message")
        return 1
    if len(text) > MAX_CHARS:
        text = text[: MAX_CHARS - 1] + "…"
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data=json.dumps({"chat_id": chat_id, "text": text}).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            resp.read()
    except Exception as exc:  # noqa: BLE001
        print(f"FAILED: {type(exc).__name__}")
        return 1
    print("OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
