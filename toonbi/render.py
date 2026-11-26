"""Terminal rendering: ANSI posters/thumbnails, tables, and detail cards."""
from __future__ import annotations

import io
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from typing import List, Optional, Sequence

from rich import box
from rich.console import Group
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from .models import Episode, Webtoon

# ---------------------------------------------------------------- image mode


def resolve_image_mode(requested: str = "auto") -> str:
    """Return 'truecolor', '256', or 'none'."""
    if requested == "none":
        return "none"
    if requested in ("truecolor", "256"):
        return requested
    if not sys.stdout.isatty():
        return "none"
    if os.environ.get("COLORTERM", "").lower() in ("truecolor", "24bit"):
        return "truecolor"
    if os.environ.get("TERM_PROGRAM", "") in ("iTerm.app", "WezTerm", "vscode", "ghostty"):
        return "truecolor"
    return "256"


_PALETTE_256: Optional[List[tuple]] = None
_256_CACHE: dict = {}


def _palette_256() -> List[tuple]:
    """The xterm 256-color palette (indices 16..255)."""
    global _PALETTE_256
    if _PALETTE_256 is None:
        levels = (0, 95, 135, 175, 215, 255)
        cube = [(r, g, b) for r in levels for g in levels for b in levels]
        grays = [(8 + 10 * i,) * 3 for i in range(24)]
        _PALETTE_256 = cube + grays
    return _PALETTE_256


def _x256(r: int, g: int, b: int) -> int:
    """Nearest xterm-256 color (16..255), cached on a 6-bit RGB bucket."""
    key = (r >> 2, g >> 2, b >> 2)
    cached = _256_CACHE.get(key)
    if cached is not None:
        return cached
    rr, gg, bb = (key[0] << 2) | 2, (key[1] << 2) | 2, (key[2] << 2) | 2
    best_index = 16
    best_distance = 1 << 30
    for offset, (pr, pg, pb) in enumerate(_palette_256()):
        distance = (rr - pr) ** 2 + (gg - pg) ** 2 + (bb - pb) ** 2
        if distance < best_distance:
            best_distance = distance
            best_index = 16 + offset
    _256_CACHE[key] = best_index
    return best_index


def render_image(
    data: bytes,
    width: int = 8,
    mode: str = "auto",
    max_height: Optional[int] = None,
    sharpen: bool = True,
    style: str = "blocks",
) -> Text:
    """Render an image as ANSI art inside a rich Text.

    ``style`` is ``"blocks"`` (half-block, 1x2 samples per cell) or
    ``"braille"`` (2x4 samples per cell, four times the detail). ``"auto"``
    picks braille for posters (width >= 16) and blocks for tiny thumbnails.

    When ``max_height`` is smaller than the poster's natural height the image
    is cropped at the bottom instead of overflowing the panel.
    """
    if mode == "none" or width <= 0 or not data:
        return Text("")
    try:
        from PIL import Image, ImageFilter
    except ImportError:  # pragma: no cover - dependency is declared
        return Text("(pillow not installed)", style="dim")
    try:
        img = Image.open(io.BytesIO(data)).convert("RGB")
    except Exception:
        return Text("")

    w = max(1, int(width))
    if style == "auto":
        style = "braille" if w >= 16 else "blocks"
    h_chars = max(1, round(w * img.height / max(1, img.width) / 2))
    if max_height and h_chars > max_height:
        crop_h = max(1, int(max_height * 2 * img.width / w))
        img = img.crop((0, 0, img.width, min(img.height, crop_h)))
        h_chars = max(1, round(w * img.height / max(1, img.width) / 2))
        h_chars = min(h_chars, max_height)

    downscaled = img.width > w * 1.5
    if style == "braille":
        return _render_braille(img, w, h_chars, mode, sharpen and downscaled)

    img = img.resize((w, h_chars * 2), Image.LANCZOS)
    if sharpen and downscaled and w >= 16:
        # Terminal cells are coarse; a light unsharp pass keeps edges readable.
        img = img.filter(ImageFilter.UnsharpMask(radius=1.0, percent=70, threshold=2))
    px = img.load()

    lines: List[str] = []
    truecolor = mode == "truecolor"
    for y in range(0, h_chars * 2, 2):
        row: List[str] = []
        for x in range(w):
            r1, g1, b1 = px[x, y]
            r2, g2, b2 = px[x, y + 1] if y + 1 < h_chars * 2 else (0, 0, 0)
            if truecolor:
                row.append(f"\x1b[38;2;{r1};{g1};{b1}m\x1b[48;2;{r2};{g2};{b2}m▀")
            else:
                row.append(f"\x1b[38;5;{_x256(r1, g1, b1)}m\x1b[48;5;{_x256(r2, g2, b2)}m▀")
        row.append("\x1b[0m")
        lines.append("".join(row))
    return Text.from_ansi("\n".join(lines))


