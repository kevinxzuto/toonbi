"""Plan and apply targeted repairs to downloader folder pages."""
from __future__ import annotations

import io
import os
import re
import struct
import uuid
import zlib
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from PIL import Image

from . import verify
from .api import EpisodeUnavailable, LoginRequired, NaverComic, NaverError, PaidEpisode
from .download import IMAGE_SUFFIXES, expected_paths

MAX_VIEWER_BYTES = 4 * 1024 * 1024
HAS_SAFE_WRITES = (verify.HAS_DIR_FD and hasattr(os, "O_DIRECTORY")
                   and {os.rename, os.unlink, os.link} <= os.supports_dir_fd
                   and os.link in os.supports_follow_symlinks)
DECODE_ERRORS = (OSError, ValueError, SyntaxError, OverflowError, IndexError, KeyError,
                 EOFError, NotImplementedError, struct.error, zlib.error)
APPLY_ERRORS = DECODE_ERRORS + (verify.UnsafeFile, verify.InvalidChapter, Image.DecompressionBombError)


class RepairError(Exception):
    """A copy-safe reason why repair must stop."""


def _signature(info: os.stat_result) -> tuple[int, ...]:
    return (info.st_dev, info.st_ino, info.st_mode, info.st_nlink, info.st_size,
            info.st_mtime_ns, info.st_ctime_ns)


def _file_signature(directory: verify._Directory, name: str) -> tuple[int, ...]:
    info = directory.stat(name)
    verify._check_type(info)
    if info.st_nlink != 1:
        raise verify.UnsafeFile
    return _signature(info)


