"""Command line interface for the Naver Webtoon downloader."""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import webbrowser
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, NoReturn, Optional, Sequence

from rich.console import Console
from rich.progress import (
    BarColumn,
    MofNCompleteColumn,
    Progress,
    SpinnerColumn,
    TextColumn,
    TimeElapsedColumn,
)
from rich.table import Table
from rich.text import Text

from . import __version__
from .api import (
    BASE,
    EpisodeUnavailable,
    LoginRequired,
    NaverComic,
    NaverError,
    NotFound,
    PaidEpisode,
    cache_dir,
    config_path,
)
from .download import download_episode, episode_path
from .models import DAY_ALIASES, DAYS, GENRE_LABELS, GENRES, Episode
from .render import (
    episode_panel,
    episode_table,
    fetch_thumbs,
    info_panel,
    render_image,
    resolve_image_mode,
    webtoon_table,
)

CONFIG_DEFAULTS: Dict[str, Any] = {
    "cookie": "",
    "out": "out",
    "workers": 8,
    "image_mode": "auto",
    "image_style": "auto",
    "thumb_width": 8,
}

GLOBAL_ATTRS = [
    "no_color",
    "no_image",
    "image_mode",
    "image_style",
    "thumb_width",
    "json",
    "cookie",
    "no_cache",
    "verbose",
]


# --------------------------------------------------------------------- config


def load_config() -> Dict[str, Any]:
    cfg = dict(CONFIG_DEFAULTS)
    path = config_path()
    try:
        raw = json.loads(path.read_text("utf-8"))
        if isinstance(raw, dict):
            for key in cfg:
                if key in raw:
                    cfg[key] = raw[key]
    except (OSError, ValueError):
        pass
    return cfg


def save_config(cfg: Dict[str, Any]) -> Path:
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.part")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), "utf-8")
    os.replace(tmp, path)
    return path


def mask_cookie(cookie: str) -> str:
    if not cookie:
        return ""
    parts = []
    for chunk in cookie.split(";"):
        chunk = chunk.strip()
        if not chunk:
            continue
        key, _, value = chunk.partition("=")
        parts.append(f"{key}=***{value[-4:]}" if len(value) > 4 else f"{key}=***")
    return "; ".join(parts)


# ---------------------------------------------------------------------- utils


def parse_eps(spec: str) -> List[int]:
    """Parse '1-3,5' into [1, 2, 3, 5]."""
    out: List[int] = []
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        a, _, b = part.partition("-")
        if not a.isdigit() or (b and not b.isdigit()):
            raise ValueError(f"invalid episode range: {part!r}")
        start = int(a)
        end = int(b) if b else start
        if end < start:
            start, end = end, start
        out.extend(range(start, end + 1))
    return sorted(dict.fromkeys(out))



def normalize_day(day: Optional[str]) -> str:
    if not day:
        return ["mon", "tue", "wed", "thu", "fri", "sat", "sun"][datetime.now().weekday()]
    key = day.strip().lower()
    key = DAY_ALIASES.get(key, key)
    if key not in DAYS:
        raise ValueError(f"unknown day: {day} (use mon..sun)")
    return key


def normalize_genre(genre: str) -> str:
    key = genre.strip().lower()
    code = GENRES.get(key, genre.strip().upper())
    if code not in GENRE_LABELS:
        raise ValueError(f"unknown genre: {genre} (try: {', '.join(sorted(GENRE_LABELS.values()))})")
    return code


def emit_json(payload: Any) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))



# ---------------------------------------------------------------------- context


@dataclass
class Ctx:
    args: argparse.Namespace
    cfg: Dict[str, Any]
    console: Console
    api: NaverComic
    image_mode: str
    image_style: str
    thumb_width: int

    @property
    def show_thumb(self) -> bool:
        return self.image_mode != "none" and not self.args.no_image

    @property
    def episode_thumb_width(self) -> int:
        if self.args.thumb_width:
            return max(1, self.args.thumb_width)
        return max(12, self.thumb_width)


# ---------------------------------------------------------------------- parser


