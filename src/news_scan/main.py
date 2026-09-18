"""news-scan CLI: run | rescore | recompute | dive | list | mark."""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import shutil
import socket
import subprocess
import sys
import time
from datetime import date, datetime, timezone

import requests

from .config import REPORTS_DIR, Settings, load_profile, load_settings
from .deep import gather, render_rundown, resolve_target, rundown
from .matcher import combine, score_item
from .report import (Scored, entry, notify, notify_breakouts, notify_deferred, notify_failure, render_markdown,
                     scored_from_row, write_report)
from .resident import apply_resident
from .breakout import detect as detect_breakout
from .sources import github_search, github_trending, hackernews
from .sources.base import Item
from .store import (connect, count_unscored, fetch_rows, filter_new, flag_breakout, get_row, mark_notified,
                    record_scored, record_unscored, row_to_item, set_rundown, set_scores,
                    set_status, touch_seen)

log = logging.getLogger("news_scan")

# A run where most scoring calls fail is a broken run, not a quiet day.
SCORE_FAILURE_ALERT_RATE = 0.5

WEB_HOST = "127.0.0.1"
WEB_PORT = 8766  # job-scan holds 8765
WEB_URL = f"http://{WEB_HOST}:{WEB_PORT}/"


def _port_open(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.3)
        return sock.connect_ex((host, port)) == 0


