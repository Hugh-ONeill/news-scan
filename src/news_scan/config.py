"""Load settings.yaml and profile.yaml."""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

import yaml

log = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = ROOT / "config"
DATA_DIR = ROOT / "data"
REPORTS_DIR = ROOT / "reports"


@dataclass
class OllamaConfig:
    host: str = "http://localhost:11434"
    model: str = "gemma4:26b-a4b-it-q4_K_M"
    deep_model: str = "gemma4:26b-a4b-it-q4_K_M"
    num_ctx: int = 8192
    deep_num_ctx: int = 16384
    timeout: int = 240
    # Adopt whatever compatible model is already loaded (see resident.py).
    prefer_resident: bool = True
    resident_families: list[str] = field(default_factory=lambda: ["gemma4"])


@dataclass
class ScoringConfig:
    """Knobs for combining the LLM sub-scores (see matcher.combine).

    relevance is the base; novelty and actionability are multiplicative gates
    so an off-setup or already-owned item is capped rather than averaged out.
    Popularity is a small additive bonus, log-scaled, so a 1000-star day and a
    5000-star day look alike.
    """
    novelty_floor: float = 0.55
    actionability_floor: float = 0.65
    popularity_max: int = 10


@dataclass
class SourcesConfig:
    github_trending: bool = True
    github_trending_languages: list[str] = field(default_factory=lambda: [""])
    github_trending_since: str = "daily"
    github_search: bool = True
    github_search_days: int = 7
    github_search_min_stars: int = 200
    github_search_max: int = 30
    hn_front: bool = True
    hn_front_max: int = 60
    hn_search: bool = True
    hn_search_hours: int = 36
    hn_search_min_points: int = 2
    hn_search_max_per_query: int = 10
    hn_queries: list[str] = field(default_factory=list)
    # Top stories of the last 24 h: catches overnight peaks the 07:00 front
    # page no longer shows.
    hn_top24: bool = True
    hn_top24_min_points: int = 150
    # Young stories gaining fast: the launch in its first hours.
    hn_rising: bool = True
    hn_rising_hours: int = 8
    hn_rising_min_points: int = 40
    # A second, narrower repo search: the 7-day search above sorts by stars,
    # so week-old giants crowd out a repo that is hours old and climbing.
    github_recent_days: int = 3
    # Reddit via its Atom feeds (sources/reddit.py): the hot listing of each
    # subreddit, no score available, so the listing itself is the filter.
    reddit: bool = True
    reddit_subreddits: list[str] = field(default_factory=lambda: ["LocalLLaMA"])
    reddit_sort: str = "hot"
    reddit_limit: int = 25


@dataclass
class BreakoutConfig:
    """Numeric 'this is blowing up' signal, independent of fit scoring.

    Calibrated 2026-09-18 on a week of HN (43 stories/day reach 100 pts, 5.9
    reach 500, the JEV launch finished at 1880 = top 0.7%) and 11 days of new
    GitHub repos (0.7/day gain 50+ stars/h; browser-use/jev-ultrafast did 271/h).
    A breakout still has to clear min_relevance, so the lane surfaces big
    things near your interests, not everything big."""
    hn_points: int = 500
    hn_velocity: float = 60.0        # points per hour of age...
    hn_velocity_min_points: int = 80  # ...once it has at least this many...
    hn_velocity_max_age_h: float = 8.0  # ...while it is this young
    gh_new_stars_per_hour: float = 40.0
    gh_new_min_stars: int = 300
    gh_new_max_age_h: float = 72.0
    gh_trending_stars_today: int = 1500
    min_relevance: int = 50
    # Intraday watch: rundowns for fresh breakouts, capped per watch run.
    watch_deep_max: int = 2


@dataclass
class ScamConfig:
    """Scam alerts (scam.py): a repo is flagged when all four hold. Set from
    the 2026-11-16 blender-ai-copilot campaign: accounts 27-41 days old,
    ~500 stars, no language, one release zip."""
    enabled: bool = True
    min_stars: int = 100             # bought stars are what gets a repo listed at all
    owner_max_age_days: int = 60     # the owner account is at most this old


