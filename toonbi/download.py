"""Chapter downloader: resume, concurrency, CBZ/PDF packing, manifest."""
from __future__ import annotations

import json
import os
import tempfile
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Dict, List, Sequence
from urllib.parse import urlparse

from .api import EpisodeUnavailable, LoginRequired, NaverComic, PaidEpisode
from .diagnostics import Diagnostic, hostname
from .models import Episode, Webtoon

IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"}


def _suffix(url: str) -> str:
    suffix = Path(urlparse(url).path).suffix.lower()
    return suffix if suffix in IMAGE_SUFFIXES else ".jpg"


def expected_paths(urls: Sequence[str], dest: Path) -> List[Path]:
    return [dest / f"{index:03d}{_suffix(url)}" for index, url in enumerate(urls, 1)]


def episode_path(out: Path, title_id: int, no: int, fmt: str) -> Path:
    base = out / str(title_id)
    if fmt == "folder":
        return base / f"{no:04d}"
    return base / f"{no:04d}.{fmt}"


def _write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".part")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def download_images(
    api: NaverComic,
    urls: Sequence[str],
    dest: Path,
    *,
    workers: int = 8,
    overwrite: bool = False,
    progress=None,
    task=None,
) -> List[Path]:
    dest.mkdir(parents=True, exist_ok=True)
    lock = threading.Lock()

    def one(index_url):
        index, url = index_url
        path = dest / f"{index:03d}{_suffix(url)}"
        if path.exists() and path.stat().st_size > 0 and not overwrite:
            if progress and task is not None:
                with lock:
                    progress.advance(task)
            return path
        data = api.fetch_image(url)
        if not data or data[:1] in (b"<", b"{"):
            raise EpisodeUnavailable(diagnostic=Diagnostic("image CDN", hostname(url), "invalid-image"))
        _write_atomic(path, data)
        if progress and task is not None:
            with lock:
                progress.advance(task)
        return path

    indexed = list(enumerate(urls, 1))
    if not indexed:
        return []
    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(indexed)))) as pool:
        futures = [pool.submit(one, item) for item in indexed]
        results = []
        for fut in as_completed(futures):
            results.append(fut.result())
    return sorted(results)


def pack_cbz(files: Sequence[Path], target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".cbz.part")
    with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_STORED) as zf:
        for path in files:
            zf.write(path, arcname=path.name)
    os.replace(tmp, target)


def pack_pdf(files: Sequence[Path], target: Path) -> None:
    from PIL import Image

    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".pdf.part")
    images = []
    try:
        for path in files:
            images.append(Image.open(path).convert("RGB"))
        if not images:
            raise EpisodeUnavailable("no images to pack")
        images[0].save(tmp, format="PDF", save_all=True, append_images=images[1:], resolution=100.0)
        os.replace(tmp, target)
    finally:
        for img in images:
            try:
                img.close()
            except Exception:
                pass


def update_manifest(
    out: Path,
    webtoon: Webtoon,
    episode: Episode,
    fmt: str,
    files: Sequence[Path],
    target: Path,
) -> None:
    manifest_path = out / str(webtoon.title_id) / "manifest.json"
    try:
        manifest = json.loads(manifest_path.read_text("utf-8"))
    except (OSError, ValueError):
        manifest = {"titleId": webtoon.title_id, "title": webtoon.title, "episodes": {}}
    manifest["title"] = webtoon.title
    manifest["author"] = webtoon.author
    manifest["url"] = webtoon.url
    manifest.setdefault("episodes", {})[str(episode.no)] = {
        "no": episode.no,
        "subtitle": episode.subtitle,
        "date": episode.date,
        "rating": episode.rating,
        "format": fmt,
        "path": str(target.relative_to(out)),
        "images": len(files),
        "size": sum(f.stat().st_size for f in files) if fmt == "folder" else (target.stat().st_size if target.exists() else 0),
    }
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = manifest_path.with_suffix(".json.part")
    tmp.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), "utf-8")
    os.replace(tmp, manifest_path)


def download_episode(
    api: NaverComic,
    webtoon: Webtoon,
    episode: Episode,
    *,
    out: Path,
    fmt: str = "folder",
    workers: int = 8,
    overwrite: bool = False,
    progress=None,
    task=None,
) -> Dict[str, object]:
    """Download one episode. Returns a result dict."""
    result: Dict[str, object] = {
        "no": episode.no,
        "subtitle": episode.subtitle,
        "status": "skipped",
        "images": 0,
        "reason": "",
    }

    if episode.charge:
        result["reason"] = "paid episode"
        return result

    target = episode_path(out, webtoon.title_id, episode.no, fmt)
    if fmt != "folder" and target.exists() and not overwrite:
        result.update(status="exists", reason="already downloaded")
        return result

    try:
        urls = api.episode_images(webtoon.title_id, episode.no)
    except PaidEpisode as exc:
        result["reason"] = str(exc)
        return result
    except LoginRequired as exc:
        result["reason"] = str(exc)
        if exc.diagnostic is not None:
            result["network_diagnostic"] = str(exc.diagnostic)
        return result
    except EpisodeUnavailable as exc:
        result["reason"] = str(exc)
        return result

    if progress and task is not None:
        progress.reset(task, total=len(urls))

    if fmt == "folder":
        expected = expected_paths(urls, target)
        complete = bool(expected) and all(p.exists() and p.stat().st_size > 0 for p in expected)
        if complete and not overwrite:
            update_manifest(out, webtoon, episode, fmt, expected, target)
            result.update(status="exists", images=len(expected), reason="already downloaded")
            return result
        files = download_images(
            api, urls, target, workers=workers, overwrite=overwrite, progress=progress, task=task
        )
        update_manifest(out, webtoon, episode, fmt, files, target)
        result.update(status="downloaded", images=len(files))
        return result

    with tempfile.TemporaryDirectory(prefix="wt-") as tmp:
        tmpdir = Path(tmp)
        files = download_images(
            api, urls, tmpdir, workers=workers, overwrite=True, progress=progress, task=task
        )
        if fmt == "cbz":
            pack_cbz(files, target)
        elif fmt == "pdf":
            pack_pdf(files, target)
        else:
            raise ValueError(f"unknown format: {fmt}")
        update_manifest(out, webtoon, episode, fmt, files, target)

    result.update(status="downloaded", images=len(urls))
    return result
