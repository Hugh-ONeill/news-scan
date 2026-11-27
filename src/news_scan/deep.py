"""Deep pass: gather the real content behind an item (README, or article +
top comments) and ask the model for a structured rundown. Runs only for the
few items that cleared the triage threshold, and on demand via `dive`."""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone

from .config import OllamaConfig, Profile, Settings
from .matcher import _JSON_OBJ, post_with_retry
from .sources import github_api, hackernews
from .sources.base import Item, get, html_to_text, trim

log = logging.getLogger(__name__)

_BADGE_LINE = re.compile(r"^\s*(?:\[!\[[^\]]*\]\([^)]*\)\]\([^)]*\)\s*|!\[[^\]]*\]\([^)]*\)\s*)+$", re.M)
_HTML_BLOCK = re.compile(r"<(p|div|a|picture|details|summary|h[1-6]|table|img|br|sub|sup|b|i|strong|em|kbd|span)\b[^>]*>|</(p|div|a|picture|details|summary|h[1-6]|table|sub|sup|b|i|strong|em|kbd|span)>", re.I)
_IMG_MD = re.compile(r"!\[[^\]]*\]\([^)]*\)")


def clean_readme(md: str) -> str:
    """Drop the parts of a README that cost tokens and carry nothing: badge
    rows, image embeds, HTML wrappers. Keeps prose, headings, code blocks."""
    s = _BADGE_LINE.sub("", md)
    s = _IMG_MD.sub("", s)
    s = _HTML_BLOCK.sub("", s)
    s = re.sub(r"[ \t]+\n", "\n", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()


def _age(iso: str) -> str:
    try:
        dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return "?"
    days = (datetime.now(timezone.utc) - dt).days
    return f"{days} days ago" if days < 60 else f"{days // 30} months ago"


def _repo_parts(full: str, it: Item, settings: Settings, adopt_description: bool) -> list[str]:
    """REPO FACTS + README for owner/repo. Refreshes the item's repo meta;
    only a GitHub item adopts the repo description as its summary (an HN
    story keeps its own text)."""
    parts: list[str] = []
    try:
        r = github_api.repo(full)
        it.meta.update({
            "stars": int(r.get("stargazers_count") or 0),
            "forks": int(r.get("forks_count") or 0),
            "open_issues": int(r.get("open_issues_count") or 0),
            "created_at": r.get("created_at") or it.meta.get("created_at", ""),
            "pushed_at": r.get("pushed_at") or "",
            "license": (r.get("license") or {}).get("spdx_id") or "",
            "language": r.get("language") or it.meta.get("language", ""),
            "archived": bool(r.get("archived")),
            "topics": list(r.get("topics") or [])[:10],
        })
        if adopt_description and r.get("description"):
            it.summary = r["description"]
        m = it.meta
        act = github_api.activity(full)
        it.meta.update({k: v for k, v in act.items() if k != "page"})
        if act.get("days_since_human_commit") is not None:
            act_str = (f"last NON-BOT commit {act['days_since_human_commit']} days ago, "
                       f"{act['human_commits_in_page']} of the last {act['page']} commits are human")
        elif act:
            act_str = f"none of the last {act['page']} commits are human (bots only)"
        else:
            act_str = "commit activity unavailable"
        parts.append(
            f"REPO FACTS ({full}): "
            f"{m['stars']} stars, {m['forks']} forks, {m['open_issues']} open issues; "
            f"created {_age(m['created_at'])}, last push {_age(m['pushed_at'])} "
            f"(pushes can be bots: {act_str}); "
            f"license {m['license'] or 'none stated'}; language {m['language'] or '?'}; "
            f"archived={m['archived']}"
        )
    except Exception as e:
        parts.append(f"REPO FACTS: unavailable ({e})")
    readme = github_api.readme(full)
    parts.append("README:\n" + (trim(clean_readme(readme), settings.deep_readme_chars) if readme else "(no README)"))
    return parts


def _hn_comment_parts(hn_ids: list[str], settings: Settings) -> list[str]:
    """Top comments across one or more HN threads about the same subject
    (a repo is often posted more than once), within the usual comment budget."""
    per = max(2, settings.deep_comments // max(1, len(hn_ids)))
    comments: list[str] = []
    for oid in hn_ids:
        comments += hackernews.top_comments(oid, per)
    comments = comments[: settings.deep_comments]
    return ["TOP HN COMMENTS:\n" + ("\n\n".join(comments) if comments else "(none)")]


def _reddit_parts(it: Item, settings: Settings, hn_ids: list[str]) -> list[str]:
    """A stored Reddit post (the source was removed 2026-11-27; Reddit closed
    both its feeds and its API to new apps): its text, what it links (a repo's
    facts + README, or the page), and any HN threads about the subject. The
    thread's own comments are no longer reachable."""
    from .subject import repo_of_url
    parts: list[str] = []
    if it.summary:
        parts.append("POST TEXT:\n" + it.summary)
    repo = repo_of_url(it.url or "")
    if repo:
        parts += _repo_parts(repo, it, settings, adopt_description=False)
    elif it.url and not it.meta.get("self_post"):
        try:
            resp = get(it.url, timeout=20)
            ctype = resp.headers.get("content-type", "")
            if "html" in ctype or "text" in ctype:
                parts.append("LINKED PAGE:\n" + trim(html_to_text(resp.text), settings.deep_article_chars))
            else:
                parts.append(f"LINKED PAGE: not fetched (content-type {ctype})")
        except Exception as e:
            parts.append(f"LINKED PAGE: not fetched ({e})")
    parts.append(f"TOP COMMENTS (r/{it.meta.get('subreddit', '?')}): not available (Reddit is no longer fetched)")
    if hn_ids:
        parts += _hn_comment_parts(hn_ids, settings)
    return parts


def gather(it: Item, settings: Settings, hn_ids: list[str] | tuple = (), earlier: str = "") -> str:
    """Text context for the rundown prompt. Never raises: a missing piece is
    reported inline so the model knows what it did not see.

    `hn_ids` are HN threads about the same subject (store.siblings): a repo's
    rundown then weighs the README against what HN said about it. An HN story
    that links into a GitHub repo is gathered from the repo (facts + README)
    rather than by scraping GitHub's HTML page as if it were an article.

    `earlier` is history.earlier_text: what this scanner's own record says
    about things with the same words, so the rundown can say what changed."""
    from .subject import repo_of_url
    parts: list[str] = []
    hn_ids = [str(x) for x in hn_ids]
    if it.kind == "github":
        parts += _repo_parts(it.title, it, settings, adopt_description=True)
        if hn_ids:
            parts += _hn_comment_parts(hn_ids, settings)
        return "\n\n".join(parts + ([earlier] if earlier else []))

    if it.kind == "reddit":
        return "\n\n".join(_reddit_parts(it, settings, hn_ids) + ([earlier] if earlier else []))
    oid = it.fingerprint.split(":", 1)[1]
    threads = [oid] + [h for h in hn_ids if h != oid]
    repo = repo_of_url(it.url or "")
    if repo:
        if it.summary:
            parts.append("POST TEXT:\n" + it.summary)
        parts += _repo_parts(repo, it, settings, adopt_description=False)
    elif it.url and "news.ycombinator.com" not in it.url:
        try:
            resp = get(it.url, timeout=20)
            ctype = resp.headers.get("content-type", "")
            if "html" in ctype or "text" in ctype:
                parts.append("ARTICLE:\n" + trim(html_to_text(resp.text), settings.deep_article_chars))
            else:
                parts.append(f"ARTICLE: not fetched (content-type {ctype})")
        except Exception as e:
            parts.append(f"ARTICLE: not fetched ({e})")
    elif it.summary:
        parts.append("POST TEXT:\n" + it.summary)
    parts += _hn_comment_parts(threads, settings)
    return "\n\n".join(parts + ([earlier] if earlier else []))


SYSTEM = """You write short, honest rundowns of a GitHub repository or a Hacker
News story for ONE specific reader, whose PROFILE you are given. You are also
given the real content (README, or article plus top comments) and some facts.
Be concrete and skeptical: name what it actually does, not what the marketing
says; call out overstated claims, single-maintainer risk, staleness, licences
that matter, and anything the comments contradict. Say plainly when there is
no fit. Never invent facts that are not in the material. Distinguish an
announced plan or a vendor claim from a shipped capability or an independently
measured result. Engagement counts (points, stars, comments) are not evidence
of consensus or correctness.

Respond with STRICT JSON only, no prose, no markdown fences:
{
  "what": "2-3 sentences: what it is and how it works, in plain words",
  "maturity": "1-2 sentences: activity, age, maintainers, issues, licence — from the FACTS and content",
  "fit": "2-3 sentences: which of the reader's named projects (if any) it helps, and how, or why it does not",
  "how_to_use": ["concrete step or command the reader would run first", "..."],
  "caveats": ["overstated claim, gap, risk, or contradiction from comments", "..."],
  "since_last_time": "1-2 sentences, ONLY when an entry under EARLIER IN THIS SCANNER'S OWN RECORD has a direct connection (a previous version of the same thing, an earlier stage of the same story): what the record said then and what is different now; otherwise an empty string",
  "verdict": "one line: try it / skim it / skip it, and why"
}

EARLIER IN THIS SCANNER'S OWN RECORD, when present, lists candidates found by
word overlap. Use at most two, and only with a direct connection; a shared
company, person or broad topic such as "local LLMs" is not one. Those entries
are what this scanner wrote before, not independent confirmation of anything
in the material."""


USER_TMPL = """PROFILE:
{profile}

---

ITEM: {title}
URL: {url}
Known signals: {badge}
Summary: {summary}

---

{context}
"""


def rundown(cfg: OllamaConfig, profile: Profile, it: Item, context: str) -> dict:
    user = USER_TMPL.format(
        profile=trim(profile.render(), 7000), title=it.title, url=it.url,
        badge=it.badge() or "(none)", summary=trim(it.summary, 1000) or "(none)",
        context=context,
    )
    payload = {
        "model": cfg.deep_model,
        "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}],
        "stream": False,
        "format": "json",
        "think": False,
        "keep_alive": "10m",
        "options": {"temperature": 0.3, "num_ctx": cfg.deep_num_ctx},
    }
    content = post_with_retry(cfg, payload)
    text = content.strip()
    if not text.startswith("{"):
        m = _JSON_OBJ.search(text)
        text = m.group(0) if m else "{}"
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        log.warning("rundown JSON parse failed for %s: %s", it.fingerprint, e)
        return {"what": "(unparseable model response)", "verdict": ""}
    out = {k: str(data.get(k) or "").strip() for k in ("what", "maturity", "fit", "since_last_time", "verdict")}
    for k in ("how_to_use", "caveats"):
        out[k] = [str(x).strip() for x in (data.get(k) or []) if str(x).strip()][:6]
    return out


def render_rundown(r: dict) -> list[str]:
    """Markdown lines for a stored rundown dict."""
    lines: list[str] = []
    if r.get("what"):
        lines += [f"**What:** {r['what']}", ""]
    if r.get("maturity"):
        lines += [f"**Maturity:** {r['maturity']}", ""]
    if r.get("fit"):
        lines += [f"**Fit:** {r['fit']}", ""]
    if r.get("how_to_use"):
        lines += ["**How to use:**", ""] + [f"{i}. {s}" for i, s in enumerate(r["how_to_use"], 1)] + [""]
    if r.get("caveats"):
        lines += ["**Caveats:**", ""] + [f"- {s}" for s in r["caveats"]] + [""]
    if r.get("since_last_time"):
        lines += [f"**Since last time:** {r['since_last_time']}", ""]
    if r.get("verdict"):
        lines += [f"**Verdict:** {r['verdict']}", ""]
    return lines


_GH_URL = re.compile(r"github\.com/([\w.-]+/[\w.-]+)")
_HN_URL = re.compile(r"news\.ycombinator\.com/item\?id=(\d+)")


def resolve_target(arg: str) -> Item:
    """Turn `owner/repo`, a GitHub URL, an HN id, or an HN URL into an Item."""
    from .sources.github_search import item_from_repo
    m = _HN_URL.search(arg)
    if m or arg.isdigit():
        oid = m.group(1) if m else arg
        data = hackernews.story(oid)
        hn_url = f"https://news.ycombinator.com/item?id={oid}"
        return Item(
            fingerprint=f"hn:{oid}", kind="hn", source="dive",
            title=(data.get("title") or "").strip(), url=data.get("url") or hn_url, hn_url=hn_url,
            summary=trim(html_to_text(data.get("text") or ""), 1200),
            meta={"points": int(data.get("points") or 0),
                  "comments": len(data.get("children") or []),
                  "author": data.get("author") or "", "created_at": data.get("created_at") or ""},
            posted_at=data.get("created_at") or "",
        )
    m = _GH_URL.search(arg)
    full = m.group(1) if m else arg.strip("/")
    if full.count("/") != 1:
        raise ValueError(f"not a repo, GitHub URL, or HN id: {arg!r}")
    return item_from_repo(github_api.repo(full), source="dive")
