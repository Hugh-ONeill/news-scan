"""Scam alerts (2026-11-16): eight blender-ai-copilot-* repos, month-old
accounts, ~500 bought stars each, no source, one release zip with a loader."""
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from news_scan.config import ScamConfig
from news_scan.matcher import Match
from news_scan.report import render_markdown, scored_from_row
from news_scan.scam import detect, payload_assets
from news_scan.sources.base import Item
from news_scan.store import clear_scam, connect, flag_scam, get_row, record_scored

NOW = datetime(2026, 11, 16, tzinfo=timezone.utc)
ZIP = [{"tag_name": "v1.0.0", "assets": [{"name": "blender-ai-mcp-addon.zip"}]}]


def _gh(full: str = "credoksopho1984/blender-ai-copilot-studio", stars: int = 516, language: str = "") -> Item:
    return Item(fingerprint=f"gh:{full}", kind="github", source="github-search", title=full,
                url=f"https://github.com/{full}", meta={"stars": stars, "language": language})


def _detect(it: Item, created: str = "2026-10-06T19:25:19Z", releases: list | None = None,
            cfg: ScamConfig | None = None) -> str | None:
    return detect(it, cfg or ScamConfig(), now=NOW, user=lambda login: {"created_at": created},
                  releases=lambda full: ZIP if releases is None else releases)


class Detect(unittest.TestCase):
    def test_the_campaign_repo_is_flagged_with_its_evidence(self):
        self.assertEqual(_detect(_gh()), "owner account 40 days old · 516 stars · no source language · "
                                         "release ships blender-ai-mcp-addon.zip")

    def test_each_condition_is_required(self):
        self.assertIsNone(_detect(_gh(stars=40)))
        self.assertIsNone(_detect(_gh(language="Python")))
        self.assertIsNone(_detect(_gh(), created="2019-03-01T00:00:00Z"))
        self.assertIsNone(_detect(_gh(), releases=[]))
        self.assertIsNone(_detect(_gh(), releases=[{"assets": [{"name": "checksums.txt"}]}]))

    def test_a_repo_that_fails_the_stored_numbers_costs_no_api_call(self):
        def boom(_):
            raise AssertionError("looked up")
        self.assertIsNone(detect(_gh(language="Rust"), ScamConfig(), now=NOW, user=boom, releases=boom))

    def test_a_failed_lookup_is_not_a_flag(self):
        def down(_):
            raise OSError("api down")
        self.assertIsNone(detect(_gh(), ScamConfig(), now=NOW, user=down, releases=lambda f: ZIP))
        self.assertIsNone(detect(_gh(), ScamConfig(), now=NOW, user=lambda l: {"created_at": "2026-10-06T00:00:00Z"},
                                 releases=down))

    def test_other_kinds_and_a_disabled_check_are_skipped(self):
        hn = Item(fingerprint="hn:1", kind="hn", source="hn-front", title="t", url="u", meta={"stars": 900})
        self.assertIsNone(_detect(hn))
        self.assertIsNone(_detect(_gh(), cfg=ScamConfig(enabled=False)))

    def test_payload_assets_keeps_archives_and_installers(self):
        rel = [{"assets": [{"name": "Setup.EXE"}, {"name": "notes.md"}]}, {"assets": [{"name": "src.tar.gz"}]}, {}]
        self.assertEqual(payload_assets(rel), ["Setup.EXE"])


class Flag(unittest.TestCase):
    def test_flag_is_subject_wide_and_can_be_cleared(self):
        m = Match(score=80, relevance=85, novelty=90, actionability=75, project="general", rationale="")
        repo = _gh()
        post = Item(fingerprint="hn:9", kind="hn", source="hn-front", title="Show HN: Blender copilot",
                    url="https://github.com/credoksopho1984/blender-ai-copilot-studio")
        with tempfile.TemporaryDirectory() as d, connect(Path(d) / "t.db") as con:
            record_scored(con, repo, m)
            record_scored(con, post, m)
            self.assertTrue(flag_scam(con, repo.fingerprint, "why"))
            self.assertFalse(flag_scam(con, post.fingerprint, "why"))
            self.assertEqual([get_row(con, fp)["scam"] for fp in (repo.fingerprint, post.fingerprint)], [1, 1])
            s = scored_from_row(get_row(con, repo.fingerprint))
            self.assertEqual(s.scam_reason, "why")
            self.assertTrue(clear_scam(con, post.fingerprint))
            self.assertEqual(get_row(con, repo.fingerprint)["scam"], 0)

    def test_report_names_scams_unlinked_in_a_folded_section(self):
        from news_scan.config import load_settings
        m = Match(score=80, relevance=85, novelty=90, actionability=75, project="general", rationale="")
        with tempfile.TemporaryDirectory() as d, connect(Path(d) / "t.db") as con:
            record_scored(con, _gh(), m)
            flag_scam(con, _gh().fingerprint, "why")
            scam = scored_from_row(get_row(con, _gh().fingerprint))
        md = render_markdown([], load_settings(), scams=[scam])
        self.assertIn("⚠ Scam alerts (1)", md)
        self.assertIn("- `credoksopho1984/blender-ai-copilot-studio`: why", md)
        self.assertNotIn("](https://github.com/credoksopho1984", md)


if __name__ == "__main__":
    unittest.main()
