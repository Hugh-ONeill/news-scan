"""The record as context (2026-11-06, from Horizon's history_search): an FTS5
index over seen.db that a rundown queries by the new item's title words."""
import json
import tempfile
import unittest
from pathlib import Path

from news_scan.history import earlier_text, query_terms, related
from news_scan.matcher import Match
from news_scan.sources.base import Item
from news_scan.store import connect, record_scored, set_rundown


def _m(score: int, project: str = "general") -> Match:
    return Match(score=score, relevance=score, novelty=50, actionability=50, project=project, rationale="")


def _gh(full: str, summary: str) -> Item:
    return Item(fingerprint=f"gh:{full}", kind="github", source="github-trending", title=full,
                url=f"https://github.com/{full}", summary=summary)


def _hn(oid: str, title: str, url: str, summary: str = "") -> Item:
    return Item(fingerprint=f"hn:{oid}", kind="hn", source="hn-front", title=title, url=url, summary=summary,
                hn_url=f"https://news.ycombinator.com/item?id={oid}")


class History(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "seen.db"

    def tearDown(self):
        self.tmp.cleanup()

    def test_query_terms_split_repo_names_and_drop_stop_words(self):
        self.assertEqual(query_terms("Show HN: ggml-org/llama.cpp gets a new CUDA backend"),
                         ["ggml-org", "ggml", "org", "llama.cpp", "llama", "cpp", "gets", "cuda", "backend"])

    def test_earlier_rows_by_title_overlap_not_the_subject_itself(self):
        with connect(self.db) as con:
            record_scored(con, _gh("acme/widgetizer", "Widgetizer turns widgets into gadgets"), _m(70, "scanners"))
            set_rundown(con, "gh:acme/widgetizer", {"what": "A widget to gadget converter, version 1."})
            record_scored(con, _hn("1", "Widgetizer hits 1.0", "https://github.com/acme/widgetizer"), _m(65))
            record_scored(con, _gh("other/unrelated", "A Hyprland bar"), _m(60, "desktop"))
            # the new item: a later HN post about v2, a different subject (a blog post)
            new = _hn("2", "Widgetizer 2.0 released", "https://acme.dev/widgetizer-2")
            rows = related(con, new)
            fps = [r["fingerprint"] for r in rows]
            self.assertIn("gh:acme/widgetizer", fps)
            self.assertIn("hn:1", fps)
            self.assertNotIn("gh:other/unrelated", fps)
            text = earlier_text(con, new)
            self.assertIn("EARLIER IN THIS SCANNER'S OWN RECORD", text)
            self.assertIn("A widget to gadget converter, version 1.", text)
            self.assertIn("scored 70, scanners", text)

    def test_the_items_own_subject_is_not_history(self):
        with connect(self.db) as con:
            record_scored(con, _gh("acme/widgetizer", "Widgetizer turns widgets into gadgets"), _m(70))
            # an HN post linking the same repo: a sibling, merged into the verdict, not history
            new = _hn("9", "Widgetizer on HN", "https://github.com/acme/widgetizer")
            self.assertEqual(related(con, new), [])

    def test_only_rows_seen_before_the_cutoff(self):
        with connect(self.db) as con:
            record_scored(con, _gh("acme/widgetizer", "Widgetizer turns widgets into gadgets"), _m(70))
            new = _hn("2", "Widgetizer 2.0 released", "https://acme.dev/widgetizer-2")
            self.assertEqual(len(related(con, new)), 1)
            self.assertEqual(related(con, new, before="2000-01-01T00:00:00"), [])

    def test_index_follows_rundown_updates(self):
        with connect(self.db) as con:
            record_scored(con, _gh("acme/widgetizer", "a tool"), _m(70))
            set_rundown(con, "gh:acme/widgetizer", {"what": "Converts zorblax files."})
            new = _hn("3", "Zorblax file format explained", "https://x.y/z")
            self.assertEqual([r["fingerprint"] for r in related(con, new)], ["gh:acme/widgetizer"])

    def test_existing_db_gets_the_index_filled(self):
        import sqlite3
        from news_scan.store import SCHEMA
        con = sqlite3.connect(self.db)
        con.executescript(SCHEMA)
        con.execute("INSERT INTO items (fingerprint, kind, source, title, url, summary, score, first_seen, last_seen) "
                    "VALUES ('gh:old/row', 'github', 'github-trending', 'old/row', 'https://github.com/old/row', "
                    "'a zorblax reader', 61, '2026-01-01T00:00:00', '2026-01-01T00:00:00')")
        con.commit(); con.close()
        with connect(self.db) as con:
            new = _hn("4", "Zorblax reader benchmark", "https://x.y/b")
            self.assertEqual([r["fingerprint"] for r in related(con, new)], ["gh:old/row"])
            self.assertEqual(json.loads(json.dumps(1)), 1)


if __name__ == "__main__":
    unittest.main()
