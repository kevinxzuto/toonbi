"""Downloader diagnostics and existing HTTP/retry contracts."""
import http.client
import socket
import ssl
import unittest
from email.message import Message
from io import BytesIO
from urllib.error import HTTPError, URLError
from unittest.mock import patch

from toonbi.api import LoginRequired, NaverComic, NaverError, NotFound, PaidEpisode

URL = "https://image-comic.pstatic.net/page.jpg?signature=private-value"


def http_error(code):
    return HTTPError(URL, code, "private-value", Message(), BytesIO())


class NetworkTest(unittest.TestCase):
    def test_image_transport_classification_keeps_three_attempts(self):
        for reason, category in (
            (socket.gaierror("private-value"), "dns"),
            (TimeoutError("private-value"), "timeout"),
            (ssl.SSLCertVerificationError("private-value"), "tls"),
            (ConnectionResetError("private-value"), "connection"),
            (http.client.IncompleteRead(b"private-value"), "connection"),
            (http_error(429), "rate-limited | HTTP 429"),
            (http_error(503), "http | HTTP 503"),
        ):
            with self.subTest(category=category):
                error = URLError(reason) if isinstance(reason, OSError) and not isinstance(reason, HTTPError) else reason
                with patch("urllib.request.urlopen", side_effect=error) as request, patch("toonbi.api.time.sleep") as sleep:
                    with self.assertRaises(NaverError) as caught:
                        NaverComic(cache=False, retries=1).fetch_image(URL)
                self.assertEqual(request.call_count, 3)
                self.assertEqual([call.args[0] for call in sleep.call_args_list], [0.8, 1.6])
                self.assertEqual(str(caught.exception), f"image CDN | image-comic.pstatic.net | {category}")

    def test_api_http_class_and_no_retry_preserved(self):
        for code, kind in ((404, NotFound), (401, LoginRequired), (403, LoginRequired), (400, NaverError)):
            with self.subTest(code=code):
                error = http_error(code)
                with patch("urllib.request.urlopen", side_effect=error) as request:
                    with self.assertRaises(kind) as caught:
                        NaverComic(cache=False).search("private-value")
                self.assertEqual(request.call_count, 1)
                self.assertEqual(str(caught.exception.diagnostic), f"metadata API | comic.naver.com | http | HTTP {code}")
                self.assertNotIn("private-value", str(caught.exception))

    def test_episode_transport_is_distinct_from_paid_redirect(self):
        api = NaverComic(cache=False, retries=1)
        with patch("urllib.request.urlopen", side_effect=URLError(TimeoutError("private-value"))):
            with self.assertRaises(NaverError) as caught:
                api.episode_images(183559, 1)
        self.assertEqual(str(caught.exception), "episode page | comic.naver.com | timeout")
        with patch.object(api, "_request", return_value=(b"", URL)):
            with self.assertRaises(PaidEpisode) as caught:
                api.episode_images(183559, 1)
        self.assertNotIn("private-value", str(caught.exception))
