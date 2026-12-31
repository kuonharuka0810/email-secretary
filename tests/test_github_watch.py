from __future__ import annotations

import http.client

import pytest

from app.config import Settings
from app.github_watch import GithubWatchThread, PrWatcher, ci_state
from app.mail import FakeMailer

REPO = "me/repo"


class FakeGitHub:
    def __init__(self):
        self.pulls: list[dict] = []
        self.runs: dict[str, list] = {}
        self.reviews: dict[int, list] = {}
        self.comments: dict[int, list] = {}
        self.calls: list[str] = []

    def pr(self, num, state="open", merged=False, updated="2026-11-21T01:00:00Z", created=None, sha="s1"):
        return {
            "number": num,
            "title": f"PR {num}",
            "state": state,
            "merged_at": "x" if merged else None,
            "updated_at": updated,
            "created_at": created or updated,
            "head": {"sha": sha},
            "user": {"login": "alice"},
            "html_url": f"https://github.com/{REPO}/pull/{num}",
        }

    def __call__(self, path):
        self.calls.append(path)
        if path.startswith(f"/repos/{REPO}/pulls?"):
            return self.pulls
        if "/check-runs" in path:
            sha = path.split("/commits/")[1].split("/")[0]
            return {"check_runs": self.runs.get(sha, [])}
        num = int(path.split("/")[5].split("?")[0] if "/issues/" in path else path.split("/pulls/")[1].split("/")[0])
        if path.endswith("reviews?per_page=100"):
            return self.reviews.get(num, [])
        if "/issues/" in path:
            return self.comments.get(num, [])
        return []


def test_ci_state():
    assert ci_state([]) == "none"
    assert ci_state([{"status": "in_progress"}]) == "pending"
    assert ci_state([{"status": "completed", "conclusion": "failure"}]) == "failure"
    assert ci_state([{"status": "completed", "conclusion": "success"}]) == "success"


def test_first_round_is_silent_then_reports_changes():
    gh = FakeGitHub()
    gh.pulls = [gh.pr(1)]
    gh.runs["s1"] = [{"status": "in_progress", "name": "test"}]
    w = PrWatcher([REPO], gh)
    assert w.poll() == []

    # CI finishes without the PR's updated_at changing.
    gh.runs["s1"] = [{"status": "completed", "conclusion": "success", "name": "test"}]
    out = w.poll()
    assert len(out) == 1 and "CI 全部通過" in out[0]

    # A comment and a review arrive.
    gh.pulls = [gh.pr(1, updated="2026-11-21T02:00:00Z")]
    gh.comments[1] = [{"id": 10, "user": {"login": "bob"}, "body": "看起來不錯"}]
    gh.reviews[1] = [{"id": 20, "user": {"login": "carol"}, "state": "APPROVED", "body": ""}]
    out = w.poll()
    assert "bob 留言：看起來不錯" in out[0] and "carol 核准" in out[0]

    # Merged.
    gh.pulls = [gh.pr(1, state="closed", merged=True, updated="2026-11-21T03:00:00Z")]
    out = w.poll()
    assert "已合併" in out[0]
    assert w.poll() == []  # nothing new


def test_deleted_accounts_do_not_stop_the_watch():
    gh = FakeGitHub()
    gh.pulls = [gh.pr(1)]
    w = PrWatcher([REPO], gh)
    w.poll()
    gh.pulls = [{**gh.pr(2, updated="2026-11-21T02:00:00Z"), "user": None}, gh.pr(1, updated="2026-11-21T02:00:00Z")]
    gh.comments[1] = [{"id": 10, "user": None, "body": "看起來不錯"}]
    gh.reviews[1] = [{"id": 20, "user": None, "state": "APPROVED", "body": ""}]
    new, changed = w.poll()
    assert "由 ? 開啟" in new and "? 留言：看起來不錯" in changed and "? 核准" in changed


def test_new_pr_and_ci_failure():
    gh = FakeGitHub()
    gh.pulls = [gh.pr(1)]
    w = PrWatcher([REPO], gh)
    w.poll()
    gh.pulls = [gh.pr(2, updated="2026-11-21T05:00:00Z", sha="s2"), gh.pr(1)]
    gh.runs["s2"] = [{"status": "completed", "conclusion": "failure", "name": "lint"}]
    out = w.poll()
    assert len(out) == 1
    assert "新 PR，由 alice 開啟" in out[0] and "CI 失敗：lint" in out[0]


