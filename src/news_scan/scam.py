"""Scam alerts: star-botted repos that exist to get a release downloaded.

2026-11-16: eight `blender-ai-copilot-*` repos, created within ten minutes of
each other under month-old accounts, ~500 bought stars each, no source code,
and one byte-identical release zip that ran an infostealer loader. Triage
scored them 77-83: the README is written to be relevant. The names and
descriptions differed, so collapse_clones (github_search.py) kept all of them.

What such a repo cannot easily fake is checked instead: who owns it and what
it ships. Flagged items are kept, not dropped: they are hidden on the
dashboard behind a toggle and listed at the foot of the report, so a false
positive is one click away instead of gone.
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime, timezone

from .config import ScamConfig
from .sources import github_api
from .sources.base import Item

log = logging.getLogger(__name__)

# What a release asset has to be to carry a payload to someone's machine.
_PAYLOAD_EXT = (".zip", ".rar", ".7z", ".exe", ".msi", ".scr", ".bat", ".dmg", ".iso")


def _days_since(iso: str | None, now: datetime) -> int | None:
    if not iso:
        return None
    try:
        dt = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return max(0, (now - dt).days)


def payload_assets(releases: list[dict]) -> list[str]:
    """Names of the release assets that are archives or installers."""
    return [a["name"] for r in releases for a in (r.get("assets") or [])
            if str(a.get("name") or "").lower().endswith(_PAYLOAD_EXT)]


def detect(it: Item, cfg: ScamConfig, now: datetime | None = None, *,
           user: Callable[[str], dict] = github_api.user,
           releases: Callable[[str], list[dict]] = github_api.releases) -> str | None:
    """The reason string if a GitHub item matches the scam pattern, else None.
    All four must hold: bought-looking stars, no source language detected, an
    owner account younger than `owner_max_age_days`, and a release shipping an
    archive or installer. The two stored numbers are checked first, so only
    the few repos that pass them cost an API call. A failed lookup is never a
    flag: no evidence, no alert."""
    if not cfg.enabled or it.kind != "github" or not it.fingerprint.startswith("gh:"):
        return None
    m = it.meta or {}
    stars = int(m.get("stars") or 0)
    if stars < cfg.min_stars or m.get("language"):
        return None
    full = it.fingerprint[3:]
    owner = full.partition("/")[0]
    now = now or datetime.now(timezone.utc)
    try:
        age = _days_since(user(owner).get("created_at"), now)
    except Exception as e:
        log.info("scam check: owner lookup for %s failed: %s", full, e)
        return None
    if age is None or age > cfg.owner_max_age_days:
        return None
    try:
        assets = payload_assets(releases(full))
    except Exception as e:
        log.info("scam check: releases lookup for %s failed: %s", full, e)
        return None
    if not assets:
        return None
    return (f"owner account {age} days old · {stars} stars · no source language · "
            f"release ships {assets[0]}")