@contextmanager
def _open_title(out: Path, title_id: int):
    # Unlike offline verification, no component of the write path may be a link.
    path = out.absolute()
    if ".." in path.parts:
        raise RepairError("use an output path without '..' components")
    anchor = Path(path.anchor)
    with ExitStack() as stack:
        fd = None
        if verify.HAS_DIR_FD:
            fd = os.open(anchor, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            stack.callback(os.close, fd)
        directory = verify._Directory(anchor, fd)
        for part in (*path.parts[1:], str(title_id)):
            directory = stack.enter_context(directory.child(part))
        yield directory


@dataclass(frozen=True)
class Target:
    number: int
    name: str | None


@dataclass(frozen=True)
class Chapter:
    entry: verify.Entry
    identity: tuple[int, int]
    files: dict[str, tuple[int, ...]]
    targets: list[Target]
    healthy_bytes: int
    healthy_pixels: int


def _identity(directory: verify._Directory) -> tuple[int, int]:
    return directory.info.st_dev, directory.info.st_ino


def _check_title(title: verify._Directory, manifest: tuple[int, ...]) -> None:
    title._check_path()
    if _file_signature(title, "manifest.json") != manifest:
        raise RepairError("manifest changed since the scan")


def _inventory(directory: verify._Directory, pages: int) -> dict[str, tuple[int, ...]]:
    files = {}
    numbers = set()
    for name in directory.names():
        match = re.fullmatch(r"([0-9]{3,4})(\.[a-z]+)", name)
        if not match or match[2] not in IMAGE_SUFFIXES:
            raise RepairError("folder has extra, unsupported, or noncanonical entries")
        number = int(match[1])
        if not 1 <= number <= pages or match[1] != f"{number:03d}" or number in numbers:
            raise RepairError("folder has extra, duplicate, or noncanonical pages")
        numbers.add(number)
        files[name] = _file_signature(directory, name)
    return files


def _image_pixels(data: bytes, remaining_pixels: int) -> int:
    pixels = verify._check_image(io.BytesIO(data), remaining_pixels)
    if isinstance(pixels, str):
        raise RepairError("chapter contains unsupported image data")
    return pixels


def _looks_unsupported(data: bytes) -> bool:
    # Recognize other Pillow formats by signature only; never decode them.
    Image.init()
    for fmt, (_, accept) in Image.OPEN.items():
        if accept is not None and fmt not in verify.IMAGE_FORMATS:
            try:
                if accept(data[:16]):
                    return True
            except (IndexError, TypeError, ValueError, struct.error):
                continue
    return False


def _scan(title: verify._Directory, entry: verify.Entry) -> Chapter:
    if not 1 <= entry.pages <= verify.MAX_PAGES:
        raise RepairError("manifest page count is outside verification limits")
    with title.child(entry.name) as directory:
        files = _inventory(directory, entry.pages)
        names = {int(name.split(".", 1)[0]): name for name in files}
        targets = []
        healthy_bytes = healthy_pixels = scanned_bytes = 0
        for number in range(1, entry.pages + 1):
            name = names.get(number)
            if name is None:
                targets.append(Target(number, None))
                continue
            with directory.file(name) as (stream, size):
                if (size > verify.MAX_IMAGE_BYTES or scanned_bytes + size > verify.MAX_CHAPTER_BYTES):
                    raise RepairError("folder exceeds verification size limits")
                data = stream.read(size + 1)
            if len(data) != size or _file_signature(directory, name) != files[name]:
                raise RepairError("page changed during the scan")
            scanned_bytes += size
            try:
                pixels = _image_pixels(data, verify.MAX_CHAPTER_PIXELS - healthy_pixels)
            except Image.DecompressionBombError:
                raise RepairError("folder exceeds verification pixel limits") from None
            except DECODE_ERRORS:
                if _looks_unsupported(data):
                    raise RepairError("chapter contains unsupported image data") from None
                targets.append(Target(number, name))
            else:
                healthy_bytes += size
                healthy_pixels += pixels
        directory._check_path()
        if _inventory(directory, entry.pages) != files:
            raise RepairError("folder changed during the scan")
        return Chapter(entry, _identity(directory), files, targets, healthy_bytes, healthy_pixels)


@dataclass(frozen=True)
class Staged:
    name: str
    signature: tuple[int, ...]


def _stage(fd: int, data: bytes, staged: dict[str, Staged], destination: str) -> None:
    temp = f".wt-repair-{uuid.uuid4().hex}.part"
    file_fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
    try:
        with os.fdopen(file_fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            staged[destination] = Staged(temp, _signature(os.fstat(stream.fileno())))
    except BaseException:
        os.unlink(temp, dir_fd=fd)
        raise


def _remove_stage(fd: int, temp: Staged) -> None:
    try:
        info = os.stat(temp.name, dir_fd=fd, follow_symlinks=False)
        if (info.st_dev, info.st_ino) == temp.signature[:2]:
            os.unlink(temp.name, dir_fd=fd)
    except FileNotFoundError:
        pass


def _unchanged(directory: verify._Directory, plan: Chapter, staged: dict[str, Staged]) -> None:
    directory._check_path()
    if _identity(directory) != plan.identity:
        raise RepairError("chapter directory changed since the scan")
    temps = {temp.name: temp.signature for temp in staged.values()}
    files = {}
    for name in directory.names():
        if name not in plan.files and name not in temps:
            raise RepairError("folder changed since the scan")
        files[name] = _file_signature(directory, name)
    if files != {**plan.files, **temps}:
        raise RepairError("folder changed since the scan")


def _apply(title: verify._Directory, manifest: tuple[int, ...], plan: Chapter,
           api: NaverComic, title_id: int) -> None:
    _check_title(title, manifest)
    with title.child(plan.entry.name) as directory:
        fd = directory.fd
        if fd is None:
            raise RepairError("safe directory-relative writes are unavailable")
        staged: dict[str, Staged] = {}
        _unchanged(directory, plan, staged)
        urls = api.episode_images(title_id, plan.entry.no, max_bytes=MAX_VIEWER_BYTES)
        if len(urls) != plan.entry.pages:
            raise RepairError("upstream page count differs from the manifest")
        names = [path.name for path in expected_paths(urls, Path())]
        if not plan.files.keys() <= set(names):
            raise RepairError("upstream page names or order differ from the folder")
        _check_title(title, manifest)
        _unchanged(directory, plan, staged)
        remaining_bytes = verify.MAX_CHAPTER_BYTES - plan.healthy_bytes
        remaining_pixels = verify.MAX_CHAPTER_PIXELS - plan.healthy_pixels
        try:
            for target in plan.targets:
                limit = min(verify.MAX_IMAGE_BYTES, remaining_bytes)
                data = api.fetch_image(urls[target.number - 1], max_bytes=limit)
                if not 0 < len(data) <= limit:
                    raise RepairError("replacement image is empty or exceeds verification limits")
                remaining_pixels -= _image_pixels(data, remaining_pixels)
                remaining_bytes -= len(data)
                _check_title(title, manifest)
                directory._check_path()
                _stage(fd, data, staged, names[target.number - 1])

            # Validate all replacements before publishing any. The full snapshot
            # catches new extras and changes to healthy pages as well as targets.
            _check_title(title, manifest)
            _unchanged(directory, plan, staged)
            for name, temp in list(staged.items()):
                _check_title(title, manifest)
                directory._check_path()
                if _file_signature(directory, temp.name) != temp.signature:
                    raise RepairError("temporary page changed before publishing")
                if name in plan.files:
                    if _file_signature(directory, name) != plan.files[name]:
                        raise RepairError("page changed since the scan")
                    os.replace(temp.name, name, src_dir_fd=fd, dst_dir_fd=fd)
                else:
                    # Publish a missing page atomically without clobbering a new file.
                    os.link(temp.name, name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
                    os.unlink(temp.name, dir_fd=fd)
                del staged[name]
        finally:
            with ExitStack() as cleanup:
                for temp in staged.values():
                    cleanup.callback(_remove_stage, fd, temp)


def _network_reason(exc: NaverError) -> str:
    if exc.diagnostic is not None:
        return str(exc.diagnostic)
    if isinstance(exc, (PaidEpisode, LoginRequired)):
        return "episode is not freely accessible"
    if isinstance(exc, EpisodeUnavailable):
        return "episode viewer has no unambiguous image list"
    return "could not safely fetch the chapter"


def _results(title: verify._Directory, entries: list[verify.Entry]) -> list[verify.Result]:
    results = []
    for entry in entries:
        result = verify._verify_entry(title, entry)
        # Normal verification ignores non-image files. Repair accepts only the
        # downloader's exact layout, even for chapters with no missing pages.
        if result.status == "OK" and entry.format == "folder":
            try:
                with title.child(entry.name) as directory:
                    _inventory(directory, entry.pages)
            except RepairError as exc:
                result = verify.Result(entry.no, "corrupt", str(exc))
            except (OSError, verify.UnsafeFile):
                result = verify.Result(entry.no, "corrupt", "unsafe or changed folder entries")
        results.append(result)
    return results


def repair_title(out: Path, title_id: int, *, dry_run: bool,
                 approve: Callable[[], bool]) -> tuple[list[verify.Result], bool]:
    """Print an offline plan and verify again after approved repairs."""
    results = []
    plans = []
    try:
        with _open_title(out, title_id) as title:
            try:
                manifest = _file_signature(title, "manifest.json")
            except FileNotFoundError:
                raise verify.ManifestError("manifest.json not found; check --out or download the title first.") from None
            entries = verify._manifest(title, title_id)
            results = _results(title, entries)
            for entry, result in zip(entries, results):
                if result.status == "OK":
                    continue
                if entry.format != "folder":
                    print(f"#{entry.no} not repairable: only folder pages can be repaired.")
                    continue
                try:
                    plan = _scan(title, entry)
                except RepairError as exc:
                    print(f"#{entry.no} not repairable: {exc}.")
                except (OSError, verify.UnsafeFile, verify.InvalidChapter):
                    print(f"#{entry.no} not repairable: unsafe, missing, unreadable, or exceeds verification limits.")
                else:
                    if plan.targets:
                        plans.append(plan)
            _check_title(title, manifest)
            if not plans:
                if any(result.status != "OK" for result in results):
                    print("No eligible folder pages to repair.")
                return results, False
            print("Repair plan (subject to upstream and local safety checks):")
            for plan in plans:
                for target in plan.targets:
                    page = target.name or f"{target.number:03d}"
                    problem = "corrupt" if target.name else "missing"
                    print(f"  #{plan.entry.no} page {page} ({problem})")
            if dry_run:
                print("Dry run: no network requests or files written.")
                return results, False
            if not HAS_SAFE_WRITES:
                print("Repair unavailable: this platform lacks safe directory-relative writes.")
                return results, False
            print("Only these pages will be requested from Naver.", flush=True)
            if not approve():
                print("Repair not approved; no changes made.")
                return results, False

            _check_title(title, manifest)
            api = NaverComic(cache=False)
            failed = False
            for plan in plans:
                try:
                    _apply(title, manifest, plan, api, title_id)
                except NaverError as exc:
                    reason = _network_reason(exc)
                except RepairError as exc:
                    reason = str(exc)
                except APPLY_ERRORS:
                    reason = "unsafe or changed local files, or invalid replacement image"
                else:
                    print(f"#{plan.entry.no} repaired {len(plan.targets)} page(s).")
                    continue
                print(f"#{plan.entry.no} repair stopped: {reason}.")
                failed = True
            _check_title(title, manifest)
            results = _results(title, entries)
            _check_title(title, manifest)
            return results, failed
    except RepairError as exc:
        print(f"Repair stopped: {exc}.")
    except (OSError, verify.UnsafeFile):
        print("Repair stopped: cannot safely access the output path or manifest.")
    return results, True
