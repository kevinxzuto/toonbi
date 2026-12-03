"""Read-only verification of downloader manifests and local chapters."""
from __future__ import annotations

import io
import json
import os
import re
import stat
import struct
import warnings
import zipfile
import zlib
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from PIL import Image

from .download import IMAGE_SUFFIXES, episode_path

MAX_MANIFEST_BYTES = 4 * 1024 * 1024
MAX_PAGES = 4096
MAX_IMAGE_BYTES = 32 * 1024 * 1024
MAX_IMAGE_PIXELS = 40_000_000
MAX_TOTAL_IMAGE_PIXELS = 80_000_000
MAX_CHAPTER_PIXELS = 1_000_000_000
MAX_FRAMES = 256
MAX_ZIP_METADATA_BYTES = 4 * 1024 * 1024
MAX_CHAPTER_BYTES = 512 * 1024 * 1024
MAX_ARCHIVE_BYTES = MAX_CHAPTER_BYTES + 2 * MAX_ZIP_METADATA_BYTES
IMAGE_FORMATS = ("JPEG", "PNG", "GIF", "WEBP", "BMP")
TIFF_SIGNATURES = (b"II\x2a\x00", b"MM\x00\x2a", b"II\x2b\x00", b"MM\x00\x2b")
AVIF_BRANDS = (b"avif", b"avis")
MAX_FILE_TYPE_BOX_BYTES = 4096
HAS_DIR_FD = (os.open in os.supports_dir_fd and os.stat in os.supports_dir_fd
              and os.scandir in os.supports_fd and hasattr(os, "O_NOFOLLOW"))


class ManifestError(Exception):
    """Manifest is absent, invalid, or unsafe to read."""


class UnsafeFile(Exception):
    """A collection entry is a link or not the expected file type."""


class InvalidChapter(Exception):
    """A chapter contains invalid data or exceeds verification limits."""


@dataclass(frozen=True)
class Result:
    no: int
    status: str
    detail: str


@dataclass(frozen=True)
class Entry:
    no: int
    format: str
    name: str
    pages: int


def _check_type(info: os.stat_result, *, directory: bool = False) -> None:
    # Reject Windows junctions and other reparse points, not just symlinks.
    reparse = getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    check = stat.S_ISDIR if directory else stat.S_ISREG
    if reparse or not check(info.st_mode):
        raise UnsafeFile


class _Directory:
    """Read children by single names, using anchored, no-follow opens where available."""

    def __init__(self, path: Path, fd: int | None = None, parent: _Directory | None = None):
        self.path = path
        self.fd = fd
        self.parent = parent
        self.info = os.fstat(fd) if fd is not None else path.lstat()
        _check_type(self.info, directory=True)

    def _check_path(self) -> None:
        if self.parent is not None:
            self.parent._check_path()
        info = self.path.lstat()
        _check_type(info, directory=True)
        if not os.path.samestat(info, self.info):
            raise UnsafeFile

    def stat(self, name: str) -> os.stat_result:
        if self.fd is not None:
            return os.stat(name, dir_fd=self.fd, follow_symlinks=False)
        self._check_path()
        return (self.path / name).lstat()

    @contextmanager
    def child(self, name: str) -> Iterator[_Directory]:
        _check_type(self.stat(name), directory=True)
        path = self.path / name
        if self.fd is None:
            yield _Directory(path, parent=self)
        else:
            fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=self.fd)
            try:
                yield _Directory(path, fd, self)
            finally:
                os.close(fd)

    @contextmanager
    def file(self, name: str) -> Iterator[tuple[BinaryIO, int]]:
        expected = self.stat(name)
        _check_type(expected)

        def opener(path: str, flags: int) -> int:
            return os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=self.fd)

        if self.fd is None:
            path, open_relative = self.path / name, None
        else:
            path, open_relative = Path(name), opener
        with open(path, "rb", opener=open_relative) as stream:
            actual = os.fstat(stream.fileno())
            _check_type(actual)
            if self.fd is None:
                self._check_path()
            if not os.path.samestat(expected, actual):
                raise UnsafeFile
            yield stream, actual.st_size

    def names(self) -> Iterator[str]:
        if self.fd is None:
            self._check_path()
        with os.scandir(self.path if self.fd is None else self.fd) as entries:
            for entry in entries:
                yield entry.name


