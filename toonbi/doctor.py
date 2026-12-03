"""Bounded, anonymous diagnostics for a known free Naver Webtoon episode."""
from __future__ import annotations

import json
import queue
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import List, Optional, Tuple

from .api import BASE, USER_AGENT, extract_images
from .diagnostics import Diagnostic, TRANSPORT_ERRORS, classify

TITLE_ID = 183559
API_HOST = "comic.naver.com"
CDN_HOST = "image-comic.pstatic.net"
METADATA = f"{BASE}/api/article/list/info?titleId={TITLE_ID}"
DETAIL = f"{BASE}/webtoon/detail?titleId={TITLE_ID}&no=1"
LIST = f"{BASE}/webtoon/list?titleId={TITLE_ID}"
TIMEOUT = 5
TEXT_LIMIT = 1024 * 1024
IMAGE_LIMIT = 32


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def http_error_302(self, req, fp, code, msg, headers):
        # Leave the response to urllib's default HTTPError handler.
        return None

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302


def _allowed(url: str, host: str) -> bool:
    if any(ord(char) <= 32 or ord(char) == 127 for char in url):
        return False
    try:
        parts = urllib.parse.urlsplit(url)
        return parts.scheme == "https" and parts.netloc.lower() in (host, f"{host}:443")
    except ValueError:
        return False


def _is_image(content_type: str, body: bytes) -> bool:
    signatures = {
        "image/jpeg": (b"\xff\xd8\xff",),
        "image/png": (b"\x89PNG\r\n\x1a\n",),
        "image/gif": (b"GIF87a", b"GIF89a"),
    }
    if content_type == "image/webp":
        return body.startswith(b"RIFF") and body[8:12] == b"WEBP"
    return body.startswith(signatures.get(content_type, ()))


def _probe(
    opener: urllib.request.OpenerDirector, stage: str, host: str, url: str, *, image: bool = False,
) -> Tuple[Diagnostic, bytes]:
    """Use a wall-clock deadline even when DNS ignores the socket timeout."""
    if not _allowed(url, host):
        return Diagnostic(stage, host, "unexpected-target"), b""
    referer = BASE + "/" if stage != "episode page" else LIST
    headers = {
        "User-Agent": USER_AGENT,
        "Referer": referer,
        "Accept": "*/*",
        "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.8",
        "Accept-Encoding": "identity",
        "Cache-Control": "no-cache, no-store",
    }
    if image:
        headers["Range"] = f"bytes=0-{IMAGE_LIMIT - 1}"
    result = queue.Queue(maxsize=1)
    deadline = time.monotonic() + TIMEOUT

    def fetch() -> Tuple[Diagnostic, bytes]:
        status: Optional[int] = None
        try:
            request = urllib.request.Request(url, headers=headers)
            with opener.open(request, timeout=TIMEOUT) as response:
                status = response.getcode()
                if status not in ((200, 206) if image else (200,)):
                    category = "rate-limited" if status == 429 else "http"
                    return Diagnostic(stage, host, category, status), b""
                limit = IMAGE_LIMIT if image else TEXT_LIMIT + 1
                data = bytearray()
                while len(data) < limit:
                    if time.monotonic() >= deadline:
                        return Diagnostic(stage, host, "timeout", status), b""
                    chunk = response.read1(min(8192, limit - len(data)))
                    if not chunk:
                        break
                    data.extend(chunk)
                body = bytes(data)
                if image and not (
                    len(body) == IMAGE_LIMIT and _is_image(response.headers.get_content_type(), body)
                ):
                    return Diagnostic(stage, host, "invalid-image", status), b""
                if not image and len(body) > TEXT_LIMIT:
                    return Diagnostic(stage, host, "response-too-large", status), b""
        except urllib.error.HTTPError as exc:
            # On Python 3.9 a bodyless HTTPError has no initialized response to close.
            if exc.fp is not None:
                exc.close()
            return classify(stage, host, exc), b""
        except TRANSPORT_ERRORS as exc:
            diagnostic = classify(stage, host, exc)
            return Diagnostic(stage, host, diagnostic.category, status), b""
        except ValueError:
            return Diagnostic(stage, host, "invalid-response", status), b""
        return Diagnostic(stage, host, "ok", status), body

    def run() -> None:
        try:
            result.put(fetch())
        except Exception as exc:
            result.put(exc)

    threading.Thread(target=run, daemon=True).start()
    try:
        outcome = result.get(timeout=max(0, deadline - time.monotonic()))
    except queue.Empty:
        return Diagnostic(stage, host, "timeout"), b""
    if isinstance(outcome, Exception):
        raise outcome
    return outcome


def run_doctor() -> List[Diagnostic]:
    # Do not use the downloader client: no disk cache, cookie jar, or redirects.
    opener = urllib.request.build_opener(_NoRedirect())
    api, data = _probe(opener, "metadata API", API_HOST, METADATA)
    if api.category == "ok":
        try:
            metadata = json.loads(data)
        except (ValueError, RecursionError):
            metadata = None
        if not isinstance(metadata, dict) or metadata.get("titleId") not in (TITLE_ID, str(TITLE_ID)):
            api = Diagnostic(api.stage, api.host, "invalid-metadata", api.status)

    # The free episode page does not depend on the metadata API.
    page, data = _probe(opener, "episode page", API_HOST, DETAIL)
    images = extract_images(data.decode("utf-8", "replace")) if page.category == "ok" else []
    if not images:
        if page.category == "ok":
            page = Diagnostic(page.stage, page.host, "no-image-url", page.status)
        cdn = Diagnostic("image CDN", CDN_HOST, "blocked by episode page")
    else:
        cdn, _ = _probe(opener, "image CDN", CDN_HOST, images[0], image=True)
    return [api, page, cdn]
