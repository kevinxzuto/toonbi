"""Offline verification against real downloader output."""
import io
import json
import os
import tempfile
import unittest
import zipfile
from base64 import b64decode
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from toonbi.cli import main
from toonbi.download import (
    episode_path,
    expected_paths,
    pack_cbz,
    pack_pdf,
    update_manifest,
)
from toonbi.models import Episode, Webtoon


class TestVerify(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.root = self.base / "collection"
        self.title = self.root / "123"
        self.manifest = self.title / "manifest.json"

    def verify(self, *args):
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(output), patch(
            "toonbi.cli.NaverComic", side_effect=AssertionError("API initialized")
        ), patch("socket.socket", side_effect=AssertionError("network accessed")):
            try:
                code = main(["verify", *args])
            except SystemExit as exc:
                code = exc.code
        return code, output.getvalue()

    def record(self, no=1, fmt="folder", pages=2):
        chapter = episode_path(self.root, 123, no, fmt)
        source = chapter if fmt == "folder" else self.base / f"source-{no}"
        source.mkdir(parents=True)
        files = []
        for n in range(1, pages + 1):
            path = source / f"{n:03d}.png"
            Image.new("RGB", (4, 4), (n, 0, 0)).save(path)
            files.append(path)
        if fmt == "cbz":
            pack_cbz(files, chapter)
        elif fmt == "pdf":
            pack_pdf(files, chapter)
        update_manifest(self.root, Webtoon(title_id=123, title="Example"), Episode(no=no), fmt, files, chapter)
        return chapter, files

    def test_downloader_folder_is_verified_offline_without_writes(self):
        self.record()

        def snapshot():
            return {
                p.relative_to(self.base): (p.stat().st_mtime_ns, p.read_bytes() if p.is_file() else None)
                for p in self.base.rglob("*")
            }

        before = snapshot()
        code, output = self.verify("123", "--out", str(self.root))
        self.assertEqual(code, 0, output)
        self.assertIn("#1 OK", output)
        self.assertEqual(snapshot(), before)

    def test_config_default_and_explicit_override(self):
        self.record()
        config = self.base / "config" / "toonbi" / "config.json"
        config.parent.mkdir(parents=True)
        config.write_text(json.dumps({"out": str(self.root), "thumb_width": "not-an-int"}))
        with patch.dict(os.environ, {"XDG_CONFIG_HOME": str(config.parent.parent)}):
            self.assertEqual(self.verify("123")[0], 0)
            self.assertEqual(self.verify("123", "--out", str(self.base / "missing"))[0], 1)

    def test_downloader_cbz_is_verified(self):
        self.record(fmt="cbz")
        code, output = self.verify("123", "--out", str(self.root))
        self.assertEqual(code, 0, output)
        self.assertIn("#1 OK", output)

    def test_tiff_with_downloader_fallback_suffix_is_unsupported(self):
        self.record(no=3)  # Normal PNG control.
        for no, fmt in ((1, "folder"), (2, "cbz")):
            chapter = episode_path(self.root, 123, no, fmt)
            source = chapter if fmt == "folder" else self.base / "tiff-source"
            source.mkdir(parents=True)
            pages = expected_paths(["https://example.invalid/page.tiff"], source)
            self.assertEqual(pages[0].name, "001.jpg")
            Image.new("RGB", (4, 4)).save(pages[0], "TIFF")
            if fmt == "cbz":
                pack_cbz(pages, chapter)
            update_manifest(self.root, Webtoon(title_id=123, title="Example"), Episode(no=no), fmt, pages, chapter)

        code, output = self.verify("123", "--out", str(self.root))
        self.assertEqual(code, 1, output)
        self.assertIn("#1 unsupported: TIFF", output)
        self.assertIn("#2 unsupported: TIFF", output)
        self.assertIn("#3 OK", output)
        with patch("toonbi.verify.MAX_IMAGE_BYTES", 100):
            code, output = self.verify("123", "--out", str(self.root))
        self.assertEqual(code, 1, output)
        self.assertIn("#1 corrupt: image file is empty or exceeds the size limit", output)
        self.assertIn("#2 corrupt: CBZ image is empty or exceeds the size limit", output)

    def test_avif_with_downloader_fallback_suffix_is_unsupported(self):
        # A 4x4 AVIF encoded with Pillow 13; tests do not require an AVIF encoder.
        avif = b64decode(
            "AAAAIGZ0eXBhdmlmAAAAAGF2aWZtaWYxbWlhZk1BMUIAAADrbWV0YQAAAAAAAAAhaGRscgAAAAAAAAAA"
            "cGljdAAAAAAAAAAAAAAAAAAAAAAOcGl0bQAAAAAAAQAAAB5pbG9jAAAAAEQAAAEAAQAAAAEAAAETAAAA"
            "IwAAAChpaW5mAAAAAAABAAAAGmluZmUCAAAAAAEAAGF2MDFDb2xvcgAAAABqaXBycAAAAEtpcGNvAAAA"
            "FGlzcGUAAAAAAAAABAAAAAQAAAAQcGl4aQAAAAADCAgIAAAADGF2MUOBAAwAAAAAE2NvbHJuY2x4AAEA"
            "DQAGgAAAABdpcG1hAAAAAAAAAAEAAQQBAoMEAAAAK21kYXQSAAoIGAR9ogIaDQgyFRTHh4ZlAgggnlAA"
            "AABIWtlc1jAXYA=="
        )
        # Use 'mif1' as the CBZ page's major brand, keeping 'avif' as a compatible brand.
        compatible = avif[:8] + b"mif1" + avif[12:20] + b"avif" + avif[24:]
        for no, fmt, data in ((1, "folder", avif), (2, "cbz", compatible)):
            chapter = episode_path(self.root, 123, no, fmt)
            source = chapter if fmt == "folder" else self.base / "avif-source"
            source.mkdir(parents=True)
            pages = expected_paths(["https://example.invalid/page.avif"], source)
            self.assertEqual(pages[0].name, "001.jpg")
            pages[0].write_bytes(data)
            if fmt == "cbz":
                pack_cbz(pages, chapter)
            update_manifest(self.root, Webtoon(title_id=123, title="Example"), Episode(no=no), fmt, pages, chapter)

        self.record(no=3, pages=1)
        _, broken = self.record(no=4, pages=1)
        broken[0].write_bytes(avif[:12])  # Truncated ftyp box, not a recognizable header.
        code, output = self.verify("123", "--out", str(self.root))
        self.assertEqual(code, 1, output)
        self.assertIn("#1 unsupported: AVIF", output)
        self.assertIn("#2 unsupported: AVIF", output)
        self.assertIn("#3 OK", output)
        self.assertIn("#4 corrupt", output)
        with patch("toonbi.verify.MAX_IMAGE_BYTES", 100):
            code, output = self.verify("123", "--out", str(self.root))
        self.assertEqual(code, 1, output)
        self.assertIn("#1 corrupt: image file is empty or exceeds the size limit", output)
        self.assertIn("#2 corrupt: CBZ image is empty or exceeds the size limit", output)

    def test_invalid_cbz_and_bad_crc_are_corrupt(self):
        chapter, files = self.record(fmt="cbz")
        original = chapter.read_bytes()
        page = files[0].read_bytes()
        bad_crc = original.replace(page, bytes([page[0] ^ 1]) + page[1:], 1)
        for data in (b"", b"not a ZIP", bad_crc):
            with self.subTest(data_length=len(data)):
                chapter.write_bytes(data)
                code, output = self.verify("123", "--out", str(self.root))
                self.assertEqual(code, 1, output)
                self.assertIn("#1 corrupt", output)

    def test_cbz_checks_image_data_even_when_zip_crc_is_valid(self):
        chapter, files = self.record(fmt="cbz")
        files[0].write_bytes(b"not an image")
        pack_cbz(files, chapter)
        self.assertIn("#1 corrupt", self.verify("123", "--out", str(self.root))[1])

    def test_cbz_wrong_page_count_is_incomplete(self):
        chapter, files = self.record(fmt="cbz")
        with zipfile.ZipFile(chapter, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.write(files[1], files[1].name)
        code, output = self.verify("123", "--out", str(self.root))
        self.assertEqual(code, 1, output)
        self.assertIn("#1 incomplete: page 001 missing", output)

    def test_empty_but_valid_cbz_is_incomplete(self):
        chapter, _ = self.record(fmt="cbz", pages=1)
        with zipfile.ZipFile(chapter, "w"):
            pass
        code, output = self.verify("123", "--out", str(self.root))
        self.assertEqual(code, 1, output)
        self.assertIn("#1 incomplete: page 001 missing; found 0 image file(s), expected 1", output)

    def test_cbz_expansion_limit_is_enforced(self):
        self.record(fmt="cbz")
        with patch("toonbi.verify.MAX_CHAPTER_BYTES", 100):
            self.assertIn("#1 corrupt", self.verify("123", "--out", str(self.root))[1])

    def test_mixed_chapters_report_each_result(self):
        self.record(no=1, fmt="cbz")
        _, gap = self.record(no=2)
        gap[0].rename(gap[0].with_name("003.png"))  # Count matches, but page 001 is gone.
        _, corrupt = self.record(no=3)
        corrupt[0].write_bytes(b"")
        self.record(no=4, fmt="pdf")
        missing, _ = self.record(no=5, fmt="cbz")
        missing.unlink()
        _, invalid = self.record(no=6)
        invalid[0].write_bytes(b"not an image")
        code, output = self.verify("123", "--out", str(self.root))
        self.assertEqual(code, 1, output)
        for line in ("#1 OK", "#2 incomplete: page 001 missing", "#3 corrupt", "#4 unsupported: PDF",
                     "#5 incomplete", "#6 corrupt", "Summary: 1 OK, 2 incomplete, 2 corrupt, 1 unsupported"):
            self.assertIn(line, output)

    def test_manifest_zero_image_count_is_not_success(self):
        self.record(pages=0)
        code, output = self.verify("123", "--out", str(self.root))
        self.assertEqual(code, 1, output)
        self.assertIn("#1 incomplete", output)

    def test_manifest_failures_are_safe(self):
        self.record()
        data = json.loads(self.manifest.read_text())
        invalid = (
            b'{"\x1b[31m":', b"not JSON", b'[]', b'{"titleId": 123, "episodes": {}}',
            json.dumps(dict(data, titleId=124)).encode(),
            json.dumps(dict(data, episodes={"1": dict(data["episodes"]["1"], images=True)})).encode(),
            b'{"titleId": 123, "titleId": 123, "episodes": {}}',
        )
        for content in invalid:
            with self.subTest(content=content):
                self.manifest.write_bytes(content)
                code, output = self.verify("123", "--out", str(self.root))
                self.assertEqual(code, 1, output)
                self.assertIn("Manifest error", output)
                self.assertNotIn("\x1b", output)
        self.manifest.unlink()
        self.assertIn("manifest.json not found", self.verify("123", "--out", str(self.root))[1])

    def test_manifest_rejects_unsafe_paths_without_echoing_them(self):
        chapter, _ = self.record()
        data = json.loads(self.manifest.read_text())
        for value in (str(chapter), "123/../123/0001", "../outside", "C:\\outside", "//outside/0001",
                      "123/0001\x1b[31m[bold]MARKER", "124/0001"):
            with self.subTest(value=value):
                data["episodes"]["1"]["path"] = value
                self.manifest.write_text(json.dumps(data))
                code, output = self.verify("123", "--out", str(self.root))
                self.assertEqual(code, 1, output)
                self.assertIn("unsafe or unexpected path", output)
                self.assertNotIn(value, output)

    def test_native_windows_path_can_be_verified_on_posix(self):
        self.record()
        data = json.loads(self.manifest.read_text())
        data["episodes"]["1"]["path"] = "123\\0001"
        self.manifest.write_text(json.dumps(data))
        self.assertEqual(self.verify("123", "--out", str(self.root))[0], 0)

    def link(self, path, target):
        try:
            path.symlink_to(target, target_is_directory=target.is_dir())
        except (OSError, NotImplementedError):
            self.skipTest("symlink creation unavailable")

    def test_rejects_linked_chapter_and_page(self):
        chapter, pages = self.record()
        outside_page = self.base / "outside.png"
        pages[0].rename(outside_page)
        self.link(pages[0], outside_page)
        self.assertIn("#1 corrupt: unsafe link", self.verify("123", "--out", str(self.root))[1])
        outside_chapter = self.base / "outside-chapter"
        chapter.rename(outside_chapter)
        self.link(chapter, outside_chapter)
        self.assertIn("#1 corrupt: unsafe link", self.verify("123", "--out", str(self.root))[1])

    def test_rejects_linked_manifest_and_title_directory(self):
        self.record()
        outside_manifest = self.base / "outside.json"
        self.manifest.rename(outside_manifest)
        self.link(self.manifest, outside_manifest)
        self.assertIn("cannot safely read manifest", self.verify("123", "--out", str(self.root))[1])
        outside_title = self.base / "outside-title"
        self.title.rename(outside_title)
        self.link(self.title, outside_title)
        self.assertIn("cannot safely read manifest", self.verify("123", "--out", str(self.root))[1])

    def test_invalid_cli_args_do_not_echo_untrusted_text(self):
        for args in ((), ("0",), ("-7",), ("12_3",), ("\x1b[31mMARKER",), ("123", "--MARKER\x1b")):
            with self.subTest(args=args):
                code, output = self.verify(*args)
                self.assertEqual(code, 2)
                self.assertNotIn("\x1b", output)
                self.assertNotIn("MARKER", output)

    def test_folder_chapter_read_budget_is_enforced(self):
        self.record()
        with patch("toonbi.verify.MAX_CHAPTER_BYTES", 100):
            self.assertIn("#1 corrupt", self.verify("123", "--out", str(self.root))[1])

    def test_chapter_pixel_budget_counts_all_pages(self):
        self.record()
        with patch("toonbi.verify.MAX_CHAPTER_PIXELS", 24):
            code, output = self.verify("123", "--out", str(self.root))
        self.assertEqual(code, 1, output)
        self.assertIn("chapter exceeds the decoded pixel limit", output)

    def test_archive_metadata_budget_is_enforced(self):
        self.record(fmt="cbz")
        with patch("toonbi.verify.MAX_ZIP_METADATA_BYTES", 100):
            self.assertIn("CBZ exceeds the ZIP metadata limit", self.verify("123", "--out", str(self.root))[1])

    def test_jpeg_decode_detects_truncation(self):
        chapter, pages = self.record(pages=1)
        pages[0].unlink()
        path = chapter / "001.jpg"
        Image.effect_noise((128, 128), 30).save(path, "JPEG")
        data = path.read_bytes()
        path.write_bytes(data[:len(data) // 2])
        self.assertIn("#1 corrupt", self.verify("123", "--out", str(self.root))[1])

    def test_platform_fallback_rejects_links_and_accepts_regular_files(self):
        _, pages = self.record()
        with patch("toonbi.verify.HAS_DIR_FD", False):
            self.assertEqual(self.verify("123", "--out", str(self.root))[0], 0)
            outside_page = self.base / "outside.png"
            pages[0].rename(outside_page)
            self.link(pages[0], outside_page)
            self.assertIn("#1 corrupt: unsafe link", self.verify("123", "--out", str(self.root))[1])

    def test_default_out_is_relative_to_working_directory(self):
        self.record()
        self.root.rename(self.base / "out")

        @contextmanager
        def local_cwd():
            previous = Path.cwd()
            os.chdir(self.base)
            try:
                yield
            finally:
                os.chdir(previous)

        with local_cwd(), patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.base / "no-config")}):
            self.assertEqual(self.verify("123")[0], 0)
