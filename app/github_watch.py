"""Watch pull requests on your GitHub repositories and report what changed.

A background thread polls the GitHub REST API every few minutes. It
reports, in one email per round (Telegram too, when forwarding is on):

- a new PR, a PR merged, closed or reopened
- CI finishing (all check runs passed, or one failed)
- a new review or a new comment

This never calls Claude: the report is built from the API data directly, so
watching costs nothing on your subscription. The first round only records
the current state, so you are not flooded with old activity.

Settings (secretary.env):
    GITHUB_REPOS          owner/repo, comma separated
    GITHUB_TOKEN          optional; without it, `gh auth token` is used
    GITHUB_POLL_SECONDS   default 300
"""

from __future__ import annotations

import json
import logging
import shutil
import subprocess
import threading
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from .config import Settings
from .mail import Mailer

log = logging.getLogger(__name__)

API = "https://api.github.com"
SNIPPET_CHARS = 300
FAILED = {"failure", "cancelled", "timed_out", "action_required", "startup_failure"}

Fetch = Callable[[str], object]


def resolve_token(settings: Settings) -> str:
    if settings.github_token:
        return settings.github_token
    gh = shutil.which("gh")
    if not gh:
        return ""
    try:
        out = subprocess.run(
            [gh, "auth", "token"],
            capture_output=True,
            text=True,
            timeout=30,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return out.stdout.strip() if out.returncode == 0 else ""


def make_fetch(token: str) -> Fetch:
    def fetch(path: str):
        req = urllib.request.Request(
            API + path,
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {token}",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "email-secretary",
            },
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))

    return fetch


def ci_state(check_runs: list[dict]) -> str:
    """'none', 'pending', 'failure' or 'success' for one commit."""
    if not check_runs:
        return "none"
    if any(r.get("status") != "completed" for r in check_runs):
        return "pending"
    if any(r.get("conclusion") in FAILED for r in check_runs):
        return "failure"
    return "success"


def _snippet(text: str | None) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= SNIPPET_CHARS else text[: SNIPPET_CHARS - 1] + "…"


def _pr_state(pr: dict) -> str:
    if pr.get("merged_at"):
        return "merged"
    return pr.get("state", "open")


