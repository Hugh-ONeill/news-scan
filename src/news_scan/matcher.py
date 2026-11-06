"""Triage: rate one item against the interests profile with a local Ollama
model. The model gives three independent 0-100 sub-scores plus a project tag;
the final 0-100 is assembled deterministically in `combine` (same idea as
job-scan: decomposed judgement, tunable math, no single LLM number)."""
from __future__ import annotations

import json
import logging
import math
import re
import time
from dataclasses import dataclass, field

import requests

from .config import OllamaConfig, Profile, ScoringConfig
from .sources import hackernews
from .sources.base import Item, trim

log = logging.getLogger(__name__)


@dataclass
class Match:
    score: int
    relevance: int
    novelty: int
    actionability: int
    project: str
    rationale: str
    why: list[str] = field(default_factory=list)


SYSTEM = """You are a personal news triager. You will be given a reader's
interest PROFILE (their projects, stack, topics, what they already use, what
they do not care about) and ONE item: a GitHub repository or a Hacker News
story. Rate the item on the dimensions below. Do NOT compute an overall score;
that is done downstream from your ratings.

relevance (0-100) — how directly the item bears on one of the reader's named
projects or topics. Judge what the item IS and DOES, not keyword overlap.
  90-100: squarely on-target for a named project; the reader wants to know today
  70-89:  clearly relevant to a project or a listed topic
  50-69:  adjacent, plausibly interesting to this reader specifically
  25-49:  general programming interest only
  0-24:   off-topic, or matches an AVOID entry

novelty (0-100) — does it offer something the reader does NOT already have
(see ALREADY HAVE)? A new capability, technique, model, dataset or a tool
that replaces a manual step = high. A clone of something they use, a
listicle, a rehash, or a "we raised money" post = low.

actionability (0-100) — could the reader try or use it within a week on their
setup (Arch Linux, AMD GPU through ROCm, local Ollama models, no paid cloud
APIs)? Open source + Linux + runs locally = high. Paid-cloud-only, macOS or
Windows only, closed beta, hardware they lack = low. A pure news item can
still score mid if it changes a decision the reader is facing.

If the title and description do not say what the item is, do not guess from
its name or domain: rate relevance 0-24 and say it is unclear in the rationale.

project — the single named project the item most touches, exactly as spelled
in PROFILE, or "general" if none.

Respond with STRICT JSON only, no prose, no markdown fences:
{
  "relevance": int 0-100,
  "novelty": int 0-100,
  "actionability": int 0-100,
  "project": "name-from-profile-or-general",
  "rationale": "one sentence, <= 25 words, names the biggest driver",
  "why": ["one concrete reason it matters (or doesn't)", "optional second"]
}"""


USER_TMPL = """PROFILE:
{profile}

---

ITEM ({kind}, via {source}):
Title: {title}
URL: {url}
Signals: {signals}

Description:
{summary}
"""


def _signals(it: Item) -> str:
    m = it.meta
    parts: list[str] = []
    if it.kind == "github":
        if m.get("stars_today"):
            parts.append(f"{m['stars_today']} stars {m.get('velocity_window', 'today')}")
        if m.get("stars"):
            parts.append(f"{m['stars']} stars total")
        if m.get("language"):
            parts.append(f"language {m['language']}")
        if m.get("created_at"):
            parts.append(f"created {str(m['created_at'])[:10]}")
        if m.get("license"):
            parts.append(f"license {m['license']}")
        if m.get("topics"):
            parts.append("topics: " + ", ".join(map(str, m["topics"])))
    elif it.kind == "reddit":
        parts.append(f"on r/{m.get('subreddit', '?')}'s {m.get('sort', 'hot')} listing (no score in the feed)")
        if m.get("domain") and not m.get("self_post"):
            parts.append(f"links to {m['domain']}")
    else:
        parts.append(f"{m.get('points', 0)} points, {m.get('comments', 0)} comments")
        if m.get("domain"):
            parts.append(f"domain {m['domain']}")
        # Not the search query that found it: that is provenance, not evidence,
        # and on a title-only post the model took it as the answer.
    return "; ".join(parts) or "(none)"


def _clamp(v, lo: int = 0, hi: int = 100) -> int:
    try:
        return int(max(lo, min(hi, round(float(v)))))
    except (TypeError, ValueError):
        return lo


