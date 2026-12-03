"""Naver Webtoon API client with retries, caching, and polite rate limiting."""
from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, cast

from .diagnostics import Diagnostic, TRANSPORT_ERRORS, classify, hostname
from .models import DAY_ALIASES, DAYS, GENRES, Episode, Webtoon

BASE = "https://comic.naver.com"
COMIC_CDN = "image-comic.pstatic.net"
NON_COMIC_IMAGES = ("agerate", "blank.gif", "/static/", "ad_", "ad-")
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)


class NaverError(Exception):
    """Generic Naver API error."""

    def __init__(self, message: str = "", *, diagnostic: Optional[Diagnostic] = None):
        super().__init__(message or (str(diagnostic) if diagnostic is not None else ""))
        self.diagnostic = diagnostic


class NotFound(NaverError):
    """Requested resource does not exist."""


class LoginRequired(NaverError):
    """Resource needs a logged-in cookie (usually adult titles)."""


class PaidEpisode(NaverError):
    """Episode is paid / locked and has no free images."""


class EpisodeUnavailable(NaverError):
    """Episode page has no comic images for an unknown reason."""


def cache_dir() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    return Path(base) / "toonbi"


def config_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return Path(base) / "toonbi"


def config_path() -> Path:
    return config_dir() / "config.json"


class Cache:
    """Tiny disk cache: <sha>.bin holds the body, <sha>.json holds metadata."""

    def __init__(self, directory: Optional[Path] = None, enabled: bool = True):
        self.dir = Path(directory) if directory else cache_dir()
        self.enabled = enabled

    def _paths(self, key: str) -> Tuple[Path, Path]:
        return self.dir / f"{key}.bin", self.dir / f"{key}.json"

    def get(self, key: str, ttl: float) -> Optional[bytes]:
        if not self.enabled:
            return None
        body, meta = self._paths(key)
        try:
            if not body.exists() or not meta.exists():
                return None
            info = json.loads(meta.read_text("utf-8"))
            if time.time() - float(info.get("ts", 0)) > ttl:
                return None
            return body.read_bytes()
        except (OSError, ValueError):
            return None

    def set(self, key: str, data: bytes) -> None:
        if not self.enabled:
            return
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            body, meta = self._paths(key)
            tmp = body.with_suffix(".tmp")
            tmp.write_bytes(data)
            os.replace(tmp, body)
            meta.write_text(json.dumps({"ts": time.time(), "size": len(data)}), "utf-8")
        except OSError:
            pass

    def clear(self) -> int:
        removed = 0
        if not self.dir.exists():
            return 0
        for p in self.dir.glob("*"):
            if p.is_file():
                try:
                    p.unlink()
                    removed += 1
                except OSError:
                    pass
        return removed


def extract_images(html: str) -> List[str]:
    """Pull episode image URLs out of a comic detail page."""
    patterns = [
        r'<img[^>]+src="([^"]+)"[^>]*alt="comic content"',
        r'<img[^>]+data-src="([^"]+)"[^>]*alt="comic content"',
        r'<img[^>]+alt="comic content"[^>]+src="([^"]+)"',
        r'<img[^>]+alt="comic content"[^>]+data-src="([^"]+)"',
    ]
    found: List[str] = []
    for pat in patterns:
        for url in re.findall(pat, html):
            found.append(url.replace("&amp;", "&"))
        if found:
            break
    out = []
    for url in found:
        if any(s in url for s in NON_COMIC_IMAGES):
            continue
        if url not in out:
            out.append(url)
    return out


