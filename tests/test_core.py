"""Unit tests for parsers and model mapping (no network)."""
import io
import tempfile
import unittest
from pathlib import Path

from toonbi.api import Cache, extract_images
from toonbi.cli import mask_cookie, normalize_day, normalize_genre, parse_eps
from toonbi.download import _suffix, episode_path, expected_paths
from toonbi.models import Episode, Webtoon
from toonbi.render import _section_label, _x256, render_image, resolve_image_mode


class TestParsers(unittest.TestCase):
    def test_parse_eps(self):
        self.assertEqual(parse_eps("1-3,5"), [1, 2, 3, 5])
        self.assertEqual(parse_eps("7"), [7])
        self.assertEqual(parse_eps("5-3"), [3, 4, 5])
        self.assertEqual(parse_eps("1,1,2"), [1, 2])
        with self.assertRaises(ValueError):
            parse_eps("a-b")

    def test_days(self):
        self.assertEqual(normalize_day("monday"), "mon")
        self.assertEqual(normalize_day("senin"), "mon")
        self.assertEqual(normalize_day("SUN"), "sun")
        with self.assertRaises(ValueError):
            normalize_day("noday")

    def test_genres(self):
        self.assertEqual(normalize_genre("romance"), "PURE")
        self.assertEqual(normalize_genre("gag"), "COMIC")
        self.assertEqual(normalize_genre("fantasy"), "FANTASY")
        with self.assertRaises(ValueError):
            normalize_genre("nope")

    def test_mask_cookie(self):
        masked = mask_cookie("NID_AUT=abcdef123456; NID_SES=zzzz9999")
        self.assertIn("NID_AUT=***", masked)
        self.assertNotIn("abcdef123456", masked)
        self.assertEqual(mask_cookie(""), "")


class TestExtraction(unittest.TestCase):
    def test_extract_images(self):
        html = """
        <img src="https://image-comic.pstatic.net/static/agerate/age_12_white.jpg" alt="12">
        <img src="https://image-comic.pstatic.net/webtoon/1/2/a.jpg"
             alt="comic content" id="content_image_0">
        <img src="https://image-comic.pstatic.net/webtoon/1/2/b.jpg" alt="comic content" id="content_image_1">
        """
        self.assertEqual(
            extract_images(html),
            [
                "https://image-comic.pstatic.net/webtoon/1/2/a.jpg",
                "https://image-comic.pstatic.net/webtoon/1/2/b.jpg",
            ],
        )

    def test_extract_images_data_src(self):
        html = '<img data-src="https://img/x.jpg" alt="comic content">'
        self.assertEqual(extract_images(html), ["https://img/x.jpg"])

    def test_extract_images_empty(self):
        self.assertEqual(extract_images("<html>login</html>"), [])


class TestModels(unittest.TestCase):
    def test_from_search(self):
        raw = {
            "titleId": 183559,
            "titleName": "신의 탑",
            "thumbnailUrl": "https://img/poster.jpg",
            "displayAuthor": "SIU",
            "synopsis": "synopsis",
            "articleTotalCount": 653,
            "finished": False,
            "rest": True,
            "adult": False,
            "tagList": [{"tagName": "판타지"}, {"tagName": "액션"}],
            "publishDescription": "월요웹툰",
        }
        w = Webtoon.from_search(raw)
        self.assertEqual(w.title_id, 183559)
        self.assertEqual(w.title, "신의 탑")
        self.assertEqual(w.tags, ["판타지", "액션"])
        self.assertEqual(w.status, "hiatus")
        self.assertEqual(w.url, "https://comic.naver.com/webtoon/list?titleId=183559")

    def test_from_info(self):
        raw = {
            "titleId": 1,
            "titleName": "t",
            "posterThumbnailUrl": "https://img/p.jpg",
            "communityArtists": [{"name": "a"}, {"name": "b"}],
            "age": {"type": "RATE_19", "description": "19세 이용가"},
            "favoriteCount": 1234567,
            "firstArticle": {"no": 1},
            "curationTagList": [{"tagName": "x"}],
        }
        w = Webtoon.from_info(raw)
        self.assertEqual(w.author, "a, b")
        self.assertTrue(w.adult)
        self.assertEqual(w.age_rating, "19세 이용가")
        self.assertEqual(w.first_episode, 1)
        self.assertEqual(w.favorite_count, 1234567)

    def test_episode(self):
        ep = Episode.from_api(
            {
                "no": 654,
                "subtitle": "3부 235화",
                "thumbnailUrl": "https://img/t.jpg",
                "starScore": 9.15,
                "serviceDateDescription": "25.02.02",
                "charge": False,
                "thumbnailLock": False,
            }
        )
        self.assertEqual(ep.no, 654)
        self.assertEqual(ep.state, "")
        self.assertIn("no=654", ep.url_for(183559))


