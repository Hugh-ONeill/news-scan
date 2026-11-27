"""Stored Reddit items. The source was removed on 2026-11-27 (Reddit closed
its feeds and its API to new apps), but ~1,400 items fetched 11-06..11-17
stay in the record and must still label, link and score sensibly."""
import unittest

from news_scan.breakout import detect
from news_scan.config import BreakoutConfig
from news_scan.matcher import _signals
from news_scan.report import _source_tag, discussion_label
from news_scan.sources.base import Item
from news_scan.subject import subject_of


def stored() -> Item:
    return Item(
        fingerprint="rd:1xpbjku", kind="reddit", source="reddit-LocalLLaMA",
        title="Qwen 4 is stealth announced", url="https://i.redd.it/032i612tjzzh1.jpeg",
        hn_url="https://www.reddit.com/r/LocalLLaMA/comments/1xpbjku/qwen_4_is_stealth_announced/",
        meta={"subreddit": "LocalLLaMA", "sort": "hot", "author": "x", "domain": "i.redd.it", "self_post": False},
        posted_at="2026-11-06T12:00:00+00:00",
    )


class StoredItems(unittest.TestCase):
    def test_labels_and_thread_link(self) -> None:
        it = stored()
        self.assertEqual(_source_tag(it), "r/LocalLLaMA")
        self.assertEqual(discussion_label(it), "r/LocalLLaMA thread")

    def test_no_popularity_no_breakout_and_honest_signals(self) -> None:
        it = stored()
        self.assertEqual(it.popularity(), 0)
        self.assertIsNone(detect(it, BreakoutConfig()))
        self.assertEqual(_signals(it), "on r/LocalLLaMA's hot listing (no score in the feed); links to i.redd.it")

    def test_a_post_linking_a_repo_joins_that_repos_subject(self) -> None:
        self.assertEqual(subject_of("reddit", "rd:abc", "https://github.com/Acme/Foo"), "gh:acme/foo")
        self.assertEqual(subject_of("reddit", "rd:abc", "https://i.redd.it/x.png"), "rd:abc")


if __name__ == "__main__":
    unittest.main()