# Braille dot -> (x, y, bit). Two dots wide, four tall per character cell.
_BRAILLE_DOTS = (
    (0, 0, 0x01),
    (0, 1, 0x02),
    (0, 2, 0x04),
    (1, 0, 0x08),
    (1, 1, 0x10),
    (1, 2, 0x20),
    (0, 3, 0x40),
    (1, 3, 0x80),
)


def _render_braille(img, w: int, h_chars: int, mode: str, sharpen: bool) -> Text:
    """2x4 dot-per-cell renderer: four times the pixels of half-blocks."""
    from PIL import Image, ImageFilter

    img = img.resize((w * 2, h_chars * 4), Image.LANCZOS)
    if sharpen and w >= 16:
        img = img.filter(ImageFilter.UnsharpMask(radius=1.0, percent=70, threshold=2))
    px = img.load()
    truecolor = mode == "truecolor"

    def color(r: int, g: int, b: int) -> str:
        return f"38;2;{r};{g};{b}" if truecolor else f"38;5;{_x256(r, g, b)}"

    def background(r: int, g: int, b: int) -> str:
        return f"48;2;{r};{g};{b}" if truecolor else f"48;5;{_x256(r, g, b)}"

    lines: List[str] = []
    for cy in range(h_chars):
        row: List[str] = []
        for cx in range(w):
            samples = [
                (px[cx * 2 + dx, cy * 4 + dy], bit) for dx, dy, bit in _BRAILLE_DOTS
            ]
            lums = [
                0.299 * r + 0.587 * g + 0.114 * b for (r, g, b), _ in samples
            ]
            low, high = min(lums), max(lums)
            if high - low < 10:
                # Flat cell: paint it as one solid background color.
                avg = tuple(
                    sum(p[i] for p, _ in samples) // len(samples) for i in range(3)
                )
                row.append(f"\x1b[{background(*avg)}m ")
                continue

            threshold = (low + high) / 2
            bits = 0
            on: List[tuple] = []
            off: List[tuple] = []
            for (pixel, bit), lum in zip(samples, lums):
                if lum >= threshold:
                    bits |= bit
                    on.append(pixel)
                else:
                    off.append(pixel)
            if not on:
                bits = samples[lums.index(high)][1]
                on = [samples[lums.index(high)][0]]
                off = [p for p, _ in samples if p not in on]
            if not off:
                off = [on[0]]

            fg = tuple(sum(p[i] for p in on) // len(on) for i in range(3))
            bg = tuple(sum(p[i] for p in off) // len(off) for i in range(3))
            char = chr(0x2800 | bits)
            row.append(f"\x1b[{color(*fg)}m\x1b[{background(*bg)}m{char}")
        row.append("\x1b[0m")
        lines.append("".join(row))
    return Text.from_ansi("\n".join(lines))


def fetch_thumbs(
    api,
    urls: Sequence[str],
    width: int = 8,
    mode: str = "auto",
    workers: int = 8,
    style: str = "auto",
) -> List[Text]:
    """Download and render thumbnails concurrently; failures become empty cells."""
    if mode == "none" or not urls:
        return [Text("") for _ in urls]

    def one(url: str) -> Text:
        if not url:
            return Text("")
        try:
            return render_image(api.image(url), width, mode, style=style)
        except Exception:
            return Text("")

    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(urls)))) as pool:
        return list(pool.map(one, urls))


