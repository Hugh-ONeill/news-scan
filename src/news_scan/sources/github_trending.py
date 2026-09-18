"""Parse github.com/trending. No API exists; the page is one request per
language per run and is stable enough to regex."""
from __future__ import annotations

import logging
import re

from .base import Item, get, html_to_text

log = logging.getLogger(__name__)

_ARTICLE = re.compile(r'<article class="Box-row.*?</article>', re.S)
_REPO = re.compile(r'<h2[^>]*>\s*<a[^>]*href="/([^"]+)"', re.S)
_DESC = re.compile(r'<p class="col-9[^>]*>\s*(.*?)\s*</p>', re.S)
_VELOCITY = re.compile(r"([\d,]+)\s+stars?\s+(today|this week|this month)")
_LANG = re.compile(r'itemprop="programmingLanguage">([^<]+)<')
_STARS = re.compile(r'href="/[^"]+/stargazers"[^>]*>(.*?)</a>', re.S)


def _int(s: str) -> int:
    try:
        return int(s.replace(",", ""))
    except ValueError:
        return 0


def fetch(languages: list[str], since: str = "daily") -> list[Item]:
    items: list[Item] = []
    seen: set[str] = set()
    for lang in languages:
        url = "https://github.com/trending" + (f"/{lang}" if lang else "")
        try:
            page = get(url, params={"since": since}).text
        except Exception as e:
            log.warning("github trending (%s) failed: %s", lang or "all", e)
            continue
        n = 0
        for art in _ARTICLE.findall(page):
            m = _REPO.search(art)
            if not m:
                continue
            full = m.group(1).strip("/")
            if full in seen:
                continue
            seen.add(full)
            desc = _DESC.search(art)
            vel = _VELOCITY.search(art)
            lang_m = _LANG.search(art)
            stars_m = _STARS.search(art)
            items.append(Item(
                fingerprint=f"gh:{full}",
                kind="github",
                source="github-trending",
                title=full,
                url=f"https://github.com/{full}",
                summary=html_to_text(desc.group(1)) if desc else "",
                meta={
                    "stars_today": _int(vel.group(1)) if vel else 0,
                    "velocity_window": vel.group(2) if vel else since,
                    "stars": _int(html_to_text(stars_m.group(1))) if stars_m else 0,
                    "language": lang_m.group(1).strip() if lang_m else "",
                    "trending_language": lang or "all",
                },
            ))
            n += 1
        log.info("github trending %s: %d repos", lang or "all", n)
    return items
