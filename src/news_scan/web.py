"""Flask dashboard: browse scored items, star / read / dismiss, dive on demand."""
from __future__ import annotations

import json
import logging
import sqlite3
from datetime import date
from pathlib import Path

from flask import Flask, abort, jsonify, render_template, request

from .store import DB_PATH, connect, get_row, set_rundown, set_status as store_set_status, row_to_item
from .store import siblings as store_siblings

log = logging.getLogger(__name__)

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"
STATIC_DIR = Path(__file__).resolve().parent / "static"

STATUSES = {"new", "read", "starred", "dismissed"}


def _connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH, timeout=5.0)
    con.row_factory = sqlite3.Row
    return con


_schema_ready = False


def _ensure_schema() -> None:
    """Create/migrate through store.connect() once; tolerate a scan holding
    the write lock (retry on the next request)."""
    global _schema_ready
    if _schema_ready:
        return
    try:
        with connect():
            pass
        _schema_ready = True
    except sqlite3.OperationalError:
        pass


def _row_to_dict(r: sqlite3.Row) -> dict:
    d = dict(r)
    for k in ("meta", "why", "rundown"):
        try:
            d[k] = json.loads(d[k]) if d.get(k) else ({} if k != "why" else [])
        except (json.JSONDecodeError, TypeError):
            d[k] = {} if k != "why" else []
    if not d.get("rundown"):
        d["rundown"] = None
    d["status"] = d.get("status") or "new"
    return d


def _collapse_subjects(out: list[dict]) -> list[dict]:
    """One dashboard entry per subject (a repo and the HN posts linking to
    it). The best-ranked row in the result stands for the subject and carries
    the others' signals, rundown, breakout and HN discussion link; `linked`
    lists every other row, even ones the current filters hid. Actions on the
    entry apply to the whole subject (store writes are subject-wide)."""
    order: list[str] = []
    groups: dict[str, list[dict]] = {}
    for d in out:
        k = d.get("subject") or d["fingerprint"]
        if k not in groups:
            groups[k] = []
            order.append(k)
        groups[k].append(d)
    linked_keys = [k for k in order if k.startswith("gh:")]
    everyone: dict[str, list[dict]] = {}
    if linked_keys:
        with _connect() as con:
            for r in con.execute(f"SELECT * FROM items WHERE subject IN ({','.join('?' * len(linked_keys))})",
                                 linked_keys):
                everyone.setdefault(r["subject"], []).append(_row_to_dict(r))
    result = []
    # dedup.py: a row whose primary is in this result folds under it.
    present = {groups[k][0]["fingerprint"]: k for k in order}
    for k in order:
        rep = groups[k][0]  # rows arrive ranked; first is the best of the subject
        if rep.get("dup_of") and rep["dup_of"] in present and present[rep["dup_of"]] != k:
            prim = groups[present[rep["dup_of"]]][0]
            prim.setdefault("same_story", []).append(
                {"fingerprint": rep["fingerprint"], "kind": rep["kind"], "source": rep["source"],
                 "title": rep["title"], "url": rep["url"], "hn_url": rep.get("hn_url") or "",
                 "score": rep.get("score")})
            prim["rundown"] = prim.get("rundown") or rep.get("rundown")
            continue
        others = [o for o in everyone.get(k, []) if o["fingerprint"] != rep["fingerprint"]]
        if others:
            m = rep["meta"]
            for o in others:
                om = o["meta"]
                if o["kind"] == "hn":
                    rep["hn_url"] = rep.get("hn_url") or o.get("hn_url")
                    for key in ("points", "comments"):
                        if isinstance(om.get(key), int):
                            m[key] = max(int(m.get(key) or 0), om[key])
                elif o["kind"] == "github":
                    for key in ("stars", "stars_today"):
                        if isinstance(om.get(key), int):
                            m[key] = max(int(m.get(key) or 0), om[key])
                    m.setdefault("language", om.get("language", ""))
                rep["rundown"] = rep.get("rundown") or o.get("rundown")
                if not rep.get("breakout") and o.get("breakout"):
                    rep["breakout"], rep["breakout_reason"] = 1, o.get("breakout_reason")
                if not rep.get("scam") and o.get("scam"):
                    rep["scam"], rep["scam_reason"] = 1, o.get("scam_reason")
            rep["linked"] = [{"fingerprint": o["fingerprint"], "kind": o["kind"], "source": o["source"],
                              "title": o["title"], "hn_url": o.get("hn_url") or "", "score": o.get("score")}
                             for o in others]
        result.append(rep)
    return result


