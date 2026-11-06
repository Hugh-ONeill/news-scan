"""The top block seats at most `top_per_project` items per project (2026-11-06:
727 of the 1,126 items ever scored >= 60 were claude-code-workflow, so the
flat top 10 was that project's top 10)."""
import unittest

from news_scan.matcher import Match
from news_scan.report import Scored, pick_top
from news_scan.sources.base import Item


def _s(i: int, score: int, project: str) -> Scored:
    it = Item(fingerprint=f"hn:{i}", kind="hn", source="hn-front", title=f"t{i}", url=f"https://x/{i}")
    return Scored(item=it, match=Match(score=score, relevance=score, novelty=50, actionability=50,
                                       project=project, rationale=""))


class PickTop(unittest.TestCase):
    def test_cap_yields_seats_to_other_projects(self):
        ranked = [_s(i, 90 - i, "cc") for i in range(6)] + [_s(10, 70, "desktop"), _s(11, 65, "godot")]
        top, rest = pick_top(ranked, top_n=5, per_project=4)
        self.assertEqual([s.match.project for s in top], ["cc", "cc", "cc", "cc", "desktop"])
        # overflow keeps rank order: the two unseated cc items, then godot
        self.assertEqual([s.item.fingerprint for s in rest], ["hn:4", "hn:5", "hn:11"])

    def test_no_cap_is_the_flat_top(self):
        ranked = [_s(i, 90 - i, "cc") for i in range(6)]
        top, rest = pick_top(ranked, top_n=5, per_project=0)
        self.assertEqual(len(top), 5)
        self.assertEqual([s.item.fingerprint for s in rest], ["hn:5"])

    def test_general_counts_as_a_project(self):
        ranked = [_s(i, 90 - i, "general") for i in range(3)]
        top, rest = pick_top(ranked, top_n=10, per_project=2)
        self.assertEqual(len(top), 2)
        self.assertEqual(len(rest), 1)


if __name__ == "__main__":
    unittest.main()
