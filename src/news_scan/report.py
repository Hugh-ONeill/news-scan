"""Render the daily markdown report and the notify-send digest."""
from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
from dataclasses import dataclass, field
from datetime import date

from .config import REPORTS_DIR, Settings
from .deep import render_rundown
from .matcher import Match
from .sources.base import Item


@dataclass
class Scored:
    item: Item
    match: Match
    rundown: dict | None = None
    unscored: bool = False
    breakout_reason: str = ""
    scam_reason: str = ""            # set when the item is a scam alert (scam.py)
    dup_of: str = ""                 # fingerprint of the entry this one folds into (dedup.py)
    also: list = field(default_factory=list)   # Scored folded into this one


def _rank(s: Scored) -> tuple:
    return (-s.match.score, -s.item.popularity())


def collapse_scored(scored: list[Scored]) -> list[Scored]:
    """One entry per subject (a repo and the HN posts linking to it), best
    scored first; the kept entry carries the others' signals: HN points and
    discussion link on a repo, stars on an HN post."""
    from .subject import subject_of
    groups: dict[str, list[Scored]] = {}
    for s in scored:
        groups.setdefault(subject_of(s.item.kind, s.item.fingerprint, s.item.url), []).append(s)
    out: list[Scored] = []
    for members in groups.values():
        members.sort(key=lambda s: (_rank(s), s.item.kind != "github"))
        keep = members[0]
        for o in members[1:]:
            om, km = o.item.meta, keep.item.meta
            if o.item.kind == "hn":
                keep.item.hn_url = keep.item.hn_url or o.item.hn_url
                for k in ("points", "comments"):
                    if isinstance(om.get(k), int):
                        km[k] = max(int(km.get(k) or 0), om[k])
            elif o.item.kind == "github":
                for k in ("stars", "stars_today"):
                    if isinstance(om.get(k), int):
                        km[k] = max(int(km.get(k) or 0), om[k])
                km.setdefault("language", om.get("language", ""))
            keep.rundown = keep.rundown or o.rundown
            keep.breakout_reason = keep.breakout_reason or o.breakout_reason
        out.append(keep)
    return fold_duplicates(out)


def fold_duplicates(entries: list[Scored]) -> list[Scored]:
    """An entry whose dup_of names another entry in the list folds under it
    (listed in its `also`); one whose primary is absent stands on its own."""
    by_fp = {e.item.fingerprint: e for e in entries}
    out: list[Scored] = []
    for e in entries:
        primary = by_fp.get(e.dup_of) if e.dup_of else None
        if primary is not None and primary is not e:
            primary.also.append(e)
            primary.rundown = primary.rundown or e.rundown
            primary.breakout_reason = primary.breakout_reason or e.breakout_reason
        else:
            out.append(e)
    return out


def pick_top(ranked: list[Scored], top_n: int, per_project: int) -> tuple[list[Scored], list[Scored]]:
    """The top block: best first, but no project takes more than `per_project`
    seats, so a busy project's fifth item yields to another project's first.
    Everything not seated stays in rank order for the "also" list. Breakouts
    are not in `ranked`; they have their own section."""
    top: list[Scored] = []
    rest: list[Scored] = []
    seats: dict[str, int] = {}
    for s in ranked:
        proj = s.match.project or "general"
        if len(top) < top_n and (per_project <= 0 or seats.get(proj, 0) < per_project):
            top.append(s)
            seats[proj] = seats.get(proj, 0) + 1
        else:
            rest.append(s)
    return top, rest


def discussion_label(it: Item) -> str:
    return f"r/{it.meta.get('subreddit', '?')} thread" if it.kind == "reddit" else "HN discussion"


def _source_tag(it: Item) -> str:
    if it.source.startswith("reddit-"):
        return "r/" + it.source[len("reddit-"):]
    return {
        "github-trending": "GH trending", "github-search": "GH new",
        "hn-front": "HN front", "hn-search": "HN search", "dive": "dive",
        "hn-top24": "HN top 24h", "hn-rising": "HN rising",
    }.get(it.source, it.source)


