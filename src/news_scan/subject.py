"""Subjects: one key per real-world thing, across sources.

A GitHub repo and an HN story that links to it are the same subject, so they
get one verdict, share a breakout flag, a rundown and a status, and display as
one entry. Before this, asciimoo/hister was scored 34 from GitHub trending and
55 from its HN post on the same morning.
"""
from __future__ import annotations

from urllib.parse import urlparse

# github.com/<first>/... paths that are not repos.
_NOT_OWNERS = {
    "orgs", "topics", "features", "sponsors", "marketplace", "settings", "apps", "collections",
    "trending", "search", "enterprise", "readme", "events", "explore", "users", "about", "pricing",
    "login", "join", "notifications", "codespaces", "issues", "pulls", "new", "site", "security",
    "customer-stories", "resources", "solutions",
}


_REPO_ITSELF = {"tree", "releases"}


def repo_of_url(url: str) -> str | None:
    """'owner/repo' for a URL that points into a GitHub repo, else None.
    Covers github.com/o/r[/tree|blob|releases/...]. Deliberately NOT
    o.github.io/...: those are mostly blog posts, and mapping them merged two
    different eiln.github.io articles into one subject. Gists are not repos."""
    try:
        u = urlparse(url)
    except ValueError:
        return None
    host = (u.netloc or "").lower().removeprefix("www.")
    parts = [p for p in u.path.split("/") if p]
    if host == "github.com":
        if len(parts) < 2 or parts[0].lower() in _NOT_OWNERS:
            return None
        # The repo itself: its root, a branch view, or a release of it. A link
        # to one issue, PR, commit or file is about THAT thing (an HN post on
        # anthropics/claude-code/issues/91870 is not a verdict on Claude Code).
        if len(parts) == 2 or parts[2].lower() in _REPO_ITSELF:
            return f"{parts[0]}/{parts[1].removesuffix('.git')}"
        return None
    return None


def subject_of(kind: str, fingerprint: str, url: str) -> str:
    """Lower-cased gh:owner/repo for anything about a repo, else the item's own
    fingerprint. GitHub owner/repo names are case-insensitive, and trending,
    search and HN links do not agree on case."""
    if kind == "github":
        return fingerprint.lower()
    repo = repo_of_url(url or "")
    return f"gh:{repo}".lower() if repo else fingerprint