def add_global_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--no-color", action="store_true", default=None, help="disable colors")
    parser.add_argument("--no-image", action="store_true", default=None, help="do not render posters")
    parser.add_argument(
        "--image-mode",
        choices=["auto", "truecolor", "256", "none"],
        default=None,
        help="terminal image renderer (default: auto)",
    )
    parser.add_argument(
        "--image-style",
        choices=["auto", "braille", "blocks"],
        default=None,
        help="poster glyph style: auto (braille for big posters), braille, or blocks",
    )
    parser.add_argument("--thumb-width", type=int, default=None, help="thumbnail width in chars")
    parser.add_argument("--json", action="store_true", default=None, help="machine-readable output")
    parser.add_argument("--cookie", default=None, help="Naver cookie header (adult titles)")
    parser.add_argument("--no-cache", action="store_true", default=None, help="bypass API cache")
    parser.add_argument("-v", "--verbose", action="store_true", default=None, help="debug logging")


class _CommandArgumentParser(argparse.ArgumentParser):
    verify_errors = False

    def error(self, message: str) -> NoReturn:
        if self.verify_errors:
            message = "expected `wt verify <positive numeric title_id> [--out DIR] [--repair [--dry-run | --yes]]`"
        super().error(message)


def _positive_title_id(value: str) -> int:
    digits = value.lstrip("0")
    if not re.fullmatch(r"[0-9]{1,255}", digits):
        raise argparse.ArgumentTypeError("expected a positive numeric title ID")
    return int(digits)


