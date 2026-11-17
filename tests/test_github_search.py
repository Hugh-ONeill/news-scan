"""Look-alike repos (2026-11-15): a spam campaign published one README under
dozens of throwaway accounts, and each copy counted as a separate launch."""
import unittest

from news_scan.sources.github_search import collapse_clones

DESC = "AI Manus is a general-purpose AI Agent system that supports running various tools."


def _r(full: str, desc: str, created: str, stars: int = 300) -> dict:
    return {"full_name": full, "name": full.split("/")[1], "description": desc,
            "created_at": created, "stargazers_count": stars}


def _names(repos: list[dict]) -> list[str]:
    return [r["full_name"] for r in collapse_clones(repos)]


class CollapseClones(unittest.TestCase):
    def test_copies_under_different_owners_leave_the_oldest(self):
        repos = [_r("spamb/ai--manus2.0", DESC, "2026-11-14T19:15:25Z", 667),
                 _r("real/tool", "A different project entirely, with its own text.", "2026-11-12T00:00:00Z"),
                 _r("spama/ai--manus", DESC, "2026-11-13T16:47:12Z", 295),
                 _r("spamc/ai--manus", "  ai manus is a GENERAL-purpose AI Agent system that supports running various tools. ",
                    "2026-11-14T19:15:24Z", 664)]
        self.assertEqual(_names(repos), ["real/tool", "spama/ai--manus"])

    def test_stars_break_a_tie_on_the_creation_time(self):
        repos = [_r("a/x", DESC, "2026-11-14T19:15:24Z", 650), _r("b/x", DESC, "2026-11-14T19:15:24Z", 678)]
        self.assertEqual(_names(repos), ["b/x"])

    def test_one_owner_reusing_a_description_is_left_alone(self):
        repos = [_r("org/kit-py", DESC, "2026-11-13T00:00:00Z"), _r("org/kit-js", DESC, "2026-11-14T00:00:00Z")]
        self.assertEqual(_names(repos), ["org/kit-py", "org/kit-js"])

    def test_a_short_description_needs_the_same_name_too(self):
        repos = [_r("a/dotfiles", "", "2026-11-13T00:00:00Z"), _r("b/notes", "", "2026-11-13T00:00:00Z"),
                 _r("c/agent", "My agent", "2026-11-13T00:00:00Z"), _r("d/other", "My agent", "2026-11-14T00:00:00Z"),
                 _r("e/agent", "my  agent", "2026-11-14T00:00:00Z")]
        self.assertEqual(_names(repos), ["a/dotfiles", "b/notes", "c/agent", "d/other"])


if __name__ == "__main__":
    unittest.main()