def test_old_pr_seen_late_is_not_reported_as_new():
    gh = FakeGitHub()
    gh.pulls = [gh.pr(5, updated="2026-11-21T05:00:00Z")]
    w = PrWatcher([REPO], gh)
    w.poll()
    gh.pulls = [gh.pr(1, created="2026-01-01T00:00:00Z", updated="2026-11-21T06:00:00Z"), gh.pr(5, updated="2026-11-21T05:00:00Z")]
    gh.comments[1] = [{"id": 1, "user": {"login": "x"}, "body": "old"}]
    assert w.poll() == []


def test_thread_sends_one_report_and_saves_state(tmp_path):
    gh = FakeGitHub()
    gh.pulls = [gh.pr(1)]
    s = Settings(owner_email="o@example.com", data_dir=str(tmp_path), github_repos=(REPO,))
    mailer = FakeMailer()
    t = GithubWatchThread(s, mailer)
    w = PrWatcher([REPO], gh, t._load())
    t.run_once(w)
    assert mailer.sent == []
    gh.pulls = [gh.pr(1, state="closed", updated="2026-11-21T09:00:00Z")]
    t.run_once(w)
    assert len(mailer.sent) == 1 and "已關閉" in mailer.sent[0]["body"]
    assert (tmp_path / "github-state.json").exists()
    assert t._load()[REPO]["prs"]["1"]["state"] == "closed"


def test_star_discovers_owned_repos_and_reports_prs_opened_since_watching():
    gh = FakeGitHub()
    gh.pulls = [gh.pr(1, updated="2026-11-21T01:00:00Z")]
    owned = [{"full_name": REPO}]

    def fetch(path):
        if path.startswith("/user/repos"):
            return owned
        if path.startswith("/repos/other/x/pulls?"):
            return [
                {**gh.pr(7, created="2026-01-01T00:00:00Z", updated="2026-01-02T00:00:00Z", sha="o1"), "title": "old"},
                {**gh.pr(8, created="2099-01-01T00:00:00Z", updated="2099-01-01T00:00:00Z", sha="o2"), "title": "new"},
            ]
        return gh(path.replace("/repos/other/x/", f"/repos/{REPO}/"))

    w = PrWatcher(["*"], fetch)
    assert w.poll() == [] and "_since" in w.state
    owned.append({"full_name": "other/x"})
    owned.append({"full_name": "old/archived", "archived": True})
    out = w.poll()
    assert len(out) == 1 and "[other/x#8]" in out[0] and "新 PR" in out[0]
    assert "old/archived" not in w.state


@pytest.mark.parametrize("error", [OSError("reset"), http.client.IncompleteRead(b""), AttributeError("no user")])
def test_error_halfway_keeps_the_changes_already_found(error):
    gh = FakeGitHub()
    gh.pulls = [gh.pr(1), gh.pr(2)]
    broken = False

    def fetch(path):
        if broken and "/pulls/2/reviews" in path:
            raise error
        return gh(path)

    w = PrWatcher([REPO], fetch)
    w.poll()
    gh.pulls = [gh.pr(n, state="closed", merged=True, updated="2026-11-21T02:00:00Z") for n in (1, 2)]
    broken = True
    [line] = w.poll()
    assert "#1]" in line and "已合併" in line
    broken = False
    [line] = w.poll()  # the one that failed is reported now, the other not again
    assert "#2]" in line and "已合併" in line


def test_report_that_could_not_be_sent_goes_out_later(tmp_path):
    class Mailer(FakeMailer):
        down = True

        def send(self, *a, **kw):
            if self.down:
                raise OSError("smtp down")
            return super().send(*a, **kw)

    gh = FakeGitHub()
    gh.pulls = [gh.pr(1), gh.pr(2)]
    s = Settings(owner_email="o@example.com", data_dir=str(tmp_path), github_repos=(REPO,))
    mailer = Mailer()
    t = GithubWatchThread(s, mailer)
    w = PrWatcher([REPO], gh, t._load())
    t.run_once(w)
    gh.pulls = [gh.pr(1, state="closed", merged=True, updated="2026-11-21T02:00:00Z"), gh.pr(2)]
    t.run_once(w)
    assert mailer.sent == []

    w = PrWatcher([REPO], gh, t._load())  # also after a restart
    gh.pulls = [gh.pulls[0], gh.pr(2, state="closed", updated="2026-11-21T03:00:00Z")]
    mailer.down = False
    t.run_once(w)
    [sent] = mailer.sent
    assert "#1]" in sent["body"] and "已合併" in sent["body"] and "#2]" in sent["body"]
    t.run_once(PrWatcher([REPO], gh, t._load()))
    assert len(mailer.sent) == 1