def _unique_object(pairs: list) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate manifest key")
        result[key] = value
    return result


def _manifest_int(value: str) -> int:
    if len(value) > 255:
        raise ValueError("manifest integer is too large")
    return int(value)


def _manifest(title: _Directory, title_id: int) -> list[Entry]:
    try:
        with title.file("manifest.json") as (stream, _):
            raw = stream.read(MAX_MANIFEST_BYTES + 1)
        if len(raw) > MAX_MANIFEST_BYTES:
            raise ManifestError("manifest.json exceeds the verification limit.")
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object, parse_int=_manifest_int)
    except FileNotFoundError:
        raise ManifestError("manifest.json not found; check --out or download the title first.") from None
    except (OSError, UnsafeFile):
        raise ManifestError("cannot safely read manifest.json or the title directory.") from None
    except (ValueError, RecursionError):
        raise ManifestError("manifest.json is not valid manifest JSON.") from None

    if (not isinstance(data, dict) or type(data.get("titleId")) is not int
            or data["titleId"] != title_id or not isinstance(data.get("episodes"), dict)):
        raise ManifestError("expected matching titleId and an episodes object in manifest.json.")
    if not data["episodes"]:
        raise ManifestError("no chapters are recorded in manifest.json.")

    entries = []
    for key, record in data["episodes"].items():
        if not isinstance(record, dict):
            raise ManifestError("invalid chapter record in manifest.json.")
        no, fmt, path, pages = (record.get(k) for k in ("no", "format", "path", "images"))
        if (type(no) is not int or no <= 0 or key != str(no) or not isinstance(fmt, str)
                or not isinstance(path, str) or type(pages) is not int or pages < 0):
            raise ManifestError("invalid chapter number, format, path or image count in manifest.json.")
        # The downloader writes paths relative to out, with OS-native separators.
        # Require its exact layout before any chapter I/O; do not resolve user paths.
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,32}", fmt):
            raise ManifestError(f"invalid format for chapter #{no}.")
        expected = episode_path(Path(), title_id, no, fmt)
        if path.replace("\\", "/") != expected.as_posix():
            raise ManifestError(f"unsafe or unexpected path for chapter #{no}.")
        entries.append(Entry(no, fmt, expected.name, pages))
    return sorted(entries, key=lambda entry: entry.no)


def _unsupported_image_format(stream: BinaryIO) -> str | None:
    # The downloader can save TIFF or AVIF bytes under a .jpg name.
    header = stream.read(16)
    if header[:4] in TIFF_SIGNATURES:
        return "TIFF"
    if len(header) < 16 or header[4:8] != b"ftyp":
        return None

    # AVIF uses an ISO BMFF file type box. Inspect only a complete, bounded
    # box at the start of the page; a brand indicates format, not validity.
    size = int.from_bytes(header[:4], "big")
    offset = 8
    if size == 1:
        size = int.from_bytes(header[8:16], "big")
        offset = 16
    if not offset + 8 <= size <= MAX_FILE_TYPE_BOX_BYTES or (size - offset) % 4:
        return None
    stream.seek(0)
    box = stream.read(size)
    if len(box) != size:
        return None
    if box[offset:offset + 4] in AVIF_BRANDS or any(
        box[i:i + 4] in AVIF_BRANDS for i in range(offset + 8, size, 4)
    ):
        return "AVIF"
    return None


