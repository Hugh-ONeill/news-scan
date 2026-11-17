# news-scan

Daily scan of GitHub trending, newly-starred GitHub repos, Hacker News and a
few subreddits, scored against a personal interests profile by a local Ollama
model. Sibling of `job-scan`, and runs right after it so the same Gemma is
already warm.

```
config/profile.yaml   what you care about — projects, topics, already-have, avoid
config/settings.yaml  sources, thresholds, scoring knobs, model
reports/YYYY-MM-DD.md daily report (top items with rundowns, rest collapsed)
data/seen.db          every item seen, its sub-scores, rundown, status
```

## Run

```
.venv/bin/news-scan run                 # collect → triage → rundowns → report + notify
.venv/bin/news-scan run --no-llm        # collect only (stored unscored)
.venv/bin/news-scan rescore --unscored-only
.venv/bin/news-scan rescore             # after editing profile.yaml or the rubric
.venv/bin/news-scan recompute           # after changing scoring knobs (no LLM)
.venv/bin/news-scan dive owner/repo     # full rundown of any repo / HN story
.venv/bin/news-scan dive 49613348 --save
.venv/bin/news-scan list [--project crystal-battle] [--min-score 75]
.venv/bin/news-scan history "Qwen 4"   # what the record already holds about it
.venv/bin/news-scan show <title substring>
.venv/bin/news-scan mark <title substring> starred
```

## Dashboard

`news-scan open` (or http://127.0.0.1:8766/ once `news-scan-web.service` is
installed). Same shape as job-scan's: filters (min score, seen-window, project,
kind, status), grouping by day or project, expand for rationale + rundown,
actions to star / read / dismiss / reset, and **Dive** to write a rundown on
demand for an item that did not get one. Keyboard: `j`/`k` move, `enter`
expand, `o` open, `h` HN discussion, `s` star, `r` read, `d` dismiss, `u`
back to new, `v` dive, `/` search. Expanding a New item marks it Read
(toggle "auto-read" off to disable). A run with items above cutoff opens the
dashboard unless `--no-open`.

## Breakouts

A second lane, independent of fit scoring: things blowing up right now and
near your interests (relevance >= `breakout.min_relevance`). Numeric rules,
calibrated on real data: HN >= 500 points, or >= 60 points/hour while under
8 h old; a GitHub repo under 72 h old gaining >= 40 stars/hour; trending
>= 1500 stars today. Breakouts lead the daily report, show on the dashboard
whatever the min-score filter says (▲ badge, `▲ breakouts only` toggle, pill
in the header), and get a rundown.

Why: the JEV launch post was seen on day one (1880 HN points, top 0.7% of the
week) but scored 55 on fit, under the cutoff, so it was folded away. The
backfill over the first 11 days flags 17 breakouts (~1.5/day), 8 of which had
been buried the same way.

`news-scan-watch.timer` runs `news-scan watch` every two hours from 09:30 to
23:30: ~2 s of fetching (HN front, top 24 h, rising; GitHub trending and
new repos), LLM calls only for NEW breakout candidates, a desktop
notification with a dashboard deep link per breakout. It adopts whatever
Gemma is resident (no reloads beside the red-recomp chain), skips its LLM
step if someone else's model is loaded, and stands aside while a daily scan
runs.

```
.venv/bin/news-scan watch                 # what the timer runs
.venv/bin/news-scan breakouts             # list flagged breakouts
.venv/bin/news-scan breakouts --backfill 7
```

## Scam alerts

Star-botted repos that exist to get a release downloaded. Eight
`blender-ai-copilot-*` repos (2026-11-16) were created within ten minutes of
each other under month-old accounts, with ~500 stars each, no source code and
one byte-identical release zip carrying an infostealer loader; triage scored
them 77-83. A GitHub item is flagged when all four hold: at least
`scam.min_stars` stars, no source language detected, an owner account at most
`scam.owner_max_age_days` old, and a release that ships an archive or
installer. Two API calls per repo that passes the first two.

A flagged item is kept, not dropped. It keeps its triage score but gets no
rundown, no dedup, no breakout and no notification; the dashboard hides it
unless `⚠ show scam alerts` is on (off by default; red badge, pill in the
header), and the report names it, unlinked, in a folded section at the foot.

