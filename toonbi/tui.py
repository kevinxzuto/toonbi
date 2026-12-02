"""Textual TUI for browsing and downloading Naver Webtoons."""
from __future__ import annotations

import time
import webbrowser
from datetime import datetime
from pathlib import Path
from typing import List, Optional

from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.events import Resize
from textual.screen import ModalScreen, Screen
from textual.widgets import Button, DataTable, Footer, Header, Input, Static, TextArea

from .api import NaverComic, NaverError
from .download import download_episode
from .models import Episode, Webtoon
from .render import format_count, format_rating, render_image

DAY_KEYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
GENRE_KEYS = [
    "romance",
    "fantasy",
    "action",
    "daily",
    "thriller",
    "comedy",
    "historical",
    "drama",
    "emotion",
    "sports",
]

POSTER_WIDTH = 36
EPISODE_THUMB_WIDTH = 30


def webtoon_meta(webtoon: Webtoon) -> Text:
    text = Text()
    text.append(webtoon.title, style="bold")
    text.append(f"  #{webtoon.title_id}\n", style="dim")
    text.append(webtoon.author or "-", style="cyan")
    text.append("  ·  ", style="dim")
    text.append(webtoon.level.replace("_", " ").title(), style="magenta")
    text.append("\n\n")
    text.append("★ ", style="dim")
    text.append(format_rating(webtoon.rating), style="bold")
    text.append("   eps ", style="dim")
    text.append(str(webtoon.episode_count or "-"), style="bold")
    text.append("   ♥ ", style="dim")
    text.append(format_count(webtoon.favorite_count), style="bold")
    text.append("\n")
    text.append("age ", style="dim")
    text.append(webtoon.age_rating or "-")
    text.append("   status ", style="dim")
    text.append(webtoon.status, style="bold green" if webtoon.status == "ongoing" else "bold yellow")
    if webtoon.schedule:
        text.append("\n")
        text.append("schedule ", style="dim")
        text.append(webtoon.schedule)
    text.append("\n")
    if webtoon.tags:
        text.append("tags ", style="dim")
        text.append(" · ".join(webtoon.tags[:6]), style="green")
        text.append("\n")
    text.append("\n")
    synopsis = (webtoon.synopsis or "(no synopsis)").strip()
    if len(synopsis) > 420:
        synopsis = synopsis[:417] + "…"
    text.append(synopsis)
    text.append("\n\n")
    text.append(webtoon.url, style="blue underline")
    return text


class ToonTable(DataTable):
    """DataTable that advertises Enter in the footer instead of hiding it."""

    BINDINGS = [
        Binding("enter", "select_cursor", "Chapters", show=True)
        if binding.key == "enter"
        else binding
        for binding in DataTable.BINDINGS
    ]


SPINNER_FRAMES = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"


class Loading(Static):
    """One-line spinner with an elapsed-time counter.

    ``start`` while a background job runs, then ``show`` the result or
    ``stop`` to clear it. When idle it simply holds whatever content it was
    given, so the same widget can host a status line, a poster, or a
    thumbnail.
    """

    def __init__(self, id: Optional[str] = None, classes: Optional[str] = None) -> None:
        super().__init__("", id=id, classes=classes)
        self._label = ""
        self._started = 0.0
        self._frame = 0

    def on_mount(self) -> None:
        self.set_interval(0.12, self._tick)

    @property
    def active(self) -> bool:
        return bool(self._label)

    def start(self, label: str = "loading…") -> None:
        self._label = label
        self._started = time.monotonic()
        self._frame = 0
        self._tick()

    def set_label(self, label: str) -> None:
        if self._label:
            self._label = label

    def show(self, renderable) -> None:
        """Replace the spinner with finished content."""
        self._label = ""
        self.update(renderable)

    def stop(self) -> None:
        self._label = ""
        self.update("")

    def _tick(self) -> None:
        if not self._label:
            return
        frame = SPINNER_FRAMES[self._frame % len(SPINNER_FRAMES)]
        self._frame += 1
        elapsed = time.monotonic() - self._started
        self.update(Text(f"{frame} {self._label}  {elapsed:.1f}s", style="yellow"))