def popularity_points(popularity: int, scoring: ScoringConfig) -> int:
    """log-scaled bonus: 0 at 0, a third at ~10, two thirds at ~100, full at ~1000."""
    if popularity <= 0:
        return 0
    return _clamp(scoring.popularity_max * math.log10(1 + popularity) / 3, 0, scoring.popularity_max)


def combine(relevance: int, novelty: int, actionability: int, popularity: int,
            scoring: ScoringConfig) -> int:
    nov_gate = scoring.novelty_floor + (1 - scoring.novelty_floor) * (novelty / 100)
    act_gate = scoring.actionability_floor + (1 - scoring.actionability_floor) * (actionability / 100)
    base = relevance * nov_gate * act_gate
    # Popularity is a tie-breaker among relevant items, never a reason on its
    # own: an off-topic repo with 5000 stars today still scores 0.
    if base <= 0:
        return 0
    return _clamp(base + popularity_points(popularity, scoring))


def _description(it: Item) -> str:
    """The item's own text, or for an HN link post with none, the opening of
    the linked page (labeled, so the model knows where it came from)."""
    if it.summary.strip():
        return trim(it.summary, 2500)
    if it.kind == "hn":
        page = hackernews.link_excerpt(it.url, 1500)
        if page:
            return "(no post text; opening of the linked page)\n" + page
    return "(no description)"


def score_item(cfg: OllamaConfig, profile: Profile, it: Item, scoring: ScoringConfig) -> Match:
    user = USER_TMPL.format(
        profile=trim(profile.render(), 7000),
        kind={"github": "GitHub repository", "reddit": "Reddit post"}.get(it.kind, "Hacker News story"),
        source=it.source,
        title=it.title,
        url=it.url,
        signals=_signals(it),
        summary=_description(it),
    )
    payload = {
        "model": cfg.model,
        "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}],
        "stream": False,
        "format": "json",
        # No chain-of-thought for batch JSON: it is ~10x slower for the same output.
        "think": False,
        "keep_alive": "10m",
        "options": {"temperature": 0.2, "num_ctx": cfg.num_ctx},
    }
    content = post_with_retry(cfg, payload)
    return parse(content, it, profile, scoring)


_RETRYABLE = (requests.exceptions.ConnectionError, requests.exceptions.Timeout,
              requests.exceptions.ChunkedEncodingError)


def post_with_retry(cfg: OllamaConfig, payload: dict, max_attempts: int = 4) -> str:
    backoffs = [2.0, 8.0, 20.0]
    last: Exception | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            r = requests.post(f"{cfg.host}/api/chat", json=payload, timeout=cfg.timeout)
            r.raise_for_status()
            return r.json().get("message", {}).get("content", "")
        except _RETRYABLE as e:
            last = e
            if attempt == max_attempts:
                break
            delay = backoffs[attempt - 1]
            log.warning("ollama transient error (attempt %d/%d): %s — sleeping %.0fs",
                        attempt, max_attempts, type(e).__name__, delay)
            time.sleep(delay)
    assert last is not None
    raise last


_JSON_OBJ = re.compile(r"\{.*\}", re.DOTALL)


def parse(content: str, it: Item, profile: Profile, scoring: ScoringConfig) -> Match:
    text = content.strip()
    if not text.startswith("{"):
        m = _JSON_OBJ.search(text)
        text = m.group(0) if m else "{}"
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        log.warning("triage JSON parse failed for %s: %s", it.fingerprint, e)
        data = None
    if not isinstance(data, dict) or not data:
        return Match(score=0, relevance=0, novelty=0, actionability=0, project="general",
                     rationale="(unparseable model response)")
    rel = _clamp(data.get("relevance", 0))
    nov = _clamp(data.get("novelty", 0))
    act = _clamp(data.get("actionability", 0))
    project = str(data.get("project") or "general").strip()
    names = {n.lower(): n for n in profile.project_names()}
    project = names.get(project.lower(), "general") if project.lower() != "general" else "general"
    why = [str(w) for w in (data.get("why") or []) if str(w).strip()][:3]
    return Match(
        score=combine(rel, nov, act, it.popularity(), scoring),
        relevance=rel, novelty=nov, actionability=act, project=project,
        rationale=str(data.get("rationale", "")).strip(), why=why,
    )