def _ensure_web_running() -> None:
    if _port_open(WEB_HOST, WEB_PORT):
        return
    log.info("starting dashboard server at %s", WEB_URL)
    subprocess.Popen([sys.executable, "-m", "news_scan", "serve"],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    for _ in range(20):
        if _port_open(WEB_HOST, WEB_PORT):
            return
        time.sleep(0.25)
    log.warning("dashboard didn't come up in time")


def _xdg_open(url: str) -> None:
    if not shutil.which("xdg-open"):
        return
    subprocess.Popen(["xdg-open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     env={**os.environ}, start_new_session=True)


def setup_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )


def _ollama_up(host: str) -> bool:
    try:
        requests.get(f"{host}/api/tags", timeout=5).raise_for_status()
        return True
    except requests.RequestException:
        return False


# ── collection ────────────────────────────────────────────────────────────

def collect(settings: Settings, profile, only: set[str] | None = None, watch: bool = False) -> list[Item]:
    """Pull every enabled source and merge on fingerprint. Front-page HN wins
    over a keyword hit for the same story; trending wins over search for the
    same repo (its stars-today is the better velocity signal). `watch` is the
    intraday profile: only the sources that can show a breakout, cheaply."""
    s = settings.sources
    items: list[Item] = []
    on = lambda name: only is None or name in only  # noqa: E731
    if s.github_trending and on("github"):
        langs = [""] if watch else s.github_trending_languages
        items += github_trending.fetch(langs, s.github_trending_since)
    if s.github_search and on("github"):
        items += github_search.fetch(s.github_recent_days, s.github_search_min_stars, s.github_search_max)
        if not watch:
            items += github_search.fetch(s.github_search_days, s.github_search_min_stars, s.github_search_max)
    if s.hn_front and on("hn"):
        items += hackernews.front_page(s.hn_front_max)
    if s.hn_top24 and on("hn"):
        items += hackernews.window(24, s.hn_top24_min_points, 100, "hn-top24")
    if s.hn_rising and on("hn"):
        items += hackernews.window(s.hn_rising_hours, s.hn_rising_min_points, 100, "hn-rising")
    if s.hn_search and on("hn") and not watch:
        queries = s.hn_queries or profile.topics
        items += hackernews.search(queries, s.hn_search_hours, s.hn_search_min_points, s.hn_search_max_per_query)
    merged: dict[str, Item] = {}
    for it in items:
        if it.fingerprint not in merged:
            merged[it.fingerprint] = it
        else:
            # keep the first (higher-priority) source; fold in any richer meta
            cur = merged[it.fingerprint]
            for k, v in it.meta.items():
                cur.meta.setdefault(k, v)
            if not cur.summary and it.summary:
                cur.summary = it.summary
    return list(merged.values())


# ── breakouts ─────────────────────────────────────────────────────────────

def flag_breakouts(con, items: list[Item], settings: Settings) -> list[str]:
    """Detect breakouts among `items` (numbers only), and flag the ones whose
    STORED relevance clears the floor. Returns fingerprints flagged for the
    first time, i.e. the ones to notify about."""
    cfg = settings.breakout
    fresh: list[str] = []
    for it in items:
        reason = detect_breakout(it, cfg)
        if not reason:
            continue
        r = get_row(con, it.fingerprint)
        if r is None or r["relevance"] is None:
            continue  # not scored yet; the next pass that scores it will flag it
        if int(r["relevance"]) < cfg.min_relevance:
            log.info("breakout below relevance floor: %s (%s, rel %s)", it.title, reason, r["relevance"])
            continue
        if flag_breakout(con, it.fingerprint, reason):
            log.info("BREAKOUT: %s (%s, rel %s)", it.title, reason, r["relevance"])
            fresh.append(it.fingerprint)
    return fresh


def recent_breakouts(con, hours: int = 24) -> list[Scored]:
    rows = fetch_rows(con, "breakout = 1 AND julianday('now', 'localtime') - julianday(breakout_at) <= ?",
                      (hours / 24,), order="score DESC")
    return [scored_from_row(r) for r in rows]


def dive_breakouts(settings: Settings, profile, con, fps: list[str], cap: int) -> int:
    """Rundowns for fresh breakouts that lack one, best first, up to `cap`."""
    n = 0
    for fp in fps:
        if n >= cap:
            break
        r = get_row(con, fp)
        if r is None or r["rundown"]:
            continue
        it = row_to_item(r)
        log.info("breakout rundown: %s", it.title)
        try:
            ctx = gather(it, settings)
            set_rundown(con, fp, rundown(settings.ollama, profile, it, ctx))
            n += 1
        except Exception as e:
            log.warning("breakout rundown failed for %s: %s", fp, e)
    return n


# ── deep pass ─────────────────────────────────────────────────────────────

def deep_pass(settings: Settings, profile, con, scored: list[Scored]) -> int:
    cands = sorted((s for s in scored if s.match.score >= settings.deep_min_score),
                   key=lambda s: -s.match.score)[: settings.deep_max_per_run]
    for s in cands:
        log.info("deep pass: %s (%d)", s.item.title, s.match.score)
        try:
            ctx = gather(s.item, settings)
            s.rundown = rundown(settings.ollama, profile, s.item, ctx)
            set_rundown(con, s.item.fingerprint, s.rundown)
        except Exception as e:
            log.warning("deep pass failed for %s: %s", s.item.fingerprint, e)
    return sum(1 for s in cands if s.rundown)


# ── commands ──────────────────────────────────────────────────────────────

def _apply_model_override(settings: Settings, args: argparse.Namespace) -> None:
    m = getattr(args, "model", "")
    if m:
        settings.ollama.model = m
        settings.ollama.deep_model = m
        log.info("model override: %s", m)


def _pick_model(settings: Settings, args: argparse.Namespace) -> None:
    """An explicit --model wins; otherwise adopt the resident runner if any."""
    if getattr(args, "model", ""):
        return
    apply_resident(settings.ollama)


def cmd_run(args: argparse.Namespace) -> int:
    settings = load_settings()
    _apply_model_override(settings, args)
    profile = load_profile()
    log.info("profile: %d projects, %d topics", len(profile.projects), len(profile.topics))

    only = set(args.sources.split(",")) if args.sources else None
    t0 = time.monotonic()
    items = collect(settings, profile, only)
    log.info("collected %d unique items in %.1fs", len(items), time.monotonic() - t0)

    with connect() as con:
        new_fps = filter_new(con, [it.fingerprint for it in items])
        new_items = [it for it in items if it.fingerprint in new_fps]
        touch_seen(con, [it for it in items if it.fingerprint not in new_fps])
        log.info("%d new, %d already seen", len(new_items), len(items) - len(new_items))

        defer = args.no_llm or not _ollama_up(settings.ollama.host)
        if defer:
            reason = "--no-llm" if args.no_llm else f"Ollama unreachable at {settings.ollama.host}"
            log.warning("scoring deferred (%s): recording %d items unscored", reason, len(new_items))
            for it in new_items:
                record_unscored(con, it)
            backlog = count_unscored(con)
            to_score: list[Item] = []
        else:
            _pick_model(settings, args)
            to_score = new_items
            if args.limit:
                to_score = to_score[: args.limit]
            elif len(to_score) > settings.max_score_per_run:
                log.info("capping at max_score_per_run=%d", settings.max_score_per_run)
                to_score = to_score[: settings.max_score_per_run]
            # Whatever we do not score this run still enters dedup, unscored.
            for it in new_items[len(to_score):]:
                record_unscored(con, it)

        scored: list[Scored] = []
        failed = 0
        for i, it in enumerate(to_score, 1):
            log.info("[%d/%d] %s", i, len(to_score), it.title)
            try:
                m = score_item(settings.ollama, profile, it, settings.scoring)
            except Exception as e:
                log.warning("scoring failed for %s: %s", it.fingerprint, e)
                failed += 1
                record_unscored(con, it)
                continue
            scored.append(Scored(item=it, match=m))
            record_scored(con, it, m)

        dived = 0
        if scored and not args.no_deep:
            dived = deep_pass(settings, profile, con, scored)
        mark_notified(con, [s.item.fingerprint for s in scored])

        # Breakouts: every item this run touched, new or already stored, is
        # re-checked with today's numbers (a story scored at 40 pts yesterday
        # can be at 1500 today).
        fresh_breakouts = flag_breakouts(con, items, settings) if not defer else []
        if fresh_breakouts and not args.no_deep and not defer:
            dived += dive_breakouts(settings, profile, con, fresh_breakouts, settings.breakout.watch_deep_max)
        breakouts = recent_breakouts(con)

    today_report = REPORTS_DIR / f"{date.today().isoformat()}.md"
    if not new_items and today_report.exists():
        # A second run today with nothing new must not overwrite the morning's report.
        report_path = str(today_report)
        log.info("nothing new; keeping existing report %s", report_path)
    else:
        report_path = write_report(scored, settings, deferred=len(new_items) if defer else 0,
                                   backlog=backlog if defer else 0, breakouts=breakouts)
        log.info("report written: %s", report_path)

    if defer:
        if not args.no_notify:
            notify_deferred(len(new_items), backlog)
        print(f"\nDone. {len(new_items)} items collected, not scored ({backlog} unscored total). "
              f"Report: {report_path}")
        return 0

    if not args.no_notify:
        notify(scored, settings, report_path, breakouts=[b for b in breakouts if b.item.fingerprint in fresh_breakouts])
    above = sum(1 for s in scored if s.match.score >= settings.min_score)
    print(f"\nDone. {above} items above cutoff, {dived} rundowns. Report: {report_path}")
    print(f"Dashboard: {WEB_URL}")
    if not args.no_open and above > 0:
        _ensure_web_running()
        _xdg_open(WEB_URL)

    attempted = len(to_score)
    if attempted and failed >= 2 and failed / attempted >= SCORE_FAILURE_ALERT_RATE:
        log.error("scoring failed for %d/%d items — is Ollama up and the model loaded?", failed, attempted)
        if not args.no_notify:
            notify_failure(failed, attempted)
        return 1
    return 0


def _unit_active(unit: str) -> bool:
    try:
        out = subprocess.run(["systemctl", "--user", "is-active", unit], capture_output=True, text=True, timeout=5)
        return out.stdout.strip() in ("active", "activating")
    except (OSError, subprocess.SubprocessError):
        return False


def _foreign_model_resident(settings: Settings) -> str | None:
    """Name of a loaded model outside our families (e.g. an RP chat on qwen),
    or None. The watch must not evict someone's interactive session."""
    try:
        models = requests.get(f"{settings.ollama.host}/api/ps", timeout=5).json().get("models") or []
    except (requests.RequestException, ValueError):
        return None
    fams = {f.lower() for f in settings.ollama.resident_families}
    ours = [m for m in models if m.get("name", "").split(":", 1)[0].lower() in fams]
    others = [m["name"] for m in models if m not in ours and "embed" not in m.get("name", "").lower()]
    return others[0] if others and not ours else None


def cmd_watch(args: argparse.Namespace) -> int:
    """Intraday breakout watch. Cheap: fetch only the sources that can show a
    breakout (~6 requests), detect numerically, and spend LLM calls only on
    NEW breakout candidates. Everything else is left for the morning run, so
    the daily report and its dedup are unchanged. No report file is written."""
    settings = load_settings()
    profile = load_profile()
    for unit in ("job-scan.service", "news-scan.service"):
        if _unit_active(unit) and not args.force:
            log.info("%s is running; skipping this watch", unit)
            return 0
    t0 = time.monotonic()
    items = collect(settings, profile, watch=True)
    cands = [it for it in items if detect_breakout(it, settings.breakout)]
    log.info("watch: %d items fetched in %.1fs, %d breakout candidates", len(items), time.monotonic() - t0, len(cands))
    if not cands:
        return 0
    with connect() as con:
        new_fps = filter_new(con, [it.fingerprint for it in cands])
        known = [it for it in cands if it.fingerprint not in new_fps]
        touch_seen(con, known)
        unscored = [it for it in cands if it.fingerprint in new_fps]
        # One LLM verdict for the whole watch: never evict someone else's
        # loaded model, never block on a missing server.
        foreign = _foreign_model_resident(settings)
        llm_ok = not args.no_llm and not foreign and _ollama_up(settings.ollama.host)
        if llm_ok:
            apply_resident(settings.ollama)
        elif unscored:
            why = f"{foreign} is loaded (someone else's session)" if foreign else "LLM unavailable"
            log.info("watch: %s; %d new candidates wait for the next watch", why, len(unscored))
            unscored = []
        for it in unscored:
            try:
                m = score_item(settings.ollama, profile, it, settings.scoring)
            except Exception as e:
                log.warning("watch scoring failed for %s: %s", it.fingerprint, e)
                continue
            record_scored(con, it, m)
        fresh = flag_breakouts(con, cands, settings)
        if fresh and llm_ok and not args.no_deep:
            dive_breakouts(settings, profile, con, fresh, settings.breakout.watch_deep_max)
        new = [scored_from_row(get_row(con, fp)) for fp in fresh]
    if new and not args.no_notify:
        notify_breakouts(new, WEB_URL)
    for b in new:
        print(f"BREAKOUT {b.match.score:3d}  {b.item.title}  ({b.breakout_reason})  → {b.match.project}")
    if not new:
        log.info("watch: no new breakouts above the relevance floor")
    return 0


def cmd_breakouts(args: argparse.Namespace) -> int:
    """List breakouts; --backfill N re-checks stored items first-seen in the
    last N days against the breakout rules (using their stored numbers)."""
    settings = load_settings()
    with connect() as con:
        if args.backfill:
            rows = fetch_rows(con, "julianday('now','localtime') - julianday(first_seen) <= ? AND relevance IS NOT NULL",
                              (args.backfill,), order="first_seen")
            n = 0
            for r in rows:
                it = row_to_item(r)
                # Judge each item at the moment it was first seen, not now.
                seen = datetime.fromisoformat(r["first_seen"]).astimezone(timezone.utc)
                reason = detect_breakout(it, settings.breakout, now=seen)
                if reason and int(r["relevance"]) >= settings.breakout.min_relevance:
                    n += flag_breakout(con, it.fingerprint, reason + " (backfill)", at=r["first_seen"])
            print(f"backfill: flagged {n} of {len(rows)} stored items from the last {args.backfill} days")
        rows = fetch_rows(con, "breakout = 1", order="breakout_at DESC", limit=args.limit)
        for r in rows:
            s = scored_from_row(r)
            print(f"{str(r['breakout_at'])[:16]}  {s.match.score:3d}  rel {s.match.relevance:3d}  {s.item.title[:70]}")
            print(f"{'':18}{r['breakout_reason']}  → {s.match.project}")
    return 0


def cmd_rescore(args: argparse.Namespace) -> int:
    """Re-triage stored items from their saved summary/meta. --unscored-only
    is the defer-mode sweep; without it, everything is re-scored under the
    current prompt (use after editing profile.yaml or the rubric)."""
    settings = load_settings()
    _apply_model_override(settings, args)
    profile = load_profile()
    if not _ollama_up(settings.ollama.host):
        print(f"Ollama unreachable at {settings.ollama.host}", file=sys.stderr)
        return 1
    _pick_model(settings, args)
    where = "score IS NULL" if args.unscored_only else "1=1"
    with connect() as con:
        rows = fetch_rows(con, where, order="first_seen DESC", limit=args.limit)
        log.info("rescoring %d items", len(rows))
        scored: list[Scored] = []
        failed = 0
        for i, r in enumerate(rows, 1):
            it = row_to_item(r)
            log.info("[%d/%d] %s", i, len(rows), it.title)
            try:
                m = score_item(settings.ollama, profile, it, settings.scoring)
            except Exception as e:
                log.warning("scoring failed for %s: %s", it.fingerprint, e)
                failed += 1
                continue
            record_scored(con, it, m)
            scored.append(Scored(item=it, match=m))
        dived = 0
        if scored and not args.no_deep:
            dived = deep_pass(settings, profile, con, scored)
    if args.report:
        # A separate file: the day's scheduled report must not be clobbered.
        REPORTS_DIR.mkdir(parents=True, exist_ok=True)
        path = REPORTS_DIR / f"{date.today().isoformat()}-rescore.md"
        path.write_text(render_markdown(scored, settings))
        print(f"Report: {path}")
    above = sum(1 for s in scored if s.match.score >= settings.min_score)
    print(f"Rescored {len(scored)} ({failed} failed): {above} above cutoff, {dived} rundowns.")
    return 0 if not rows or failed < len(rows) else 1


def cmd_recompute(args: argparse.Namespace) -> int:
    """Recombine stored sub-scores under the current scoring knobs. No LLM."""
    settings = load_settings()
    n = 0
    with connect() as con:
        for r in fetch_rows(con, "relevance IS NOT NULL"):
            it = row_to_item(r)
            new = combine(int(r["relevance"]), int(r["novelty"]), int(r["actionability"]),
                          it.popularity(), settings.scoring)
            if new != r["score"]:
                set_scores(con, r["fingerprint"], new)
                n += 1
    print(f"Recomputed: {n} scores changed.")
    return 0


def cmd_dive(args: argparse.Namespace) -> int:
    """Full rundown of one repo / HN story, on demand."""
    settings = load_settings()
    _apply_model_override(settings, args)
    profile = load_profile()
    it = resolve_target(args.target)
    ctx = gather(it, settings)
    if args.context_only:
        print(f"# {it.title}\n{it.url}\n{it.badge()}\n\n{ctx}")
        return 0
    if not _ollama_up(settings.ollama.host):
        print(f"Ollama unreachable at {settings.ollama.host}", file=sys.stderr)
        return 1
    _pick_model(settings, args)
    rd = rundown(settings.ollama, profile, it, ctx)
    lines = [f"# {it.title}", "", f"{it.url}  ", f"*{it.badge()}*", ""] + render_rundown(rd)
    text = "\n".join(lines) + "\n"
    print(text)
    with connect() as con:
        if get_row(con, it.fingerprint) is None:
            record_unscored(con, it)
        set_rundown(con, it.fingerprint, rd)
    if args.save:
        d = REPORTS_DIR / "dives"
        d.mkdir(parents=True, exist_ok=True)
        slug = re.sub(r"[^\w.-]+", "-", it.title).strip("-")[:80]
        path = d / f"{date.today().isoformat()}-{slug}.md"
        path.write_text(text)
        print(f"Saved: {path}")
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    settings = load_settings()
    min_score = args.min_score if args.min_score is not None else settings.min_score
    where, params = "score >= ?", (min_score,)
    if args.project:
        where += " AND project = ?"
        params += (args.project,)
    if args.status:
        where += " AND status = ?"
        params += (args.status,)
    with connect() as con:
        rows = fetch_rows(con, where, params, limit=args.limit)
        for i, r in enumerate(rows, 1):
            s = scored_from_row(r)
            flag = "*" if s.rundown else " "
            proj = f" → {s.match.project}" if s.match.project != "general" else ""
            print(f"{i:3d}. {s.match.score:3d}{flag} {s.item.title}{proj}  ({r['status']}, {r['first_seen'][:10]})")
            print(f"      {s.item.url}")
            if args.verbose and s.match.rationale:
                print(f"      {s.match.rationale}")
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    """Print one stored item as a report entry (rationale, why, rundown)."""
    with connect() as con:
        r = get_row(con, args.fingerprint) or _find_by_title(con, args.fingerprint)
        if r is None:
            print("not found", file=sys.stderr)
            return 1
        print("\n".join(entry(scored_from_row(r))))
    return 0


def _find_by_title(con, needle: str):
    rows = con.execute("SELECT * FROM items WHERE title LIKE ? ORDER BY score DESC LIMIT 1",
                       (f"%{needle}%",)).fetchall()
    return rows[0] if rows else None


def cmd_mark(args: argparse.Namespace) -> int:
    with connect() as con:
        r = get_row(con, args.fingerprint) or _find_by_title(con, args.fingerprint)
        if r is None:
            print("not found", file=sys.stderr)
            return 1
        set_status(con, r["fingerprint"], args.status)
        print(f"{r['title']}: {args.status}")
    return 0


def _row_for(con, ref: str):
    return get_row(con, ref) or _find_by_title(con, ref)


def cmd_discuss(args: argparse.Namespace) -> int:
    """Open a conversation about one item (fingerprint or title substring)."""
    from .discuss import briefing_markdown, start, write_briefing
    from .web import _row_to_dict
    settings = load_settings()
    profile = load_profile()
    with connect() as con:
        r = _row_for(con, args.item)
        if r is None:
            print("not found", file=sys.stderr)
            return 1
        d = _row_to_dict(r)
    if args.briefing_only:
        path = write_briefing(d, profile)
        print(briefing_markdown(d, profile))
        print(f"\n[written to {path}]", file=sys.stderr)
        return 0
    result = start(d, profile, settings, args.with_, here=args.here)
    print(f"{result['with']}: launched via {result['how']} in {result['cwd']}\nbriefing: {result['briefing']}")
    return 0


def cmd_chat(args: argparse.Namespace) -> int:
    """The local-model REPL (what the 'Discuss · local' window runs)."""
    from .discuss import chat
    from .web import _row_to_dict
    settings = load_settings()
    profile = load_profile()
    with connect() as con:
        r = _row_for(con, args.item)
        if r is None:
            print("not found", file=sys.stderr)
            return 1
        d = _row_to_dict(r)
    return chat(d, profile, settings)


def cmd_serve(args: argparse.Namespace) -> int:
    from .web import main as web_main
    log.info("serving dashboard on http://%s:%d/", args.host, args.port)
    web_main(host=args.host, port=args.port)
    return 0


def cmd_open(args: argparse.Namespace) -> int:
    _ensure_web_running()
    _xdg_open(WEB_URL)
    print(WEB_URL)
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="news-scan", description="daily GitHub trending + HN scan scored against your interests")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd")

    run = sub.add_parser("run", help="collect, triage, deep-dive, report (default)")
    run.add_argument("--no-llm", action="store_true", help="collect only; store items unscored")
    run.add_argument("--no-deep", action="store_true", help="skip the README/article rundown pass")
    run.add_argument("--no-notify", action="store_true")
    run.add_argument("--no-open", action="store_true", help="don't open the dashboard after the run")
    run.add_argument("--limit", type=int, default=0, help="triage at most N new items")
    run.add_argument("--sources", default="", help="comma list: github,hn")
    run.add_argument("--model", default="", help="override the Ollama model for this invocation")
    run.set_defaults(func=cmd_run)

    rs = sub.add_parser("rescore", help="re-triage stored items (--unscored-only = defer sweep)")
    rs.add_argument("--unscored-only", action="store_true")
    rs.add_argument("--limit", type=int, default=0)
    rs.add_argument("--no-deep", action="store_true")
    rs.add_argument("--report", action="store_true", help="also write reports/<date>-rescore.md from the rescored set")
    rs.add_argument("--model", default="", help="override the Ollama model for this invocation")
    rs.set_defaults(func=cmd_rescore)

    rc = sub.add_parser("recompute", help="recombine stored sub-scores under current knobs (no LLM)")
    rc.set_defaults(func=cmd_recompute)

    dv = sub.add_parser("dive", help="full rundown of owner/repo, a GitHub URL, or an HN id/URL")
    dv.add_argument("target")
    dv.add_argument("--save", action="store_true", help="also write reports/dives/<date>-<slug>.md")
    dv.add_argument("--context-only", action="store_true", help="print the gathered material, no LLM")
    dv.add_argument("--model", default="", help="override the Ollama model for this invocation")
    dv.set_defaults(func=cmd_dive)

    ls = sub.add_parser("list", help="stored items above a score")
    ls.add_argument("--min-score", type=int, default=None)
    ls.add_argument("--project", default="")
    ls.add_argument("--status", default="")
    ls.add_argument("--limit", type=int, default=50)
    ls.set_defaults(func=cmd_list)

    sh = sub.add_parser("show", help="print one item's full entry (fingerprint or title substring)")
    sh.add_argument("fingerprint")
    sh.set_defaults(func=cmd_show)

    mk = sub.add_parser("mark", help="set status: new | read | starred | dismissed")
    mk.add_argument("fingerprint")
    mk.add_argument("status", choices=["new", "read", "starred", "dismissed"])
    mk.set_defaults(func=cmd_mark)

    wt = sub.add_parser("watch", help="intraday breakout watch (cheap; notifies on new breakouts)")
    wt.add_argument("--no-llm", action="store_true")
    wt.add_argument("--no-deep", action="store_true")
    wt.add_argument("--no-notify", action="store_true")
    wt.add_argument("--force", action="store_true", help="run even while a scan is running")
    wt.set_defaults(func=cmd_watch)

    bo = sub.add_parser("breakouts", help="list breakouts (--backfill N to re-check the last N days)")
    bo.add_argument("--backfill", type=int, default=0)
    bo.add_argument("--limit", type=int, default=30)
    bo.set_defaults(func=cmd_breakouts)

    ds = sub.add_parser("discuss", help="open a conversation about an item (fingerprint or title substring)")
    ds.add_argument("item")
    ds.add_argument("--with", dest="with_", choices=["claude", "local"], default="claude")
    ds.add_argument("--here", action="store_true", help="run in this terminal instead of a new window")
    ds.add_argument("--briefing-only", action="store_true", help="print + write the briefing, launch nothing")
    ds.set_defaults(func=cmd_discuss)

    ch = sub.add_parser("chat", help="local-model chat about an item (used by discuss --with local)")
    ch.add_argument("item")
    ch.set_defaults(func=cmd_chat)

    sv = sub.add_parser("serve", help="run the dashboard web server")
    sv.add_argument("--host", default=WEB_HOST)
    sv.add_argument("--port", type=int, default=WEB_PORT)
    sv.set_defaults(func=cmd_serve)

    op = sub.add_parser("open", help="open the dashboard in the browser (starts the server if needed)")
    op.set_defaults(func=cmd_open)

    args = p.parse_args(argv)
    setup_logging(args.verbose)
    if not args.cmd:
        args = p.parse_args(["run", *(argv or [])])
        setup_logging(args.verbose)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
