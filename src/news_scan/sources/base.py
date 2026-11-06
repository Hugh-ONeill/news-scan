"""Shared item type and small HTTP/HTML helpers."""
from __future__ import annotations

import html
import logging
import re
from dataclasses import dataclass, field

import requests

log = logging.getLogger(__name__)

UA = "Mozilla/5.0 (X11; Linux x86_64) news-scan/0.1 (personal daily scanner)"


@dataclass
class Item:
    fingerprint: str          # "gh:owner/name" | "hn:<objectID>" | "rd:<post id>"
    kind: str                 # "github" | "hn" | "reddit"
    source: str               # github-trending | github-search | hn-front | hn-search | reddit-<sub>
    title: str
    url: str                  # canonical link: repo page, or the story's article
    hn_url: str = ""          # discussion link, if any (the HN thread, or the Reddit thread)
    summary: str = ""         # repo description / story text
    meta: dict = field(default_factory=dict)
    posted_at: str = ""       # ISO-8601 if known

    def popularity(self) -> int:
        """Stars gained today (GitHub) or points (HN) — the velocity signal."""
        m = self.meta
        for k in ("stars_today", "points", "stars"):
            v = m.get(k)
            if isinstance(v, int) and v > 0:
                return v
        return 0

    def badge(self) -> str:
        m = self.meta
        gh, hn = [], []
        if m.get("stars_today"):
            gh.append(f"+{m['stars_today']} today")
        if m.get("stars"):
            gh.append(f"{m['stars']} stars")
        if m.get("language"):
            gh.append(str(m["language"]))
        if m.get("points") is not None:
            hn.append(f"{m['points']} pts")
        if m.get("comments") is not None:
            hn.append(f"{m['comments']} comments")
        # A repo linked to an HN post (or vice versa) shows both sets of signals.
        return " · ".join(gh + hn if self.kind == "github" else hn + gh)


def get(url: str, *, params: dict | None = None, headers: dict | None = None,
        timeout: int = 30) -> requests.Response:
    h = {"User-Agent": UA}
    if headers:
        h.update(headers)
    r = requests.get(url, params=params, headers=h, timeout=timeout)
    r.raise_for_status()
    return r


_TAG = re.compile(r"<[^>]+>")
_BLOCK = re.compile(r"</?(?:p|div|br|li|h[1-6]|tr|section|article|blockquote|pre)[^>]*>", re.I)
_SCRIPT = re.compile(r"<(script|style|noscript|svg|nav|footer|header)[^>]*>.*?</\1>", re.I | re.S)


def html_to_text(raw: str) -> str:
    """Crude but dependency-free HTML -> text. Good enough for articles and
    READMEs rendered as HTML; markdown READMEs are fetched raw anyway."""
    s = _SCRIPT.sub(" ", raw)
    s = _BLOCK.sub("\n", s)
    s = _TAG.sub(" ", s)
    s = html.unescape(s)
    s = re.sub(r"[ \t\r\f\v]+", " ", s)
    s = re.sub(r"\n\s*\n+", "\n\n", s)
    return s.strip()


def trim(s: str, n: int) -> str:
    s = s.strip()
    return s if len(s) <= n else s[:n].rstrip() + "\n[... truncated]"
