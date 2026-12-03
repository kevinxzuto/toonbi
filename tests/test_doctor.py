"""Deterministic CLI probes using the real urllib request/response path."""
import io
import os
import socket
import ssl
import threading
import unittest
import urllib.error
from contextlib import redirect_stderr, redirect_stdout
from email.message import Message
from typing import Optional
from unittest.mock import patch
from urllib.parse import urlsplit
from urllib.response import addinfourl

from toonbi.cli import main

CDN = "https://image-comic.pstatic.net/sample.jpg?signature=private-value"
DETAIL = f'<img src="{CDN}" alt="comic content">'.encode()
METADATA = b'{"titleId":183559}'
JPEG = b"\xff\xd8\xff\xe0" + b"x" * 70


class ResponseBody(io.BytesIO):
    def __init__(self, content):
        super().__init__(content)
        self.bytes_read = 0

    def read(self, size: Optional[int] = -1, /):
        data = super().read(size)
        self.bytes_read += len(data)
        return data

    read1 = read


class DoctorTest(unittest.TestCase):
    def run_probe(self, *, metadata=(200, METADATA), detail=(200, DETAIL),
                  image=(206, JPEG), content_type="image/jpeg"):
        requests = []
        bodies = []

        def open_request(request, timeout):
            requests.append(request)
            self.assertGreater(timeout, 0)
            self.assertLessEqual(timeout, 5)
            url = request.full_url
            headers = Message()
            if urlsplit(url).path.startswith("/api/"):
                outcome = metadata
            elif urlsplit(url).path == "/webtoon/detail":
                outcome = detail
            else:
                self.assertEqual(url, CDN)
                self.assertEqual(request.get_header("Range"), "bytes=0-31")
                headers["Content-Type"] = content_type
                outcome = image
            if isinstance(outcome, Exception):
                raise outcome
            status, payload = outcome
            body = ResponseBody(payload)
            bodies.append(body)
            return addinfourl(body, headers, url, status)

        output = io.StringIO()
        with patch("urllib.request.OpenerDirector.open", side_effect=open_request), \
             patch("toonbi.cli.load_config", side_effect=AssertionError("read config")), \
             patch.dict(os.environ, {"TOONBI_COOKIE": "private-value"}), \
             redirect_stdout(output):
            status = main(["doctor", "--verbose", "--cookie", "private-value"])
        for req in requests:
            self.assertIsNone(req.get_header("Cookie"))
        for body in bodies:
            self.assertTrue(body.closed)
        self.assertNotIn("private-value", output.getvalue())
        self.assertNotIn("https://", output.getvalue())
        return status, output.getvalue(), requests, bodies

    def test_all_stages_succeed_with_bounded_cdn_read(self):
        status, output, requests, bodies = self.run_probe()
        self.assertEqual(status, 0)
        self.assertIn("metadata API | comic.naver.com | ok | HTTP 200", output)
        self.assertIn("episode page | comic.naver.com | ok | HTTP 200", output)
        self.assertIn("image CDN | image-comic.pstatic.net | ok | HTTP 206", output)
        self.assertEqual(len(requests), 3)
        self.assertEqual(bodies[-1].bytes_read, 32)
        self.assertNotIn("Next step", output)

    def test_failed_probe_suggests_a_safe_step_for_each_category(self):
        marker = "https://example.test/?token=private-value"
        cases = (
            (socket.gaierror(socket.EAI_AGAIN, marker), "dns", "Check DNS resolution"),
            (ssl.SSLError(marker), "tls", "Check your system clock and trusted CA certificates"),
            (TimeoutError(marker), "timeout", "Check your connection and try again"),
            (urllib.error.HTTPError(marker, 429, marker, Message(), None),
             "rate-limited | HTTP 429", "Wait before trying again"),
            (ConnectionResetError(marker), "connection", "Check your connection or proxy settings"),
        )
        for error, category, advice in cases:
            with self.subTest(category=category):
                if not isinstance(error, urllib.error.HTTPError):
                    error = urllib.error.URLError(error)
                status, output, _, _ = self.run_probe(metadata=error)
                self.assertEqual(status, 1)
                self.assertIn(f"metadata API | comic.naver.com | {category}", output)
                hints = [line for line in output.splitlines() if line.strip().startswith("Next step:")]
                self.assertEqual(len(hints), 1)
                self.assertIn(advice, hints[0])
                self.assertNotIn("cookie", output.lower())

    def test_api_rate_limit_does_not_block_cdn(self):
        status, output, requests, _ = self.run_probe(metadata=(429, b""))
        self.assertEqual(status, 1)
        self.assertIn("metadata API | comic.naver.com | rate-limited | HTTP 429", output)
        self.assertIn("image CDN | image-comic.pstatic.net | ok", output)
        self.assertEqual(len(requests), 3)

    def test_http_error_response_is_closed_without_reading_body(self):
        marker = "https://example.test/?token=private-value"
        body = ResponseBody(b"private-value")
        error = urllib.error.HTTPError(marker, 429, marker, Message(), body)

        status, output, _, _ = self.run_probe(metadata=error)

        self.assertEqual(status, 1)
        self.assertIn("metadata API | comic.naver.com | rate-limited | HTTP 429", output)
        self.assertTrue(body.closed)
        self.assertEqual(body.bytes_read, 0)

    def test_failed_episode_page_blocks_cdn(self):
        status, output, requests, _ = self.run_probe(detail=(503, b""))
        self.assertEqual(status, 1)
        self.assertIn("episode page | comic.naver.com | http | HTTP 503", output)
        self.assertIn("image CDN | image-comic.pstatic.net | blocked by episode page", output)
        self.assertEqual(len(requests), 2)

    def test_disallowed_cdn_targets_are_not_requested(self):
        for url in ("http://image-comic.pstatic.net/a.jpg",
                    "https://example.test/a.jpg",
                    "https://image-comic.pstatic.net:444/a.jpg",
                    "https://private-value@image-comic.pstatic.net/a.jpg"):
            with self.subTest(url=url):
                html = f'<img src="{url}" alt="comic content">'.encode()
                status, output, requests, _ = self.run_probe(detail=(200, html))
                self.assertEqual(status, 1)
                self.assertIn("image CDN | image-comic.pstatic.net | unexpected-target", output)
                self.assertEqual(len(requests), 2)

    def test_fake_image_mime_is_not_success(self):
        status, output, _, _ = self.run_probe(image=(200, b"<html>private-value</html>"))
        self.assertEqual(status, 1)
        self.assertIn("image CDN | image-comic.pstatic.net | invalid-image | HTTP 200", output)

    def test_incomplete_partial_image_is_not_success(self):
        status, output, _, _ = self.run_probe(image=(206, b"\xff\xd8\xff"))
        self.assertEqual(status, 1)
        self.assertIn("image CDN | image-comic.pstatic.net | invalid-image | HTTP 206", output)

    def test_redirect_is_reported_without_parsing_or_following_location(self):
        for location in ("https://image-comic.pstatic.net/private-value.jpg",
                         "https://example.test/private-value", "https://[private-value"):
            with self.subTest(location=location):
                requests = []

                def open_https(request):
                    requests.append(request.full_url)
                    headers = Message()
                    is_api = urlsplit(request.full_url).path.startswith("/api/")
                    code = 200 if is_api else 302
                    if not is_api:
                        headers["Location"] = location
                    response = addinfourl(io.BytesIO(METADATA if is_api else b""),
                                          headers, request.full_url, code)
                    response.msg = "private-value"
                    return response

                output = io.StringIO()
                with patch("urllib.request.HTTPSHandler.https_open", side_effect=open_https), \
                     patch.dict(os.environ, {"no_proxy": "*"}), redirect_stdout(output):
                    self.assertEqual(main(["doctor"]), 1)
                self.assertEqual(len(requests), 2)
                self.assertIn("episode page | comic.naver.com | http | HTTP 302", output.getvalue())
                self.assertIn("blocked by episode page", output.getvalue())
                self.assertNotIn("private-value", output.getvalue())

    def test_timeout_when_transport_does_not_respect_socket_timeout(self):
        # A blocked DNS lookup behaves like this: it ignores urllib's timeout.
        gate = threading.Event()
        release = threading.Event()

        def open_request(request, timeout):
            if urlsplit(request.full_url).path.startswith("/api/"):
                if not gate.wait(2):
                    raise AssertionError("timeout test did not release the worker")
                release.set()
                raise TimeoutError("private-value")
            return addinfourl(ResponseBody(b""), Message(), request.full_url, 200)

        output = io.StringIO()
        try:
            with patch("urllib.request.OpenerDirector.open", side_effect=open_request), \
                 patch("toonbi.doctor.TIMEOUT", 0.25), redirect_stdout(output):
                self.assertEqual(main(["doctor"]), 1)
                self.assertFalse(release.is_set())
            self.assertIn("metadata API | comic.naver.com | timeout", output.getvalue())
            self.assertIn("episode page | comic.naver.com | no-image-url", output.getvalue())
        finally:
            gate.set()
        self.assertTrue(release.wait(2))

    def test_doctor_does_not_accept_a_target(self):
        errors = io.StringIO()
        with patch("urllib.request.OpenerDirector.open") as request, redirect_stderr(errors):
            with self.assertRaises(SystemExit) as caught:
                main(["doctor", "https://example.test/?token=private-value"])
        self.assertEqual(caught.exception.code, 2)
        self.assertNotIn("private-value", errors.getvalue())
        request.assert_not_called()

    def test_doctor_rejects_bad_global_options_without_echoing_values(self):
        marker = "https://example.test/?token=private-value"
        cases = (
            ["doctor", "--thumb-width", marker],
            ["--thumb-width", marker, "doctor"],
            ["doctor", f"--image-mode={marker}"],
            ["--image-style", marker, "doctor"],
            ["doctor", f"--verbose={marker}"],
            ["doctor", f"--no={marker}"],
            ["doctor", "--thumb-width"],
        )
        for argv in cases:
            with self.subTest(argv=argv):
                errors = io.StringIO()
                output = io.StringIO()
                with patch("urllib.request.OpenerDirector.open") as request, \
                     patch("toonbi.cli.load_config", side_effect=AssertionError("read config")), \
                     redirect_stderr(errors), redirect_stdout(output):
                    with self.assertRaises(SystemExit) as caught:
                        main(argv)
                self.assertEqual(caught.exception.code, 2)
                self.assertIn("error:", errors.getvalue())
                self.assertNotIn("private-value", errors.getvalue())
                self.assertNotIn("https://", errors.getvalue())
                self.assertEqual(output.getvalue(), "")
                request.assert_not_called()

    def test_subcommand_specific_argument_errors_still_report_the_cause(self):
        errors = io.StringIO()
        with redirect_stderr(errors), self.assertRaises(SystemExit) as caught:
            main(["search", "doctor", "--limit", "not-an-int"])
        self.assertEqual(caught.exception.code, 2)
        self.assertIn("argument --limit: invalid int value: 'not-an-int'", errors.getvalue())