def create_app() -> Flask:
    app = Flask(__name__, template_folder=str(TEMPLATES_DIR), static_folder=str(STATIC_DIR))
    app.config["TEMPLATES_AUTO_RELOAD"] = True
    app.jinja_env.auto_reload = True
    app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0

    @app.before_request
    def _before():
        _ensure_schema()

    @app.get("/")
    def index():
        # Embed the default view so the first paint has content; the client
        # then re-queries with its saved preferences.
        try:
            with app.test_request_context("/api/items?min_score=60&days=7&status=new&status=read&status=starred"):
                initial_items = list_items().get_json()
            with app.test_request_context("/api/stats"):
                initial_stats = stats().get_json()
        except Exception as e:  # never let a DB hiccup blank the page
            log.warning("initial data failed: %s", e)
            initial_items, initial_stats = [], {}
        return render_template("dashboard.html",
                               initial={"items": initial_items, "stats": initial_stats})

    @app.get("/api/items")
    def list_items():
        """Filtered, ordered items. Text search and per-project filters are
        done server-side; grouping and keyboard state live in the client."""
        if not DB_PATH.exists():
            return jsonify([])
        min_score = int(request.args.get("min_score", 0))
        statuses = request.args.getlist("status") or ["new", "read", "starred"]
        statuses = [s for s in statuses if s in STATUSES] or ["new"]
        days = int(request.args.get("days", 0))          # 0 = all
        project = request.args.get("project", "").strip()
        kind = request.args.get("kind", "").strip()      # github | hn | ""
        q = request.args.get("q", "").strip().lower()
        include_unscored = request.args.get("include_unscored") == "1"

        where = [f"COALESCE(status, 'new') IN ({','.join('?' * len(statuses))})"]
        params: list = list(statuses)
        # Breakouts bypass the score cutoff: that cutoff is exactly what buried
        # the JEV launch post (1880 HN points, fit score 55).
        if include_unscored:
            where.append("(score IS NULL OR score >= ? OR COALESCE(breakout, 0) = 1)")
        else:
            where.append("(score >= ? OR COALESCE(breakout, 0) = 1)")
        params.append(min_score)
        if request.args.get("breakouts_only") == "1":
            where.append("COALESCE(breakout, 0) = 1")
        # Scam alerts (scam.py) are kept in the record but stay out of every
        # view unless asked for; a breakout flag does not bring one back.
        if request.args.get("show_scams") != "1":
            where.append("COALESCE(scam, 0) = 0")
        if days:
            where.append("julianday('now','localtime') - julianday(first_seen) <= ?")
            params.append(days)
        if project:
            where.append("COALESCE(project, 'general') = ?")
            params.append(project)
        if kind in ("github", "hn", "reddit"):
            where.append("kind = ?")
            params.append(kind)
        sql = (f"SELECT * FROM items WHERE {' AND '.join(where)} "
               "ORDER BY COALESCE(breakout, 0) DESC, score IS NULL, score DESC, first_seen DESC")
        with _connect() as con:
            rows = con.execute(sql, params).fetchall()
        out = [_row_to_dict(r) for r in rows]
        if q:
            def hit(d: dict) -> bool:
                hay = " ".join([
                    d.get("title") or "", d.get("summary") or "", d.get("rationale") or "",
                    d.get("project") or "", " ".join(d.get("why") or []),
                    json.dumps(d.get("rundown") or {}),
                ]).lower()
                return q in hay
            out = [d for d in out if hit(d)]
        return jsonify(_collapse_subjects(out))

    @app.post("/api/items/<path:fingerprint>/status")
    def set_status(fingerprint: str):
        status = (request.get_json(silent=True) or {}).get("status")
        if status not in STATUSES:
            abort(400, f"status must be one of {sorted(STATUSES)}")
        with _connect() as con:
            ok = store_set_status(con, fingerprint, status)
            con.commit()
        if not ok:
            abort(404)
        return jsonify({"fingerprint": fingerprint, "status": status})

    @app.post("/api/items/<path:fingerprint>/dive")
    def dive(fingerprint: str):
        """Run the deep pass for one item on demand. Synchronous: 6-20 s with
        the model warm, longer if it has to load. The client shows a spinner."""
        from .config import load_profile, load_settings
        from .deep import gather, rundown
        from .resident import apply_resident
        with _connect() as con:
            r = get_row(con, fingerprint)
        if r is None:
            abort(404)
        settings = load_settings()
        profile = load_profile()
        apply_resident(settings.ollama)
        it = row_to_item(r)
        from .history import earlier_text
        with _connect() as con:
            hn_ids = [x["fingerprint"].split(":", 1)[1] for x in store_siblings(con, fingerprint) if x["kind"] == "hn"]
            earlier = earlier_text(con, it)
        try:
            ctx = gather(it, settings, hn_ids, earlier)
            rd = rundown(settings.ollama, profile, it, ctx)
        except Exception as e:  # Ollama down, network, etc.
            log.warning("dive failed for %s: %s", fingerprint, e)
            abort(502, f"dive failed: {e}")
        with _connect() as con:
            set_rundown(con, fingerprint, rd)
            # gather() may have refreshed repo facts (stars, license, pushed_at)
            con.execute("UPDATE items SET meta = ?, summary = ? WHERE fingerprint = ?",
                        (json.dumps(it.meta), it.summary, fingerprint))
            con.commit()
        return jsonify({"fingerprint": fingerprint, "rundown": rd, "meta": it.meta, "summary": it.summary})

    @app.post("/api/items/<path:fingerprint>/discuss")
    def discuss_item(fingerprint: str):
        """Write a briefing and open a conversation about the item in a new
        terminal window: {"with": "claude"} (Claude Code, opus by default) or
        {"with": "local"} (streaming chat on the resident Ollama model)."""
        from .config import load_profile, load_settings
        from .discuss import start
        with_ = (request.get_json(silent=True) or {}).get("with", "claude")
        if with_ not in ("claude", "local"):
            abort(400, "with must be 'claude' or 'local'")
        with _connect() as con:
            r = get_row(con, fingerprint)
        if r is None:
            abort(404)
        try:
            result = start(_row_to_dict(r), load_profile(), load_settings(), with_)
        except Exception as e:
            log.warning("discuss failed for %s: %s", fingerprint, e)
            abort(502, f"discuss failed: {e}")
        return jsonify({"fingerprint": fingerprint, **result})

    @app.get("/api/stats")
    def stats():
        if not DB_PATH.exists():
            return jsonify({"total": 0, "by_status": {}, "projects": [], "unscored": 0, "today": 0})
        today = date.today().isoformat()
        with _connect() as con:
            by_status = {r["status"] or "new": r["n"] for r in con.execute(
                "SELECT COALESCE(status,'new') AS status, COUNT(*) AS n FROM items GROUP BY status")}
            projects = [r["p"] for r in con.execute(
                "SELECT COALESCE(project,'general') AS p, COUNT(*) AS n FROM items "
                "WHERE score IS NOT NULL GROUP BY p ORDER BY n DESC")]
            unscored = con.execute("SELECT COUNT(*) FROM items WHERE score IS NULL").fetchone()[0]
            today_n = con.execute("SELECT COUNT(*) FROM items WHERE substr(first_seen,1,10) = ?",
                                  (today,)).fetchone()[0]
            breakouts_7d = con.execute(
                "SELECT COUNT(*) FROM items WHERE breakout = 1 "
                "AND julianday('now','localtime') - julianday(breakout_at) <= 7").fetchone()[0]
            scams_7d = con.execute(
                "SELECT COUNT(*) FROM items WHERE scam = 1 "
                "AND julianday('now','localtime') - julianday(scam_at) <= 7").fetchone()[0]
            total = sum(by_status.values())
        return jsonify({"total": total, "by_status": by_status, "projects": projects,
                        "unscored": unscored, "today": today_n, "breakouts_7d": breakouts_7d,
                        "scams_7d": scams_7d})

    return app


def main(host: str = "127.0.0.1", port: int = 8766) -> None:
    app = create_app()
    app.run(host=host, port=port, debug=False, use_reloader=False)


if __name__ == "__main__":
    main()