def build_parser(*, verify_errors: bool = False) -> argparse.ArgumentParser:
    common = _CommandArgumentParser(add_help=False)
    add_global_args(common)

    p = _CommandArgumentParser(
        prog="wt",
        description="Naver Webtoon CLI: search, browse posters, list episodes, download chapters.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "examples:\n"
            "  wt search '신의 탑'\n"
            "  wt list --day mon\n"
            "  wt list --genre fantasy --page 2\n"
            "  wt info 183559\n"
            "  wt episodes 183559 --limit 15\n"
            "  wt episode 183559 654\n"
            "  wt download 183559 --eps 1-10 --format cbz\n"
            "  wt download '신의 탑' --latest 3 --out ~/comics\n"
            "  wt verify 183559\n"
            "  wt tui\n"
            "  wt doctor\n"
        ),
    )
    p.verify_errors = verify_errors
    p.add_argument("--version", action="version", version=f"toonbi {__version__} (wt)")

    sub = p.add_subparsers(dest="command", metavar="<command>")

    s = sub.add_parser("search", aliases=["s"], parents=[common], help="search webtoons")
    s.add_argument("query", nargs="+", help="search keywords")
    s.add_argument("--limit", type=int, default=10, help="max results (default: 10)")
    s.add_argument("--kind", choices=["webtoon", "all"], default="webtoon", help="search scope")
    s.set_defaults(func=cmd_search)

    l = sub.add_parser("list", aliases=["ls"], parents=[common], help="browse daily / genre / completed")
    l.add_argument("--day", help="mon,tue,wed,thu,fri,sat,sun (default: today)")
    l.add_argument("--genre", help="romance, fantasy, action, daily, thriller, comedy, historical, drama, emotion, sports")
    l.add_argument("--finished", action="store_true", help="completed webtoons")
    l.add_argument("--page", type=int, default=1)
    l.add_argument("--limit", type=int, default=25, help="max titles to show (default: 25)")
    l.add_argument("--all", action="store_true", help="show every title on the page")
    l.add_argument("--sort", choices=["default", "rating", "title", "eps"], default="default")
    l.set_defaults(func=cmd_list)

    i = sub.add_parser("info", aliases=["i"], parents=[common], help="show a webtoon card")
    i.add_argument("ref", help="titleId, URL, or title name")
    i.add_argument("--poster-width", type=int, default=24, help="poster width in chars")
    i.add_argument("--episodes", type=int, default=0, help="also list the latest N episodes")
    i.set_defaults(func=cmd_info)

    e = sub.add_parser("episodes", aliases=["ep"], parents=[common], help="list chapters with thumbnails")
    e.add_argument("ref", help="titleId, URL, or title name")
    e.add_argument("--limit", type=int, default=30, help="how many recent chapters (default: 30)")
    e.add_argument("--page", type=int, default=1, help="page of the recent list (1 = newest)")
    e.add_argument("--all", action="store_true", help="show every chapter")
    e.add_argument("--asc", action="store_true", help="oldest first")
    e.set_defaults(func=cmd_episodes)

    d = sub.add_parser("episode", parents=[common], help="inspect one chapter")
    d.add_argument("ref")
    d.add_argument("no", type=int)
    d.add_argument("--preview", type=int, default=3, help="number of strip previews (default: 3)")
    d.add_argument("--preview-width", type=int, default=22)
    d.set_defaults(func=cmd_episode)

    im = sub.add_parser("images", parents=[common], help="print chapter image URLs")
    im.add_argument("ref")
    im.add_argument("no", type=int)
    im.set_defaults(func=cmd_images)

    dl = sub.add_parser("download", aliases=["dl"], parents=[common], help="download chapters")
    dl.add_argument("ref", help="titleId, URL, or title name")
    dl.add_argument("--eps", help="episode numbers, e.g. 1-10,15")
    dl.add_argument("--from", dest="from_no", type=int, help="first episode number")
    dl.add_argument("--to", dest="to_no", type=int, help="last episode number")
    dl.add_argument("--latest", type=int, help="only the newest N episodes")
    dl.add_argument("--out", help="output directory (default: out)")
    dl.add_argument("--format", choices=["folder", "cbz", "pdf"], default="folder")
    dl.add_argument("--workers", type=int, help="parallel image downloads (default: 8)")
    dl.add_argument("--overwrite", action="store_true", help="re-download existing chapters")
    dl.add_argument("--dry-run", action="store_true", help="show what would be downloaded")
    dl.set_defaults(func=cmd_download)

    verify = sub.add_parser("verify", help="check local downloads; optionally repair folder pages", allow_abbrev=False)
    verify.verify_errors = True
    verify.add_argument("title_id", type=_positive_title_id, help="positive numeric Naver title ID")
    verify.add_argument("--out", metavar="DIR", help="download directory (default: config or out)")
    verify.add_argument("--repair", action="store_true", help="offer to restore missing folder pages without overwriting files")
    mode = verify.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="with --repair, show the plan offline without writes")
    mode.add_argument("--yes", action="store_true", help="with --repair, approve the plan without a prompt")

    o = sub.add_parser("open", parents=[common], help="open a webtoon or chapter in the browser")
    o.add_argument("ref")
    o.add_argument("no", nargs="?", type=int)
    o.set_defaults(func=cmd_open)

    c = sub.add_parser("config", parents=[common], help="view or change defaults")
    c.add_argument("--set-cookie", dest="set_cookie", help="store a Naver cookie header")
    c.add_argument("--unset-cookie", action="store_true", help="remove the stored cookie")
    c.add_argument("--out", dest="set_out", help="default output directory")
    c.add_argument("--workers", dest="set_workers", type=int)
    c.add_argument("--set-image-mode", dest="set_image_mode", choices=["auto", "truecolor", "256", "none"])
    c.add_argument("--set-image-style", dest="set_image_style", choices=["auto", "braille", "blocks"])
    c.add_argument("--show", action="store_true", help="print current config (default)")
    c.set_defaults(func=cmd_config)

    ca = sub.add_parser("cache", parents=[common], help="inspect or clear the API cache")
    ca.add_argument("action", choices=["path", "size", "clear"], nargs="?", default="path")
    ca.set_defaults(func=cmd_cache)

    t = sub.add_parser("tui", parents=[common], help="interactive terminal UI (needs textual)")
    t.add_argument("--out", help="download directory (default: config or out)")
    t.add_argument("--workers", type=int, help="parallel image downloads (default: 8)")
    t.set_defaults(func=cmd_tui)

    sub.add_parser("doctor", help="check anonymous Naver API and image CDN access")

    return p


# -------------------------------------------------------------------- commands