def entry(s: Scored, compact: bool = False) -> list[str]:
    it, m = s.item, s.match
    head = f"### [{it.title}]({it.url}) — **{'unscored' if s.unscored else m.score}**"
    meta_bits = [_source_tag(it), it.badge()]
    if s.breakout_reason:
        meta_bits.insert(0, f"▲ {s.breakout_reason}")
    if m.project and m.project != "general":
        meta_bits.append(f"→ {m.project}")
    if it.hn_url:
        meta_bits.append(f"[{discussion_label(it)}]({it.hn_url})")
    meta = " · ".join(b for b in meta_bits if b)
    body = [head, "", f"*{meta}*", ""]
    for a in s.also:
        a_bits = [_source_tag(a.item), a.item.badge()]
        if a.item.hn_url and a.item.hn_url != it.hn_url:
            a_bits.append(f"[{discussion_label(a.item)}]({a.item.hn_url})")
        body += [f"*Same story:* [{a.item.title}]({a.item.url}) · " + " · ".join(b for b in a_bits if b)]
    if s.also:
        body.append("")
    if it.summary and it.kind == "github":
        body += [f"{it.summary}", ""]
    if m.rationale:
        body += [f"> {m.rationale}", ""]
    if compact:
        return [l for l in body if l != ""] + [""]
    if m.why:
        body += [f"- {w}" for w in m.why] + [""]
    if not s.unscored:
        body += [f"<sub>relevance {m.relevance} · novelty {m.novelty} · actionability {m.actionability}</sub>", ""]
    if s.rundown:
        body += render_rundown(s.rundown) + [""]
    return body


def _breakout_lines(breakouts: list[Scored] | None) -> list[str]:
    """Breakouts lead the report: big and near your interests, whatever their
    fit score says. Full entries, rundown included when one exists."""
    if not breakouts:
        return []
    lines = [f"## ▲ Breakouts ({len(breakouts)})", "",
             "_Blowing up right now and near your interests. Shown whatever the fit score._", ""]
    for b in breakouts:
        lines += entry(b)
    return lines


def _scam_lines(scams: list[Scored] | None) -> list[str]:
    """Scam alerts close the report, folded, and are named without a link:
    the point of these repos is to be clicked through to a download."""
    if not scams:
        return []
    lines = [f"<details><summary>⚠ Scam alerts ({len(scams)})</summary>", "",
             "_Matched the scam-repo pattern (scam.py). Hidden on the dashboard unless "
             "\"show scam alerts\" is on. Do not run what they ship._", ""]
    for s in sorted(scams, key=lambda s: s.item.title.casefold()):
        lines.append(f"- `{s.item.title}`: {s.scam_reason}")
    return lines + ["", "</details>", ""]


def render_markdown(scored: list[Scored], settings: Settings, deferred: int = 0, backlog: int = 0,
                    breakouts: list[Scored] | None = None, scams: list[Scored] | None = None) -> str:
    today = date.today().isoformat()
    breakouts = collapse_scored(list(breakouts or []))
    bo_lines = _breakout_lines(breakouts)
    scam_lines = _scam_lines(scams)
    from .subject import subject_of
    bo_subjects = {subject_of(b.item.kind, b.item.fingerprint, b.item.url) for b in breakouts}
    if deferred or backlog:
        return "\n".join([
            f"# news-scan {today}", "",
            f"Collected **{deferred}** new items but scoring was deferred (LLM unavailable). "
            f"**{backlog}** items are stored unscored — run `news-scan rescore --unscored-only` "
            f"once Ollama is back.", "",
        ]) + "\n"
    if not scored:
        return "\n".join([f"# news-scan {today}", "", *bo_lines, "Nothing else new today.", "", *scam_lines]) + "\n"
    # A breakout is listed once, in its own section; a subject once overall.
    scored = [s for s in collapse_scored(scored)
              if subject_of(s.item.kind, s.item.fingerprint, s.item.url) not in bo_subjects]

    above = sorted((s for s in scored if s.match.score >= settings.min_score), key=_rank)
    top, rest = pick_top(above, settings.top_n, settings.top_per_project)
    below = sorted((s for s in scored if s.match.score < settings.min_score), key=_rank)
    dived = sum(1 for s in scored if s.rundown)

    lines = [f"# news-scan {today}", ""]
    lines.append(
        f"Triaged **{len(scored)}** new items | **{len(above)}** above cutoff (>= {settings.min_score}) "
        f"| **{dived}** with a full rundown."
    )
    lines.append("")
    lines += bo_lines
    if top:
        lines += [f"## Top {len(top)}", ""]
        for s in top:
            lines += entry(s)
    if rest:
        lines += [f"## Also above cutoff ({len(rest)})", ""]
        for s in rest:
            lines += entry(s, compact=True)
    if below:
        lines += [f"<details><summary>Below cutoff ({len(below)})</summary>", ""]
        for s in below:
            lines += entry(s, compact=True)
        lines += ["</details>", ""]
    lines += scam_lines
    return "\n".join(lines) + "\n"


