"""Folder repair through the CLI with real files and deterministic HTTP."""
import gzip
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from email.message import Message
from pathlib import Path
from typing import cast
from urllib.error import HTTPError, URLError
from unittest.mock import patch

from PIL import Image

from toonbi.cli import main
from toonbi.download import pack_cbz, pack_pdf, update_manifest
from toonbi.models import Episode, Webtoon
from toonbi.repair import HAS_SAFE_WRITES

BASE = "https://comic.naver.com/webtoon/detail?titleId=123&no=1"
URLS = [f"https://image-comic.pstatic.net/{n}.png?sig=private-value" for n in (1, 2, 3)]
requires_safe_writes = unittest.skipUnless(HAS_SAFE_WRITES, "requires directory-relative no-follow writes")


class Response(io.BytesIO):
    def __init__(self, url, data, headers=None):
        super().__init__(data)
        self.url = url
        self.headers = headers or {}

    def geturl(self):
        return self.url


class TestRepair(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "out"
        self.title = self.root / "123"
        self.chapter = self.title / "0001"
        self.chapter.mkdir(parents=True)
        self.pages = [self.chapter / f"{n:03d}.png" for n in (1, 2, 3)]
        for i, path in enumerate(self.pages):
            Image.new("RGB", (4, 4), (i, 0, 0)).save(path)
        self.original = [path.read_bytes() for path in self.pages]
        update_manifest(self.root, Webtoon(title_id=123, title="Fixture"), Episode(no=1),
                        "folder", self.pages, self.chapter)
        self.manifest = self.title / "manifest.json"
        self.manifest_before = self.manifest.read_bytes()
        self.requests = []
        self.urls = list(URLS)
        self.reply = {}

    def transport(self, request, **kwargs):
        url = request.full_url
        self.requests.append(url)
        self.assertNotIn("Cookie", request.headers)
        if url in self.reply:
            return self.reply[url]()
        if url == BASE:
            return Response(url, "".join(f'<img src="{src}" alt="comic content">'
                                         for src in self.urls).encode())
        return Response(url, self.original[URLS.index(url)])

    def run_verify(self, *flags, answer="n", out=None, tty=True):
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(output), patch(
            "urllib.request.OpenerDirector.open", side_effect=self.transport
        ), patch("toonbi.api.time.sleep"), patch("sys.stdin.isatty", return_value=tty), patch(
            "builtins.input", return_value=answer
        ) as prompt, patch.dict(os.environ, {"TOONBI_COOKIE": "never-use-this"}):
            try:
                code = main(["verify", "123", "--out", str(out or self.root), *flags])
            except SystemExit as exc:
                code = exc.code
        return code, output.getvalue(), prompt.call_count

    @requires_safe_writes
    def test_yes_repairs_only_corrupt_and_missing_pages(self):
        healthy = self.pages[0].stat()
        self.pages[1].write_bytes(b"broken")
        self.pages[2].unlink()
        code, output, prompted = self.run_verify("--repair", "--yes")
        self.assertEqual(code, 0, output)
        self.assertEqual(prompted, 0)
        self.assertIn("#1 page 002.png", output)
        self.assertIn("#1 page 003", output)
        self.assertNotIn("page 001", output)
        self.assertEqual(self.requests, [BASE, URLS[1], URLS[2]])
        self.assertEqual([path.read_bytes() for path in self.pages], self.original)
        self.assertEqual(self.pages[0].stat().st_ino, healthy.st_ino)
        self.assertEqual(self.pages[0].stat().st_mtime_ns, healthy.st_mtime_ns)
        self.assertEqual(self.manifest.read_bytes(), self.manifest_before)
        self.assertEqual(set(self.chapter.iterdir()), set(self.pages))

    def test_dry_run_and_decline_show_plan_without_network_or_write(self):
        self.pages[0].unlink()
        for flags, prompts, tty in ((["--repair", "--dry-run"], 0, True),
                                    (["--repair"], int(HAS_SAFE_WRITES), True),
                                    (["--repair"], 0, False)):
            with self.subTest(flags=flags):
                code, output, prompted = self.run_verify(*flags, tty=tty)
                self.assertEqual(code, 1, output)
                self.assertIn("#1 page 001", output)
                self.assertEqual(prompted, prompts)
                self.assertEqual(self.requests, [])
                self.assertEqual(set(self.chapter.iterdir()), set(self.pages[1:]))
                self.assertEqual(self.manifest.read_bytes(), self.manifest_before)

    def test_good_collection_needs_no_repair(self):
        code, output, prompted = self.run_verify("--repair")
        self.assertEqual(code, 0, output)
        self.assertEqual(prompted, 0)
        self.assertEqual(self.requests, [])

    def test_repair_only_options_misuse(self):
        for flags in (("--yes",), ("--dry-run",), ("--repair", "--yes", "--dry-run")):
            with self.subTest(flags=flags):
                self.assertEqual(self.run_verify(*flags)[0], 2)
                self.assertEqual(self.requests, [])

    @requires_safe_writes
    def test_confirmation_precedes_network(self):
        self.pages[0].unlink()
        output_at_first_request = []

        def after_confirmation():
            output_at_first_request.append(cast(io.StringIO, sys.stdout).getvalue())
            return Response(BASE, "".join(f'<img src="{src}" alt="comic content">'
                                          for src in URLS).encode())

        self.reply[BASE] = after_confirmation
        code, output, prompted = self.run_verify("--repair", answer="yes")
        self.assertEqual(code, 0, output)
        self.assertEqual(prompted, 1)
        self.assertIn("#1 page 001 (missing)", output_at_first_request[0])

    @requires_safe_writes
    def test_transport_error_after_staging_one_page_cleans_up_without_publishing(self):
        self.pages[0].write_bytes(b"")
        self.pages[2].unlink()

        def fail():
            raise URLError(TimeoutError("private-value"))

        self.reply[URLS[2]] = fail
        code, output, _ = self.run_verify("--repair", "--yes")
        self.assertEqual(code, 1, output)
        self.assertIn("image CDN | image-comic.pstatic.net | timeout", output)
        self.assertNotIn("private-value", output)
        self.assertEqual(self.requests, [BASE, URLS[0], URLS[2], URLS[2], URLS[2]])
        self.assertEqual(self.pages[0].read_bytes(), b"")
        self.assertEqual(set(self.chapter.iterdir()), set(self.pages[:2]))
        self.assertEqual(self.manifest.read_bytes(), self.manifest_before)

    @requires_safe_writes
    def test_viewer_refuses_short_duplicate_reordered_and_noncanonical_mapping(self):
        def html(urls):
            return "".join(f'<img src="{url}" alt="comic content">' for url in urls).encode()

        for body in (html(URLS[:2]), html([URLS[0], URLS[0] + "2", URLS[2]]),
                     html([URLS[0], URLS[1].replace(".png", ".jpg"), URLS[2]]),
                     html([URLS[0], "https://example.invalid/2.png", URLS[2]]),
                     html([URLS[0], URLS[1], URLS[2].replace(".png", ".avif")]),
                     html([URLS[0], URLS[1], URLS[2]]) + b'<img alt="comic content">',
                     "".join(f'<img src="{url}" alt="comic content" id="content_image_{n}">'
                             for url, n in zip(URLS, (1, 3, 2))).encode()):
            with self.subTest(body=body[:100]):
                self.pages[0].write_bytes(b"broken")
                self.requests.clear()
                self.reply[BASE] = lambda: Response(BASE, body)
                code, output, _ = self.run_verify("--repair", "--yes")
                self.assertEqual(code, 1, output)
                self.assertNotIn("private-value", output)
                self.assertEqual(self.requests, [BASE])
                self.assertEqual(self.pages[0].read_bytes(), b"broken")

    @requires_safe_writes
    def test_access_denied_or_redirect_never_fetches_pages(self):
        self.pages[0].unlink()
        for status in (302, 403, 404):
            self.requests.clear()

            def denied():
                headers = Message()
                headers["Location"] = URLS[0]
                raise HTTPError(BASE, status, "private-value", headers, None)

            self.reply[BASE] = denied
            code, output, _ = self.run_verify("--repair", "--yes")
            self.assertEqual(code, 1, output)
            self.assertIn(f"HTTP {status}", output)
            self.assertNotIn("private-value", output)
            self.assertEqual(self.requests, [BASE])
            self.assertFalse(self.pages[0].exists())

    @requires_safe_writes
    def test_invalid_unsupported_and_oversize_replacements_leave_original(self):
        self.pages[0].write_bytes(b"broken")
        tiff = io.BytesIO()
        Image.new("RGB", (4, 4)).save(tiff, "TIFF")
        for data, headers in ((b"<html>private-value", {}), (tiff.getvalue(), {}),
                              (b"z" * 2048, {}), (gzip.compress(b"z" * 2048), {"Content-Encoding": "gzip"})):
            with self.subTest(headers=headers, length=len(data)), patch("toonbi.verify.MAX_IMAGE_BYTES", 1024):
                self.reply[URLS[0]] = lambda: Response(URLS[0], data, headers)
                code, output, _ = self.run_verify("--repair", "--yes")
                self.assertEqual(code, 1, output)
                self.assertNotIn("private-value", output)
                self.assertEqual(self.pages[0].read_bytes(), b"broken")
                self.assertEqual(set(self.chapter.iterdir()), set(self.pages))

    def test_local_unsupported_and_extra_entries_prevent_repair(self):
        self.pages[0].write_bytes(b"broken")
        for fmt in ("TIFF", "PPM"):
            Image.new("RGB", (4, 4)).save(self.pages[1], fmt)
            code, output, _ = self.run_verify("--repair", "--yes")
            self.assertEqual(code, 1, output)
            self.assertIn("unsupported image data", output)
            self.assertEqual(self.requests, [])
        self.pages[1].write_bytes(self.original[1])
        for name in ("001.jpg", "004.png", "extra.avif"):
            with self.subTest(name=name):
                extra = self.chapter / name
                extra.write_bytes(self.original[0])
                code, output, _ = self.run_verify("--repair", "--yes")
                self.assertEqual(code, 1, output)
                self.assertIn("extra", output)
                self.assertEqual(self.requests, [])
                extra.unlink()
        self.assertEqual(self.pages[0].read_bytes(), b"broken")

    def test_extra_unsupported_entry_is_reported_even_with_all_expected_pages_healthy(self):
        extra = self.chapter / "004.avif"
        extra.write_bytes(b"extra")
        code, output, _ = self.run_verify("--repair", "--yes")
        self.assertEqual(code, 1, output)
        self.assertIn("extra", output)
        self.assertEqual(self.requests, [])
        self.assertEqual(extra.read_bytes(), b"extra")

    def test_archives_and_unmanifested_chapters_are_not_repaired(self):
        cbz = self.title / "0002.cbz"
        pdf = self.title / "0003.pdf"
        for no, archive, fmt, pack in ((2, cbz, "cbz", pack_cbz), (3, pdf, "pdf", pack_pdf)):
            pack(self.pages, archive)
            update_manifest(self.root, Webtoon(title_id=123, title="Fixture"), Episode(no=no),
                            fmt, self.pages, archive)
        cbz.write_bytes(b"broken cbz")
        pdf.write_bytes(b"broken pdf")
        unseen = self.title / "0004"
        unseen.mkdir()
        untracked_page = unseen / "001.png"
        untracked_page.write_bytes(b"broken untracked")
        code, output, _ = self.run_verify("--repair", "--yes")
        self.assertEqual(code, 1, output)
        self.assertIn("#2 corrupt", output)
        self.assertIn("#3 unsupported", output)
        self.assertEqual(self.requests, [])
        self.assertEqual(cbz.read_bytes(), b"broken cbz")
        self.assertEqual(pdf.read_bytes(), b"broken pdf")
        self.assertEqual(untracked_page.read_bytes(), b"broken untracked")

    def test_invalid_or_missing_manifest_is_offline(self):
        invalid = json.loads(self.manifest_before)
        invalid["episodes"]["1"]["path"] = "../private-value"
        self.manifest.write_text(json.dumps(invalid))
        for exists in (True, False):
            if not exists:
                self.manifest.unlink()
            code, output, _ = self.run_verify("--repair", "--yes")
            self.assertEqual(code, 1, output)
            self.assertIn("Manifest error", output)
            self.assertNotIn("private-value", output)
            self.assertEqual(self.requests, [])

    def symlink(self, path, target):
        try:
            path.symlink_to(target, target_is_directory=target.is_dir())
        except (OSError, NotImplementedError):
            self.skipTest("symlinks unavailable")

    def test_linked_page_and_linked_output_root_are_not_written(self):
        bad = self.root.parent / "external.png"
        self.pages[0].rename(bad)
        self.symlink(self.pages[0], bad)
        code, output, _ = self.run_verify("--repair", "--yes")
        self.assertEqual(code, 1, output)
        self.assertIn("unsafe", output)
        self.pages[0].unlink()
        alias = self.root.parent / "alias"
        self.symlink(alias, self.root)
        code, output, _ = self.run_verify("--repair", "--yes", out=alias)
        self.assertEqual(code, 1, output)
        self.assertIn("cannot safely access", output)
        self.assertEqual(self.requests, [])
        self.assertEqual(bad.read_bytes(), self.original[0])
        self.assertFalse(self.pages[0].exists())

    @requires_safe_writes
    def test_changed_page_during_download_is_not_overwritten(self):
        self.pages[0].write_bytes(b"broken")

        def concurrent_edit():
            self.pages[0].write_bytes(b"concurrent editor")
            return Response(URLS[0], self.original[0])

        self.reply[URLS[0]] = concurrent_edit
        code, output, _ = self.run_verify("--repair", "--yes")
        self.assertEqual(code, 1, output)
        self.assertIn("changed since the scan", output)
        self.assertEqual(self.pages[0].read_bytes(), b"concurrent editor")
        self.assertEqual(set(self.chapter.iterdir()), set(self.pages))

    @requires_safe_writes
    def test_changed_manifest_during_download_stops_repair(self):
        self.pages[0].write_bytes(b"broken")
        changed_manifest = self.manifest_before + b"\n"

        def concurrent_edit():
            self.manifest.write_bytes(changed_manifest)
            return Response(URLS[0], self.original[0])

        self.reply[URLS[0]] = concurrent_edit
        code, output, _ = self.run_verify("--repair", "--yes")
        self.assertEqual(code, 1, output)
        self.assertIn("manifest changed since the scan", output)
        self.assertEqual(self.pages[0].read_bytes(), b"broken")
        self.assertEqual(self.manifest.read_bytes(), changed_manifest)

    @requires_safe_writes
    def test_directory_swapped_during_fetch_never_receives_writes(self):
        outside = self.root.parent / "outside"
        self.pages[0].unlink()

        def swap_chapter():
            self.chapter.rename(outside)
            self.symlink(self.chapter, outside)
            return Response(URLS[0], self.original[0])

        self.reply[URLS[0]] = swap_chapter
        code, output, _ = self.run_verify("--repair", "--yes")
        self.assertEqual(code, 1, output)
        self.assertEqual({path.name for path in outside.iterdir()}, {"002.png", "003.png"})
        self.assertEqual(self.manifest.read_bytes(), self.manifest_before)

    @requires_safe_writes
    def test_repair_success_does_not_hide_unverified_chapter(self):
        pdf = self.title / "0002.pdf"
        pack_pdf(self.pages, pdf)
        update_manifest(self.root, Webtoon(title_id=123, title="Fixture"), Episode(no=2),
                        "pdf", self.pages, pdf)
        self.pages[0].unlink()

        code, output, _ = self.run_verify("--repair", "--yes")
        self.assertEqual(code, 1, output)
        self.assertIn("#1 OK", output)
        self.assertIn("#2 unsupported", output)
        self.assertEqual(self.pages[0].read_bytes(), self.original[0])