def _check_image(stream: BinaryIO, remaining_pixels: int) -> int | str:
    unsupported = _unsupported_image_format(stream)
    if unsupported is not None:
        return unsupported
    stream.seek(0)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # Do not print untrusted decoder diagnostics.
        with Image.open(stream, formats=IMAGE_FORMATS) as image:
            if image.width * image.height > MAX_IMAGE_PIXELS:
                raise InvalidChapter("image exceeds the pixel limit")
            image.verify()
        stream.seek(0)
        with Image.open(stream, formats=IMAGE_FORMATS) as image:
            pixels = 0
            for frame in range(MAX_FRAMES + 1):
                try:
                    image.seek(frame)
                except EOFError:
                    break
                frame_pixels = image.width * image.height
                pixels += frame_pixels
                if frame == MAX_FRAMES or frame_pixels > MAX_IMAGE_PIXELS or pixels > MAX_TOTAL_IMAGE_PIXELS:
                    raise InvalidChapter("image exceeds the frame or pixel limit")
                if pixels > remaining_pixels:
                    raise InvalidChapter("chapter exceeds the decoded pixel limit")
                image.load()  # verify() alone does not decode pixel data, notably for JPEG.
    return pixels


def _check_pages(names: list[str], expected: int, unsupported: set[str]) -> tuple[str, str]:
    if expected == 0:
        return "incomplete", "manifest records no pages for this chapter"
    numbers = set()
    for name in names:
        match = re.fullmatch(r"([0-9]{3,})\.[^.]+", name)
        if match:
            # Ignore leading zeros in this comparison only after checking the padding.
            digits = match[1].lstrip("0")
            if 0 < len(digits) <= len(str(expected)):
                number = int(digits)
                if match[1] == f"{number:03d}" and number <= expected:
                    numbers.add(number)
    if len(numbers) != expected:
        missing = next(i for i in range(1, expected + 1) if i not in numbers)
        return "incomplete", f"page {missing:03d} missing; found {len(names)} image file(s), expected {expected}"
    if len(names) != expected:
        return "incomplete", f"found {len(names)} image file(s), expected {expected}"
    if unsupported:
        formats = ", ".join(sorted(unsupported))
        return "unsupported", f"{formats} page contents are not checked; inspect the files separately"
    return "OK", f"verified {expected} page(s)"


def _folder(directory: _Directory, pages: int) -> tuple[str, str]:
    names = []
    unsupported = set()
    remaining = MAX_CHAPTER_BYTES
    remaining_pixels = MAX_CHAPTER_PIXELS
    for index, name in enumerate(directory.names()):
        if index >= MAX_PAGES * 2:
            raise InvalidChapter("folder exceeds the entry limit")
        if Path(name).suffix.lower() not in IMAGE_SUFFIXES:
            continue
        names.append(name)
        with directory.file(name) as (stream, size):
            if not 0 < size <= MAX_IMAGE_BYTES:
                raise InvalidChapter("image file is empty or exceeds the size limit")
            if size > remaining or len(names) > MAX_PAGES:
                raise InvalidChapter("folder exceeds the image count or total size limit")
            # Bound the input even if a file grows after we opened it.
            data = stream.read(size + 1)
            if len(data) != size:
                raise InvalidChapter("image size changed during verification")
            remaining -= size
        with io.BytesIO(data) as image:
            checked = _check_image(image, remaining_pixels)
        if isinstance(checked, str):
            unsupported.add(checked)
        else:
            remaining_pixels -= checked
    return _check_pages(names, pages, unsupported)


class _ZipSource(io.BufferedIOBase):
    """Cap metadata reads before ZipFile allocates its central directory."""

    def __init__(self, stream: BinaryIO):
        self.stream = stream
        self.reading_metadata = True

    def read(self, size: int | None = -1) -> bytes:
        if size is None:
            size = -1
        if not self.reading_metadata:
            return self.stream.read(size)
        if size > MAX_ZIP_METADATA_BYTES:
            raise InvalidChapter("CBZ exceeds the ZIP metadata limit")
        data = self.stream.read(MAX_ZIP_METADATA_BYTES + 1 if size < 0 else size)
        if len(data) > MAX_ZIP_METADATA_BYTES:
            raise InvalidChapter("CBZ exceeds the ZIP metadata limit")
        return data

    def tell(self) -> int:
        return self.stream.tell()

    def seek(self, offset: int, whence: int = 0) -> int:
        return self.stream.seek(offset, whence)

    def seekable(self) -> bool:
        return True


