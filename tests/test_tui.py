"""Headless smoke tests for the Textual TUI (no network)."""
import io
import tempfile
import threading
import unittest
from pathlib import Path

from PIL import Image
from textual.widgets import DataTable, Input

from rich.text import Text

from toonbi.models import Episode, Webtoon
from toonbi.tui import (
    SPINNER_FRAMES,
    ConfirmScreen,
    EpisodeScreen,
    Loading,
    PosterScreen,
    WebtoonApp,
)


def _png() -> bytes:
    """Textured sample so both block and braille renderers produce glyphs."""
    import random

    rng = random.Random(1234)
    image = Image.new("RGB", (6, 9))
    image.putdata([tuple(rng.randrange(256) for _ in range(3)) for _ in range(54)])
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()


PNG = _png()

SAMPLE = Webtoon(
    title_id=183559,
    title="신의 탑",
    author="SIU",
    thumbnail="https://example.test/poster.jpg",
    synopsis="A boy climbs the tower.",
    rating=9.5,
    episode_count=653,
    tags=["판타지", "탑등반"],
    favorite_count=1_900_000,
    age_rating="12세 이용가",
    schedule="월요웹툰",
)

OTHER = Webtoon(
    title_id=720121,
    title="치즈인더트랩",
    author="순끼",
    finished=True,
    episode_count=312,
)

# The real API returns newest first; the TUI reverses this for display.
EPISODES = [
    Episode(no=3, subtitle="3화", rating=9.3, date="10.07.14", thumbnail="https://example.test/e3.jpg"),
    Episode(no=2, subtitle="2화", rating=9.2, date="10.07.07", charge=True),
    Episode(no=1, subtitle="1화", rating=9.1, date="10.06.30", thumbnail="https://example.test/e1.jpg"),
]


class FakeAPI:
    def __init__(self):
        self.calls = []

    def daily(self, day):
        self.calls.append(("daily", day))
        return [SAMPLE, OTHER]

    def by_genre(self, genre, page):
        self.calls.append(("genre", genre, page))
        return [SAMPLE], {"page": page, "totalPages": 1}

    def finished(self, page):
        self.calls.append(("finished", page))
        return [OTHER], {"page": page, "totalPages": 1}

    def search(self, query, limit=30):
        self.calls.append(("search", query, limit))
        return [SAMPLE]

    def episodes(self, title_id):
        self.calls.append(("episodes", title_id))
        return list(EPISODES)

    def image(self, url):
        return PNG

    def fetch_image(self, url):
        return PNG

    def episode_images(self, title_id, no):
        return [f"https://example.test/{title_id}/{no}/001.png"]


class GatedAPI(FakeAPI):
    """FakeAPI whose first list call blocks until the test opens the gate."""

    def __init__(self):
        super().__init__()
        self.gate = threading.Event()

    def daily(self, day):
        self.gate.wait(5)
        return super().daily(day)