def write_report(scored: list[Scored], settings: Settings, deferred: int = 0, backlog: int = 0,
                 breakouts: list[Scored] | None = None, scams: list[Scored] | None = None) -> str:
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    path = REPORTS_DIR / f"{date.today().isoformat()}.md"
    path.write_text(render_markdown(scored, settings, deferred=deferred, backlog=backlog, breakouts=breakouts,
                                    scams=scams))
    return str(path)


def _notify_send(args: list[str]) -> None:
    if not shutil.which("notify-send"):
        return
    subprocess.run(["notify-send", "-a", "news-scan", *args], check=False)


def notify_deferred(collected: int, backlog: int) -> None:
    _notify_send(["-u", "low", f"news-scan: collected {collected}, scoring deferred",
                  f"{backlog} items await scoring — `news-scan rescore --unscored-only` once Ollama is back."])


def notify_failure(failed: int, attempted: int) -> None:
    _notify_send(["-u", "critical", "news-scan: scoring is failing",
                  f"{failed}/{attempted} items failed to score — is Ollama up and the model loaded?"])


def notify_breakouts(breakouts: list[Scored], dashboard_url: str) -> None:
    """Intraday alert. Critical-free on purpose: it is news, not an outage."""
    if not breakouts:
        return
    lines = []
    for b in breakouts[:4]:
        tag = f" → {b.match.project}" if b.match.project != "general" else ""
        lines.append(f"<b>{b.item.title}</b>{tag}\n{b.breakout_reason}")
    lines.append(f"\n{dashboard_url}#{breakouts[0].item.fingerprint}")
    head = f"news-scan: ▲ {len(breakouts)} breakout" + ("s" if len(breakouts) > 1 else "")
    _notify_send(["-u", "normal", head, "\n".join(lines)])


def notify(scored: list[Scored], settings: Settings, report_path: str,
           breakouts: list[Scored] | None = None) -> None:
    if breakouts:
        notify_breakouts(breakouts, "http://127.0.0.1:8766/")
    above = [s for s in scored if s.match.score >= settings.min_score]
    if not above:
        _notify_send(["-u", "low", "news-scan", "Nothing new today."])
        return
    top = sorted(above, key=_rank)[:3]
    lines = [f"<b>{len(above)} item(s)</b> — report: {report_path}", ""]
    for s in top:
        tag = f" → {s.match.project}" if s.match.project != "general" else ""
        lines.append(f"<b>{s.match.score}</b> · {s.item.title}{tag}")
    _notify_send(["-u", settings.notify_urgency, f"news-scan: {len(above)} new item(s)", "\n".join(lines)])


def scored_from_row(r: sqlite3.Row) -> Scored:
    from .store import row_to_item
    try:
        why = json.loads(r["why"] or "[]")
    except json.JSONDecodeError:
        why = []
    try:
        rd = json.loads(r["rundown"]) if r["rundown"] else None
    except json.JSONDecodeError:
        rd = None
    m = Match(score=int(r["score"] or 0), relevance=int(r["relevance"] or 0),
              novelty=int(r["novelty"] or 0), actionability=int(r["actionability"] or 0),
              project=r["project"] or "general", rationale=r["rationale"] or "", why=why)
    keys = r.keys()
    reason = (r["breakout_reason"] or "") if "breakout" in keys and r["breakout"] else ""
    dup_of = (r["dup_of"] or "") if "dup_of" in keys else ""
    scam = (r["scam_reason"] or "scam alert") if "scam" in keys and r["scam"] else ""
    return Scored(item=row_to_item(r), match=m, rundown=rd, unscored=r["score"] is None, breakout_reason=reason,
                  scam_reason=scam, dup_of=dup_of)
