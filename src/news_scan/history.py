"""The scanner's own record as context: earlier entries about the same thing.

A rundown written today for "foo v2" should say what this scanner said about
foo v1 and what changed, not re-describe foo from scratch. The record is
seen.db itself: an FTS5 index over every row's title, summary and rundown
(kept in sync by triggers, see store.SCHEMA), queried by the words of the new
item's title. Matches are CANDIDATES found by word overlap; the model is
told so and given Horizon's rule for using them: at most two, only with a
direct connection (a previous version of the same thing, an earlier stage of
the same story), and the date is when the scanner saw it, not an event date.
Borrowed from Thysrael/Horizon's history_search (a BM25 over its own
Markdown digests), 2026-11-06.
"""
from __future__ import annotations

import json
import re
import sqlite3

from .sources.base import Item
from .subject import subject_of

_WORD = re.compile(r"[a-z0-9][a-z0-9.+#-]*")
_STOP = set("""a an and are as at be by for from in is it of on or the to was with this that
your you new via how what why using use into over about just show hn ask tell""".split())


def query_terms(text: str, limit: int = 12) -> list[str]:
    """Distinct lowercase words of 3+ characters, in order of appearance.
    A repo name "owner/foo-bar" yields owner, foo-bar, foo, bar."""
    out: list[str] = []
    for w in _WORD.findall(text.lower().replace("/", " ").replace("_", " ")):
        parts = [w] + ([p for p in re.split(r"[.+#-]", w) if p] if re.search(r"[.+#-]", w) else [])
        for p in parts:
            p = p.strip(".-+#")
            if len(p) >= 3 and p not in _STOP and p not in out:
                out.append(p)
    return out[:limit]


def related(con: sqlite3.Connection, it: Item, n: int = 3, before: str | None = None) -> list[sqlite3.Row]:
    """Earlier scored rows whose title, summary or rundown share words with
    `it`'s title, best match first. Never the item itself or its subject
    siblings (those are merged into its own verdict already); never a row
    first seen at or after `before` (an ISO timestamp), so a backfill sees
    only what was on the record at the time."""
    terms = query_terms(it.title)
    if not terms:
        return []
    q = " OR ".join(f'"{t}"' for t in terms)
    sql = """SELECT i.*, bm25(items_fts, 0, 3.0, 1.0, 1.0) AS rank
             FROM items_fts JOIN items i ON i.fingerprint = items_fts.fingerprint
             WHERE items_fts MATCH ? AND i.score IS NOT NULL
               AND i.fingerprint != ? AND COALESCE(i.subject, '') != ?"""
    params: list = [q, it.fingerprint, subject_of(it.kind, it.fingerprint, it.url)]
    if before:
        sql += " AND i.first_seen < ?"
        params.append(before)
    sql += " ORDER BY rank LIMIT ?"
    params.append(n)
    return con.execute(sql, params).fetchall()


def _one_line(r: sqlite3.Row) -> str:
    try:
        rd = json.loads(r["rundown"]) if r["rundown"] else {}
    except json.JSONDecodeError:
        rd = {}
    text = (rd.get("what") or r["summary"] or "").strip()
    text = " ".join(text.split())
    return text[:300] + ("..." if len(text) > 300 else "")


def earlier_text(con: sqlite3.Connection, it: Item, n: int = 3, before: str | None = None) -> str:
    """The prompt section, or "" when the record has nothing that overlaps."""
    rows = related(con, it, n=n, before=before)
    if not rows:
        return ""
    lines = ["EARLIER IN THIS SCANNER'S OWN RECORD (candidates found by word overlap, not a verified "
             "relationship; the date is when the scanner saw it, not an event date):"]
    for r in rows:
        verdict = f"scored {r['score']}" + (f", {r['project']}" if r["project"] and r["project"] != "general" else "")
        lines.append(f"- {str(r['first_seen'])[:10]} ({verdict}): {r['title']} — {_one_line(r)}")
    return "\n".join(lines)
