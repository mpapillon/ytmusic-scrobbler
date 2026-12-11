import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from collections.abc import Sequence
from contextlib import redirect_stdout
from datetime import datetime
from io import StringIO
from pathlib import Path
from typing import Any, cast

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ytscrobbler.collector import ListenCollector
from ytscrobbler.errors import AuthError, LastFmError, PendingListensError
from ytscrobbler.models import Listen, PendingListen, Track
from ytscrobbler.scrobbler import Scrobbler
from ytscrobbler.services.types import ServiceProtocol
from ytscrobbler.store import DataStore
from ytscrobbler.ytmusic import YTMusicClient

UNTIL = datetime(2026, 12, 8, 18, 0)
NOW = int(UNTIL.timestamp())


def make_track(video_id: str, played: str = "Today") -> Track:
    return Track(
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


def pending(video_id: str, attempts: int = 1) -> PendingListen:
    return {
        "track": make_track(video_id).json,
        "timestamp": NOW - 7200,
        "attempts": attempts,
        "error": "(code: NETWORK) timeout",
    }


class FakeLastFm:
    id = "lastfm"
    name = "Last.fm"

    def __init__(self, batch_size: int = 50) -> None:
        self.batch_size = batch_size
        self.calls: list[list[str]] = []
        self.error: Exception | None = None

    def is_authenticated(self) -> bool:
        return True

    def scrobble(self, plays: Sequence[Listen]) -> None:
        self.calls.append([Track(p["track"]).video_id for p in plays])
        if self.error is not None:
            raise self.error


class FakeYTMusic:
    def __init__(self, tracks: list[Track]) -> None:
        self.tracks = tracks

    def get_history(self) -> list[Track]:
        return self.tracks


class ScrobblerTestCase(unittest.TestCase):
    def setUp(self) -> None:
        stack = contextlib.ExitStack()
        stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
        self.addCleanup(stack.close)
        self._dir = tempfile.TemporaryDirectory()
        self.path = Path(self._dir.name) / "data.json"
        self.lastfm = FakeLastFm()

    def tearDown(self) -> None:
        self._dir.cleanup()

    def store(self, data: dict[str, Any] | None = None) -> DataStore:
        if data is not None:
            self.path.write_text(json.dumps(data))
        return DataStore(self.path)

    def scrobbler(self, store: DataStore, dry_run: bool = False) -> Scrobbler:
        return Scrobbler(store, cast(ServiceProtocol, self.lastfm), dry_run=dry_run)

    def collector(
        self, store: DataStore, tracks: list[Track], dry_run: bool = False
    ) -> ListenCollector:
        ytm = cast(YTMusicClient, FakeYTMusic(tracks))
        return ListenCollector(store, ytm, dry_run=dry_run)

    def run_with(
        self,
        store: DataStore,
        tracks: list[Track],
        dry_run: bool = False,
    ) -> None:
        # Same wiring as commands.sync, but leaves exceptions observable so the
        # tests can assert on ScrobblerError subclasses.
        scrobbler = self.scrobbler(store, dry_run)
        scrobbler.require_auth()
        listens = self.collector(store, tracks, dry_run).collect(UNTIL)
        scrobbler.enqueue(listens)
        scrobbler.scrobble()

    def saved(self) -> dict[str, Any]:
        return json.loads(self.path.read_text())

    def known(self, *video_ids: str) -> dict[str, Any]:
        """A store from a previous run today, knowing these tracks."""
        return {
            "last_fetch_at": NOW - 3600,
            "positions": {video_id: i + 1 for i, video_id in enumerate(video_ids)},
        }


class TestScrobble(ScrobblerTestCase):
    def test_new_listens_are_saved_before_sending(self):
        store = self.store(self.known())
        original_scrobble = self.lastfm.scrobble

        def check_saved(plays: Sequence[Listen]) -> None:
            saved = self.saved()
            self.assertEqual(saved["last_fetch_at"], NOW)
            self.assertEqual(
                [p["track"]["videoId"] for p in saved["pending"]["lastfm"]], ["new"]
            )
            original_scrobble(plays)

        self.lastfm.scrobble = check_saved  # type: ignore[method-assign]

        self.run_with(store, [make_track("new")])

        self.assertEqual(self.lastfm.calls, [["new"]])

    def test_auth_error_stops_scrobbling(self):
        self.lastfm = FakeLastFm(batch_size=1)
        self.lastfm.error = AuthError("Invalid session key")
        store = self.store({"pending": {"lastfm": [pending("a"), pending("b")]}})

        with self.assertRaises(AuthError) as ctx:
            self.scrobbler(store).scrobble()

        self.assertEqual(ctx.exception.failure_type.exit_code, 77)
        self.assertEqual(self.lastfm.calls, [["a"]])
        self.assertEqual(len(self.saved()["pending"]["lastfm"]), 2)

    def test_dry_run_shows_queued_and_new_listens(self):
        data = {**self.known(), "pending": {"lastfm": [pending("old")]}}
        store = self.store(data)
        out = StringIO()

        with redirect_stdout(out):
            self.run_with(store, [make_track("new")], dry_run=True)

        self.assertIn('"Title old"', out.getvalue())
        self.assertIn('"Title new"', out.getvalue())
        self.assertIn("2 listens would be scrobbled", out.getvalue())
        self.assertEqual(self.saved(), data)

    def test_successful_batch_leaves_the_queue(self):
        store = self.store({"pending": {"lastfm": [pending("ok"), pending("too-old")]}})

        self.scrobbler(store).scrobble()

        self.assertEqual(self.lastfm.calls, [["ok", "too-old"]])
        self.assertEqual(len(self.saved()["pending"]["lastfm"]), 0)

    def test_failed_batches_stay_queued_others_are_sent(self):
        self.lastfm = FakeLastFm(batch_size=1)
        store = self.store({"pending": {"lastfm": [pending("a"), pending("b")]}})
        original_scrobble = self.lastfm.scrobble

        def flaky(plays: Sequence[Listen]) -> None:
            if Track(plays[0]["track"]).video_id == "a":
                self.lastfm.calls.append(["a"])
                raise LastFmError("Service Offline")
            original_scrobble(plays)

        self.lastfm.scrobble = flaky  # type: ignore[method-assign]

        with self.assertRaises(PendingListensError):
            self.scrobbler(store).scrobble()

        self.assertEqual(self.lastfm.calls, [["a"], ["b"]])
        [listen] = self.saved()["pending"]["lastfm"]
        self.assertEqual(listen["track"]["videoId"], "a")
        self.assertEqual(listen["attempts"], 2)

    def test_failed_middle_batch_does_not_requeue_sent_ones(self):
        self.lastfm = FakeLastFm(batch_size=1)
        queue = [pending("a"), pending("b"), pending("c")]
        store = self.store({"pending": {"lastfm": queue}})
        original_scrobble = self.lastfm.scrobble

        def flaky(plays: Sequence[Listen]) -> None:
            if Track(plays[0]["track"]).video_id == "b":
                self.lastfm.calls.append(["b"])
                raise LastFmError("Service Offline")
            original_scrobble(plays)

        self.lastfm.scrobble = flaky  # type: ignore[method-assign]

        with self.assertRaises(PendingListensError):
            self.scrobbler(store).scrobble()

        self.assertEqual(self.lastfm.calls, [["a"], ["b"], ["c"]])
        self.assertEqual(
            [p["track"]["videoId"] for p in self.saved()["pending"]["lastfm"]], ["b"]
        )

    def test_empty_queue_is_a_success(self):
        store = self.store({})

        self.scrobbler(store).scrobble()

        self.assertEqual(self.lastfm.calls, [])


if __name__ == "__main__":
    unittest.main()