class TuiTest(unittest.IsolatedAsyncioTestCase):
    async def test_spinner_while_list_loads(self):
        api = GatedAPI()
        app = WebtoonApp(api=api, image_mode="none")
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(0.3)
            status = str(app.query_one("#status", Loading).content)
            self.assertIn("loading", status)
            self.assertTrue(any(ch in SPINNER_FRAMES for ch in status))
            self.assertRegex(status, r"\d+\.\ds$")

            api.gate.set()
            await app.workers.wait_for_complete()
            await pilot.pause(0.3)
            status = str(app.query_one("#status", Loading).content)
            self.assertIn("2 title(s)", status)
            self.assertFalse(any(ch in SPINNER_FRAMES for ch in status))

    async def test_loading_widget_starts_and_stops(self):
        app = WebtoonApp(api=FakeAPI(), image_mode="none")
        async with app.run_test(size=(120, 40)) as pilot:
            await app.workers.wait_for_complete()
            widget = app.query_one("#status", Loading)
            widget.start("loading test")
            await pilot.pause()
            self.assertTrue(widget.active)
            self.assertIn("loading test", str(widget.content))
            widget.show(Text("done"))
            await pilot.pause()
            self.assertFalse(widget.active)
            self.assertEqual(str(widget.content), "done")

    async def test_episode_status_after_load(self):
        app = WebtoonApp(api=FakeAPI(), image_mode="none")
        async with app.run_test(size=(120, 40)) as pilot:
            await app.workers.wait_for_complete()
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            await pilot.pause()
            status = str(app.screen.query_one("#epstatus", Loading).content)
            self.assertIn("3 chapter(s)", status)

    async def test_boot_lists_today(self):
        api = FakeAPI()
        app = WebtoonApp(api=api, image_mode="none")
        async with app.run_test(size=(120, 40)) as pilot:
            await app.workers.wait_for_complete()
            await pilot.pause()

            table = app.query_one("#toons", DataTable)
            self.assertEqual(table.row_count, 2)
            self.assertEqual(api.calls[0][0], "daily")
            self.assertIn("DAILY", str(app.query_one("#mode").content))
            self.assertIn("신의 탑", str(app.query_one("#meta").content))

    async def test_poster_renders(self):
        api = FakeAPI()
        app = WebtoonApp(api=api, image_mode="256")
        async with app.run_test(size=(120, 40)) as pilot:
            await app.workers.wait_for_complete()
            await pilot.pause()
            art = str(app.query_one("#poster").content)
            self.assertTrue(any(0x2800 < ord(ch) <= 0x28FF for ch in art))

    async def test_search_open_episodes_download(self):
        api = FakeAPI()
        with tempfile.TemporaryDirectory() as tmp:
            app = WebtoonApp(api=api, image_mode="none", out=tmp)
            async with app.run_test(size=(120, 40)) as pilot:
                await app.workers.wait_for_complete()

                await pilot.press("/")
                app.query_one("#search", Input).value = "tower"
                await pilot.press("enter")
                await app.workers.wait_for_complete()
                await pilot.pause()

                self.assertIn("SEARCH", str(app.query_one("#mode").content))
                self.assertTrue(any(call[0] == "search" for call in api.calls))
                self.assertIsInstance(app.focused, DataTable)

                await pilot.press("escape")  # leave the search box
                await pilot.press("enter")  # open the highlighted webtoon
                await app.workers.wait_for_complete()
                await pilot.pause()

                self.assertIsInstance(app.screen, EpisodeScreen)
                rows = app.screen.query_one("#eps", DataTable)
                self.assertEqual(rows.row_count, 3)

                await pilot.press("d")  # download the highlighted (free) episode
                await app.workers.wait_for_complete()
                await pilot.pause()

                files = sorted(Path(tmp).rglob("*.png"))
                self.assertEqual(len(files), 1)
                self.assertEqual(files[0].parent.name, "0001")

    async def test_download_all_after_confirm(self):
        api = FakeAPI()
        with tempfile.TemporaryDirectory() as tmp:
            app = WebtoonApp(api=api, image_mode="none", out=tmp)
            async with app.run_test(size=(120, 40)) as pilot:
                await app.workers.wait_for_complete()
                await pilot.press("/")
                app.query_one("#search", Input).value = "tower"
                await pilot.press("enter")
                await app.workers.wait_for_complete()
                await pilot.pause()

                await pilot.press("enter")
                await app.workers.wait_for_complete()
                await pilot.pause()
                self.assertIsInstance(app.screen, EpisodeScreen)

                await pilot.press("a")
                await pilot.pause()
                self.assertIsInstance(app.screen, ConfirmScreen)

                await pilot.press("y")
                await app.workers.wait_for_complete()
                await pilot.pause()

                self.assertIsInstance(app.screen, EpisodeScreen)
                folders = sorted(p.parent.name for p in Path(tmp).rglob("*.png"))
                self.assertEqual(folders, ["0001", "0003"])  # paid #2 skipped

    async def test_poster_zoom(self):
        api = FakeAPI()
        app = WebtoonApp(api=api, image_mode="256")
        async with app.run_test(size=(120, 40)) as pilot:
            await app.workers.wait_for_complete()
            await pilot.pause()

            await pilot.press("p")
            await app.workers.wait_for_complete()
            await pilot.pause()

            self.assertIsInstance(app.screen, PosterScreen)
            art = str(app.screen.query_one("#bigposter").content)
            self.assertTrue(any(0x2800 < ord(ch) <= 0x28FF for ch in art))

    async def test_day_and_genre_cycling(self):
        api = FakeAPI()
        app = WebtoonApp(api=api, image_mode="none")
        async with app.run_test(size=(120, 40)) as pilot:
            await app.workers.wait_for_complete()
            first_day = app.day

            await pilot.press("]")
            await app.workers.wait_for_complete()
            await pilot.pause()
            self.assertNotEqual(app.day, first_day)
            self.assertEqual(api.calls[-1], ("daily", app.day))

            await pilot.press("2")
            await app.workers.wait_for_complete()
            await pilot.pause()
            self.assertEqual(app.mode, "genre")
            self.assertEqual(api.calls[-1][0], "genre")

            genre = api.calls[-1][1]
            await pilot.press("]")
            await app.workers.wait_for_complete()
            await pilot.pause()
            self.assertNotEqual(api.calls[-1][1], genre)


if __name__ == "__main__":
    unittest.main()
