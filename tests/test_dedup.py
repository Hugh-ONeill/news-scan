"""Topic dedup (2026-11-06, Horizon's rules): one LLM call names the keepers
that report the identical event; the others fold under the best-scored one."""
import tempfile
import unittest
from pathlib import Path

from news_scan import dedup
from news_scan.matcher import Match
from news_scan.report import Scored, collapse_scored, entry, scored_from_row
from news_scan.sources.base import Item
from news_scan.store import connect, get_row, record_scored


def _s(fp: str, score: int, title: str, url: str, kind: str = "hn") -> Scored:
    it = Item(fingerprint=fp, kind=kind, source="hn-front" if kind == "hn" else "github-trending",
              title=title, url=url, hn_url=f"https://news.ycombinator.com/item?id={fp[3:]}" if kind == "hn" else "")
    return Scored(item=it, match=Match(score=score, relevance=score, novelty=50, actionability=50,
                                       project="local-llm-rig", rationale=""))


class ParseGroups(unittest.TestCase):
    def test_valid_groups_are_sorted_and_disjoint(self):
        got = dedup.parse_groups('{"duplicates": [[2, 0], [1, 2, 3], [5]]}', n=6)
        self.assertEqual(got, [[0, 2], [1, 3]])

    def test_out_of_range_and_junk_are_dropped(self):
        got = dedup.parse_groups('{"duplicates": [[0, 9], ["a", 1, 1], [true, 2], "x"]}', n=3)
        self.assertEqual(got, [])

    def test_prose_around_the_json_is_tolerated(self):
        got = dedup.parse_groups('Sure: {"duplicates": [[0, 1]]} done', n=2)
        self.assertEqual(got, [[0, 1]])

    def test_garbage_means_no_groups(self):
        self.assertEqual(dedup.parse_groups("not json", n=4), [])
        self.assertEqual(dedup.parse_groups('{"duplicates": "none"}', n=4), [])


class ApplyAndFold(unittest.TestCase):
    def test_fold_under_the_best_scored_and_keep_the_rest(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        a = _s("hn:1", 90, "Foo 2.0 released", "https://foo.dev/blog/2")
        b = _s("hn:2", 80, "Foo 2.0 paper", "https://arxiv.org/abs/1")
        c = _s("hn:3", 70, "Unrelated bar", "https://bar.io")
        with connect(Path(tmp.name) / "seen.db") as con:
            for s in (a, b, c):
                record_scored(con, s.item, s.match)
            self.assertEqual(dedup.apply(con, [a, b, c], [[0, 1]]), 1)
            self.assertEqual(b.dup_of, "hn:1")
            self.assertEqual(get_row(con, "hn:2")["dup_of"], "hn:1")
            self.assertEqual(scored_from_row(get_row(con, "hn:2")).dup_of, "hn:1")
            self.assertEqual(get_row(con, "hn:1")["dup_of"], None)
        out = collapse_scored([a, b, c])
        self.assertEqual([s.item.fingerprint for s in out], ["hn:1", "hn:3"])
        self.assertEqual([s.item.fingerprint for s in out[0].also], ["hn:2"])
        text = "\n".join(entry(out[0]))
        self.assertIn("*Same story:* [Foo 2.0 paper](https://arxiv.org/abs/1)", text)
        self.assertIn("[HN discussion](https://news.ycombinator.com/item?id=2)", text)

    def test_a_dup_whose_primary_is_absent_stands_alone(self):
        b = _s("hn:2", 80, "Foo 2.0 paper", "https://arxiv.org/abs/1")
        b.dup_of = "hn:1"
        out = collapse_scored([b])
        self.assertEqual([s.item.fingerprint for s in out], ["hn:2"])

    def test_items_text_is_score_ordered_with_domains(self):
        a = _s("gh:acme/foo", 90, "acme/foo", "https://github.com/acme/foo", kind="github")
        a.item.summary = "Foo does things"
        b = _s("hn:2", 80, "Foo 2.0 paper", "https://arxiv.org/abs/1")
        text = dedup.items_text([a, b])
        self.assertEqual(text.splitlines(), ["[0] (GitHub repo) acme/foo | github.com | Foo does things",
                                             "[1] (hn-front) Foo 2.0 paper | arxiv.org"])


if __name__ == "__main__":
    unittest.main()
