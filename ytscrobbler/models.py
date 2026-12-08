from dataclasses import dataclass
from typing import Literal, TypedDict

from ytmusicapi.type_alias import JsonDict


@dataclass(frozen=True, slots=True)
class Artist:
    json: JsonDict

    @property
    def id(self) -> str:
        return self.json.get("id") or ""

    @property
    def name(self) -> str:
        return self.json.get("name") or ""


@dataclass(frozen=True, slots=True)
class Album:
    json: JsonDict

    @property
    def id(self) -> str:
        return self.json.get("id") or ""

    @property
    def name(self) -> str:
        return self.json.get("name") or ""


@dataclass(frozen=True, slots=True)
class Track:
    json: JsonDict

    @property
    def video_id(self) -> str:
        return self.json.get("videoId") or ""

    @property
    def title(self) -> str:
        return self.json.get("title") or ""

    @property
    def artists(self) -> list[Artist]:
        artists: list[JsonDict] = self.json.get("artists") or []
        return [Artist(a) for a in artists]

    @property
    def artist(self) -> str:
        # deprecated, should be unsued
        return self.artists[0].name

    @property
    def album(self) -> Album:
        return Album(self.json.get("album") or {})

    @property
    def played(self) -> str:
        return self.json.get("played") or ""

    @property
    def duration_seconds(self) -> int:
        value = self.json.get("duration_seconds")
        return int(value) if isinstance(value, (int, float)) else 0

    @property
    def video_type(self) -> str:
        return self.json.get("videoType") or ""

    @property
    def is_regular_track(self) -> bool:
        return self.video_type.startswith("MUSIC_VIDEO_TYPE_") and not any(
            a.name.endswith(" - Topic") for a in self.artists
        )

    @property
    def was_played_today(self) -> bool:
        return self.played.lower() == "today"


@dataclass(frozen=True, slots=True)
class TrackToScrobble:
    track: Track
    position: int
    reason: Literal[
        "calibration",
        "new_song",
        "reproduction",
        "position_update",
        "skipped",
    ]
    previous_position: int | None = None

    @property
    def should_scrobble(self) -> bool:
        return self.reason in ["new_song", "reproduction"]


class Listen(TypedDict):
    """A play to send to a scrobbling service."""

    track: JsonDict
    timestamp: int


class PendingListen(Listen):
    """A listen waiting in the retry queue of a service."""

    attempts: int
    error: str | None
