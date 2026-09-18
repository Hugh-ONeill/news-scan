"""Recently created repos by stars: the launches the trending page misses."""
from __future__ import annotations

import logging
from datetime import date, timedelta

from . import github_api
from .base import Item

log = logging.getLogger(__name__)


def fetch(days: int, min_stars: int, max_items: int) -> list[Item]:
    since = (date.today() - timedelta(days=days)).isoformat()
    q = f"created:>{since} stars:>{min_stars}"
    try:
        repos = github_api.search_repos(q, per_page=min(max_items, 100))
    except Exception as e:
        log.warning("github search failed: %s", e)
        return []
    items = [item_from_repo(r, source="github-search") for r in repos[:max_items]]
    log.info("github search (%s): %d repos", q, len(items))
    return items


def item_from_repo(r: dict, source: str = "github-search") -> Item:
    full = r["full_name"]
    return Item(
        fingerprint=f"gh:{full}",
        kind="github",
        source=source,
        title=full,
        url=r.get("html_url") or f"https://github.com/{full}",
        summary=(r.get("description") or "").strip(),
        meta={
            "stars": int(r.get("stargazers_count") or 0),
            "forks": int(r.get("forks_count") or 0),
            "language": r.get("language") or "",
            "created_at": r.get("created_at") or "",
            "pushed_at": r.get("pushed_at") or "",
            "license": (r.get("license") or {}).get("spdx_id") or "",
            "open_issues": int(r.get("open_issues_count") or 0),
            "archived": bool(r.get("archived")),
            "topics": list(r.get("topics") or [])[:10],
        },
        posted_at=r.get("created_at") or "",
    )