class ConfirmScreen(ModalScreen[bool]):
    """Small yes/no dialog used before batch downloads."""

    BINDINGS = [
        Binding("escape", "cancel", "Cancel"),
        Binding("n", "cancel", "No", show=False),
        Binding("y", "confirm", "Yes", show=False),
    ]

    def __init__(self, message: str, confirm_label: str = "Confirm"):
        super().__init__()
        self.message = message
        self.confirm_label = confirm_label

    def compose(self) -> ComposeResult:
        with Vertical(id="confirm"):
            yield Static(self.message, id="confirmmsg")
            with Horizontal(id="confirmbuttons"):
                yield Button("Cancel", id="cancel")
                yield Button(self.confirm_label, id="ok", variant="primary")

    def action_cancel(self) -> None:
        self.dismiss(False)

    def action_confirm(self) -> None:
        self.dismiss(True)

    @on(Button.Pressed, "#cancel")
    def _cancel(self) -> None:
        self.dismiss(False)

    @on(Button.Pressed, "#ok")
    def _ok(self) -> None:
        self.dismiss(True)


class NetworkDetailsScreen(ModalScreen[None]):
    BINDINGS = [Binding("escape", "close", "Close")]

    def __init__(self, message: str):
        super().__init__()
        self.message = message

    def compose(self) -> ComposeResult:
        with Vertical(id="network-dialog"):
            yield Static("Network details · select text to copy · Esc to close")
            yield TextArea(self.message, read_only=True, id="network-details")

    def action_close(self) -> None:
        self.dismiss()


class PosterScreen(Screen):
    """Full-width poster/thumbnail view (scroll down for the rest)."""

    BINDINGS = [
        Binding("escape", "app.pop_screen", "Close"),
        Binding("q", "app.pop_screen", "Close", show=False),
        Binding("o", "open_image", "Open image"),
    ]

    def __init__(self, title: str, url: str, meta: Optional[Webtoon] = None):
        super().__init__()
        self.title_text = title
        self.url = url
        self.meta = meta

    def compose(self) -> ComposeResult:
        yield Header(show_clock=False)
        yield Static(Text(self.title_text, style="bold"), id="postertitle")
        yield Loading(id="posterstatus")
        with VerticalScroll(id="posterbody"):
            yield Static(id="bigposter")
            if self.meta is not None:
                yield Static(webtoon_meta(self.meta), id="bigmeta")
        yield Footer()

    def on_mount(self) -> None:
        # Cap at the source poster width (~480px): past that there is no detail
        # left to gain, only a bigger scroll.
        width = max(20, min(240, self.size.width - 6))
        self.query_one("#posterstatus", Loading).start(f"loading poster · {width} cols")
        self._load(width)

    @work(thread=True, group="poster-zoom")
    def _load(self, width: int) -> None:
        try:
            art = render_image(
                self.app.api.image(self.url),
                width,
                self.app.image_mode,
                style=self.app.image_style,
            )
        except Exception as exc:
            self.app.call_from_thread(self._load_failed, exc)
            return
        self.app.call_from_thread(self._set, art)

    def _load_failed(self, error: Exception) -> None:
        if self.is_mounted:
            self._set(Text(self.app.error_message("Poster", error), style="red"))

    def _set(self, art: Text) -> None:
        if self.is_mounted:
            self.query_one("#bigposter", Static).update(art)
            self.query_one("#posterstatus", Loading).stop()

    def action_open_image(self) -> None:
        webbrowser.open(self.url)