class _RepairImages(HTMLParser):
    """Preserve viewer order and reject ambiguous sources instead of deduplicating."""

    def __init__(self):
        super().__init__()
        self.urls: List[str] = []
        self.ids: List[int] = []
        self.paths: set[str] = set()

    def handle_starttag(self, tag, attrs):
        if tag != "img" or ("alt", "comic content") not in attrs:
            return
        found = [value for key, value in attrs if key in ("src", "data-src") and value]
        sources = {value for value in found if not any(part in value for part in NON_COMIC_IMAGES)}
        if len(sources) != 1:
            raise ValueError
        url = sources.pop()
        if any(not 32 < ord(char) < 127 or char == "\\" for char in url):
            raise ValueError
        parsed = urllib.parse.urlsplit(url)
        # The public viewer's known CDN only. Reject query-only duplicate variants.
        path = urllib.parse.unquote(parsed.path)
        if (parsed.scheme != "https" or parsed.netloc.lower() != COMIC_CDN
                or not path.startswith("/") or parsed.fragment or path in self.paths
                or any(part in ("", ".", "..") for part in path.split("/")[1:])
                or Path(path).suffix.lower() in (".avif", ".tiff", ".tif")):
            raise ValueError
        self.paths.add(path)
        self.urls.append(url)
        ids = [value for key, value in attrs if key == "id"]
        if len(ids) != 1 or not ids[0] or not re.fullmatch(r"content_image_[0-9]{1,6}", ids[0]):
            raise ValueError
        self.ids.append(int(ids[0].rsplit("_", 1)[1]))


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _bounded_body(resp, limit: int) -> bytes:
    lengths = resp.headers.get_all("Content-Length", [])
    expected = None
    if lengths:
        if len(lengths) != 1 or resp.headers.get_all("Transfer-Encoding"):
            raise ValueError
        length = lengths[0].strip(" \t")
        if not re.fullmatch(r"[0-9]+", length):
            raise ValueError
        expected = int(length)
        if expected > limit:
            raise ValueError

    # A bounded HTTPResponse.read() can return early at EOF without raising.
    # Content-Length describes the wire body before any content decoding.
    raw = resp.read(limit + 1)
    if len(raw) > limit or (expected is not None and len(raw) != expected):
        raise ValueError
    encoding = (resp.headers.get("Content-Encoding") or "identity").lower()
    if encoding == "gzip":
        with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream:
            raw = stream.read(limit + 1)
    elif encoding != "identity":
        raise ValueError
    if len(raw) > limit:
        raise ValueError
    return raw


def _cache_key(url: str, auth: bool) -> str:
    return hashlib.sha256((url + ("|auth" if auth else "")).encode("utf-8")).hexdigest()