# --------------------------------------------------------------- formatting


def format_rating(value: Optional[float]) -> str:
    if value is None:
        return "-"
    return f"{value:.2f}"


def format_count(n: Optional[int]) -> str:
    if not n:
        return "-"
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}k"
    return str(n)


# ------------------------------------------------------------------- tables


def _section_label(section: str) -> str:
    if not section:
        return "-"
    name = section.replace("search", "").replace("Result", "")
    out = []
    for i, ch in enumerate(name):
        if ch.isupper() and i and not name[i - 1].isupper():
            out.append(" ")
        out.append(ch)
    return "".join(out) or "-"


def webtoon_table(
    items: Sequence[Webtoon],
    thumbs: Optional[Sequence[Text]] = None,
    *,
    title: Optional[str] = None,
    thumb_width: int = 8,
    show_thumb: bool = True,
    show_section: bool = False,
) -> Table:
    table = Table(
        box=box.SIMPLE_HEAD,
        pad_edge=False,
        show_edge=False,
        header_style="bold cyan",
        title=title,
        title_justify="left",
    )
    has_tags = any(w.tags for w in items)
    has_eps = any(w.episode_count for w in items)
    has_rating = any(w.rating is not None for w in items)

    if show_thumb:
        table.add_column("", width=thumb_width, no_wrap=True)
    table.add_column("ID", justify="right", style="dim", no_wrap=True, width=8)
    table.add_column("Title", style="bold", no_wrap=True, max_width=38, min_width=16)
    table.add_column("Author", max_width=22, no_wrap=True)
    if show_section:
        table.add_column("Section", style="magenta", no_wrap=True, width=16)
    if has_tags:
        table.add_column("Tags", style="green", max_width=20, no_wrap=True)
    if has_rating:
        table.add_column("★", justify="right", no_wrap=True, width=6)
    if has_eps:
        table.add_column("Eps", justify="right", no_wrap=True, width=5)
    table.add_column("Status", no_wrap=True, width=10)
    table.add_column("Notes", style="yellow", no_wrap=True, width=12)

    for idx, w in enumerate(items):
        row = []
        if show_thumb:
            row.append(thumbs[idx] if thumbs and idx < len(thumbs) else Text(""))
        row.extend([str(w.title_id), w.title, w.author or "-"])
        if show_section:
            row.append(_section_label(w.section))
        if has_tags:
            row.append(", ".join(w.tags[:2]) or "-")
        if has_rating:
            row.append(format_rating(w.rating))
        if has_eps:
            row.append(str(w.episode_count) if w.episode_count else "-")
        row.extend([w.status, w.notes or "-"])
        table.add_row(*row)
    return table


def episode_table(
    episodes: Sequence[Episode],
    thumbs: Optional[Sequence[Text]] = None,
    *,
    title: Optional[str] = None,
    thumb_width: int = 8,
    show_thumb: bool = True,
) -> Table:
    table = Table(
        box=box.SIMPLE_HEAD,
        pad_edge=False,
        show_edge=False,
        header_style="bold cyan",
        title=title,
        title_justify="left",
    )
    if show_thumb:
        table.add_column("", width=thumb_width, no_wrap=True)
    table.add_column("No", justify="right", style="bold", no_wrap=True)
    table.add_column("Subtitle", no_wrap=True, max_width=42)
    table.add_column("Date", style="dim", no_wrap=True)
    table.add_column("★", justify="right", no_wrap=True)
    table.add_column("State", style="yellow", no_wrap=True)

    for idx, ep in enumerate(episodes):
        row = []
        if show_thumb:
            row.append(thumbs[idx] if thumbs and idx < len(thumbs) else Text(""))
        row.extend([str(ep.no), ep.subtitle or "-", ep.date or "-", format_rating(ep.rating), ep.state or "-"])
        table.add_row(*row)
    return table


