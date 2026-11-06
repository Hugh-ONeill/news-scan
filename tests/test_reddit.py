"""Reddit through its Atom feeds (2026-11-06): the one no-key endpoint that
answers from this box. Fixtures are r/LocalLLaMA's hot listing and one
thread's feed, cut to a few entries."""
import unittest
from pathlib import Path

from news_scan.breakout import detect
from news_scan.config import BreakoutConfig
from news_scan.matcher import _signals
from news_scan.report import _source_tag, discussion_label
from news_scan.sources import reddit
from news_scan.subject import subject_of

FIX = Path(__file__).parent / "fixtures"


class Listing(unittest.TestCase):
    def setUp(self):
        self.items = reddit.parse_listing((FIX / "reddit_listing.atom").read_text(), "LocalLLaMA", "hot")

    def test_every_entry_becomes_an_item(self):
        self.assertEqual(len(self.items), 5)
        it = self.items[0]
        self.assertEqual(it.fingerprint, "rd:1xpbjku")
        self.assertEqual(it.kind, "reddit")
        self.assertEqual(it.source, "reddit-LocalLLaMA")
        self.assertEqual(it.title, "Qwen 4 is stealth announced")
        self.assertEqual(it.hn_url, "https://www.reddit.com/r/LocalLLaMA/comments/1xpbjku/qwen_4_is_stealth_announced/")
        self.assertEqual(it.meta["author"], "Bestlife73")
        self.assertEqual(it.meta["subreddit"], "LocalLLaMA")
        self.assertTrue(it.posted_at.startswith("2026-11-06"))

    def test_a_link_post_points_at_the_thing_linked(self):
        it = self.items[0]
        self.assertEqual(it.url, "https://i.redd.it/032i612tjzzh1.jpeg")
        self.assertFalse(it.meta["self_post"])
        self.assertEqual(it.meta["domain"], "i.redd.it")
        # the post body (a link to the tweet) is the summary
        self.assertIn("x.com/Alibaba_Qwen", it.summary)

    def test_a_self_post_points_at_its_thread(self):
        xml = (FIX / "reddit_listing.atom").read_text()
        # rewrite entry 1's [link] anchor into a self link (the content is XML-escaped in the file)
        old = 'href="https://i.redd.it/k36bnqtvjzzh1.png"&gt;[link]'
        self.assertIn(old, xml)
        xml = xml.replace(old, 'href="https://www.reddit.com/r/LocalLLaMA/comments/1xpbjzi/qwen_the_becoming_begins/"&gt;[link]')
        it = reddit.parse_listing(xml, "LocalLLaMA", "hot")[1]
        self.assertTrue(it.meta["self_post"])
        self.assertEqual(it.url, it.hn_url)

    def test_a_post_linking_a_repo_joins_that_repos_subject(self):
        self.assertEqual(subject_of("reddit", "rd:abc", "https://github.com/Acme/Foo"), "gh:acme/foo")
        self.assertEqual(subject_of("reddit", "rd:abc", "https://i.redd.it/x.png"), "rd:abc")

    def test_no_popularity_no_breakout_and_honest_signals(self):
        it = self.items[0]
        self.assertEqual(it.popularity(), 0)
        self.assertIsNone(detect(it, BreakoutConfig()))
        self.assertEqual(_signals(it), "on r/LocalLLaMA's hot listing (no score in the feed); links to i.redd.it")
        self.assertEqual(_source_tag(it), "r/LocalLLaMA")
        self.assertEqual(discussion_label(it), "r/LocalLLaMA thread")

    def test_bad_feed_is_empty_not_fatal(self):
        self.assertEqual(reddit.parse_listing("<not xml", "x", "hot"), [])


class Comments(unittest.TestCase):
    def test_the_post_entry_is_skipped_and_comments_are_attributed(self):
        got = reddit.parse_comments((FIX / "reddit_comments.atom").read_text(), n=2)
        self.assertEqual(len(got), 2)
        self.assertTrue(got[0].startswith("Hanthunius: I need it stealth released"), got[0])

    def test_top_comments_refuses_a_non_thread_url(self):
        self.assertEqual(reddit.top_comments("https://example.com/x", 3), [])


if __name__ == "__main__":
    unittest.main()
