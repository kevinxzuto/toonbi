"""Opt-in live smoke tests: WEBTOON_LIVE=1 python -m unittest tests.test_live"""
import os
import unittest

from toonbi.api import NaverComic

LIVE = os.environ.get("WEBTOON_LIVE") == "1"


@unittest.skipUnless(LIVE, "set WEBTOON_LIVE=1 to run network tests")
class TestLive(unittest.TestCase):
    def setUp(self):
        self.api = NaverComic(cache=False, delay=0, retries=2)

    def test_search_info_episodes(self):
        results = self.api.search("신의 탑", limit=3)
        self.assertTrue(results)
        tid = results[0].title_id
        info = self.api.info(tid)
        self.assertTrue(info.title)
        episodes = self.api.episodes(tid)
        self.assertTrue(episodes)

    def test_episode_images(self):
        images = self.api.episode_images(183559, 1)
        self.assertTrue(images)
        self.assertTrue(images[0].startswith("http"))

    def test_daily_and_genre(self):
        self.assertTrue(self.api.daily("mon"))
        items, page = self.api.by_genre("fantasy", 1)
        self.assertTrue(items)
        self.assertIn("totalPages", page)


if __name__ == "__main__":
    unittest.main()
