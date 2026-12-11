import os
from collections.abc import Sequence
from typing import Any

import requests

from ytscrobbler import errors
from ytscrobbler.models import Listen, Track
from ytscrobbler.services.types import Service

API_BASE_URL = "https://api.listenbrainz.org"
SUBMIT_ENDPOINT = "/1/submit-listens"
REQUEST_TIMEOUT = 30
_MAX_LISTENS_PER_REQUEST = 500


class ListenBrainzClient:
    def __init__(
        self, token: str, id: str, name: str, api_base: str = API_BASE_URL
    ) -> None:
        self._token = token
        self._id = id
        self._name = name
        self._url = api_base.rstrip("/") + SUBMIT_ENDPOINT

    @property
    def id(self) -> str:
        return self._id

    @property
    def name(self) -> str:
        return self._name

    @property
    def batch_size(self) -> int:
        return _MAX_LISTENS_PER_REQUEST

    def is_authenticated(self) -> bool:
        return bool(self._token)

    def scrobble(self, plays: Sequence[Listen]) -> None:
        payload = {
            "listen_type": "import",
            "payload": [self._listen_payload(play) for play in plays],
        }

        try:
            response = requests.post(
                self._url,
                json=payload,
                headers={"Authorization": f"Token {self._token}"},
                timeout=REQUEST_TIMEOUT,
            )
        except requests.RequestException as e:
            raise errors.ListenBrainzError(
                f"{self.name}: failed to submit listens: {e}", client_name=self.name
            ) from e

        if response.status_code in (401, 403):
            raise errors.ListenBrainzAuthError(
                f"{self.name}: invalid token (HTTP {response.status_code})",
                client_name=self.name,
            )
        if not response.ok:
            raise errors.ListenBrainzError(
                f"{self.name}: HTTP {response.status_code}: {response.text[:200]}",
                client_name=self.name,
            )

    @staticmethod
    def _listen_payload(play: Listen) -> dict[str, Any]:
        track = Track(play["track"])
        return {
            "listened_at": play["timestamp"],
            "track_metadata": {
                "artist_name": track.artists[0].name,
                "track_name": track.title,
                "release_name": track.album.name,
                "additional_info": {"music_service": "music.youtube.com"},
            },
        }


def client_from_env() -> ListenBrainzClient | None:
    token = os.environ.get("LISTENBRAINZ_TOKEN")
    if not token:
        return None
    return ListenBrainzClient(token, id=Service.LISTENBRAINZ, name="ListenBrainz")
