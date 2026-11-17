"""Recently created repos by stars: the launches the trending page misses."""
from __future__ import annotations

import logging
from datetime import date, timedelta

from . import github_api
from .base import Item

log = logging.getLogger(__name__)


# A description this long is specific enough to identify a repo on its own.
_MIN_DESC = 30


def _clone_key(r: dict) -> str:
    """What copies of one repo have in common. Spam campaigns publish the
    same README under dozens of throwaway accounts and vary the repo name
    (ai--manus, ai--manus2.0), so a real description is the key by itself;
    a short or empty one only counts together with the repo name."""
    desc = " ".join((r.get("description") or "").split()).casefold()
    if len(desc) >= _MIN_DESC:
        return desc
    name = (r.get("name") or r["full_name"].rpartition("/")[2]).casefold()
    return f"{name}|{desc}"


def _owner(r: dict) -> str:
    return r["full_name"].partition("/")[0].casefold()


def collapse_clones(repos: list[dict]) -> list[dict]:
    """One repo per group of look-alikes under different owners (2026-11-15:
    28 star-botted copies of ai-manus, each linking a malware download, took
    28 of the 30 seats). The oldest of a group stays, since an original
    predates its copies; more stars, then the name, break a tie. One owner
    publishing several repos with one description is left alone."""
    groups: dict[str, list[dict]] = {}
    for r in repos:
        groups.setdefault(_clone_key(r), []).append(r)
    drop: set[str] = set()
    for g in groups.values():
        if len({_owner(r) for r in g}) < 2:
            continue
        keep = min(g, key=lambda r: (r.get("created_at") or "~",
                                     -int(r.get("stargazers_count") or 0), r["full_name"]))
        drop.update(r["full_name"] for r in g if r is not keep)
        log.info("github search: %d look-alike repos collapse into %s", len(g), keep["full_name"])
    return [r for r in repos if r["full_name"] not in drop]


def fetch(days: int, min_stars: int, max_items: int) -> list[Item]:
    since = (date.today() - timedelta(days=days)).isoformat()
    q = f"created:>{since} stars:>{min_stars}"
    try:
        # A full page, so the seats that clones would have taken go to the
        # next real repos instead of staying empty.
        repos = github_api.search_repos(q, per_page=100)
    except Exception as e:
        log.warning("github search failed: %s", e)
        return []
    items = [item_from_repo(r, source="github-search") for r in collapse_clones(repos)[:max_items]]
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