def cmd_search(args: argparse.Namespace, ctx: Ctx) -> int:
    query = " ".join(args.query)
    items = ctx.api.search(query, limit=max(1, args.limit), kind=args.kind)
    if args.json:
        emit_json([w.to_dict() for w in items])
        return 0
    if not items:
        ctx.console.print(f"no results for [bold]{query}[/]")
        return 0
    thumbs = fetch_thumbs(
        ctx.api,
        [w.thumbnail for w in items],
        ctx.thumb_width,
        ctx.image_mode,
        style=ctx.image_style,
    ) if ctx.show_thumb else None
    table = webtoon_table(
        items,
        thumbs,
        title=f'Search "{query}" · {len(items)} result(s)',
        show_section=args.kind == "all",
        show_thumb=ctx.show_thumb,
    )
    ctx.console.print(table)
    return 0


def cmd_list(args: argparse.Namespace, ctx: Ctx) -> int:
    page_info: Dict[str, Any] = {}
    if args.genre:
        code = normalize_genre(args.genre)
        items, page_info = ctx.api.by_genre(code, max(1, args.page))
        heading = f"Genre · {GENRE_LABELS.get(code, code)} · page {args.page}"
    elif args.finished:
        items, page_info = ctx.api.finished(max(1, args.page))
        heading = f"Completed · page {args.page}"
    else:
        day = normalize_day(args.day)
        items = ctx.api.daily(day)
        heading = f"{day.upper()} webtoons · {len(items)} title(s)"

    if args.sort == "rating":
        items.sort(key=lambda w: w.rating or 0, reverse=True)
    elif args.sort == "title":
        items.sort(key=lambda w: w.title)
    elif args.sort == "eps":
        items.sort(key=lambda w: w.episode_count or 0, reverse=True)

    total = len(items)
    if not args.all:
        items = items[: max(1, args.limit)]

    if args.json:
        emit_json([w.to_dict() for w in items])
        return 0
    if not items:
        ctx.console.print("no webtoons found")
        return 0

    if total != len(items):
        heading = f"{heading} · showing {len(items)}/{total}"

    thumbs = fetch_thumbs(
        ctx.api,
        [w.thumbnail for w in items],
        ctx.thumb_width,
        ctx.image_mode,
        style=ctx.image_style,
    ) if ctx.show_thumb else None
    table = webtoon_table(items, thumbs, title=heading, show_thumb=ctx.show_thumb)
    ctx.console.print(table)
    if page_info.get("totalPages"):
        ctx.console.print(
            f"[dim]page {page_info.get('page')}/{page_info.get('totalPages')} · "
            f"{page_info.get('totalRows')} total · --page N for more[/]"
        )
    return 0


def cmd_info(args: argparse.Namespace, ctx: Ctx) -> int:
    tid = ctx.api.resolve(args.ref)
    webtoon = ctx.api.info(tid)
    overview = ctx.api.overview(tid)
    count = overview["total"]
    webtoon.episode_count = count or webtoon.episode_count
    rating_note = ""
    if webtoon.rating is None and overview["recent_rating"]:
        webtoon.rating = overview["recent_rating"]
        rating_note = f"(avg of {overview['recent_count']} recent)"

    if args.json:
        data = webtoon.to_dict()
        data["episodeCount"] = count
        data["recentRating"] = overview["recent_rating"]
        emit_json(data)
        return 0

    poster = None
    if ctx.show_thumb and webtoon.thumbnail:
        try:
            poster = render_image(
                ctx.api.image(webtoon.thumbnail),
                args.poster_width,
                ctx.image_mode,
                style=ctx.image_style,
            )
        except Exception:
            poster = None
    ctx.console.print(
        info_panel(
            webtoon,
            poster=poster,
            episode_count=count,
            poster_width=args.poster_width,
            rating_note=rating_note,
        )
    )

    if args.episodes > 0:
        eps = ctx.api.episodes(tid)[-args.episodes:]
        eps.reverse()
        thumbs = fetch_thumbs(
            ctx.api,
            [e.thumbnail for e in eps],
            ctx.episode_thumb_width,
            ctx.image_mode,
            style=ctx.image_style,
        ) if ctx.show_thumb else None
        ctx.console.print(
            episode_table(
                eps,
                thumbs,
                title=f"Latest {len(eps)} chapter(s)",
                thumb_width=ctx.episode_thumb_width,
                show_thumb=ctx.show_thumb,
            )
        )
    return 0


