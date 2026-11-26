"""Data models for Naver Webtoon API payloads."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional

BASE = "https://comic.naver.com"

DAYS = {
    "mon": "MONDAY",
    "tue": "TUESDAY",
    "wed": "WEDNESDAY",
    "thu": "THURSDAY",
    "fri": "FRIDAY",
    "sat": "SATURDAY",
    "sun": "SUNDAY",
}

DAY_ALIASES = {
    "monday": "mon",
    "tuesday": "tue",
    "wednesday": "wed",
    "thursday": "thu",
    "friday": "fri",
    "saturday": "sat",
    "sunday": "sun",
    "senin": "mon",
    "selasa": "tue",
    "rabu": "wed",
    "kamis": "thu",
    "jumat": "fri",
    "sabtu": "sat",
    "minggu": "sun",
}

GENRES = {
    "pure": "PURE",
    "romance": "PURE",
    "love": "PURE",
    "fantasy": "FANTASY",
    "action": "ACTION",
    "daily": "DAILY",
    "slice": "DAILY",
    "slice-of-life": "DAILY",
    "slice_of_life": "DAILY",
    "thrill": "THRILL",
    "thriller": "THRILL",
    "comic": "COMIC",
    "comedy": "COMIC",
    "gag": "COMIC",
    "historical": "HISTORICAL",
    "history": "HISTORICAL",
    "martial": "HISTORICAL",
    "drama": "DRAMA",
    "sensibility": "SENSIBILITY",
    "emotion": "SENSIBILITY",
    "sports": "SPORTS",
}

GENRE_LABELS = {
    "PURE": "romance",
    "FANTASY": "fantasy",
    "ACTION": "action",
    "DAILY": "daily",
    "THRILL": "thriller",
    "COMIC": "comedy",
    "HISTORICAL": "historical",
    "DRAMA": "drama",
    "SENSIBILITY": "emotion",
    "SPORTS": "sports",
}


def _author_from_artists(artists: Any) -> str:
    if not artists:
        return ""
    names = [a.get("name", "") for a in artists if isinstance(a, dict) and a.get("name")]
    return ", ".join(names)


def _tags(raw: Any) -> List[str]:
    out: List[str] = []
    for tag in raw or []:
        if isinstance(tag, dict):
            name = tag.get("tagName") or tag.get("description")
            if name:
                out.append(str(name))
    return out


@dataclass
class Webtoon:
    title_id: int
    title: str
    author: str = ""
    thumbnail: str = ""
    synopsis: str = ""
    rating: Optional[float] = None
    episode_count: Optional[int] = None
    finished: bool = False
    adult: bool = False
    rest: bool = False
    up: bool = False
    new: bool = False
    level: str = "WEBTOON"
    schedule: str = ""
    tags: List[str] = field(default_factory=list)
    favorite_count: Optional[int] = None
    age_rating: str = ""
    first_episode: Optional[int] = None
    section: str = ""

    @property
    def url(self) -> str:
        return f"{BASE}/webtoon/list?titleId={self.title_id}"

    @property
    def status(self) -> str:
        if self.finished:
            return "completed"
        if self.rest:
            return "hiatus"
        return "ongoing"

    @property
    def notes(self) -> str:
        flags = []
        if self.adult:
            flags.append("19+")
        if self.new:
            flags.append("NEW")
        if self.up:
            flags.append("UP")
        if self.level and self.level != "WEBTOON":
            flags.append(self.level.replace("_", " ").title())
        return " ".join(flags)

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["url"] = self.url
        d["status"] = self.status
        return d

    @classmethod
    def from_search(cls, raw: Dict[str, Any], section: str = "") -> "Webtoon":
        return cls(
            title_id=int(raw.get("titleId") or raw.get("contentId") or 0),
            title=raw.get("titleName") or "",
            author=raw.get("displayAuthor") or _author_from_artists(raw.get("communityArtists")),
            thumbnail=raw.get("thumbnailUrl") or "",
            synopsis=raw.get("synopsis") or "",
            episode_count=raw.get("articleTotalCount"),
            finished=bool(raw.get("finished")),
            adult=bool(raw.get("adult") or raw.get("nineteen")),
            rest=bool(raw.get("rest")),
            up=bool(raw.get("up")),
            new=bool(raw.get("new")),
            level=raw.get("webtoonLevelCode") or "WEBTOON",
            schedule=raw.get("publishDescription") or "",
            tags=_tags(raw.get("tagList")) + _tags(raw.get("genreList")),
            section=section,
        )

    @classmethod
    def from_list(cls, raw: Dict[str, Any]) -> "Webtoon":
        return cls(
            title_id=int(raw.get("titleId") or 0),
            title=raw.get("titleName") or "",
            author=raw.get("author") or _author_from_artists(raw.get("writers")),
            thumbnail=raw.get("thumbnailUrl") or "",
            rating=raw.get("starScore"),
            finished=bool(raw.get("finish") or raw.get("finished")),
            adult=bool(raw.get("adult")),
            rest=bool(raw.get("rest")),
            up=bool(raw.get("up")),
            new=bool(raw.get("new")),
            schedule=raw.get("publishDescription") or "",
        )

    @classmethod
    def from_info(cls, raw: Dict[str, Any]) -> "Webtoon":
        first = raw.get("firstArticle") or {}
        return cls(
            title_id=int(raw.get("titleId") or 0),
            title=raw.get("titleName") or "",
            author=_author_from_artists(raw.get("communityArtists")),
            thumbnail=raw.get("posterThumbnailUrl") or raw.get("thumbnailUrl") or "",
            synopsis=raw.get("synopsis") or "",
            finished=bool(raw.get("finished")),
            adult=bool((raw.get("age") or {}).get("type") == "RATE_19"),
            rest=bool(raw.get("rest")),
            level=raw.get("webtoonLevelCode") or "WEBTOON",
            schedule=raw.get("publishDescription") or "",
            tags=_tags(raw.get("curationTagList")),
            favorite_count=raw.get("favoriteCount"),
            age_rating=(raw.get("age") or {}).get("description") or "",
            first_episode=first.get("no"),
        )


@dataclass
class Episode:
    no: int
    subtitle: str = ""
    thumbnail: str = ""
    rating: Optional[float] = None
    date: str = ""
    charge: bool = False
    locked: bool = False
    volume_no: Optional[int] = None

    def url_for(self, title_id: int) -> str:
        return f"{BASE}/webtoon/detail?titleId={title_id}&no={self.no}"

    @property
    def state(self) -> str:
        if self.charge:
            return "paid"
        if self.locked:
            return "locked"
        return ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_api(cls, raw: Dict[str, Any]) -> "Episode":
        return cls(
            no=int(raw.get("no") or 0),
            subtitle=raw.get("subtitle") or "",
            thumbnail=raw.get("thumbnailUrl") or "",
            rating=raw.get("starScore"),
            date=raw.get("serviceDateDescription") or "",
            charge=bool(raw.get("charge")),
            locked=bool(raw.get("thumbnailLock")),
            volume_no=raw.get("volumeNo"),
        )