class NaverComic:
    def __init__(
        self,
        cookie: Optional[str] = None,
        *,
        cache: bool = True,
        cache_ttl: int = 600,
        timeout: int = 30,
        retries: int = 3,
        delay: float = 0.25,
        verbose: bool = False,
    ):
        self.cookie = cookie or ""
        self.cache = Cache(enabled=cache)
        self.cache_ttl = cache_ttl
        self.timeout = timeout
        self.retries = retries
        self.delay = delay
        self.verbose = verbose

    # ------------------------------------------------------------------ HTTP

    def _headers(self, referer: Optional[str] = None) -> Dict[str, str]:
        headers = {
            "User-Agent": USER_AGENT,
            "Accept": "*/*",
            "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.8",
            "Accept-Encoding": "gzip",
            "Referer": referer or BASE + "/",
        }
        if self.cookie:
            headers["Cookie"] = self.cookie
        return headers

    def _log(self, msg: str) -> None:
        if self.verbose:
            import sys

            print(f"[api] {msg}", file=sys.stderr)

    def _request(
        self,
        url: str,
        *,
        referer: Optional[str] = None,
        ttl: Optional[float] = None,
        cache: bool = True,
        retries: Optional[int] = None,
        with_url: bool = False,
        stage: str = "metadata API",
        max_bytes: Optional[int] = None,
    ):
        """Fetch a URL. Returns bytes, or (bytes, final_url) when with_url=True."""
        ttl = self.cache_ttl if ttl is None else ttl
        key = _cache_key(url, bool(self.cookie))
        if max_bytes is not None:
            cache = False
        if cache:
            hit = self.cache.get(key, ttl)
            if hit is not None:
                self._log(f"cache hit {url}")
                return (hit, url) if with_url else hit

        attempts = self.retries if retries is None else retries
        host = hostname(url)
        diagnostic = Diagnostic(stage, host, "connection")
        open_url = (urllib.request.urlopen if max_bytes is None
                    else urllib.request.build_opener(_NoRedirect()).open)
        for attempt in range(attempts):
            try:
                req = urllib.request.Request(url, headers=self._headers(referer))
                with open_url(req, timeout=self.timeout) as resp:
                    final_url = resp.geturl()
                    if max_bytes is None:
                        data = resp.read()
                        if (resp.headers.get("Content-Encoding") or "").lower() == "gzip":
                            data = gzip.decompress(data)
                    else:
                        try:
                            if final_url != url or getattr(resp, "status", 200) != 200:
                                raise ValueError
                            data = _bounded_body(resp, max_bytes)
                        except (ValueError, EOFError, zlib.error, gzip.BadGzipFile):
                            raise NaverError(diagnostic=Diagnostic(stage, host, "invalid-response")) from None
                self._log(f"GET {url} ({len(data)} bytes)")
                if cache:
                    self.cache.set(key, data)
                if self.delay:
                    time.sleep(self.delay)
                return (data, final_url) if with_url else data
            except urllib.error.HTTPError as exc:
                if exc.fp is not None:
                    exc.close()
                diagnostic = classify(stage, host, exc)
                if exc.code == 404:
                    raise NotFound(diagnostic=diagnostic) from None
                if exc.code in (401, 403):
                    raise LoginRequired(diagnostic=diagnostic) from None
                if exc.code not in (408, 429) and exc.code < 500:
                    raise NaverError(diagnostic=diagnostic) from None
            except TRANSPORT_ERRORS as exc:
                diagnostic = classify(stage, host, exc)
            if attempt < attempts - 1:
                time.sleep(0.8 * (2**attempt))
        raise NaverError(diagnostic=diagnostic)

    def _json(self, path: str, **kwargs: Any) -> Dict[str, Any]:
        url = path if path.startswith("http") else BASE + path
        raw = self._request(url, **kwargs)
        try:
            return json.loads(raw.decode("utf-8", "replace"))
        except (ValueError, RecursionError):
            raise NaverError(diagnostic=Diagnostic("metadata API", hostname(url), "invalid-metadata")) from None

    # -------------------------------------------------------------- discovery

    def search(self, query: str, limit: int = 20, kind: str = "webtoon") -> List[Webtoon]:
        q = urllib.parse.quote(query)
        if kind == "all":
            data = self._json(f"/api/search/all?keyword={q}")
            order = [
                "searchWebtoonResult",
                "searchBestChallengeResult",
                "searchChallengeResult",
                "searchNbooksComicResult",
                "searchNbooksNovelResult",
            ]
            sections = order + [k for k in data if k not in order]
            items: List[Webtoon] = []
            seen = set()
            for section in sections:
                payload = data.get(section)
                if not isinstance(payload, dict):
                    continue
                for row in payload.get("searchViewList") or []:
                    w = Webtoon.from_search(row, section=section)
                    key = (w.title_id, w.level)
                    if w.title_id and key not in seen:
                        seen.add(key)
                        items.append(w)
            return items[:limit]

        items = []
        page = 1
        while len(items) < limit and page <= 20:
            data = self._json(f"/api/search/webtoon?keyword={q}&page={page}")
            rows = data.get("searchList") or []
            if not rows:
                break
            items.extend(Webtoon.from_search(row) for row in rows)
            total_pages = int((data.get("pageInfo") or {}).get("totalPages") or 1)
            if page >= total_pages:
                break
            page += 1
        return items[:limit]

    def daily(self, day: str) -> List[Webtoon]:
        key = day.strip().lower()
        key = DAY_ALIASES.get(key, key)
        if key not in DAYS:
            raise ValueError(f"unknown day: {day} (use mon..sun)")
        data = self._json(f"/api/webtoon/titlelist/weekday?week={key}")
        return [Webtoon.from_list(row) for row in data.get("titleList") or []]

    def by_genre(self, genre: str, page: int = 1) -> Tuple[List[Webtoon], Dict[str, Any]]:
        key = genre.lower()
        code = GENRES.get(key, genre.upper())
        if code not in GENRES.values():
            raise ValueError(
                f"unknown genre: {genre} (try: {', '.join(sorted(set(GENRES.values())))})"
            )
        data = self._json(f"/api/webtoon/titlelist/genre?genre={code}&page={page}")
        items = [Webtoon.from_list(row) for row in data.get("titleList") or []]
        return items, data.get("pageInfo") or {}

    def finished(self, page: int = 1) -> Tuple[List[Webtoon], Dict[str, Any]]:
        data = self._json(f"/api/webtoon/titlelist/finished?page={page}")
        items = [Webtoon.from_list(row) for row in data.get("titleList") or []]
        return items, data.get("pageInfo") or {}

    # ----------------------------------------------------------------- detail

    def info(self, title_id: int) -> Webtoon:
        data = self._json(f"/api/article/list/info?titleId={title_id}")
        return Webtoon.from_info(data)

    def episodes(self, title_id: int) -> List[Episode]:
        out: List[Episode] = []
        page = 1
        while True:
            data = self._json(f"/api/article/list?titleId={title_id}&page={page}")
            out.extend(Episode.from_api(row) for row in data.get("articleList") or [])
            total_pages = int((data.get("pageInfo") or {}).get("totalPages") or 1)
            if page >= total_pages:
                break
            page += 1
        return sorted(out, key=lambda e: e.no)

    def overview(self, title_id: int) -> Dict[str, Any]:
        """Total chapter count plus an average of the latest page's ratings."""
        data = self._json(f"/api/article/list?titleId={title_id}&page=1")
        ratings = [
            float(row["starScore"])
            for row in data.get("articleList") or []
            if row.get("starScore")
        ]
        return {
            "total": int(data.get("totalCount") or 0),
            "recent_rating": round(sum(ratings) / len(ratings), 2) if ratings else None,
            "recent_count": len(ratings),
        }

    def episode_images(self, title_id: int, no: int, *, max_bytes: Optional[int] = None) -> List[str]:
        url = f"{BASE}/webtoon/detail?titleId={title_id}&no={no}"
        raw, final_url = self._request(
            url,
            referer=f"{BASE}/webtoon/list?titleId={title_id}",
            ttl=1800,
            cache=False,
            with_url=True,
            stage="episode page",
            max_bytes=max_bytes,
        )
        html = raw.decode("utf-8", "replace")
        if max_bytes is None:
            images = extract_images(html)
        else:
            parser = _RepairImages()
            try:
                parser.feed(html)
                parser.close()
                if parser.ids:
                    first = parser.ids[0]
                    if first not in (0, 1) or any(index != first + offset
                                                   for offset, index in enumerate(parser.ids)):
                        raise ValueError
            except (ValueError, AssertionError):
                raise EpisodeUnavailable("ambiguous viewer image list") from None
            images = parser.urls
        if images:
            return images
        if "/webtoon/detail" not in final_url:
            raise PaidEpisode(
                f"episode {no} is paid/locked or needs login (redirected)"
            )
        if re.search(r"(유료|충전|쿠키|대여)", html):
            raise PaidEpisode(f"episode {no} is paid/locked")
        if re.search(r"(성인|19세|본인인증)", html):
            raise LoginRequired(f"episode {no} needs a logged-in adult account")
        raise EpisodeUnavailable(f"episode {no} has no images (login or region issue?)")

    def image(self, url: str, *, ttl: int = 86400) -> bytes:
        return self._request(url, ttl=ttl, cache=True, stage="image CDN")

    def fetch_image(self, url: str, *, max_bytes: Optional[int] = None) -> bytes:
        return cast(bytes, self._request(url, cache=False, retries=3, stage="image CDN", max_bytes=max_bytes))

    # ---------------------------------------------------------------- resolve

    def resolve(self, ref: str) -> int:
        ref = ref.strip()
        m = re.search(r"titleId=(\d+)", ref)
        if m:
            return int(m.group(1))
        if ref.isdigit():
            return int(ref)
        results = self.search(ref, limit=10)
        if not results:
            raise NotFound(f"no webtoon matched {ref!r}")
        needle = ref.casefold()
        for w in results:
            if w.title.casefold() == needle:
                return w.title_id
        return results[0].title_id