def cmd_episodes(args: argparse.Namespace, ctx: Ctx) -> int:
    tid = ctx.api.resolve(args.ref)
    webtoon = ctx.api.info(tid)
    episodes = ctx.api.episodes(tid)
    total = len(episodes)

    if not args.all:
        limit = max(1, args.limit)
        start = max(0, total - limit * max(1, args.page))
        end = start + limit
        shown = episodes[start:end]
    else:
        shown = episodes
    if not args.asc:
        shown = list(reversed(shown))

    if args.json:
        emit_json([ep.to_dict() for ep in shown])
        return 0
    if not shown:
        ctx.console.print("no episodes")
        return 0

    thumbs = fetch_thumbs(
        ctx.api,
        [e.thumbnail for e in shown],
        ctx.episode_thumb_width,
        ctx.image_mode,
        style=ctx.image_style,
    ) if ctx.show_thumb else None
    table = episode_table(
        shown,
        thumbs,
        title=f"{webtoon.title} · {len(shown)}/{total} chapter(s)",
        thumb_width=ctx.episode_thumb_width,
        show_thumb=ctx.show_thumb,
    )
    ctx.console.print(table)
    if not args.all:
        ctx.console.print("[dim]use --all to list every chapter[/]")
    return 0


def cmd_episode(args: argparse.Namespace, ctx: Ctx) -> int:
    tid = ctx.api.resolve(args.ref)
    webtoon = ctx.api.info(tid)
    episode = next((e for e in ctx.api.episodes(tid) if e.no == args.no), None)
    if episode is None:
        raise NotFound(f"episode {args.no} not found in title {tid}")
    note = ""
    if episode.charge:
        images = []
        note = "paid episode (purchase or rental required)"
    else:
        try:
            images = ctx.api.episode_images(tid, args.no)
        except (PaidEpisode, LoginRequired, EpisodeUnavailable) as exc:
            images = []
            note = str(exc)

    if args.json:
        data = episode.to_dict()
        data["images"] = images
        data["url"] = episode.url_for(tid)
        if note:
            data["error"] = note
        emit_json(data)
        return 0

    previews: List[Text] = []
    if ctx.show_thumb:
        for url in images[: max(0, args.preview)]:
            try:
                previews.append(
                    render_image(
                        ctx.api.image(url),
                        args.preview_width,
                        ctx.image_mode,
                        max_height=16,
                        style=ctx.image_style,
                    )
                )
            except Exception:
                pass
    ctx.console.print(
        episode_panel(
            episode,
            tid,
            images=images,
            previews=previews,
            title=webtoon.title,
            note=note,
        )
    )
    return 0


def cmd_images(args: argparse.Namespace, ctx: Ctx) -> int:
    tid = ctx.api.resolve(args.ref)
    images = ctx.api.episode_images(tid, args.no)
    if args.json:
        emit_json({"titleId": tid, "no": args.no, "count": len(images), "images": images})
        return 0
    for url in images:
        print(url)
    return 0


def _select_episodes(episodes: Sequence[Episode], args: argparse.Namespace) -> List[Episode]:
    selected = list(episodes)
    if args.eps:
        wanted = set(parse_eps(args.eps))
        selected = [e for e in selected if e.no in wanted]
    if args.from_no is not None:
        selected = [e for e in selected if e.no >= args.from_no]
    if args.to_no is not None:
        selected = [e for e in selected if e.no <= args.to_no]
    if args.latest:
        selected = selected[-max(1, args.latest):]
    return selected


