from collections.abc import Sequence
from enum import StrEnum
from typing import Protocol

from ytscrobbler.models import Listen


class Service(StrEnum):
    LASTFM = "lastfm"
    LISTENBRAINZ = "listenbrainz"
    KOITO = "koito"

    @classmethod
    def list(cls) -> tuple[str, ...]:
        return tuple(e for e in cls)


class ServiceProtocol(Protocol):
    @property
    def id(self) -> str: ...

    @property
    def name(self) -> str: ...

    @property
    def batch_size(self) -> int: ...

    def is_authenticated(self) -> bool: ...
    def scrobble(self, plays: Sequence[Listen]) -> None: ...
