"""Hacker News via the Algolia API (free, no key)."""
from __future__ import annotations

import logging
import re
import time

from . import github_api
from .base import Item, get, html_to_text, trim

log = logging.getLogger(__name__)

ALGOLIA = "https://hn.algolia.com/api/v1"


def _item(h: dict, source: str) -> Item:
    oid = str(h.get("objectID"))
    hn_url = f"https://news.ycombinator.com/item?id={oid}"
    url = h.get("url") or hn_url
    text = h.get("story_text") or ""
    return Item(
        fingerprint=f"hn:{oid}",
        kind="hn",
        source=source,
        title=(h.get("title") or "").strip(),
        url=url,
        hn_url=hn_url,
        summary=trim(html_to_text(text), 1200) if text else "",
        meta={
            "points": int(h.get("points") or 0),
            "comments": int(h.get("num_comments") or 0),
            "author": h.get("author") or "",
            "created_at": h.get("created_at") or "",
            "domain": _domain(url),
        },
        posted_at=h.get("created_at") or "",
    )


def _domain(url: str) -> str:
    try:
        host = url.split("//", 1)[1].split("/", 1)[0]
        return host[4:] if host.startswith("www.") else host
    except IndexError:
        return ""


def front_page(max_items: int) -> list[Item]:
    try:
        hits = get(f"{ALGOLIA}/search", params={"tags": "front_page", "hitsPerPage": max_items}).json()["hits"]
    except Exception as e:
        log.warning("hn front page failed: %s", e)
        return []
    items = [_item(h, "hn-front") for h in hits]
    log.info("hn front page: %d stories", len(items))
    return items


def _mentions(h: dict, query: str) -> bool:
    """Every word of `query` appears as a whole word, singular or plural, in
    the title, URL or post text ("open weights" matches "open-weight LLM").
    Algolia also matches the author field, which says nothing about the story."""
    hay = " ".join(h.get(k) or "" for k in ("title", "url", "story_text")).lower()
    return all(re.search(rf"\b{re.escape(_singular(w))}(?:s|es)?\b", hay) for w in query.lower().split())


def _singular(word: str) -> str:
    return word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith("ss") else word


def search(queries: list[str], hours: int, min_points: int, max_per_query: int) -> list[Item]:
    """Stories that literally mention a query. Algolia's defaults allow typos
    and prefix matches, which on short topics are almost all noise ("rocm"
    matched "rock" in zapfast.rocks, "rag" matched nearly anything), so both
    are off and each hit is checked for a whole-word mention."""
    since = int(time.time()) - hours * 3600
    out: list[Item] = []
    seen: set[str] = set()
    for q in queries:
        try:
            hits = get(f"{ALGOLIA}/search_by_date", params={
                "query": q, "tags": "story",
                "numericFilters": f"created_at_i>{since},points>={min_points}",
                "hitsPerPage": max_per_query,
                "typoTolerance": "false", "queryType": "prefixNone",
            }).json()["hits"]
        except Exception as e:
            log.warning("hn search %r failed: %s", q, e)
            continue
        n = 0
        for h in hits:
            oid = str(h.get("objectID"))
            if oid in seen or not _mentions(h, q):
                continue
            seen.add(oid)
            it = _item(h, "hn-search")
            it.meta["query"] = q
            out.append(it)
            n += 1
        log.info("hn search %r: %d new", q, n)
    return out


_GH_REPO = re.compile(r"^https?://(?:www\.)?github\.com/([\w.-]+/[\w.-]+?)(?:\.git)?/?(?:[#?].*)?$")


def link_excerpt(url: str, n: int) -> str:
    """The opening of whatever a link post points at: a repo's README, or
    the page text. For triaging posts whose title is only a product name.
    Empty when there is nothing fetchable."""
    if not url or "news.ycombinator.com" in url:
        return ""
    m = _GH_REPO.match(url)
    if m:
        text = github_api.readme(m.group(1))
    else:
        try:
            resp = get(url, timeout=15)
        except Exception as e:
            log.info("link excerpt for %s failed: %s", url, e)
            return ""
        ctype = resp.headers.get("content-type", "")
        text = html_to_text(resp.text) if "html" in ctype or "text" in ctype else ""
    return trim(text, n) if text.strip() else ""


def story(object_id: str) -> dict:
    """Full item with nested comments (Algolia items endpoint)."""
    return get(f"{ALGOLIA}/items/{object_id}").json()


def top_comments(object_id: str, n: int, each_chars: int = 700) -> list[str]:
    """First n top-level comments, HTML stripped and trimmed. Algolia returns
    children in display order, which on HN is roughly by rank."""
    try:
        data = story(object_id)
    except Exception as e:
        log.info("hn comments for %s failed: %s", object_id, e)
        return []
    out: list[str] = []
    for c in data.get("children") or []:
        t = c.get("text")
        if not t:
            continue
        out.append(f"{c.get('author') or '?'}: {trim(html_to_text(t), each_chars)}")
        if len(out) >= n:
            break
    return out


def window(hours: int, min_points: int, max_items: int, source: str) -> list[Item]:
    """Stories created in the last `hours` with at least `min_points`, best
    first. Two uses: a 24 h top list (catches stories that peaked overnight and
    fell off the front page before the morning run), and a short rising window
    (catches a launch in its first hours, before it is anyone's headline)."""
    since = int(time.time()) - hours * 3600
    try:
        hits = get(f"{ALGOLIA}/search", params={
            "tags": "story",
            "numericFilters": f"created_at_i>{since},points>={min_points}",
            "hitsPerPage": max_items,
        }).json()["hits"]
    except Exception as e:
        log.warning("hn window %dh failed: %s", hours, e)
        return []
    items = [_item(h, source) for h in hits]
    log.info("hn %s (%dh, >=%d pts): %d stories", source, hours, min_points, len(items))
    return items