def _cbz(title: _Directory, entry: Entry) -> tuple[str, str]:
    with title.file(entry.name) as (stream, size):
        if not 0 < size <= MAX_ARCHIVE_BYTES:
            raise InvalidChapter("CBZ is empty or exceeds the archive size limit")
        source = _ZipSource(stream)
        # ZipFile accepts seekable file-like objects, including this capped reader.
        with zipfile.ZipFile(source) as archive:
            source.reading_metadata = False
            members = archive.infolist()
            if len(members) > MAX_PAGES or max(
                sum(member.file_size for member in members),
                sum(member.compress_size for member in members),
            ) > MAX_CHAPTER_BYTES:
                raise InvalidChapter("CBZ exceeds the member count or total size limit")
            names = set()
            unsupported = set()
            remaining_pixels = MAX_CHAPTER_PIXELS
            for member in members:
                name = member.orig_filename
                mode = stat.S_IFMT(member.external_attr >> 16)
                if (not re.fullmatch(r"[0-9]{3,}\.[a-zA-Z]+", name)
                        or Path(name).suffix.lower() not in IMAGE_SUFFIXES
                        or mode not in (0, stat.S_IFREG) or name in names):
                    raise InvalidChapter("CBZ contains an unexpected or duplicate member")
                names.add(name)
                if (not 0 < member.file_size <= MAX_IMAGE_BYTES
                        or not 0 < member.compress_size <= MAX_IMAGE_BYTES):
                    raise InvalidChapter("CBZ image is empty or exceeds the size limit")
                if member.flag_bits & 1 or member.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                    raise InvalidChapter("CBZ uses encryption or unsupported ZIP compression")
                if member.compress_type == zipfile.ZIP_STORED and member.compress_size != member.file_size:
                    raise InvalidChapter("stored CBZ member has inconsistent sizes")
                with archive.open(member) as page:
                    # Consume the full bounded member so ZipExtFile checks its CRC.
                    data = page.read(member.file_size + 1)
                if len(data) != member.file_size:
                    raise InvalidChapter("CBZ image size does not match ZIP metadata")
                with io.BytesIO(data) as image:
                    checked = _check_image(image, remaining_pixels)
                if isinstance(checked, str):
                    unsupported.add(checked)
                else:
                    remaining_pixels -= checked
            return _check_pages(list(names), entry.pages, unsupported)


def _verify_entry(title: _Directory, entry: Entry) -> Result:
    try:
        if entry.pages > MAX_PAGES:
            raise InvalidChapter("manifest image count exceeds the verification limit")
        if entry.format == "folder":
            with title.child(entry.name) as chapter:
                status, detail = _folder(chapter, entry.pages)
        elif entry.format == "cbz":
            status, detail = _cbz(title, entry)
        else:
            _check_type(title.stat(entry.name))
            kind = "PDF" if entry.format == "pdf" else "This format"
            status, detail = "unsupported", f"{kind} contents are not checked; inspect the file separately"
    except FileNotFoundError:
        status, detail = "incomplete", "chapter or page file is missing"
    except UnsafeFile:
        status, detail = "corrupt", "unsafe link or unexpected file type; check the chapter files"
    except InvalidChapter as exc:
        status, detail = "corrupt", str(exc)
    except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError, struct.error):
        status, detail = "corrupt", "invalid or unreadable CBZ archive or image data"
    except (OSError, ValueError, SyntaxError, OverflowError, IndexError, KeyError, Image.DecompressionBombError):
        status, detail = "corrupt", "cannot read or decode chapter files"
    return Result(entry.no, status, detail)


def verify_title(out: Path, title_id: int) -> list[Result]:
    """Verify chapters listed in one manifest without changing the collection."""
    try:
        root = out.resolve(strict=True)
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW) if HAS_DIR_FD else None
        try:
            with _Directory(root, fd).child(str(title_id)) as title:
                return [_verify_entry(title, entry) for entry in _manifest(title, title_id)]
        finally:
            if fd is not None:
                os.close(fd)
    except FileNotFoundError:
        raise ManifestError("manifest.json not found; check --out or download the title first.") from None
    except (OSError, UnsafeFile):
        raise ManifestError("cannot safely read manifest.json or the title directory.") from None
