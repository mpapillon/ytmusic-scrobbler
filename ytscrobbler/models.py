import copy
from dataclasses import dataclass
from typing import Any, Literal, TypedDict, cast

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


class ServiceStatusDict(TypedDict, total=False):
    processed_at: str | None
    error: str | None


@dataclass
class Scrobble:
    json: dict[str, Any]

    def __init__(self, json: dict[str, Any] | None = None) -> None:
        self.json = {} if json is None else copy.deepcopy(json)

    @property
    def track(self) -> Track:
        track: dict[str, Any] = self.json.get("track", {})
        return Track(track)

    @track.setter
    def track(self, value: Track):
        self.json["track"] = value.json

    @property
    def video_id(self) -> str:
        return self.track.video_id

    @property
    def max_array_position(self) -> int | None:
        return self.json.get("max_array_position")

    @max_array_position.setter
    def max_array_position(self, value: int | None):
        self.json["max_array_position"] = value

    @property
    def array_position(self) -> int | None:
        return self.json.get("array_position")

    @array_position.setter
    def array_position(self, value: int):
        self.json["array_position"] = value

    @property
    def timestamp(self) -> int | None:
        return self.json.get("timestamp")

    @timestamp.setter
    def timestamp(self, value: int):
        self.json["timestamp"] = value

    @property
    def services(self) -> dict[str, ServiceStatusDict]:
        return cast(
            "dict[str, ServiceStatusDict]", self.json.setdefault("services", {})
        )

    def service(self, name: str) -> ServiceStatusDict:
        return self.services.setdefault(name, {})
