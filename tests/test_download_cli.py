"""Offline tests for the download command."""
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from typing import Union
from unittest.mock import patch

from PIL import Image

from toonbi.cli import main
from toonbi.models import Episode, Webtoon


class TestDownloadCLI(unittest.TestCase):
    def test_json_exit_status_matches_episode_results(self):
        page = io.BytesIO()
        Image.new("RGB", (1, 1)).save(page, "PNG")
        downloaded = {"no": 1, "subtitle": "First", "status": "downloaded", "images": 1, "reason": ""}
        failed = {"no": 2, "subtitle": "Second", "status": "failed", "images": 0, "reason": "CDN unavailable"}

        for has_failure in (False, True):
            with self.subTest(has_failure=has_failure), tempfile.TemporaryDirectory() as out:
                episodes = [Episode(no=1, subtitle="First")]
                image_responses: list[Union[bytes, OSError]] = [page.getvalue()]
                expected = {
                    "titleId": 123,
                    "title": "웹툰",
                    "out": out,
                    "format": "folder",
                    "counts": {"downloaded": 1},
                    "episodes": [downloaded],
                }
                if has_failure:
                    episodes.append(Episode(no=2, subtitle="Second"))
                    image_responses.append(OSError("CDN unavailable"))
                    expected["counts"]["failed"] = 1
                    expected["episodes"].append(failed)

                stdout = io.StringIO()
                with redirect_stdout(stdout), patch("toonbi.cli.load_config", return_value={}), patch(
                    "toonbi.cli.NaverComic", autospec=True
                ) as api_class:
                    api = api_class.return_value
                    api.resolve.return_value = 123
                    api.info.return_value = Webtoon(title_id=123, title="웹툰")
                    api.episodes.return_value = episodes
                    api.episode_images.return_value = ["https://example.invalid/page.png"]
                    api.fetch_image.side_effect = image_responses
                    code = main(["download", "123", "--json", "--out", out])

                self.assertEqual(stdout.getvalue(), json.dumps(expected, ensure_ascii=False, indent=2) + "\n")
                self.assertEqual(code, 1 if has_failure else 0)
