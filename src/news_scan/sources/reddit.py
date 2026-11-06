"""Reddit via its Atom feeds (the only no-key endpoint that answers from here).

Measured 2026-09-18 and again 2026-11-06 from this box: `/r/x/hot.json` and
old.reddit.com's HTML and JSON all 403 behind a login wall for an
unauthenticated client; `/r/x/hot/.rss` answers (25 entries) and so does a
post's `<permalink>.rss` (the post, then its comments). Horizon tries HTML,
then JSON, then RSS; here RSS is the one that works, so it is the only one.

The feed has no score or comment count, so a Reddit item carries no
popularity bonus and cannot be a breakout; the `hot` listing is the filter.
A post that links a GitHub repo joins that repo's subject (subject.py).

Rate limit, measured 2026-11-06: about ten unauthenticated requests a minute,
then 429 with `x-ratelimit-reset` (48 s seen) and nothing else; a burst of
three thread feeds in a row already hit it. Every request here goes through
`_get`, which keeps them six seconds apart and waits out one 429.
"""
from __future__ import annotations

import logging
import re
import time
import xml.etree.ElementTree as ET

from .base import Item, get, html_to_text, trim

log = logging.getLogger(__name__)

BASE = "https://www.reddit.com"
# The feed answers a browser-like UA; the scanner's own UA string was not
# tried against the login wall, so this stays explicit and separate.
_HEADERS = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64; rv:133.0) Gecko/20100101 Firefox/133.0",
            "Accept": "application/atom+xml, application/xml;q=0.9, */*;q=0.8"}
_NS = {"a": "http://www.w3.org/2005/Atom"}
_ANCHOR = re.compile(r'<a href="([^"]+)">\s*\[link\]\s*</a>')
_MD_DIV = re.compile(r'<div class="md">(.*?)</div>\s*<!-- SC_ON -->', re.S)
_PERMALINK = re.compile(r"^https?://(?:www\.)?reddit\.com/r/([^/]+)/comments/([a-z0-9]+)/")
MIN_GAP_S = 6.0
_gap = MIN_GAP_S      # grows to the window length after the first 429
_last_request = 0.0


def _get(url: str, params: dict):
    """One throttled request. A 429 is waited out once (x-ratelimit-reset,
    else Retry-After, capped at 90 s) and retried; from then on every request
    keeps that whole window apart, so one 429 per run is the most it costs."""
    global _last_request, _gap
    for attempt in (1, 2):
        wait = _gap - (time.monotonic() - _last_request)
        if wait > 0:
            time.sleep(wait)
        _last_request = time.monotonic()
        try:
            resp = get(url, params=params, headers=_HEADERS, timeout=20)
        except Exception as e:  # noqa: BLE001
            r = getattr(e, "response", None)
            if attempt == 2 or getattr(r, "status_code", None) != 429:
                raise
            h = r.headers
            window = min(90, int(float(h.get("x-ratelimit-reset") or h.get("Retry-After") or 30)) + 1)
            log.info("reddit: 429 on %s, waiting %ds and spacing requests %ds from now on", url, window, window)
            _gap = max(_gap, float(window))
            time.sleep(window)
            _last_request = 0.0
            continue
        log.debug("reddit: %s used=%s remaining=%s reset=%s", url, resp.headers.get("x-ratelimit-used"),
                  resp.headers.get("x-ratelimit-remaining"), resp.headers.get("x-ratelimit-reset"))
        return resp


def _text(e: ET.Element, tag: str) -> str:
    el = e.find(f"a:{tag}", _NS)
    return (el.text or "").strip() if el is not None else ""


def _domain(url: str) -> str:
    m = re.match(r"https?://(?:www\.)?([^/]+)", url or "")
    return m.group(1) if m else ""


def parse_listing(xml_text: str, subreddit: str, sort: str) -> list[Item]:
    """Items from a subreddit feed. A link post's `url` is the thing linked
    (an article, a repo, an image); a self post's `url` is the thread. The
    thread is always in `hn_url`, the field every discussion link lives in."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as e:
        log.warning("reddit r/%s: bad feed (%s)", subreddit, e)
        return []
    out: list[Item] = []
    for e in root.findall("a:entry", _NS):
        link_el = e.find("a:link", _NS)
        permalink = link_el.attrib.get("href", "") if link_el is not None else ""
        m = _PERMALINK.match(permalink)
        if not m:
            continue
        post_id = m.group(2)
        content = e.find("a:content", _NS)
        html = (content.text or "") if content is not None else ""
        a = _ANCHOR.search(html)
        linked = a.group(1) if a else permalink
        is_self = _PERMALINK.match(linked) is not None
        md = _MD_DIV.search(html)
        body = html_to_text(md.group(1)) if md else ""
        author_el = e.find("a:author/a:name", _NS)
        author = (author_el.text or "").strip().removeprefix("/u/") if author_el is not None else ""
        published = _text(e, "published") or _text(e, "updated")
        url = permalink if is_self else linked
        out.append(Item(
            fingerprint=f"rd:{post_id}",
            kind="reddit",
            source=f"reddit-{subreddit}",
            title=_text(e, "title"),
            url=url,
            hn_url=permalink,
            summary=trim(body, 1200) if body else "",
            meta={"subreddit": subreddit, "sort": sort, "author": author, "created_at": published,
                  "domain": _domain(url), "self_post": is_self},
            posted_at=published,
        ))
    return out


def fetch(subreddits: list[str], sort: str = "hot", limit: int = 25) -> list[Item]:
    """One feed per subreddit, throttled (see _get). A subreddit that fails
    is skipped, not fatal."""
    out: list[Item] = []
    for sub in subreddits:
        url = f"{BASE}/r/{sub}/{sort}/.rss"
        try:
            resp = _get(url, {"limit": limit})
        except Exception as e:  # noqa: BLE001
            log.warning("reddit r/%s failed: %s", sub, e)
            continue
        items = parse_listing(resp.text, sub, sort)
        log.info("reddit r/%s (%s): %d posts", sub, sort, len(items))
        out += items
    return out


def parse_comments(xml_text: str, n: int, each_chars: int = 700) -> list[str]:
    """The first n comments of a thread feed (its first entry is the post)."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []
    out: list[str] = []
    for e in root.findall("a:entry", _NS)[1:]:
        content = e.find("a:content", _NS)
        md = _MD_DIV.search((content.text or "") if content is not None else "")
        text = html_to_text(md.group(1)) if md else ""
        if not text:
            continue
        author_el = e.find("a:author/a:name", _NS)
        author = (author_el.text or "?").strip().removeprefix("/u/") if author_el is not None else "?"
        out.append(f"{author}: {trim(text, each_chars)}")
        if len(out) >= n:
            break
    return out


def top_comments(permalink: str, n: int) -> list[str]:
    """Top comments of a thread, in the feed's order (Reddit's default sort
    for the thread, which is 'best' on hot posts)."""
    if not _PERMALINK.match(permalink or ""):
        return []
    try:
        resp = _get(permalink.rstrip("/") + "/.rss", {"limit": n + 1})
    except Exception as e:  # noqa: BLE001
        log.info("reddit comments for %s failed: %s", permalink, e)
        return []
    return parse_comments(resp.text, n)
