"""SQLite store: every item we have seen, with its scores and rundown."""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from .config import DATA_DIR
from .sources.base import Item

DB_PATH = DATA_DIR / "seen.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    fingerprint  TEXT PRIMARY KEY,
    kind         TEXT NOT NULL,          -- github | hn
    source       TEXT NOT NULL,          -- github-trending | github-search | hn-front | hn-search
    title        TEXT NOT NULL,
    url          TEXT NOT NULL,
    hn_url       TEXT,
    summary      TEXT,
    meta         TEXT,                   -- JSON
    posted_at    TEXT,
    score        INTEGER,                -- NULL = not scored yet
    relevance    INTEGER,
    novelty      INTEGER,
    actionability INTEGER,
    project      TEXT,
    rationale    TEXT,
    why          TEXT,                   -- JSON array
    rundown      TEXT,                   -- JSON object from the deep pass, NULL if none
    status       TEXT DEFAULT 'new',     -- new | read | starred | dismissed
    first_seen   TEXT NOT NULL,
    last_seen    TEXT NOT NULL,
    notified     INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_items_score ON items(score DESC);
CREATE INDEX IF NOT EXISTS idx_items_first_seen ON items(first_seen);
"""

# Columns added after the first schema. Applied to old DBs on connect().
MIGRATIONS: list[tuple[str, str]] = [
    # Breakout lane (2026-09-18): numeric "blowing up" signal, see breakout.py.
    ("breakout",        "ALTER TABLE items ADD COLUMN breakout INTEGER DEFAULT 0"),
    ("breakout_reason", "ALTER TABLE items ADD COLUMN breakout_reason TEXT"),
    ("breakout_at",     "ALTER TABLE items ADD COLUMN breakout_at TEXT"),
]

# Idempotent data fixes, run on EVERY connect (never tied to column creation).
BACKFILLS: list[str] = []


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _apply_migrations(con: sqlite3.Connection) -> None:
    existing = {row["name"] for row in con.execute("PRAGMA table_info(items)")}
    for col, ddl in MIGRATIONS:
        if col not in existing:
            con.execute(ddl)
    for sql in BACKFILLS:
        con.execute(sql)


@contextmanager
def connect(path: Path = DB_PATH):
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    try:
        con.executescript(SCHEMA)
        _apply_migrations(con)
        yield con
        con.commit()
    finally:
        con.close()


def filter_new(con: sqlite3.Connection, fingerprints: list[str]) -> set[str]:
    if not fingerprints:
        return set()
    qs = ",".join("?" * len(fingerprints))
    rows = con.execute(f"SELECT fingerprint FROM items WHERE fingerprint IN ({qs})", fingerprints)
    seen = {r["fingerprint"] for r in rows}
    return {fp for fp in fingerprints if fp not in seen}


def touch_seen(con: sqlite3.Connection, items: list[Item]) -> None:
    """Items we already have: bump last_seen and refresh the popularity meta
    (an HN story climbs from 3 to 500 points; a repo keeps gaining stars).
    Scores are NOT recomputed — novelty and relevance did not change."""
    if not items:
        return
    now = _now()
    for it in items:
        row = con.execute("SELECT meta FROM items WHERE fingerprint = ?", (it.fingerprint,)).fetchone()
        if row is None:
            continue
        try:
            meta = json.loads(row["meta"] or "{}")
        except json.JSONDecodeError:
            meta = {}
        for k in ("stars", "stars_today", "points", "comments", "forks"):
            if k in it.meta and isinstance(it.meta[k], int):
                meta[k] = max(int(meta.get(k) or 0), it.meta[k])
        con.execute("UPDATE items SET last_seen = ?, meta = ? WHERE fingerprint = ?",
                    (now, json.dumps(meta), it.fingerprint))


def record_unscored(con: sqlite3.Connection, it: Item) -> None:
    """Insert with score NULL (LLM unavailable). Enters dedup now; scored later
    by `rescore --unscored-only`."""
    now = _now()
    con.execute(
        """INSERT INTO items (fingerprint, kind, source, title, url, hn_url, summary, meta,
                              posted_at, status, first_seen, last_seen, notified)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'new', ?, ?, 0)
           ON CONFLICT(fingerprint) DO NOTHING""",
        (it.fingerprint, it.kind, it.source, it.title, it.url, it.hn_url, it.summary,
         json.dumps(it.meta), it.posted_at, now, now),
    )


def record_scored(con: sqlite3.Connection, it: Item, m) -> None:
    now = _now()
    con.execute(
        """INSERT INTO items (fingerprint, kind, source, title, url, hn_url, summary, meta,
                              posted_at, score, relevance, novelty, actionability, project,
                              rationale, why, status, first_seen, last_seen, notified)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'new', ?, ?, 0)
           ON CONFLICT(fingerprint) DO UPDATE SET
             last_seen = excluded.last_seen,
             summary = excluded.summary,
             meta = excluded.meta,
             score = excluded.score,
             relevance = excluded.relevance,
             novelty = excluded.novelty,
             actionability = excluded.actionability,
             project = excluded.project,
             rationale = excluded.rationale,
             why = excluded.why""",
        (it.fingerprint, it.kind, it.source, it.title, it.url, it.hn_url, it.summary,
         json.dumps(it.meta), it.posted_at, m.score, m.relevance, m.novelty, m.actionability,
         m.project, m.rationale, json.dumps(m.why), now, now),
    )


def flag_breakout(con: sqlite3.Connection, fingerprint: str, reason: str, at: str | None = None) -> bool:
    """Mark an item as a breakout. Returns True only the first time, so callers
    notify once per item even though every run re-detects it."""
    cur = con.execute(
        "UPDATE items SET breakout = 1, breakout_reason = ?, breakout_at = ? "
        "WHERE fingerprint = ? AND COALESCE(breakout, 0) = 0",
        (reason, at or _now(), fingerprint),
    )
    if cur.rowcount == 0:  # already flagged: keep the reason current, not the time
        con.execute("UPDATE items SET breakout_reason = ? WHERE fingerprint = ?", (reason, fingerprint))
    return cur.rowcount > 0


def set_rundown(con: sqlite3.Connection, fingerprint: str, rundown: dict) -> None:
    con.execute("UPDATE items SET rundown = ? WHERE fingerprint = ?",
                (json.dumps(rundown), fingerprint))


def set_scores(con: sqlite3.Connection, fingerprint: str, score: int) -> None:
    con.execute("UPDATE items SET score = ? WHERE fingerprint = ?", (score, fingerprint))


def set_status(con: sqlite3.Connection, fingerprint: str, status: str) -> bool:
    cur = con.execute("UPDATE items SET status = ? WHERE fingerprint = ?", (status, fingerprint))
    return cur.rowcount > 0


def mark_notified(con: sqlite3.Connection, fingerprints: list[str]) -> None:
    if not fingerprints:
        return
    qs = ",".join("?" * len(fingerprints))
    con.execute(f"UPDATE items SET notified = 1 WHERE fingerprint IN ({qs})", fingerprints)


def count_unscored(con: sqlite3.Connection) -> int:
    return con.execute("SELECT COUNT(*) FROM items WHERE score IS NULL").fetchone()[0]


def row_to_item(r: sqlite3.Row) -> Item:
    try:
        meta = json.loads(r["meta"] or "{}")
    except json.JSONDecodeError:
        meta = {}
    return Item(
        fingerprint=r["fingerprint"], kind=r["kind"], source=r["source"], title=r["title"],
        url=r["url"], hn_url=r["hn_url"] or "", summary=r["summary"] or "", meta=meta,
        posted_at=r["posted_at"] or "",
    )


def fetch_rows(con: sqlite3.Connection, where: str = "1=1", params: tuple = (),
               order: str = "score DESC, first_seen DESC", limit: int | None = None) -> list[sqlite3.Row]:
    sql = f"SELECT * FROM items WHERE {where} ORDER BY {order}"
    if limit:
        sql += f" LIMIT {int(limit)}"
    return con.execute(sql, params).fetchall()


def get_row(con: sqlite3.Connection, fingerprint: str) -> sqlite3.Row | None:
    return con.execute("SELECT * FROM items WHERE fingerprint = ?", (fingerprint,)).fetchone()