class PrWatcher:
    """One polling round at a time; state is a JSON-able dict saved between rounds."""

    def __init__(self, repos: list[str], fetch: Fetch, state: dict | None = None) -> None:
        # "*" means every non-archived repository you own, looked up again each round.
        self.discover = "*" in repos
        self.repos = [r for r in repos if r != "*"]
        self.fetch = fetch
        self.state = state if state is not None else {}

    def current_repos(self) -> list[str]:
        repos = list(self.repos)
        if self.discover:
            try:
                owned = self.fetch("/user/repos?affiliation=owner&per_page=100&sort=pushed")
                repos += [r["full_name"] for r in owned if not r.get("archived")]
            except (OSError, urllib.error.URLError, ValueError) as exc:
                log.warning("GitHub repo list failed (%s)", type(exc).__name__)
                repos += [k for k in self.state if not k.startswith("_")]
        return list(dict.fromkeys(repos))

    def poll(self) -> list[str]:
        lines: list[str] = []
        for repo in self.current_repos():
            try:
                self._poll_repo(repo, lines)
            except Exception as exc:  # noqa: BLE001 - one odd reply must not lose the lines found so far
                log.warning("GitHub poll of %s failed (%s)", repo, type(exc).__name__)
        self.state.setdefault("_since", datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"))
        return lines

    def _poll_repo(self, repo: str, lines: list[str]) -> None:
        """Add to `lines` as it goes: PRs reported before a network error are already in the state."""
        repo_state = self.state.setdefault(repo, {"prs": {}, "baseline": False})
        known: dict = repo_state["prs"]
        first_round = not repo_state["baseline"]
        if first_round and "_since" in self.state:
            # A repo added after watching began: report PRs opened since then.
            repo_state["baseline_at"] = self.state["_since"]
            first_round = False
        pulls = self.fetch(f"/repos/{repo}/pulls?state=all&sort=updated&direction=desc&per_page=20")
        for pr in pulls:
            num = str(pr["number"])
            prev = known.get(num)
            state = _pr_state(pr)
            sha = (pr.get("head") or {}).get("sha", "")
            if prev and prev.get("updated_at") == pr.get("updated_at") and not (
                state == "open" and prev.get("ci") in ("pending", "none")
            ):
                continue  # nothing changed, and no CI run to wait for
            is_new = prev is None and (pr.get("created_at") or "") > repo_state.get("baseline_at", "")
            if prev is None and (first_round or not is_new):
                # Baseline (or an old PR seen for the first time): remember without reporting.
                known[num] = self._snapshot(repo, pr, state, sha, report=False)[0]
                continue
            snap, events = self._snapshot(repo, pr, state, sha, report=True, prev=prev, is_new=is_new)
            known[num] = snap
            if events:
                head = f"[{repo}#{num}] {pr.get('title', '')}"
                lines.append(head + "\n" + "\n".join(f"  - {e}" for e in events) + f"\n  {pr.get('html_url', '')}")
        if first_round:
            repo_state["baseline_at"] = max((p.get("updated_at") or "" for p in pulls), default="")
        repo_state["baseline"] = True

    def _snapshot(self, repo, pr, state, sha, report, prev=None, is_new=False):
        num = pr["number"]
        prev = prev or {}
        events: list[str] = []
        snap = {"updated_at": pr.get("updated_at"), "state": state, "sha": sha}

        if report and is_new:
            events.append(f"新 PR，由 {(pr.get('user') or {}).get('login', '?')} 開啟")
            if state != "open":
                events.append({"merged": "已合併", "closed": "已關閉（未合併）"}[state])
        elif report and prev.get("state") != state:
            events.append({"merged": "已合併", "closed": "已關閉（未合併）", "open": "重新開啟"}[state])

        ci = "none"
        if sha and state == "open":
            runs = self.fetch(f"/repos/{repo}/commits/{sha}/check-runs?per_page=100").get("check_runs", [])
            ci = ci_state(runs)
            changed = ci != prev.get("ci") or sha != prev.get("sha")
            if report and changed and ci == "success":
                events.append("CI 全部通過")
            elif report and changed and ci == "failure":
                bad = [r.get("name", "?") for r in runs if r.get("conclusion") in FAILED]
                events.append("CI 失敗：" + "、".join(bad))
        snap["ci"] = ci

        reviews = self.fetch(f"/repos/{repo}/pulls/{num}/reviews?per_page=100")
        comments = self.fetch(f"/repos/{repo}/issues/{num}/comments?per_page=100")
        review_comments = self.fetch(f"/repos/{repo}/pulls/{num}/comments?per_page=100")
        seen_reviews = set(prev.get("reviews", []))
        seen_comments = set(prev.get("comments", []))
        verdict = {"APPROVED": "核准", "CHANGES_REQUESTED": "要求修改", "COMMENTED": "審查留言"}
        for r in reviews:
            if report and prev and r["id"] not in seen_reviews and r.get("state") in verdict:
                body = _snippet(r.get("body"))
                events.append(
                    f"{(r.get('user') or {}).get('login', '?')} {verdict[r['state']]}" + (f"：{body}" if body else "")
                )
        for c in [*comments, *review_comments]:
            if report and prev and c["id"] not in seen_comments:
                events.append(f"{(c.get('user') or {}).get('login', '?')} 留言：{_snippet(c.get('body'))}")
        snap["reviews"] = [r["id"] for r in reviews]
        snap["comments"] = [c["id"] for c in [*comments, *review_comments]]
        return snap, events


class GithubWatchThread(threading.Thread):
    def __init__(self, settings: Settings, mailer: Mailer) -> None:
        super().__init__(name="github-watch", daemon=True)
        self.s = settings
        self.mailer = mailer
        self.stop_event = threading.Event()
        self.state_file = Path(settings.data_dir) / "github-state.json"

    def stop(self) -> None:
        self.stop_event.set()

    def _load(self) -> dict:
        try:
            return json.loads(self.state_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _save(self, state: dict) -> None:
        self.state_file.write_text(json.dumps(state), encoding="utf-8")

    def run_once(self, watcher: PrWatcher) -> None:
        state = watcher.state
        # Lines wait in "_unsent" until the mail is out, since the state already counts them as seen.
        state["_unsent"] = lines = [*state.get("_unsent", []), *watcher.poll()]
        self._save(state)
        if lines:
            body = "GitHub PR 動態：\n\n" + "\n\n".join(lines)
            try:
                self.mailer.send(self.s.owner_email, "GitHub PR 動態", body)
                log.info("GitHub report sent (%d PRs)", len(lines))
            except Exception as exc:  # noqa: BLE001 - keep watching
                log.warning("GitHub report failed to send (%s), will retry", type(exc).__name__)
                return
            state["_unsent"] = []
            self._save(state)

    def run(self) -> None:
        token = resolve_token(self.s)
        if not token:
            log.warning("GitHub watch off: no GITHUB_TOKEN and `gh auth token` gave none")
            return
        watcher = PrWatcher(self.s.github_repos, make_fetch(token), self._load())
        log.info("GitHub watch started: %s", ", ".join(self.s.github_repos))
        while not self.stop_event.is_set():
            try:
                self.run_once(watcher)
            except Exception:
                log.exception("GitHub watch round failed")
            self.stop_event.wait(max(60, self.s.github_poll_seconds))
