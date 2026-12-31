"""Memory files: small Markdown documents that outlive any single run.

Three files load on every run (see ALWAYS_LOADED); everything else under
notes/ and progress/ is read on demand through the memory tools.
"""

from __future__ import annotations

import re

from .store import Store

INSTRUCTIONS = "instructions.md"
INDEX = "index.md"
REPORTED = "reported.md"
ALWAYS_LOADED = [INSTRUCTIONS, INDEX, REPORTED]

MAX_FILE_CHARS = 20_000
REPORTED_KEEP_LINES = 50

_PATH_RE = re.compile(r"^[a-z0-9][a-z0-9_\-]*(/[a-z0-9][a-z0-9_\-]*)*\.md$")

DEFAULT_INSTRUCTIONS = """# 使用者指示

- 用繁體中文回覆。
- 時區為 Asia/Taipei。
- 提醒要簡短，一封信講一件事。
- 我交代的事情若到期仍沒回覆，隔一段合理時間再追問一次，不要一直催。
"""

DEFAULT_INDEX = """# 記憶索引

- notes/：關於使用者的筆記（偏好、習慣、更正）
- progress/：進行中的待辦，一件事一個檔案
"""


class MemoryPathError(ValueError):
    pass


def check_path(path: str) -> str:
    path = path.strip()
    if len(path) > 200 or not _PATH_RE.match(path):
        raise MemoryPathError("路徑需為小寫英數、底線或連字號組成的 .md 檔，例如 notes/preferences.md")
    return path


def ensure_defaults(store: Store) -> None:
    if store.read_memory(INSTRUCTIONS) is None:
        store.write_memory(INSTRUCTIONS, DEFAULT_INSTRUCTIONS)
    if store.read_memory(INDEX) is None:
        store.write_memory(INDEX, DEFAULT_INDEX)


def load_core(store: Store) -> str:
    blocks = []
    for path in ALWAYS_LOADED:
        content = store.read_memory(path) or "（空）"
        blocks.append(f'<file path="{path}">\n{content.strip()}\n</file>')
    return "\n".join(blocks)


def append_reported(store: Store, when_local: str, subject: str, body: str) -> None:
    """Log what was told to the user so later runs don't repeat it."""
    summary = " ".join(body.split())[:120]
    line = f"- {when_local}｜{subject}｜{summary}"
    current = store.read_memory(REPORTED) or "# 已告知使用者的內容（最新在下）\n"
    header, *lines = current.rstrip("\n").split("\n")
    lines = [ln for ln in lines if ln.strip()] + [line]
    store.write_memory(REPORTED, "\n".join([header, *lines[-REPORTED_KEEP_LINES:]]) + "\n")
