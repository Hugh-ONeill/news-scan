"""Breakouts: a numeric 'this is blowing up' signal that fit scoring cannot bury.

Fit scoring gates relevance by novelty and actionability, which is right for
the daily ranking but wrong for launch-day events: the JEV launch post (HN,
1880 points, top 0.7% of the week) was seen on day one and scored 55, under the
cutoff, because a closed model scores low on "could I run this this week".
A breakout only needs to be big and near your interests (relevance floor).
"""
from __future__ import annotations

from datetime import datetime, timezone

from .config import BreakoutConfig
from .sources.base import Item


def _age_h(iso: str, now: datetime) -> float | None:
    if not iso:
        return None
    try:
        dt = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return max(0.25, (now - dt).total_seconds() / 3600)


def detect(it: Item, cfg: BreakoutConfig, now: datetime | None = None) -> str | None:
    """The reason string if the item is breaking out, else None. Pure numbers,
    no LLM, so the intraday watch can run it on everything it fetches."""
    now = now or datetime.now(timezone.utc)
    m = it.meta or {}
    if it.kind == "reddit":
        return None  # the feed carries no score or velocity to judge by
    if it.kind == "hn":
        pts = int(m.get("points") or 0)
        age = _age_h(m.get("created_at") or it.posted_at, now)
        if pts >= cfg.hn_points:
            return f"{pts} pts on HN" + (f" in {age:.0f}h" if age else "")
        if (age is not None and age <= cfg.hn_velocity_max_age_h
                and pts >= cfg.hn_velocity_min_points and pts / age >= cfg.hn_velocity):
            return f"rising on HN: {pts} pts in {age:.1f}h ({pts / age:.0f}/h)"
        return None
    # github
    stars_today = int(m.get("stars_today") or 0)
    if stars_today >= cfg.gh_trending_stars_today:
        return f"+{stars_today} stars {m.get('velocity_window') or 'today'} on GitHub trending"
    stars = int(m.get("stars") or 0)
    age = _age_h(m.get("created_at") or it.posted_at, now)
    if (age is not None and age <= cfg.gh_new_max_age_h and stars >= cfg.gh_new_min_stars
            and stars / age >= cfg.gh_new_stars_per_hour):
        return f"new repo: {stars} stars in {age:.0f}h ({stars / age:.0f}/h)"
    return None