```
.venv/bin/news-scan scams                  # list
.venv/bin/news-scan scams --backfill 7     # re-check stored repos from the last 7 days
.venv/bin/news-scan scams --clear owner/repo   # undo a false positive
```

## The report

Breakouts first, then a top block of `top_n` entries with at most
`top_per_project` from any one project (727 of the first 1,126 items ever
scored >= 60 were claude-code-workflow, so a flat top 10 was that project's
top 10), then everything else above cutoff, then the rest collapsed.

Two passes borrowed from [Horizon](https://github.com/Thysrael/Horizon)
(2026-11-06):

- **Topic dedup.** One model call per run over the items above cutoff names
  the ones that report the identical event (a release posted as a blog
  post, a paper and a repo). They fold under the best-scored one, in the
  report ("Same story:" lines) and on the dashboard ("= same story" tag).
  Same product, different event is not a duplicate; when unsure, separate.
  No score changes, nothing is deleted (`dup_of` column).
- **The record as context.** An FTS5 index over every stored title, summary
  and rundown (`items_fts`, kept current by triggers). A rundown is shown the
  three earlier entries that share words with the item, told they are
  candidates found by word overlap, and asked for a "Since last time" line
  only when one has a direct connection: a previous version of the same
  thing, an earlier stage of the same story. `news-scan history <text>`
  shows what a rundown would be shown.

## Reddit

The hot listing of each subreddit in `reddit_subreddits`, through Reddit's
Atom feed: the one no-key endpoint that answers from here (the JSON and
old.reddit HTML both sit behind a login wall). The feed carries no score, so
a Reddit item earns no popularity bonus and cannot be a breakout; the hot
listing is the filter. A post that links a repo joins that repo's subject.
Unauthenticated feeds are rate-limited hard (one request a minute was seen
after a burst), so requests are spaced out and a run with eight subreddits
and a few thread feeds can spend ten minutes waiting; keep the list short.

## Subjects: one verdict per thing

A GitHub repo and any HN story linking to it (the repo root, a branch view
or a release, not one issue, PR, commit or file) share a subject key,
`gh:owner/repo`. The subject is triaged once with the merged context (repo
description plus how HN titled it), and the verdict is written to every row,
each keeping its own popularity bonus. A breakout, rundown or status change
on one row applies to all of them. The dashboard and report show one entry
carrying both sets of signals and the HN discussion link, and rundowns read
the README plus the HN comments. `github.io` pages are not linked: they are
mostly blog posts.

Before this, asciimoo/hister scored 34 from GitHub trending and 55 from its
HN post on the same morning.

```
.venv/bin/news-scan relink            # recompute subjects, give linked rows one verdict
.venv/bin/news-scan relink --no-llm   # only carry flags / rundowns / status
```

## Discuss

Every expanded item has two more buttons (keys `c` and `m`): **Discuss ·
Claude** opens a kitty window running `claude --model opus` in `~`, and
**Discuss · local model** opens one running a streaming chat REPL on the
resident Ollama model. Both start from a briefing the scanner writes to
`reports/discuss/<date>-<slug>.md`: the item, the scan's judgement, the
rundown, and the slice of your profile it touches. Windows launch through
`uwsm app` so they outlive the dashboard service. From the CLI:

```
.venv/bin/news-scan discuss context-mode                 # Claude, new window
.venv/bin/news-scan discuss context-mode --with local    # local model, new window
.venv/bin/news-scan discuss context-mode --here          # in this terminal
.venv/bin/news-scan discuss context-mode --briefing-only # just print the briefing
```

Model, working directory and terminal are in `settings.yaml` under `discuss:`.

## How scoring works

Triage: the model rates `relevance`, `novelty` (vs. `already_have`) and
`actionability` (runs locally on Linux/ROCm?) 0-100 and tags a `project`.
Python combines them: relevance is the base, novelty and actionability are
multiplicative gates, plus a small log-scaled popularity bonus. Knobs in
`settings.yaml`.

Deep pass: items at or above `deep_min_score` (max `deep_max_per_run`) get the
README (GitHub) or article + top comments (HN) and a structured rundown:
what / maturity / fit / how to use / caveats / verdict.

## Schedule

`systemd/install.sh` installs a user timer at 07:06 ordered after
`job-scan.service` (`run.sh` also waits while job-scan is mid-run), plus the
long-running `news-scan-web.service` for the dashboard. Both scan units hold
a sleep inhibitor for the duration of the run.
