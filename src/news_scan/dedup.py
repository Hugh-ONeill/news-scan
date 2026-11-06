"""Topic dedup: one entry per real-world event among the day's keepers.

subject.py merges a repo with the HN posts that link to it; it cannot merge
a release announced as a blog post, a paper and a repo, which land as three
entries. One LLM call over the scored list (titles and a line of summary,
best first) names the groups that report the identical event. The rules are
Horizon's (Thysrael/Horizon, src/ai/prompting/deduplication.py, 2026-11-06):
same event only, same product but a different event is not a duplicate, err
on the side of separate. The best-scored row of a group is the primary; the
others get `dup_of` = its fingerprint and fold into its entry in the report
and on the dashboard. Nothing is deleted and no score changes.
"""
from __future__ import annotations

import json
import logging
import re
import sqlite3

from .config import OllamaConfig
from .matcher import _JSON_OBJ, post_with_retry
from .report import Scored

log = logging.getLogger(__name__)

SYSTEM = """You are a news deduplication assistant. Identify groups of items that cover
the exact same real-world event, release, or announcement.

Rules:
- Group items ONLY if they report on the identical event (same product
  release, same incident, same announcement).
- Items about the same product but different events are NOT duplicates
  ("Gemma 4 released" vs "Gemma 4 jailbroken").
- A repository and a post that merely mentions it are NOT duplicates unless
  the post is about that repository's release.
- Err on the side of keeping items separate when unsure.

Respond with STRICT JSON only, no prose, no markdown fences:
{"duplicates": [[<idx>, <idx>, ...], ...]}
Each inner list is one group of 2+ indices. If there are no duplicates at
all, return {"duplicates": []}."""

USER_TMPL = """The following items are sorted by score (best first). Which ones are
duplicates of each other?

{items}
"""


def _domain(url: str) -> str:
    m = re.match(r"https?://(?:www\.)?([^/]+)", url or "")
    return m.group(1) if m else ""


def items_text(scored: list[Scored]) -> str:
    lines = []
    for i, s in enumerate(scored):
        it = s.item
        summary = " ".join((it.summary or "").split())[:160]
        src = "GitHub repo" if it.kind == "github" else it.source
        lines.append(f"[{i}] ({src}) {it.title} | {_domain(it.url)}" + (f" | {summary}" if summary else ""))
    return "\n".join(lines)


def parse_groups(content: str, n: int) -> list[list[int]]:
    """Validated groups: distinct in-range ints, 2+ per group, each index in
    one group at most, each group sorted so its first member is the best
    scored (the list given to the model was in score order)."""
    text = content.strip()
    if not text.startswith("{"):
        m = _JSON_OBJ.search(text)
        text = m.group(0) if m else "{}"
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        log.warning("dedup: could not parse the model's answer")
        return []
    raw = data.get("duplicates") if isinstance(data, dict) else None
    if not isinstance(raw, list):
        return []
    taken: set[int] = set()
    groups: list[list[int]] = []
    for g in raw:
        if not isinstance(g, list):
            continue
        idx = sorted({int(x) for x in g if isinstance(x, (int, float)) and not isinstance(x, bool)
                      and 0 <= int(x) < n and int(x) not in taken})
        if len(idx) >= 2:
            taken.update(idx)
            groups.append(idx)
    return groups


def find_groups(cfg: OllamaConfig, scored: list[Scored]) -> list[list[int]]:
    """One LLM call; [] when there is nothing to compare or the call fails."""
    if len(scored) < 2:
        return []
    payload = {
        "model": cfg.model,
        "messages": [{"role": "system", "content": SYSTEM},
                     {"role": "user", "content": USER_TMPL.format(items=items_text(scored))}],
        "stream": False,
        "format": "json",
        "think": False,
        "keep_alive": "10m",
        "options": {"temperature": 0.0, "num_ctx": cfg.num_ctx},
    }
    try:
        content = post_with_retry(cfg, payload)
    except Exception as e:
        log.warning("dedup: model call failed (%s); keeping every item separate", e)
        return []
    return parse_groups(content, len(scored))


def apply(con: sqlite3.Connection, scored: list[Scored], groups: list[list[int]]) -> int:
    """Mark the non-primary members of each group in the store and on the
    Scored objects. Returns the number of rows folded."""
    folded = 0
    for g in groups:
        primary = scored[g[0]]
        for i in g[1:]:
            d = scored[i]
            d.dup_of = primary.item.fingerprint
            con.execute("UPDATE items SET dup_of = ? WHERE fingerprint = ?",
                        (primary.item.fingerprint, d.item.fingerprint))
            folded += 1
            log.info("  dedup: %s  folds into  %s", d.item.title, primary.item.title)
    return folded


def run(cfg: OllamaConfig, con: sqlite3.Connection, scored: list[Scored], min_score: int, max_items: int) -> int:
    """Dedup the keepers (score >= min_score), best first, at most max_items.
    Breakouts and below-cutoff items are left alone: they are not competing
    for the same seats."""
    from .report import collapse_scored
    keep = sorted((s for s in collapse_scored(list(scored)) if s.match.score >= min_score),
                  key=lambda s: -s.match.score)[:max_items]
    if len(keep) < 2:
        return 0
    groups = find_groups(cfg, keep)
    if not groups:
        return 0
    return apply(con, keep, groups)