def cmd_download(args: argparse.Namespace, ctx: Ctx) -> int:
    tid = ctx.api.resolve(args.ref)
    webtoon = ctx.api.info(tid)
    episodes = ctx.api.episodes(tid)
    selected = _select_episodes(episodes, args)
    if not selected:
        raise NotFound("no episodes matched your filter")

    out = Path(args.out or ctx.cfg.get("out") or "out").expanduser()
    fmt = args.format
    workers = max(1, args.workers or int(ctx.cfg.get("workers") or 8))

    if args.dry_run:
        table = Table(box=None, pad_edge=False, header_style="bold cyan")
        table.add_column("No", justify="right")
        table.add_column("Subtitle")
        table.add_column("Date", style="dim")
        table.add_column("Target")
        table.add_column("State", style="yellow")
        for ep in selected:
            target = episode_path(out, tid, ep.no, fmt)
            state = "paid" if ep.charge else ("exists" if target.exists() else "todo")
            table.add_row(str(ep.no), ep.subtitle or "-", ep.date or "-", str(target), state)
        ctx.console.print(f"[bold]{webtoon.title}[/] · {len(selected)} episode(s) → {out}")
        ctx.console.print(table)
        return 0

    def run_one(ep, progress=None, task=None):
        try:
            return download_episode(
                ctx.api,
                webtoon,
                ep,
                out=out,
                fmt=fmt,
                workers=workers,
                overwrite=args.overwrite,
                progress=progress,
                task=task,
            )
        except Exception as exc:  # keep going on a broken chapter
            return {
                "no": ep.no,
                "subtitle": ep.subtitle,
                "status": "failed",
                "images": 0,
                "reason": str(exc),
            }

    results = []
    if ctx.console.is_terminal:
        progress = Progress(
            SpinnerColumn(),
            TextColumn("[bold]{task.description}"),
            BarColumn(),
            MofNCompleteColumn(),
            TimeElapsedColumn(),
            console=ctx.console,
            transient=True,
        )
        with progress:
            overall = progress.add_task(f"{webtoon.title}", total=len(selected))
            ep_task = progress.add_task("waiting", total=1)
            for ep in selected:
                progress.update(
                    ep_task, description=f"#{ep.no} {ep.subtitle}"[:48], completed=0, total=1
                )
                results.append(run_one(ep, progress, ep_task))
                progress.advance(overall)
    else:
        for ep in selected:
            res = run_one(ep)
            results.append(res)
            if not args.json:
                color = {"downloaded": "green", "exists": "dim", "skipped": "yellow", "failed": "red"}[
                    res["status"]
                ]
                ctx.console.print(
                    f"  [{color}]{res['status']}[/] #{ep.no} {ep.subtitle or ''}".rstrip(),
                    highlight=False,
                )

    counts: Dict[str, int] = {}
    for res in results:
        counts[res["status"]] = counts.get(res["status"], 0) + 1

    if args.json:
        emit_json(
            {
                "titleId": tid,
                "title": webtoon.title,
                "out": str(out),
                "format": fmt,
                "counts": counts,
                "episodes": results,
            }
        )
    else:
        ctx.console.print(
            f"[bold]{webtoon.title}[/] → {out} "
            f"[dim]({fmt}, {workers} workers)[/]"
        )
        for status in ("downloaded", "exists", "skipped", "failed"):
            if counts.get(status):
                color = {"downloaded": "green", "exists": "dim", "skipped": "yellow", "failed": "red"}[status]
                ctx.console.print(f"  [{color}]{status}[/]: {counts[status]}")
        for res in results:
            if res["status"] in ("skipped", "failed") and res["reason"]:
                ctx.console.print(f"  [yellow]#{res['no']}[/] {res['reason']}", highlight=False)
    return 0 if not counts.get("failed") else 1


