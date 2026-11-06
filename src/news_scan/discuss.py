"""Discuss an item: write a briefing, then open a conversation about it in a
new terminal window, with Claude Code or with the resident local model."""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path

import requests

from .config import REPORTS_DIR, ROOT, DiscussConfig, Profile, Settings
from .deep import render_rundown
from .sources.base import Item

log = logging.getLogger(__name__)

DISCUSS_DIR = REPORTS_DIR / "discuss"


def _slug(title: str) -> str:
    return re.sub(r"[^\w.-]+", "-", title).strip("-")[:80] or "item"


def briefing_markdown(d: dict, profile: Profile) -> str:
    """One self-contained page the conversation starts from: the item, the
    scan's judgement, the rundown if any, and the slice of the profile it
    touches."""
    it = Item(fingerprint=d["fingerprint"], kind=d["kind"], source=d["source"], title=d["title"],
              url=d["url"], hn_url=d.get("hn_url") or "", summary=d.get("summary") or "",
              meta=d.get("meta") or {})
    lines = [f"# {it.title}", "", f"- Link: {it.url}"]
    if it.hn_url and it.kind == "hn":
        lines.append(f"- HN discussion: {it.hn_url}")
    elif it.hn_url and it.kind == "reddit":
        lines.append(f"- Reddit thread: {it.hn_url}")
    if it.badge():
        lines.append(f"- Signals: {it.badge()}")
    lines.append(f"- Found by news-scan via {it.source} on {str(d.get('first_seen') or '')[:10]}; id `{it.fingerprint}`")
    lines.append("")
    if d.get("score") is not None:
        proj = d.get("project") or "general"
        lines += ["## What the scan thought", "",
                  f"Score **{d['score']}** (relevance {d.get('relevance')}, novelty {d.get('novelty')}, "
                  f"actionability {d.get('actionability')}), tagged to project **{proj}**.", ""]
        if d.get("rationale"):
            lines += [f"> {d['rationale']}", ""]
        for w in d.get("why") or []:
            lines.append(f"- {w}")
        if d.get("why"):
            lines.append("")
    if it.summary:
        lines += ["## Description", "", it.summary.strip(), ""]
    if d.get("rundown"):
        lines += ["## Rundown (model-written from the README / article + comments)", ""]
        lines += render_rundown(d["rundown"]) + [""]
    # The profile slice: about + the touched project in full, other projects by name.
    lines += ["## Who is asking", "", profile.about.strip(), ""]
    touched = next((p for p in profile.projects if str(p.get("name")) == d.get("project")), None)
    if touched:
        lines += [f"### Project it touches: {touched.get('name')}", "",
                  " ".join(str(touched.get("summary", "")).split()), ""]
        if touched.get("stack"):
            lines.append(f"- Stack: {', '.join(map(str, touched['stack']))}")
        for w in touched.get("wants") or []:
            lines.append(f"- Wants: {w}")
        lines.append("")
    others = [str(p.get("name")) for p in profile.projects if p is not touched]
    if others:
        lines += [f"Other active projects: {', '.join(others)}.", ""]
    if profile.already_have:
        lines += ["Already in use (so a clone is low value): " + "; ".join(profile.already_have) + ".", ""]
    lines += ["## Starters", "",
              "1. Your own take in a few sentences, not a restatement of the above. Where does the rundown overreach?",
              "2. The smallest real experiment that would tell me whether this earns a place in the project it touches.",
              "3. What it replaces or duplicates in what I already run, and what it would cost to adopt.",
              ""]
    return "\n".join(lines)


def write_briefing(d: dict, profile: Profile) -> Path:
    DISCUSS_DIR.mkdir(parents=True, exist_ok=True)
    path = DISCUSS_DIR / f"{date.today().isoformat()}-{_slug(d['title'])}.md"
    path.write_text(briefing_markdown(d, profile))
    return path


# ---- launching -----------------------------------------------------------------

def launch_in_terminal(cmd: list[str], title: str, cwd: str, cfg: DiscussConfig) -> str:
    """Open `cmd` in a new terminal window that outlives the caller. Under
    uwsm, `uwsm app` puts it in its own scope with the session environment,
    so a window launched from the dashboard service survives a service
    restart. Falls back to a transient systemd scope, then a plain spawn."""
    term = shutil.which(cfg.terminal) or cfg.terminal
    if os.path.basename(term) == "kitty":
        tcmd = [term, "--title", title, "--directory", cwd, *cmd]
    else:  # generic: most terminals accept -e
        tcmd = [term, "-e", *cmd]
    if shutil.which("uwsm"):
        full = ["uwsm", "app", "-a", "news-scan-discuss", "--", *tcmd]
        how = "uwsm app"
    elif shutil.which("systemd-run"):
        full = ["systemd-run", "--user", "--scope", "--collect", "--quiet", "--", *tcmd]
        how = "systemd-run scope"
    else:
        full = tcmd
        how = "spawn"
    log.info("launching (%s): %s", how, " ".join(full))
    subprocess.Popen(full, cwd=cwd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)
    return how


