"""GitHub REST helpers: auth token via gh, repo metadata, README, search."""
from __future__ import annotations

import functools
import logging
import shutil
import subprocess

from .base import get

log = logging.getLogger(__name__)

API = "https://api.github.com"


@functools.lru_cache(maxsize=1)
def token() -> str:
    """Borrow the gh CLI's token when present (5000 req/h instead of 60).
    Empty string = unauthenticated, which is still plenty for a daily run."""
    if not shutil.which("gh"):
        return ""
    try:
        out = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True, timeout=10)
        return out.stdout.strip() if out.returncode == 0 else ""
    except (subprocess.SubprocessError, OSError):
        return ""


def _headers(accept: str = "application/vnd.github+json") -> dict:
    h = {"Accept": accept, "X-GitHub-Api-Version": "2022-11-28"}
    t = token()
    if t:
        h["Authorization"] = f"Bearer {t}"
    return h


def repo(full_name: str) -> dict:
    return get(f"{API}/repos/{full_name}", headers=_headers()).json()


def user(login: str) -> dict:
    """Account metadata; `created_at` is what scam.py reads."""
    return get(f"{API}/users/{login}", headers=_headers()).json()


def releases(full_name: str, per_page: int = 5) -> list[dict]:
    """The newest releases with their assets. Empty list if the repo has none."""
    out = get(f"{API}/repos/{full_name}/releases", params={"per_page": per_page}, headers=_headers()).json()
    return out if isinstance(out, list) else []


def readme(full_name: str) -> str:
    """Raw README text (markdown). Empty if the repo has none."""
    try:
        r = get(f"{API}/repos/{full_name}/readme", headers=_headers("application/vnd.github.raw+json"))
    except Exception as e:  # 404 = no README; anything else is also non-fatal
        log.info("no README for %s: %s", full_name, e)
        return ""
    return r.text


def search_repos(query: str, *, sort: str = "stars", order: str = "desc", per_page: int = 30) -> list[dict]:
    r = get(f"{API}/search/repositories",
            params={"q": query, "sort": sort, "order": order, "per_page": per_page},
            headers=_headers())
    return r.json().get("items", [])


_BOT_HINTS = ("[bot]", "github-actions", "dependabot", "renovate")
_BOT_SUBJECTS = ("ci: update install stats", "chore(deps)", "bump version", "update stats")


def activity(full_name: str, per_page: int = 30) -> dict:
    """Human-commit activity: the star count and 'last push' lie when a bot
    commits daily (context-mode: 'ci: update install stats' every day for ten
    weeks after the last real change). Returns days since the last non-bot
    commit and how many non-bot commits the last page holds, or {} on error."""
    from datetime import datetime, timezone
    try:
        commits = get(f"{API}/repos/{full_name}/commits", params={"per_page": per_page},
                      headers=_headers()).json()
    except Exception as e:
        log.info("commits for %s failed: %s", full_name, e)
        return {}
    if not isinstance(commits, list):
        return {}
    human: list[str] = []
    for c in commits:
        author = (c.get("author") or {}).get("login") or ""
        name = ((c.get("commit") or {}).get("author") or {}).get("name") or ""
        subject = ((c.get("commit") or {}).get("message") or "").split("\n", 1)[0].lower()
        if any(h in author.lower() or h in name.lower() for h in _BOT_HINTS):
            continue
        if any(subject.startswith(b) for b in _BOT_SUBJECTS):
            continue
        human.append(((c.get("commit") or {}).get("author") or {}).get("date") or "")
    if not human:
        return {"human_commits_in_page": 0, "page": len(commits)}
    try:
        last = datetime.fromisoformat(human[0].replace("Z", "+00:00"))
        days = (datetime.now(timezone.utc) - last).days
    except ValueError:
        days = None
    return {"human_commits_in_page": len(human), "page": len(commits),
            "days_since_human_commit": days}