def cmd_verify(args: argparse.Namespace) -> int:
    from .verify import ManifestError, verify_title

    try:
        out = Path(args.out or load_config().get("out") or "out").expanduser()
        repair_failed = False
        if args.repair:
            from .repair import repair_title

            def approve() -> bool:
                if args.yes:
                    return True
                if not sys.stdin.isatty():
                    print("No interactive input; use --yes to approve repair.")
                    return False
                try:
                    return input("Repair these pages? [y/N] ").strip().lower() in ("y", "yes")
                except EOFError:
                    return False

            results, repair_failed = repair_title(out, args.title_id, dry_run=args.dry_run, approve=approve)
        else:
            results = verify_title(out, args.title_id)
    except ManifestError as exc:
        print(f"Manifest error for title {args.title_id}: {exc}")
        return 1
    except (TypeError, ValueError, RuntimeError, OSError):
        print("Cannot use the download directory; check --out or the configured out directory.")
        return 1
    counts: dict[str, int] = dict.fromkeys(("OK", "incomplete", "corrupt", "unsupported"), 0)
    for result in results:
        print(f"#{result.no} {result.status}: {result.detail}")
        counts[result.status] += 1
    print("Summary: " + ", ".join(f"{count} {status}" for status, count in counts.items()))
    return 0 if not repair_failed and results and counts["OK"] == len(results) else 1


def cmd_open(args: argparse.Namespace, ctx: Ctx) -> int:
    tid = ctx.api.resolve(args.ref)
    if args.no is not None:
        url = f"{BASE}/webtoon/detail?titleId={tid}&no={args.no}"
    else:
        url = f"{BASE}/webtoon/list?titleId={tid}"
    ctx.console.print(url)
    webbrowser.open(url)
    return 0


def cmd_config(args: argparse.Namespace, ctx: Ctx) -> int:
    cfg = dict(ctx.cfg)
    changed = False
    if args.unset_cookie:
        cfg["cookie"] = ""
        changed = True
    if args.set_cookie is not None:
        cfg["cookie"] = args.set_cookie
        changed = True
    elif args.cookie:
        # `wt config --cookie ...` is treated as "store this cookie"
        cfg["cookie"] = args.cookie
        changed = True
    if args.set_out is not None:
        cfg["out"] = args.set_out
        changed = True
    if args.set_workers is not None:
        cfg["workers"] = max(1, args.set_workers)
        changed = True
    if args.set_image_mode is not None:
        cfg["image_mode"] = args.set_image_mode
        changed = True
    elif args.image_mode:
        cfg["image_mode"] = args.image_mode
        changed = True
    if args.set_image_style is not None:
        cfg["image_style"] = args.set_image_style
        changed = True
    elif args.image_style:
        cfg["image_style"] = args.image_style
        changed = True

    if changed:
        path = save_config(cfg)
        ctx.console.print(f"saved [bold]{path}[/]")
    elif not args.show:
        args.show = True

    if args.show or not changed:
        path = config_path()
        table = Table(box=None, pad_edge=False, show_header=False)
        table.add_column("key", style="cyan", no_wrap=True)
        table.add_column("value")
        table.add_row("path", str(path))
        table.add_row("cookie", mask_cookie(cfg.get("cookie") or "") or "-")
        table.add_row("out", str(cfg.get("out")))
        table.add_row("workers", str(cfg.get("workers")))
        table.add_row("image_mode", str(cfg.get("image_mode")))
        table.add_row("image_style", str(cfg.get("image_style")))
        table.add_row("thumb_width", str(cfg.get("thumb_width")))
        ctx.console.print(table)
    return 0


def cmd_tui(args: argparse.Namespace, ctx: Ctx) -> int:
    if not sys.stdout.isatty():
        raise ValueError("tui needs an interactive terminal (run it directly, not piped)")
    try:
        from .tui import run_tui
    except ImportError as exc:  # textual is optional at runtime
        raise ValueError("tui needs textual; install it with `pip install textual`") from exc

    out = args.out or ctx.cfg.get("out") or "out"
    workers = max(1, args.workers or int(ctx.cfg.get("workers") or 8))
    image_mode = "none" if args.no_image else (
        args.image_mode or ctx.cfg.get("image_mode") or "auto"
    )
    image_style = args.image_style or ctx.cfg.get("image_style") or "auto"
    run_tui(
        ctx.api,
        image_mode=image_mode,
        out=out,
        workers=workers,
        image_style=image_style,
    )
    return 0