def claude_command(briefing: Path, title: str, cfg: DiscussConfig) -> list[str]:
    claude = shutil.which("claude") or os.path.expanduser("~/.local/bin/claude")
    prompt = (
        f"Read {briefing} first: it is a briefing my news-scan wrote about \"{title}\". "
        "Then open the discussion in your own words: give me your take in a few sentences "
        "(not a restatement), point out anything in the briefing that looks wrong or overstated, "
        "and ask which angle I want to dig into. It is fine to fetch the link or the discussion "
        "if the briefing leaves a real question open."
    )
    return [claude, "--model", cfg.claude_model, *cfg.claude_args, prompt]


def local_command(fingerprint: str) -> list[str]:
    py = str(ROOT / ".venv" / "bin" / "python")
    if not os.path.exists(py):
        py = sys.executable
    return [py, "-m", "news_scan", "chat", fingerprint]


def start(d: dict, profile: Profile, settings: Settings, with_: str, here: bool = False) -> dict:
    """Write the briefing and launch the conversation. Returns what happened."""
    briefing = write_briefing(d, profile)
    cfg = settings.discuss
    if with_ == "claude":
        cmd = claude_command(briefing, d["title"], cfg)
        cwd = os.path.expanduser(cfg.claude_cwd)
        title = f"discuss (claude): {d['title'][:60]}"
    else:
        cmd = local_command(d["fingerprint"])
        cwd = str(ROOT)
        title = f"discuss (local): {d['title'][:60]}"
    if here:
        os.chdir(cwd)
        os.execvp(cmd[0], cmd)  # never returns
    how = launch_in_terminal(cmd, title, cwd, cfg)
    return {"with": with_, "briefing": str(briefing), "how": how, "cwd": cwd}


# ---- local chat REPL ------------------------------------------------------------

CHAT_SYSTEM = """You are a sharp technical peer talking with the reader about ONE
item their news scanner surfaced. The BRIEFING below is your shared context; the
reader has it on screen too, so do not recite it. Have opinions, be concrete,
disagree with the briefing where it overreaches, and keep replies short unless
asked for depth. Never invent facts about the item that are not in the briefing;
say what you would need to check instead.

BRIEFING:
"""


def chat(d: dict, profile: Profile, settings: Settings) -> int:
    """Streaming multi-turn chat on the resident model. stdin may be a pipe
    (one question per line) or a terminal."""
    from .resident import apply_resident
    try:
        import readline  # noqa: F401  (line editing + history when interactive)
    except ImportError:
        pass
    apply_resident(settings.ollama)
    cfg = settings.ollama
    briefing = briefing_markdown(d, profile)
    messages = [{"role": "system", "content": CHAT_SYSTEM + briefing}]
    interactive = sys.stdin.isatty()
    print(f"\033[1m{d['title']}\033[0m  ·  {d['url']}")
    print(f"model {cfg.model} @ {cfg.num_ctx}  ·  /brief prints the briefing, /quit exits\n")
    while True:
        try:
            q = input("you> " if interactive else "")
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        q = q.strip()
        if not q:
            continue
        if q in ("/quit", "/exit", "/q"):
            return 0
        if q == "/brief":
            print(briefing)
            continue
        if not interactive:
            print(f"you> {q}")
        messages.append({"role": "user", "content": q})
        print("\033[36mmodel>\033[0m ", end="", flush=True)
        reply = _stream(cfg, messages, settings.discuss.local_think)
        print("\n")
        messages.append({"role": "assistant", "content": reply})


def _stream(cfg, messages: list[dict], think: bool) -> str:
    payload = {"model": cfg.model, "messages": messages, "stream": True, "think": think,
               "keep_alive": "30m", "options": {"temperature": 0.6, "num_ctx": cfg.num_ctx}}
    out: list[str] = []
    try:
        with requests.post(f"{cfg.host}/api/chat", json=payload, stream=True, timeout=cfg.timeout) as r:
            r.raise_for_status()
            for line in r.iter_lines():
                if not line:
                    continue
                chunk = json.loads(line)
                tok = (chunk.get("message") or {}).get("content") or ""
                if tok:
                    print(tok, end="", flush=True)
                    out.append(tok)
                if chunk.get("done"):
                    break
    except requests.RequestException as e:
        print(f"\n[ollama error: {e}]")
    return "".join(out)