@dataclass
class DiscussConfig:
    """'Discuss' button: spin up a conversation about one item."""
    claude_model: str = "opus"
    claude_cwd: str = "~"                 # Claude's memory is per-cwd; ~ has the project memories
    claude_args: list[str] = field(default_factory=list)
    terminal: str = "kitty"
    local_think: bool = False             # Gemma chain-of-thought in the local chat


@dataclass
class Settings:
    ollama: OllamaConfig
    scoring: ScoringConfig
    sources: SourcesConfig
    discuss: DiscussConfig = field(default_factory=DiscussConfig)
    breakout: BreakoutConfig = field(default_factory=BreakoutConfig)
    scam: ScamConfig = field(default_factory=ScamConfig)
    min_score: int = 60
    top_n: int = 10
    # Seats in the top block any one project may take; the overflow goes to
    # "Also above cutoff". 0 = no cap.
    top_per_project: int = 4
    # One LLM call per run that folds items reporting the identical event
    # into the best-scored one (dedup.py); over at most this many keepers.
    topic_dedup: bool = True
    topic_dedup_max: int = 40
    notify_urgency: str = "normal"
    max_score_per_run: int = 120
    deep_min_score: int = 72
    deep_max_per_run: int = 5
    deep_readme_chars: int = 12000
    deep_article_chars: int = 8000
    deep_comments: int = 8


@dataclass
class Profile:
    about: str = ""
    projects: list[dict] = field(default_factory=list)
    topics: list[str] = field(default_factory=list)
    already_have: list[str] = field(default_factory=list)
    avoid: list[str] = field(default_factory=list)

    def project_names(self) -> list[str]:
        return [str(p.get("name", "")) for p in self.projects if p.get("name")]

    def render(self) -> str:
        """Plain-text block the scorer reads. Kept compact: it rides along on
        every triage call."""
        out: list[str] = []
        if self.about:
            out += ["ABOUT:", self.about.strip(), ""]
        if self.projects:
            out.append("PROJECTS:")
            for p in self.projects:
                name = p.get("name", "?")
                out.append(f"- {name}: {' '.join(str(p.get('summary', '')).split())}")
                if p.get("stack"):
                    out.append(f"  stack: {', '.join(map(str, p['stack']))}")
                for w in p.get("wants") or []:
                    out.append(f"  wants: {w}")
            out.append("")
        if self.topics:
            out += ["TOPICS: " + ", ".join(self.topics), ""]
        if self.already_have:
            out += ["ALREADY HAVE (a clone of these is low novelty):"]
            out += [f"- {a}" for a in self.already_have] + [""]
        if self.avoid:
            out += ["AVOID (score relevance low):"]
            out += [f"- {a}" for a in self.avoid] + [""]
        return "\n".join(out).strip()


def _raw(name: str) -> dict:
    path = CONFIG_DIR / name
    return yaml.safe_load(path.read_text()) or {}


def _load_breakout(b: dict) -> BreakoutConfig:
    d = BreakoutConfig()
    return BreakoutConfig(**{k: type(getattr(d, k))(b.get(k, getattr(d, k))) for k in d.__dataclass_fields__})


def _load_scam(b: dict) -> ScamConfig:
    d = ScamConfig()
    return ScamConfig(**{k: type(getattr(d, k))(b.get(k, getattr(d, k))) for k in d.__dataclass_fields__})


