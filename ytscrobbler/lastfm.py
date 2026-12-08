import hashlib
import os
import re
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import requests

from ytscrobbler.errors import ConfigError, LastFmAuthError, LastFmError
from ytscrobbler.models import Listen, Track
from ytscrobbler.scrobble_utils import log_info

API_URL = "https://ws.audioscrobbler.com/2.0/"
AUTH_URL = "https://www.last.fm/api/auth/"
REQUEST_TIMEOUT = 30
# track.scrobble accepts at most 50 tracks per request
MAX_SCROBBLE_BATCH = 50

AUTH_POLL_INTERVAL = 5
AUTH_TIMEOUT = 5 * 60

# auth.getSession: "This token has not been authorized"
ERROR_TOKEN_NOT_AUTHORIZED = "14"
AUTH_ERROR_CODES = frozenset({"4", "9", "10", ERROR_TOKEN_NOT_AUTHORIZED, "26"})

_SANITIZE_REPLACEMENTS = {
    "…": "...",  # ellipsis
    "–": "-",  # en dash
    "—": "-",  # em dash
    "‘": "'",  # left single quotation mark
    "’": "'",  # right single quotation mark
    "“": '"',  # left double quotation mark
    "”": '"',  # right double quotation mark
}


def _sanitize(s: str) -> str:
    """Sanitize a string for the Last.fm API."""
    s = re.sub(r"\\u([0-9A-Fa-f]{4})", lambda m: chr(int(m.group(1), 16)), s)
    for old, new in _SANITIZE_REPLACEMENTS.items():
        s = s.replace(old, new)
    return re.sub(r"[\u0000-\u001F\u007F￾￿]", "", s)


@dataclass(frozen=True, slots=True)
class ScrobbleResult:
    accepted: bool
    corrected_track: str | None = None
    corrected_artist: str | None = None
    ignored_message: str | None = None

    @property
    def is_corrected(self) -> bool:
        return self.corrected_track is not None or self.corrected_artist is not None


def _corrected(node: dict[str, Any] | None) -> str | None:
    if not node or str(node.get("corrected", "0")) == "0":
        return None
    return node.get("#text", "")


class LastFmClient:
    def __init__(
        self, api_key: str, secret_key: str, session_key: str | None = None
    ) -> None:
        self._api_key = api_key
        self._secret_key = secret_key
        self.session_key = session_key

    @property
    def id(self) -> str:
        return "lastfm"

    @property
    def name(self) -> str:
        return "Last.fm"

    @property
    def batch_size(self) -> int:
        return MAX_SCROBBLE_BATCH

    @property
    def is_authenticated(self) -> bool:
        return self.session_key is not None

    def _sign(self, params: dict[str, str]) -> str:
        payload = "".join(k + params[k] for k in sorted(params)) + self._secret_key
        return hashlib.md5(payload.encode("utf8")).hexdigest()

    def _call(
        self, method: str, params: dict[str, str], with_session: bool = True
    ) -> dict[str, Any]:
        data = {"method": method, "api_key": self._api_key, **params}
        if with_session:
            if self.session_key is None:
                raise LastFmAuthError(
                    f"Last.fm {method} requires an authenticated session"
                )
            data["sk"] = self.session_key
        data["api_sig"] = self._sign(data)
        data["format"] = "json"

        response = requests.post(API_URL, data, timeout=REQUEST_TIMEOUT)
        try:
            payload = response.json()
        except ValueError as e:
            raise LastFmError(
                f"Last.fm {method} returned an invalid response: {response.text}"
            ) from e
        if not isinstance(payload, dict):
            raise LastFmError(
                f"Last.fm {method} returned an unexpected response: {response.text}"
            )

        if "error" in payload:
            message = payload.get("message") or response.text
            err_code = str(payload["error"])
            if err_code in AUTH_ERROR_CODES:
                raise LastFmAuthError(
                    f"Last.fm {method} failed: {message}", code=err_code
                )
            raise LastFmError(f"Last.fm {method} failed: {message}", code=err_code)
        return payload

    def get_token(self) -> str:
        token = self._call("auth.getToken", {}, with_session=False).get("token")
        if not token:
            raise LastFmError("Last.fm auth.getToken returned no token")
        return token

    def auth_url(self, token: str) -> str:
        return f"{AUTH_URL}?api_key={self._api_key}&token={token}"

    def get_session(self, token: str) -> str | None:
        try:
            payload = self._call(
                "auth.getSession", {"token": token}, with_session=False
            )
        except LastFmAuthError as e:
            if e.code == ERROR_TOKEN_NOT_AUTHORIZED:
                return None
            raise
        key = (payload.get("session") or {}).get("key")
        if not key:
            raise LastFmError("Last.fm auth.getSession returned no session key")
        return key

    def scrobble(self, plays: Sequence[Listen]) -> list[ScrobbleResult]:
        if len(plays) > self.batch_size:
            raise ValueError(
                f"Last.fm accepts at most {self.batch_size} scrobbles per request, "
                f"got {len(plays)}"
            )

        params: dict[str, str] = {}
        for i, play in enumerate(plays):
            track = Track(play["track"])
            params[f"timestamp[{i}]"] = str(play["timestamp"])
            params[f"track[{i}]"] = _sanitize(track.title)
            params[f"artist[{i}]"] = _sanitize(track.artists[0].name)
            params[f"album[{i}]"] = _sanitize(track.album.name)

        payload = self._call("track.scrobble", params)

        entries = (payload.get("scrobbles") or {}).get("scrobble")
        # A single scrobble comes back as an object, several as a list
        if isinstance(entries, dict):
            entries = [entries]
        if not isinstance(entries, list) or len(entries) != len(plays):
            raise LastFmError(
                f"Last.fm track.scrobble returned {len(entries or [])} results "
                f"for {len(plays)} plays"
            )

        return [_scrobble_result(entry) for entry in entries]


def _scrobble_result(entry: dict[str, Any]) -> ScrobbleResult:
    ignored = entry.get("ignoredMessage") or {}
    return ScrobbleResult(
        accepted=str(ignored.get("code", "0")) == "0",
        corrected_track=_corrected(entry.get("track")),
        corrected_artist=_corrected(entry.get("artist")),
        ignored_message=ignored.get("#text") or None,
    )


def authenticate(client: LastFmClient) -> str:
    token = client.get_token()
    url = client.auth_url(token)

    log_info(
        "\nLast.fm authorization required. Open this URL and approve access:\n"
        f"\n    {url}\n\n"
        f"Waiting up to {AUTH_TIMEOUT // 60} minutes for approval...\n"
    )

    for _ in range(AUTH_TIMEOUT // AUTH_POLL_INTERVAL):
        session_key = client.get_session(token)
        if session_key is not None:
            client.session_key = session_key
            log_info("Last.fm authorization successful.")
            return session_key
        time.sleep(AUTH_POLL_INTERVAL)

    raise LastFmError(
        f"Timed out after {AUTH_TIMEOUT // 60} minutes waiting for Last.fm "
        f"authorization. Open {url} and approve access, then rerun."
    )


def client_from_env(session_key: str | None = None) -> LastFmClient:
    api_key = os.environ.get("LAST_FM_API")
    api_secret = os.environ.get("LAST_FM_API_SECRET")
    if not api_key or not api_secret:
        raise ConfigError(
            "Missing LAST_FM_API or LAST_FM_API_SECRET environment variables"
        )
    return LastFmClient(api_key, api_secret, session_key)