def info_panel(
    webtoon: Webtoon,
    *,
    poster: Optional[Text] = None,
    episode_count: Optional[int] = None,
    poster_width: int = 28,
    rating_note: str = "",
) -> Panel:
    meta = Text()
    meta.append(webtoon.title, style="bold white")
    meta.append(f"  #{webtoon.title_id}", style="dim")
    meta.append("\n")
    meta.append(webtoon.author or "-", style="cyan")
    meta.append("  ·  ", style="dim")
    meta.append(webtoon.level.replace("_", " ").title(), style="magenta")
    meta.append("\n\n")

    count = episode_count if episode_count is not None else webtoon.episode_count
    meta.append("★ ", style="dim")
    meta.append(format_rating(webtoon.rating), style="bold")
    if rating_note:
        meta.append(f" {rating_note}", style="dim")
    meta.append("   eps ", style="dim")
    meta.append(str(count) if count else "-", style="bold")
    meta.append("   ♥ ", style="dim")
    meta.append(format_count(webtoon.favorite_count), style="bold")
    meta.append("\n")

    meta.append("age ", style="dim")
    meta.append(webtoon.age_rating or "-")
    meta.append("   status ", style="dim")
    meta.append(
        webtoon.status,
        style="bold green" if webtoon.status == "ongoing" else "bold yellow",
    )
    if webtoon.schedule:
        meta.append("   schedule ", style="dim")
        meta.append(webtoon.schedule)
    meta.append("\n")

    if webtoon.tags:
        meta.append("tags ", style="dim")
        meta.append(" · ".join(webtoon.tags), style="green")
        meta.append("\n")

    meta.append("\n")
    meta.append(webtoon.synopsis.strip() or "(no synopsis)", style="white")
    meta.append("\n\n")
    meta.append(webtoon.url, style="blue underline")

    if poster is not None and str(poster):
        grid = Table.grid(padding=(0, 2))
        grid.add_column(width=poster_width, no_wrap=True)
        grid.add_column(ratio=1)
        grid.add_row(poster, meta)
        body = grid
    else:
        body = meta

    return Panel(
        body,
        border_style="cyan",
        title=f"[bold]{webtoon.title}[/]",
        subtitle="[dim]naver webtoon[/]",
        padding=(1, 2),
    )


def episode_panel(
    episode: Episode,
    title_id: int,
    *,
    images: Sequence[str],
    previews: Sequence[Text],
    title: Optional[str] = None,
    note: str = "",
) -> Panel:
    head = Text()
    head.append(f"#{episode.no}", style="bold")
    head.append(f"  {episode.subtitle or '-'}", style="bold white")
    head.append("\n")
    head.append("date ", style="dim")
    head.append(episode.date or "-")
    head.append("   rating ", style="dim")
    head.append(format_rating(episode.rating))
    head.append("   images ", style="dim")
    head.append(str(len(images)), style="bold")
    if episode.state:
        head.append("   state ", style="dim")
        head.append(episode.state, style="yellow")
    head.append("\n")
    head.append(episode.url_for(title_id), style="blue underline")

    parts: List[object] = [head]
    if note:
        parts.append(Text(""))
        parts.append(Text(note, style="yellow"))
    if previews:
        strip = Table.grid(padding=(0, 1))
        for _ in previews:
            strip.add_column(no_wrap=True)
        strip.add_row(*previews)
        parts.append(Text(""))
        parts.append(strip)
        parts.append(Text("first images (strip preview)", style="dim"))
    return Panel(
        Group(*parts),
        border_style="cyan",
        title=f"[bold]{title or 'episode'}[/]",
        padding=(1, 2),
    )