def cmd_cache(args: argparse.Namespace, ctx: Ctx) -> int:
    path = cache_dir()
    if args.action == "path":
        print(path)
        return 0
    if args.action == "size":
        total = sum(p.stat().st_size for p in path.glob("*") if p.is_file()) if path.exists() else 0
        print(f"{path}: {total / 1024 / 1024:.2f} MiB")
        return 0
    removed = ctx.api.cache.clear()
    ctx.console.print(f"removed {removed} cache file(s) from [bold]{path}[/]")
    return 0


# ------------------------------------------------------------------------ main


class _GlobalArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        # This pass runs before command dispatch. Argparse errors can include
        # raw values (even in option names); never echo them in this pass.
        super().error("invalid global option; see `wt --help` for usage")


def _merge_globals(args: argparse.Namespace, gargs: argparse.Namespace) -> None:
    for name in GLOBAL_ATTRS:
        if getattr(args, name, None) is None:
            setattr(args, name, getattr(gargs, name, None))


DOCTOR_ADVICE = {
    "dns": "Check DNS resolution for this host.",
    "tls": "Check your system clock and trusted CA certificates; keep TLS verification enabled.",
    "timeout": "Check your connection and try again.",
    "rate-limited": "Wait before trying again.",
}
DOCTOR_DEFAULT_ADVICE = "Check your connection or proxy settings, or share this diagnostic summary."


def main(argv: Optional[Sequence[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)

    # Windows consoles default to cp1252, which cannot print Korean titles.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")

    gparser = _GlobalArgumentParser(prog="wt", add_help=False)
    add_global_args(gparser)
    gargs, rest = gparser.parse_known_args(argv)

    is_verify = rest[:1] == ["verify"]
    parser = build_parser(verify_errors=is_verify)
    if is_verify and any(value is not None for value in vars(gargs).values()):
        parser.error("verify does not accept global options")
    if rest[:1] == ["doctor"] and rest[1:] not in ([], ["-h"], ["--help"]):
        # argparse normally echoes rejected values, which could include a signed URL.
        parser.error("doctor does not accept a target or additional arguments")
    args = parser.parse_args(rest)
    _merge_globals(args, gargs)

    if args.command == "verify":
        if not args.repair and (args.dry_run or args.yes):
            parser.error("--dry-run and --yes require --repair")
        # Do not initialize the normal API, cache, or renderer.
        try:
            return cmd_verify(args)
        except KeyboardInterrupt:
            return 130

    if args.command == "doctor":
        # Run before loading config, cookies, or the downloader cache.
        from .doctor import run_doctor

        try:
            checks = run_doctor()
        except KeyboardInterrupt:
            return 130
        for check in checks:
            print(check)
            if check.category not in ("ok", "blocked by episode page"):
                advice = DOCTOR_ADVICE.get(check.category, DOCTOR_DEFAULT_ADVICE)
                print(f"  Next step: {advice}")
        return 0 if all(check.category == "ok" for check in checks) else 1

    if not getattr(args, "func", None):
        parser.print_help()
        return 0

    cfg = load_config()
    console = Console(
        no_color=bool(args.no_color),
        highlight=False,
        width=None if sys.stdout.isatty() else 160,
    )

    cookie = args.cookie or os.environ.get("TOONBI_COOKIE") or cfg.get("cookie") or ""
    api = NaverComic(
        cookie=cookie,
        cache=not bool(args.no_cache),
        verbose=bool(args.verbose),
    )

    mode = "none" if args.no_image else (args.image_mode or cfg.get("image_mode") or "auto")
    mode = resolve_image_mode(mode)
    image_style = args.image_style or cfg.get("image_style") or "auto"
    thumb_width = max(1, int(args.thumb_width or cfg.get("thumb_width") or 8))

    ctx = Ctx(
        args=args,
        cfg=cfg,
        console=console,
        api=api,
        image_mode=mode,
        image_style=image_style,
        thumb_width=thumb_width,
    )

    try:
        return int(args.func(args, ctx) or 0)
    except (NaverError, ValueError) as exc:
        console.print(f"[red]error:[/] {exc}")
        return 1
    except KeyboardInterrupt:
        console.print("\n[dim]interrupted[/]")
        return 130


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
