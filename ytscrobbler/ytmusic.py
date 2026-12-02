import json
import os
from collections.abc import Collection

import ytmusicapi
from ytmusicapi.exceptions import YTMusicUserError

from ytscrobbler.errors import (
    ConfigError,
    FailureType,
    YTMusicAuthError,
    YTMusicFetchError,
)
from ytscrobbler.models import Track
from ytscrobbler.scrobble_utils import categorize_error, log_error, log_info

BROWSER_JSON_PATH = "browser.json"
MAX_BROWSER_SETUP_ATTEMPTS = 3

_AUTH_ARG = "'auth ytmusic'"


def _check_browser_json(filepath: str) -> None:
    with open(filepath, encoding="utf-8") as f:
        headers = json.load(f)
    if "SAPISIDHASH" not in headers.get("authorization", ""):
        raise YTMusicUserError(
            "browser.json has no valid 'authorization' header (SAPISIDHASH). "
            "Copy the request headers of a 'browse' request while signed in, "
            "making sure they include 'authorization'."
        )


def refresh_auth(filepath: str | None = None) -> None:
    if filepath is None:
        filepath = BROWSER_JSON_PATH
    log_info("Refresh YouTube Music credentials. To copy the request headers:")
    log_info("1. Go to https://music.youtube.com and sign in")
    log_info("2. Open Developer Tools (F12) -> Network tab, refresh the page")
    log_info("3. Select any 'browse' request to music.youtube.com")
    log_info("4. In 'Request Headers', select all and copy (must include 'cookie',")
    log_info("   'authorization' and 'x-goog-authuser')\n")

    for attempt in range(1, MAX_BROWSER_SETUP_ATTEMPTS + 1):
        try:
            ytmusicapi.setup(filepath=filepath)
            _check_browser_json(filepath)
        except (OSError, ValueError, YTMusicUserError) as e:
            remaining = MAX_BROWSER_SETUP_ATTEMPTS - attempt
            log_error(str(e))
            if remaining <= 0:
                raise ConfigError(
                    f"Could not update {filepath} after {MAX_BROWSER_SETUP_ATTEMPTS} attempts"
                )
            log_error(f"{remaining} attempt(s) left.")
            continue

        log_info(f"YouTube Music credentials saved to {filepath}")
        return


def handle_authentication_error(error: YTMusicAuthError) -> None:
    log_error(f"YouTube Music authentication failed: {error}")
    log_error("Your YouTube Music credentials appear to be expired or invalid.")
    log_error(
        f"Run this script with {_AUTH_ARG} and paste the request headers of a signed-in"
    )
    log_error("music.youtube.com 'browse' request when prompted.")


class YTMusicClient:
    def __init__(self, filepath: str | None = None) -> None:
        if filepath is None:
            filepath = BROWSER_JSON_PATH
        if not os.path.isfile(filepath):
            raise ConfigError(
                f"YouTube Music credentials not found: {filepath} does not exist. "
                f"Run this script with {_AUTH_ARG} to create it."
            )
        try:
            self._ytmusic = ytmusicapi.YTMusic(filepath)
        except (OSError, ValueError, YTMusicUserError) as e:
            raise ConfigError(
                f"Could not load YouTube Music credentials from {filepath}: {e}. "
                f"Run this script with {_AUTH_ARG} to refresh them."
            ) from e

    def get_history(self) -> Collection[Track]:
        try:
            raw_history = self._ytmusic.get_history()
        except Exception as error:
            failure_type = categorize_error(error)
            msg = f"Failed to fetch history: {error}"
            if failure_type == FailureType.AUTH:
                raise YTMusicAuthError(msg) from error
            raise YTMusicFetchError(msg) from error

        if raw_history is None:
            # Expired browser.json credentials: the endpoint answers with a
            # sign-in page instead of history, so get_history() returns None
            # without raising. Treat it as an auth failure.
            raise YTMusicAuthError("The history request returned no data.")

        return tuple(Track(h) for h in raw_history)
