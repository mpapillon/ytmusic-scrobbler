import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ytscrobbler import models
from ytscrobbler.store import DataStore

UNTIL = datetime(2026, 12, 8, 18, 0)
NOW = int(UNTIL.timestamp())


def make_track(video_id: str, played: str = "Today") -> models.Track:
    return models.Track(
        {
            "videoId": video_id,
            "title": f"Title {video_id}",
            "artists": [{"name": "Artist"}],
            "album": {"name": "Album"},
            "videoType": "MUSIC_VIDEO_TYPE_ATV",
            "played": played,
            "duration_seconds": 60,
        }
    )


def pending(video_id: str, attempts: int = 1) -> models.PendingListen:
    return {
        "track": make_track(video_id).json,
        "timestamp": NOW - 7200,
        "attempts": attempts,
        "error": "(code: NETWORK) timeout",
    }


def video_ids(listens: Sequence[models.Listen]) -> list[str]:
    return [models.Track(listen["track"]).video_id for listen in listens]


class FakeService:
    def __init__(
        self,
        id: str = "lastfm",
        name: str = "Last.fm",
        batch_size: int = 50,
        authenticated: bool = True,
    ) -> None:
        self.id = id
        self.name = name
        self.batch_size = batch_size
        self.authenticated = authenticated
        self.calls: list[list[str]] = []
        self.error: Exception | None = None

    def is_authenticated(self) -> bool:
        return self.authenticated

    def scrobble(self, plays: Sequence[models.Listen]) -> None:
        self.calls.append(video_ids(plays))
        if self.error is not None:
            raise self.error


class FakeYTMusic:
    def __init__(self, tracks: list[models.Track] | None = None) -> None:
        self.tracks = tracks or []
        self.error: Exception | None = None

    def get_history(self) -> list[models.Track]:
        if self.error is not None:
            raise self.error
        return self.tracks


class StoreTestCase(unittest.TestCase):
    """Silences output and provides a temporary data.json."""

    def setUp(self) -> None:
        stack = contextlib.ExitStack()
        stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
        self.addCleanup(stack.close)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "data.json"

    def store(self, data: dict[str, Any] | None = None) -> DataStore:
        if data is not None:
            self.path.write_text(json.dumps(data))
        return DataStore(self.path)

    def saved(self) -> dict[str, Any]:
        return json.loads(self.path.read_text())

    def saved_queue(self, service_id: str) -> list[str]:
        return video_ids(self.saved().get("pending", {}).get(service_id, []))

    @staticmethod
    def known(*video_ids: str) -> dict[str, Any]:
        """A store from a previous run today, knowing these tracks."""
        return {
            "last_fetch_at": NOW - 3600,
            "positions": {video_id: i + 1 for i, video_id in enumerate(video_ids)},
        }