class EpisodeScreen(Screen):
    BINDINGS = [
        Binding("escape", "app.pop_screen", "Back"),
        Binding("b", "app.pop_screen", "Back", show=False),
        Binding("d", "download", "Download"),
        Binding("a", "download_all", "Download all"),
        Binding("p", "poster", "Poster"),
        Binding("o", "open_browser", "Browser"),
        Binding("r", "reload", "Reload", show=False),
    ]

    def __init__(self, webtoon: Webtoon):
        super().__init__()
        self.webtoon = webtoon
        self.episodes: List[Episode] = []
        self._seq = 0
        self._downloading: set = set()
        self._batch_running = False

    def compose(self) -> ComposeResult:
        yield Header(show_clock=False)
        yield Static(id="eptitle")
        yield Loading(id="epstatus")
        with Horizontal(id="epbody"):
            yield DataTable(id="eps")
            with VerticalScroll(id="epside"):
                yield Loading(id="epthumb")
                yield Static(id="epmeta")
        yield Footer()

    def on_mount(self) -> None:
        self.query_one("#eptitle", Static).update(
            f"[bold]{self.webtoon.title}[/]  [dim]#{self.webtoon.title_id}[/]"
        )
        table = self.query_one("#eps", DataTable)
        table.cursor_type = "row"
        table.zebra_stripes = True
        table.add_columns("No", "Subtitle", "Date", "★", "State")
        self._reload()

    def _reload(self) -> None:
        self.query_one("#epstatus", Loading).start(
            f"loading {self.webtoon.title} chapters"
        )
        self.load_episodes()

    def _idle_status(self) -> Text:
        count = len(self.episodes)
        return Text(f"{count} chapter(s) loaded", style="dim")

    @work(thread=True, exclusive=True, group="episodes")
    def load_episodes(self) -> None:
        try:
            episodes = self.app.api.episodes(self.webtoon.title_id)
        except Exception as exc:
            self.app.call_from_thread(self._fail, exc)
            return
        episodes.reverse()
        self.app.call_from_thread(self._fill, episodes)

    def _fail(self, error: Exception) -> None:
        if not self.is_mounted:
            return
        message = self.app.error_message("Episodes", error)
        self.query_one("#epthumb", Loading).stop()
        self.query_one("#epmeta", Static).update(Text(message, style="red"))
        self.query_one("#epstatus", Loading).show(Text(message, style="red"))
        self.app.notify(message, severity="error")

    def _fill(self, episodes: List[Episode]) -> None:
        if not self.is_mounted:
            return
        self.episodes = episodes
        table = self.query_one("#eps", DataTable)
        table.clear()
        for ep in episodes:
            table.add_row(
                str(ep.no),
                ep.subtitle or "-",
                ep.date or "-",
                format_rating(ep.rating),
                ep.state or "-",
                key=str(ep.no),
            )
        if episodes:
            table.move_cursor(row=0)
        else:
            self.query_one("#epmeta", Static).update(Text("no episodes", style="dim"))
        self.query_one("#epstatus", Loading).show(self._idle_status())

    @on(DataTable.RowHighlighted, "#eps")
    def _highlighted(self, event: DataTable.RowHighlighted) -> None:
        row = event.cursor_row
        if 0 <= row < len(self.episodes):
            self.show_episode(self.episodes[row])

    def show_episode(self, episode: Episode) -> None:
        meta = Text()
        meta.append(f"#{episode.no}", style="bold")
        meta.append(f"  {episode.subtitle or '-'}\n", style="bold")
        meta.append("date ", style="dim")
        meta.append(episode.date or "-")
        meta.append("\nrating ", style="dim")
        meta.append(format_rating(episode.rating))
        meta.append("\nstate ", style="dim")
        meta.append(episode.state or "free", style="yellow" if episode.state else "green")
        meta.append("\n\n")
        meta.append(episode.url_for(self.webtoon.title_id), style="blue underline")
        self.query_one("#epmeta", Static).update(meta)

        thumb = self.query_one("#epthumb", Loading)
        self._seq += 1
        if self.app.image_mode == "none" or not episode.thumbnail:
            thumb.stop()
            return
        seq = self._seq
        thumb.start(f"loading #{episode.no}")
        self._load_thumb(episode.thumbnail, seq)

    @work(thread=True, exclusive=True, group="thumb")
    def _load_thumb(self, url: str, seq: int) -> None:
        try:
            art = render_image(
                self.app.api.image(url),
                EPISODE_THUMB_WIDTH,
                self.app.image_mode,
                max_height=10,
                style=self.app.image_style,
            )
        except NaverError as exc:
            self.app.call_from_thread(self._thumb_failed, exc, seq)
            return
        except Exception:
            art = Text("")
        self.app.call_from_thread(self._set_thumb, art, seq)

    def _thumb_failed(self, error: NaverError, seq: int) -> None:
        if self.is_mounted and seq == self._seq:
            message = self.app.error_message("Episode thumbnail", error)
            self._set_thumb(Text(message, style="red"), seq)
            self.app.notify(message, severity="error")

    def _set_thumb(self, art: Text, seq: int) -> None:
        if not self.is_mounted:
            return
        if seq == self._seq:
            self.query_one("#epthumb", Loading).show(art)

    def current_episode(self) -> Optional[Episode]:
        table = self.query_one("#eps", DataTable)
        row = table.cursor_row
        if 0 <= row < len(self.episodes):
            return self.episodes[row]
        return None

    def action_download(self) -> None:
        episode = self.current_episode()
        if episode is None:
            return
        if self._batch_running:
            self.app.notify("a batch download is already running", severity="warning")
            return
        if episode.charge:
            self.app.notify(f"#{episode.no} is a paid episode", severity="warning")
            return
        if episode.no in self._downloading:
            self.app.notify(f"#{episode.no} is already downloading", severity="warning")
            return
        self._downloading.add(episode.no)
        status = self.query_one("#epstatus", Loading)
        label = f"downloading {len(self._downloading)} chapter(s)"
        if status.active:
            status.set_label(label)
        else:
            status.start(label)
        self.app.notify(f"downloading #{episode.no}…")
        self._download(episode)

    @work(thread=True, group="downloads", exclusive=False)
    def _download(self, episode: Episode) -> None:
        try:
            result = download_episode(
                self.app.api,
                self.webtoon,
                episode,
                out=self.app.out,
                fmt="folder",
                workers=self.app.download_workers,
            )
        except Exception as exc:
            self.app.call_from_thread(self._download_failed, episode.no, exc)
        else:
            self.app.call_from_thread(self._download_result, episode.no, result)
        finally:
            self.app.call_from_thread(self._finish_download, episode.no)

    def _download_failed(self, no: int, error: Exception) -> None:
        message = self.app.error_message("Download", error)
        self.app.notify(f"#{no} failed: {message}", severity="error")

    def _download_result(self, no: int, result: dict) -> None:
        status = str(result.get("status"))
        diagnosis = result.get("network_diagnostic")
        reason = result.get("reason")
        if diagnosis:
            reason = self.app.remember_network_error("Download", diagnosis)
        message = f"#{no} {status}" + (f" — {reason}" if reason else "")
        severity = "error" if diagnosis or status == "failed" else "information"
        self.app.notify(message, severity=severity)

    def _finish_download(self, no: int) -> None:
        self._downloading.discard(no)
        if not self._downloading and not self._batch_running and self.is_mounted:
            self.query_one("#epstatus", Loading).show(self._idle_status())

    def action_download_all(self) -> None:
        if self._batch_running:
            self.app.notify("a batch download is already running", severity="warning")
            return
        free = [ep for ep in self.episodes if not ep.charge]
        if not free:
            self.app.notify("no free chapters to download", severity="warning")
            return
        self.app.push_screen(
            ConfirmScreen(
                f"Download {len(free)} free chapter(s) of {self.webtoon.title} "
                f"to {self.app.out}?",
                "Download all",
            ),
            self._on_download_all,
        )

    def _on_download_all(self, confirmed: Optional[bool]) -> None:
        if not confirmed:
            return
        self._batch_running = True
        free = [ep for ep in self.episodes if not ep.charge]
        self.query_one("#epstatus", Loading).start(f"downloading 0/{len(free)} chapters")
        self._download_many(free)

    @work(thread=True, group="batch")
    def _download_many(self, episodes: List[Episode]) -> None:
        counts: dict = {}
        total = len(episodes)
        last_diagnosis: Optional[str] = None
        try:
            for index, episode in enumerate(episodes, 1):
                self.app.call_from_thread(self._batch_progress, index, total, episode)
                try:
                    result = download_episode(
                        self.app.api,
                        self.webtoon,
                        episode,
                        out=self.app.out,
                        fmt="folder",
                        workers=self.app.download_workers,
                    )
                except Exception as exc:
                    result = {"status": "failed"}
                    if isinstance(exc, NaverError) and exc.diagnostic is not None:
                        last_diagnosis = str(exc.diagnostic)
                if result.get("network_diagnostic"):
                    last_diagnosis = str(result["network_diagnostic"])
                status = str(result.get("status") or "failed")
                counts[status] = counts.get(status, 0) + 1
        finally:
            self.app.call_from_thread(self._batch_done, counts, last_diagnosis)

    def _batch_progress(self, index: int, total: int, episode: Episode) -> None:
        if not self.is_mounted:
            return
        self.query_one("#epstatus", Loading).set_label(
            f"downloading {index}/{total} · #{episode.no}"
        )
        self.query_one("#eptitle", Static).update(
            f"[bold]{self.webtoon.title}[/]  [yellow]downloading {index}/{total}[/]"
            f"  [dim]#{episode.no} {episode.subtitle or ''}[/]"
        )

    def _batch_done(self, counts: dict, diagnosis: Optional[str]) -> None:
        self._batch_running = False
        if diagnosis:
            message = self.app.remember_network_error("Batch download", diagnosis)
            self.app.notify(message, severity="error")
        if not self.is_mounted:
            return
        self.query_one("#eptitle", Static).update(
            f"[bold]{self.webtoon.title}[/]  [dim]#{self.webtoon.title_id}[/]"
        )
        summary = ", ".join(f"{status} {n}" for status, n in counts.items()) or "nothing done"
        self.query_one("#epstatus", Loading).show(
            Text(f"batch finished: {summary}", style="dim")
        )
        self.app.notify(f"batch finished: {summary}")

    def action_poster(self) -> None:
        episode = self.current_episode()
        if episode is None or not episode.thumbnail:
            self.app.notify("no thumbnail for this chapter", severity="warning")
            return
        self.app.push_screen(
            PosterScreen(f"#{episode.no}  {episode.subtitle or ''}".strip(), episode.thumbnail)
        )

    def action_open_browser(self) -> None:
        episode = self.current_episode()
        if episode:
            webbrowser.open(episode.url_for(self.webtoon.title_id))

    def action_reload(self) -> None:
        self._reload()