class TestRender(unittest.TestCase):
    def test_x256_bounds(self):
        for rgb in [(0, 0, 0), (255, 255, 255), (128, 64, 200)]:
            idx = _x256(*rgb)
            self.assertGreaterEqual(idx, 16)
            self.assertLessEqual(idx, 255)

    def test_x256_nearest(self):
        self.assertEqual(_x256(0, 0, 0), 16)
        self.assertEqual(_x256(255, 255, 255), 231)
        self.assertEqual(_x256(128, 128, 128), 244)

    def test_render_image_max_height(self):
        art = render_image(self._png(), 40, "256", max_height=6)
        self.assertLessEqual(len(art.plain.splitlines()), 6)
        self.assertIn("▀", art.plain)
        self.assertLessEqual(len(art.plain.splitlines()[0]), 40)

    def _png(self, size=(60, 90)):
        import random

        from PIL import Image

        rng = random.Random(1234)
        image = Image.new("RGB", size)
        image.putdata([tuple(rng.randrange(256) for _ in range(3)) for _ in range(size[0] * size[1])])
        buffer = io.BytesIO()
        image.save(buffer, "PNG")
        return buffer.getvalue()

    def test_braille_style(self):
        art = render_image(self._png(), 32, "256", style="braille")
        self.assertTrue(any(0x2800 < ord(ch) <= 0x28FF for ch in art.plain))

    def test_blocks_style(self):
        art = render_image(self._png(), 32, "256", style="blocks")
        self.assertIn("▀", art.plain)
        self.assertFalse(any(0x2800 < ord(ch) <= 0x28FF for ch in art.plain))

    def test_auto_style_wide_uses_braille(self):
        art = render_image(self._png(), 32, "256", style="auto")
        self.assertTrue(any(0x2800 < ord(ch) <= 0x28FF for ch in art.plain))

    def test_auto_style_tiny_uses_blocks(self):
        art = render_image(self._png(), 8, "256", style="auto")
        self.assertIn("▀", art.plain)
        self.assertFalse(any(0x2800 < ord(ch) <= 0x28FF for ch in art.plain))

    def test_render_image_none_mode(self):
        self.assertEqual(str(render_image(b"x", 10, "none")), "")

    def test_image_mode_none(self):
        self.assertEqual(resolve_image_mode("none"), "none")

    def test_section_label(self):
        self.assertEqual(_section_label("searchBestChallengeResult"), "Best Challenge")
        self.assertEqual(_section_label("searchWebtoonResult"), "Webtoon")
        self.assertEqual(_section_label(""), "-")


class TestDownloadPaths(unittest.TestCase):
    def test_suffix(self):
        self.assertEqual(_suffix("https://x/a.JPG"), ".jpg")
        self.assertEqual(_suffix("https://x/a.png?type=w1"), ".png")
        self.assertEqual(_suffix("https://x/a"), ".jpg")

    def test_episode_path(self):
        out = Path("/tmp/out")
        self.assertEqual(episode_path(out, 183559, 7, "folder"), Path("/tmp/out/183559/0007"))
        self.assertEqual(episode_path(out, 183559, 7, "cbz"), Path("/tmp/out/183559/0007.cbz"))

    def test_expected_paths(self):
        dest = Path("/tmp/d")
        urls = ["https://x/a.jpg", "https://x/b.png"]
        self.assertEqual(
            expected_paths(urls, dest),
            [Path("/tmp/d/001.jpg"), Path("/tmp/d/002.png")],
        )


class TestCache(unittest.TestCase):
    def test_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Cache(Path(tmp))
            cache.set("k", b"hello")
            self.assertEqual(cache.get("k", 60), b"hello")
            self.assertIsNone(cache.get("k", -1))
            self.assertEqual(cache.clear(), 2)


if __name__ == "__main__":
    unittest.main()