def load_settings() -> Settings:
    raw = _raw("settings.yaml")
    o = raw.get("ollama") or {}
    s = raw.get("scoring") or {}
    src = raw.get("sources") or {}
    dc = raw.get("discuss") or {}
    od, sd, srcd, dd = OllamaConfig(), ScoringConfig(), SourcesConfig(), DiscussConfig()
    return Settings(
        ollama=OllamaConfig(
            host=o.get("host", od.host),
            model=o.get("model", od.model),
            deep_model=o.get("deep_model") or o.get("model", od.model),
            num_ctx=int(o.get("num_ctx", od.num_ctx)),
            deep_num_ctx=int(o.get("deep_num_ctx", od.deep_num_ctx)),
            timeout=int(o.get("timeout", od.timeout)),
            prefer_resident=bool(o.get("prefer_resident", od.prefer_resident)),
            resident_families=[str(x) for x in (o.get("resident_families") or od.resident_families)],
        ),
        scoring=ScoringConfig(
            novelty_floor=float(s.get("novelty_floor", sd.novelty_floor)),
            actionability_floor=float(s.get("actionability_floor", sd.actionability_floor)),
            popularity_max=int(s.get("popularity_max", sd.popularity_max)),
        ),
        sources=SourcesConfig(
            github_trending=bool(src.get("github_trending", srcd.github_trending)),
            github_trending_languages=[str(x) for x in (src.get("github_trending_languages") or srcd.github_trending_languages)],
            github_trending_since=str(src.get("github_trending_since", srcd.github_trending_since)),
            github_search=bool(src.get("github_search", srcd.github_search)),
            github_search_days=int(src.get("github_search_days", srcd.github_search_days)),
            github_search_min_stars=int(src.get("github_search_min_stars", srcd.github_search_min_stars)),
            github_search_max=int(src.get("github_search_max", srcd.github_search_max)),
            hn_front=bool(src.get("hn_front", srcd.hn_front)),
            hn_front_max=int(src.get("hn_front_max", srcd.hn_front_max)),
            hn_search=bool(src.get("hn_search", srcd.hn_search)),
            hn_search_hours=int(src.get("hn_search_hours", srcd.hn_search_hours)),
            hn_search_min_points=int(src.get("hn_search_min_points", srcd.hn_search_min_points)),
            hn_search_max_per_query=int(src.get("hn_search_max_per_query", srcd.hn_search_max_per_query)),
            hn_queries=[str(x) for x in (src.get("hn_queries") or [])],
            hn_top24=bool(src.get("hn_top24", srcd.hn_top24)),
            hn_top24_min_points=int(src.get("hn_top24_min_points", srcd.hn_top24_min_points)),
            hn_rising=bool(src.get("hn_rising", srcd.hn_rising)),
            hn_rising_hours=int(src.get("hn_rising_hours", srcd.hn_rising_hours)),
            hn_rising_min_points=int(src.get("hn_rising_min_points", srcd.hn_rising_min_points)),
            github_recent_days=int(src.get("github_recent_days", srcd.github_recent_days)),
            reddit=bool(src.get("reddit", srcd.reddit)),
            reddit_subreddits=[str(x) for x in (src.get("reddit_subreddits") or srcd.reddit_subreddits)],
            reddit_sort=str(src.get("reddit_sort", srcd.reddit_sort)),
            reddit_limit=int(src.get("reddit_limit", srcd.reddit_limit)),
        ),
        breakout=_load_breakout(raw.get("breakout") or {}),
        scam=_load_scam(raw.get("scam") or {}),
        discuss=DiscussConfig(
            claude_model=str(dc.get("claude_model", dd.claude_model)),
            claude_cwd=str(dc.get("claude_cwd") or dd.claude_cwd),  # bare ~ parses as null in YAML
            claude_args=[str(x) for x in (dc.get("claude_args") or [])],
            terminal=str(dc.get("terminal", dd.terminal)),
            local_think=bool(dc.get("local_think", dd.local_think)),
        ),
        min_score=int(raw.get("min_score", 60)),
        top_n=int(raw.get("top_n", 10)),
        top_per_project=int(raw.get("top_per_project", 4)),
        topic_dedup=bool(raw.get("topic_dedup", True)),
        topic_dedup_max=int(raw.get("topic_dedup_max", 40)),
        notify_urgency=str(raw.get("notify_urgency", "normal")),
        max_score_per_run=int(raw.get("max_score_per_run", 120)),
        deep_min_score=int(raw.get("deep_min_score", 75)),
        deep_max_per_run=int(raw.get("deep_max_per_run", 5)),
        deep_readme_chars=int(raw.get("deep_readme_chars", 12000)),
        deep_article_chars=int(raw.get("deep_article_chars", 8000)),
        deep_comments=int(raw.get("deep_comments", 8)),
    )


def load_profile() -> Profile:
    raw = _raw("profile.yaml")
    return Profile(
        about=str(raw.get("about") or ""),
        projects=list(raw.get("projects") or []),
        topics=[str(t) for t in (raw.get("topics") or [])],
        already_have=[str(t) for t in (raw.get("already_have") or [])],
        avoid=[str(t) for t in (raw.get("avoid") or [])],
    )