class WebtoonApp(App):
    TITLE = "toonbi"
    SUB_TITLE = "Naver Webtoon · browse · episodes · download"

    CSS = """
    Screen {
        background: $surface;
    }
    #topbar {
        height: 3;
        padding: 0 1;
    }
    #search {
        width: 1fr;
    }
    #mode {
        width: auto;
        max-width: 44;
        padding: 1 2;
        color: $text-muted;
    }
    #status {
        height: 1;
        padding: 0 2;
        color: $text-muted;
    }
    #body {
        height: 1fr;
    }
    #toons {
        width: 1fr;
    }
    #side {
        width: 40;
        border-left: solid $primary;
        padding: 0 1;
    }
    #poster {
        width: auto;
    }
    #meta {
        width: auto;
    }
    EpisodeScreen #eptitle {
        height: 1;
        padding: 0 2;
        background: $boost;
    }
    EpisodeScreen #epstatus {
        height: 1;
        padding: 0 2;
        color: $text-muted;
    }
    EpisodeScreen #epbody {
        height: 1fr;
    }
    EpisodeScreen #eps {
        width: 1fr;
    }
    EpisodeScreen #epside {
        width: 34;
        border-left: solid $primary;
        padding: 0 1;
    }
    EpisodeScreen #epthumb {
        width: auto;
    }
    ConfirmScreen {
        align: center middle;
    }
    #confirm {
        width: 64;
        height: auto;
        max-height: 14;
        padding: 1 2;
        border: thick $primary;
        background: $surface;
    }
    #confirmmsg {
        height: auto;
        padding-bottom: 1;
    }
    #confirmbuttons {
        height: auto;
        align-horizontal: right;
    }
    #confirmbuttons Button {
        margin-left: 2;
    }
    NetworkDetailsScreen {
        align: center middle;
    }
    #network-dialog {
        width: 70;
        max-width: 95%;
        height: auto;
        padding: 1 2;
        border: thick $primary;
        background: $surface;
    }
    #network-details {
        height: 8;
    }
    PosterScreen #postertitle {
        height: 1;
        padding: 0 2;
        background: $boost;
    }
    PosterScreen #posterstatus {
        height: 1;
        padding: 0 2;
        color: $text-muted;
    }
    PosterScreen #posterbody {
        height: 1fr;
    }
    PosterScreen #bigposter {
        width: auto;
    }
    PosterScreen #bigmeta {
        width: auto;
        padding: 1 2;
    }
    """

    BINDINGS = [
        Binding("q", "quit", "Quit"),
        Binding("1", "daily", "Daily"),
        Binding("2", "genre", "Genre"),
        Binding("3", "finished", "Finished"),
        Binding("/", "focus_search", "Search"),
        Binding("left_square_bracket", "prev_filter", "Prev", show=False),
        Binding("right_square_bracket", "next_filter", "Next", show=False),
        Binding("enter", "open_toon", "Episodes"),
        Binding("p", "poster", "Poster"),
        Binding("o", "open_browser", "Browser", show=False),
        Binding("f2", "network_details", "Network details"),
        Binding("r", "reload", "Reload", show=False),
        Binding("escape", "blur", "", show=False),
    ]

    def __init__(
        self,
        api: NaverComic,
        image_mode: str = "auto",
        image_style: str = "auto",
        out: str = "out",
        workers: int = 8,
    ):
        super().__init__()
        self.api = api
        self.requested_mode = image_mode
        self.image_style = image_style
        self.out = Path(out).expanduser()
        self.download_workers = max(1, workers)
        self.mode = "daily"
        self.day = DAY_KEYS[datetime.now().weekday()]
        self.genre_index = 0
        self.query_text = ""
        self.webtoons: List[Webtoon] = []
        self.image_mode = "none"
        self._seq = 0
        self._last_network_error: Optional[str] = None

    def compose(self) -> ComposeResult:
        yield Header(show_clock=False)
        with Horizontal(id="topbar"):
            yield Input(placeholder="Search title…  (Enter)", id="search")
            yield Static(id="mode")
        yield Loading(id="status")
        with Horizontal(id="body"):
            yield ToonTable(id="toons")
            with VerticalScroll(id="side"):
                yield Loading(id="poster")
                yield Static(id="meta")
        yield Footer()

    def on_mount(self) -> None:
        self.image_mode = self._resolve_image_mode()
        table = self.query_one("#toons", ToonTable)
        table.cursor_type = "row"
        table.zebra_stripes = True
        table.add_columns("ID", "Title", "Author", "★", "Eps", "Status", "Notes")
        table.focus()
        self._update_mode_label()
        self._start_list()

    def _resolve_image_mode(self) -> str:
        if self.requested_mode == "none":
            return "none"
        if self.requested_mode in ("truecolor", "256"):
            return self.requested_mode
        color_system = self.console.color_system
        return "truecolor" if color_system == "truecolor" else "256"

    # ------------------------------------------------------------------ data

    def _idle_label(self) -> str:
        if self.mode == "daily":
            return f"daily · {self.day.upper()}"
        if self.mode == "genre":
            return f"genre · {GENRE_KEYS[self.genre_index]}"
        if self.mode == "finished":
            return "finished"
        return f'search · "{self.query_text}"'

    def _start_list(self) -> None:
        self.query_one("#status", Loading).start(f"loading {self._idle_label()}")
        self.load_list()

    @work(thread=True, exclusive=True, group="list")
    def load_list(self) -> None:
        try:
            if self.mode == "daily":
                items = self.api.daily(self.day)
            elif self.mode == "genre":
                items, _ = self.api.by_genre(GENRE_KEYS[self.genre_index], 1)
            elif self.mode == "finished":
                items, _ = self.api.finished(1)
            else:
                items = self.api.search(self.query_text, limit=30)
        except Exception as exc:
            self.app.call_from_thread(self._fail, exc)
            return
        self.app.call_from_thread(self._populate, items)

    def _populate(self, items: List[Webtoon]) -> None:
        self.webtoons = items
        table = self.query_one("#toons", ToonTable)
        table.clear()
        for w in items:
            table.add_row(
                str(w.title_id),
                w.title,
                w.author or "-",
                format_rating(w.rating),
                str(w.episode_count) if w.episode_count else "-",
                w.status,
                w.notes or "-",
                key=str(w.title_id),
            )
        if items:
            table.move_cursor(row=0)
        else:
            self._clear_side(Text("no results", style="dim"))
        self.query_one("#status", Loading).show(
            Text(f"{len(items)} title(s) · {self._idle_label()}", style="dim")
        )

    @on(DataTable.RowSelected, "#toons")
    def _row_selected(self, _event: DataTable.RowSelected) -> None:
        self.action_open_toon()

    @on(DataTable.RowHighlighted, "#toons")
    def _row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        row = event.cursor_row
        if 0 <= row < len(self.webtoons):
            self.show_webtoon(self.webtoons[row])

    def show_webtoon(self, webtoon: Webtoon) -> None:
        self.query_one("#meta", Static).update(webtoon_meta(webtoon))
        poster = self.query_one("#poster", Loading)
        self._seq += 1
        if self.image_mode == "none" or not webtoon.thumbnail:
            poster.stop()
            return
        seq = self._seq
        poster.start(f"loading poster · {webtoon.title}")
        self._load_poster(webtoon.thumbnail, seq)

    @work(thread=True, exclusive=True, group="poster")
    def _load_poster(self, url: str, seq: int) -> None:
        try:
            art = render_image(
                self.api.image(url),
                POSTER_WIDTH,
                self.image_mode,
                style=self.image_style,
            )
        except NaverError as exc:
            self.call_from_thread(self._poster_failed, exc, seq)
            return
        except Exception:
            art = Text("")
        self.app.call_from_thread(self._set_poster, art, seq)

    def _poster_failed(self, error: NaverError, seq: int) -> None:
        if seq == self._seq:
            message = self.error_message("Browse poster", error)
            self._set_poster(Text(message, style="red"), seq)
            self.notify(message, severity="error")

    def _set_poster(self, art: Text, seq: int) -> None:
        if seq == self._seq:
            self.query_one("#poster", Loading).show(art)

    def _fail(self, error: Exception) -> None:
        message = self.error_message("Browse", error)
        self._clear_side(Text(message, style="red"))
        self.query_one("#status", Loading).show(Text(message, style="red"))
        self.notify(message, severity="error")

    def _clear_side(self, message: Text) -> None:
        self._seq += 1
        self.query_one("#poster", Loading).stop()
        self.query_one("#meta", Static).update(message)

    # -------------------------------------------------------------- actions

    def remember_network_error(self, operation: str, diagnosis: str) -> str:
        self._last_network_error = f"{operation}: {diagnosis}\nRun wt doctor for a connection check."
        return f"{operation}: {diagnosis}. Run wt doctor (F2 for details)."

    def error_message(self, operation: str, error: Exception) -> str:
        if isinstance(error, NaverError):
            if error.diagnostic is not None:
                return self.remember_network_error(operation, str(error.diagnostic))
            return f"{operation}: {error}"
        return f"{operation} failed."

    def action_network_details(self) -> None:
        if self._last_network_error is not None:
            self.push_screen(NetworkDetailsScreen(self._last_network_error))
        else:
            self.notify("No network failure recorded. Run wt doctor for a connection check.")

    def _update_mode_label(self) -> None:
        if self.mode == "daily":
            label = f"DAILY · {self.day.upper()}"
        elif self.mode == "genre":
            label = f"GENRE · {GENRE_KEYS[self.genre_index]}"
        elif self.mode == "finished":
            label = "FINISHED"
        else:
            label = f'SEARCH · "{self.query_text}"'
        self.query_one("#mode", Static).update(f"[bold]{label}[/]")
        self.sub_title = label

    def _switch(self, mode: str) -> None:
        self.mode = mode
        self._update_mode_label()
        self.query_one("#toons", ToonTable).clear()
        self._clear_side(Text("", style="dim"))
        self._start_list()

    def action_daily(self) -> None:
        self._switch("daily")

    def action_genre(self) -> None:
        self._switch("genre")

    def action_finished(self) -> None:
        self._switch("finished")

    def action_reload(self) -> None:
        self._start_list()

    def action_focus_search(self) -> None:
        self.query_one("#search", Input).focus()

    def action_blur(self) -> None:
        self.set_focus(None)

    def action_prev_filter(self) -> None:
        if self.mode == "daily":
            index = (DAY_KEYS.index(self.day) - 1) % len(DAY_KEYS)
            self.day = DAY_KEYS[index]
            self._switch("daily")
        elif self.mode == "genre":
            self.genre_index = (self.genre_index - 1) % len(GENRE_KEYS)
            self._switch("genre")

    def action_next_filter(self) -> None:
        if self.mode == "daily":
            index = (DAY_KEYS.index(self.day) + 1) % len(DAY_KEYS)
            self.day = DAY_KEYS[index]
            self._switch("daily")
        elif self.mode == "genre":
            self.genre_index = (self.genre_index + 1) % len(GENRE_KEYS)
            self._switch("genre")

    def action_open_toon(self) -> None:
        table = self.query_one("#toons", ToonTable)
        row = table.cursor_row
        if 0 <= row < len(self.webtoons):
            self.push_screen(EpisodeScreen(self.webtoons[row]))

    def action_open_browser(self) -> None:
        table = self.query_one("#toons", ToonTable)
        row = table.cursor_row
        if 0 <= row < len(self.webtoons):
            webbrowser.open(self.webtoons[row].url)

    def action_poster(self) -> None:
        table = self.query_one("#toons", ToonTable)
        row = table.cursor_row
        if 0 <= row < len(self.webtoons):
            webtoon = self.webtoons[row]
            if not webtoon.thumbnail:
                self.notify("no poster for this title", severity="warning")
                return
            self.push_screen(
                PosterScreen(
                    f"{webtoon.title}  #{webtoon.title_id}",
                    webtoon.thumbnail,
                    meta=webtoon,
                )
            )

    @on(Input.Submitted, "#search")
    def _search_submitted(self, event: Input.Submitted) -> None:
        text = event.value.strip()
        table = self.query_one("#toons", ToonTable)
        if not text:
            table.focus()
            return
        self.query_text = text
        self._switch("search")
        table.focus()

    def on_resize(self, event: Resize) -> None:
        try:
            self.query_one("#side").display = event.size.width >= 90
        except Exception:
            pass


def run_tui(
    api: NaverComic,
    image_mode: str = "auto",
    out: str = "out",
    workers: int = 8,
    image_style: str = "auto",
) -> None:
    WebtoonApp(
        api=api,
        image_mode=image_mode,
        out=out,
        workers=workers,
        image_style=image_style,
    ).run()
