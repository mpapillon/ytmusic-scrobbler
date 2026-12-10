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
from ytscrobbler.lastfm import LastFmClient, ScrobbleResult
from ytscrobbler.models import Listen, PendingListen, Track
from ytscrobbler.scrobble_utils import start_of_day
from ytscrobbler.scrobbler import Scrobbler
from ytscrobbler.store import DataStore
from ytscrobbler.sync import sync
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
    is_authenticated = True

    def __init__(self, batch_size: int = 50) -> None:
        self.batch_size = batch_size
        self.calls: list[list[str]] = []
        self.error: Exception | None = None
        self.rejected: set[str] = set()

    def scrobble(self, plays: Sequence[Listen]) -> list[ScrobbleResult]:
        ids = [Track(p["track"]).video_id for p in plays]
        self.calls.append(ids)
        if self.error is not None:
            raise self.error
        return [
            ScrobbleResult(accepted=False, ignored_message="Timestamp too old")
            if video_id in self.rejected
            else ScrobbleResult(accepted=True)
            for video_id in ids
        ]


def timestamps_by_id(listens: Sequence[Listen]) -> dict[str, int]:
    return {Track(l["track"]).video_id: l["timestamp"] for l in listens}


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
        return Scrobbler(store, cast(LastFmClient, self.lastfm), dry_run=dry_run)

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
        sync(
            self.collector(store, tracks, dry_run),
            self.scrobbler(store, dry_run),
            UNTIL,
        )

    def saved(self) -> dict[str, Any]:
        return json.loads(self.path.read_text())

    def known(self, *video_ids: str) -> dict[str, Any]:
        """A store from a previous run today, knowing these tracks."""
        return {
            "last_fetch_at": NOW - 3600,
            "positions": {video_id: i + 1 for i, video_id in enumerate(video_ids)},
        }


class TestRun(ScrobblerTestCase):
    def test_new_listens_are_sent_and_state_saved(self):
        store = self.store(self.known("old"))

        self.run_with(store, [make_track("new"), make_track("old")])

        self.assertEqual(self.lastfm.calls, [["new"]])
        saved = self.saved()
        self.assertEqual(saved["positions"], {"new": 1, "old": 2})
        self.assertEqual(saved["last_fetch_at"], NOW)
        self.assertEqual(len(self.saved()["pending"]["lastfm"]), 0)

    def test_failed_listens_are_queued_and_fetch_still_advances(self):
        store = self.store(self.known())
        self.lastfm.error = LastFmError("Service Offline")

        with self.assertRaises(PendingListensError) as ctx:
            self.run_with(store, [make_track("new")])

        self.assertEqual(ctx.exception.failure_type.exit_code, 75)
        saved = self.saved()
        self.assertEqual(saved["last_fetch_at"], NOW)
        [listen] = saved["pending"]["lastfm"]
        self.assertEqual(listen["track"]["videoId"], "new")
        self.assertEqual(listen["attempts"], 1)
        self.assertIn("Service Offline", listen["error"])

    def test_queued_listens_are_resent_with_new_ones(self):
        store = self.store({**self.known(), "pending": {"lastfm": [pending("old")]}})

        self.run_with(store, [make_track("new")])

        self.assertEqual(self.lastfm.calls, [["old", "new"]])
        self.assertEqual(len(self.saved()["pending"]["lastfm"]), 0)

    def test_new_listens_are_saved_before_sending(self):
        store = self.store(self.known())
        original_scrobble = self.lastfm.scrobble

        def check_saved(plays: Sequence[Listen]) -> list[ScrobbleResult]:
            saved = self.saved()
            self.assertEqual(saved["last_fetch_at"], NOW)
            self.assertEqual(
                [p["track"]["videoId"] for p in saved["pending"]["lastfm"]], ["new"]
            )
            return original_scrobble(plays)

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

    def test_dry_run_writes_nothing(self):
        store = self.store(self.known())

        self.run_with(store, [make_track("new")], dry_run=True)

        self.assertEqual(self.lastfm.calls, [])
        self.assertEqual(self.saved(), self.known())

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


class TestCollector(ScrobblerTestCase):
    def test_collect_updates_state_without_saving(self):
        store = self.store(self.known("old"))

        listens = self.collector(store, [make_track("new"), make_track("old")]).collect(
            UNTIL
        )

        self.assertEqual([Track(l["track"]).video_id for l in listens], ["new"])
        self.assertEqual(self.lastfm.calls, [])
        self.assertEqual(store.data.get("last_fetch_at"), NOW)
        self.assertEqual(store.data.get("positions"), {"new": 1, "old": 2})
        self.assertNotIn("pending", store.data)
        self.assertEqual(self.saved(), self.known("old"))

    def test_first_run_only_calibrates(self):
        store = self.store({})

        listens = self.collector(store, [make_track("a"), make_track("b")]).collect(
            UNTIL
        )

        self.assertEqual(listens, [])
        self.assertEqual(store.data.get("positions"), {"a": 1, "b": 2})

    def test_first_run_of_the_day_scrobbles_new_plays(self):
        yesterday = start_of_day(NOW) - 600
        store = self.store({"last_fetch_at": yesterday, "positions": {"old": 1}})

        listens = self.collector(store, [make_track("new")]).collect(UNTIL)

        self.assertEqual([Track(l["track"]).video_id for l in listens], ["new"])

    def test_listens_played_before_midnight_are_not_lost(self):
        last_fetch = start_of_day(NOW) - 7200
        store = self.store({"last_fetch_at": last_fetch, "positions": {"a": 1}})
        history = [
            make_track("c"),
            make_track("b", "Yesterday"),
            make_track("a", "Yesterday"),
        ]

        listens = self.collector(store, history).collect(UNTIL)

        self.assertCountEqual([Track(l["track"]).video_id for l in listens], ["c", "b"])

        timestamps = timestamps_by_id(listens)
        self.assertGreaterEqual(timestamps["b"], last_fetch)
        self.assertLess(timestamps["b"], start_of_day(NOW))
        self.assertGreaterEqual(timestamps["c"], start_of_day(NOW))
        self.assertLessEqual(timestamps["c"], NOW)

    def test_timestamps_do_not_depend_on_history_order(self):
        last_fetch = start_of_day(NOW) - 7200
        store = self.store({"last_fetch_at": last_fetch, "positions": {"a": 3}})
        history = [
            make_track("b", "Yesterday"),
            make_track("c"),
            make_track("a", "Yesterday"),
        ]

        timestamps = timestamps_by_id(self.collector(store, history).collect(UNTIL))

        self.assertLess(timestamps["b"], start_of_day(NOW))
        self.assertGreaterEqual(timestamps["c"], start_of_day(NOW))

    def test_runs_around_midnight_do_not_scrobble_twice(self):
        before = datetime(2026, 12, 7, 23, 0)
        store = self.store(
            {
                "last_fetch_at": int(before.timestamp()) - 3600,
                "positions": {"x": 1, "y": 2, "p": 3},
            }
        )
        history = [make_track("x"), make_track("y"), make_track("p", "Yesterday")]
        self.assertEqual(self.collector(store, history).collect(before), [])

        after = datetime(2026, 12, 8, 0, 30)
        history = [make_track("x", "Yesterday"), make_track("y", "Yesterday")]
        self.assertEqual(self.collector(store, history).collect(after), [])

        history = [make_track("z"), *history]
        listens = self.collector(store, history).collect(after)
        self.assertEqual([Track(l["track"]).video_id for l in listens], ["z"])

    def test_yesterday_plays_stay_before_midnight_after_a_recent_fetch(self):
        midnight = start_of_day(NOW)
        store = self.store({"last_fetch_at": NOW - 3600, "positions": {"k": 1}})
        history = [
            make_track("k"),
            make_track("u", "Yesterday"),
            make_track("v", "Yesterday"),
        ]

        timestamps = timestamps_by_id(self.collector(store, history).collect(UNTIL))

        self.assertEqual(set(timestamps), {"u", "v"})
        for ts in timestamps.values():
            self.assertLessEqual(ts, midnight)
            self.assertGreaterEqual(ts, midnight - 86400)

    def test_replay_across_midnight_is_scrobbled_once(self):
        last_fetch = start_of_day(NOW) - 7200
        store = self.store(
            {
                "last_fetch_at": last_fetch,
                "positions": {"w": 1, "x": 2, "y": 3, "z": 4, "a": 5},
            }
        )
        history = [
            make_track("a"),
            make_track("a", "Yesterday"),
            make_track("w", "Yesterday"),
            make_track("x", "Yesterday"),
            make_track("y", "Yesterday"),
            make_track("z", "Yesterday"),
        ]

        listens = self.collector(store, history).collect(UNTIL)

        self.assertEqual([Track(l["track"]).video_id for l in listens], ["a"])

    def test_empty_history_advances_last_fetch_and_resets_positions(self):
        # Yesterday's last track is also the first one played today
        yesterday = start_of_day(NOW) - 600
        store = self.store({"last_fetch_at": yesterday, "positions": {"a": 1}})

        self.assertEqual(self.collector(store, []).collect(UNTIL), [])

        saved = self.saved()
        self.assertEqual(saved["last_fetch_at"], yesterday)
        self.assertEqual(saved["positions"], {"a": 1})

        # Not a calibration run, and the stale position of "a" is not used
        listens = self.collector(store, [make_track("a")]).collect(UNTIL)
        self.assertEqual([Track(l["track"]).video_id for l in listens], ["a"])

    def test_empty_history_writes_nothing_on_dry_run(self):
        yesterday = start_of_day(NOW) - 600
        store = self.store({"last_fetch_at": yesterday, "positions": {"a": 1}})

        self.collector(store, [], dry_run=True).collect(UNTIL)

        self.assertEqual(
            self.saved(), {"last_fetch_at": yesterday, "positions": {"a": 1}}
        )

    def test_track_back_after_leaving_history_is_a_new_listen(self):
        store = self.store(self.known("kept", "gone"))

        listens = self.collector(store, [make_track("kept")]).collect(UNTIL)

        self.assertEqual(listens, [])
        self.assertEqual(store.data.get("positions"), {"kept": 1})

        listens = self.collector(
            store, [make_track("gone"), make_track("kept")]
        ).collect(UNTIL)

        self.assertEqual([Track(l["track"]).video_id for l in listens], ["gone"])


class TestScrobble(ScrobblerTestCase):
    def test_scrobbled_and_rejected_listens_leave_the_queue(self):
        self.lastfm.rejected = {"too-old"}
        store = self.store({"pending": {"lastfm": [pending("ok"), pending("too-old")]}})

        self.scrobbler(store).scrobble()

        self.assertEqual(self.lastfm.calls, [["ok", "too-old"]])
        self.assertEqual(len(self.saved()["pending"]["lastfm"]), 0)

    def test_failed_batches_stay_queued_others_are_sent(self):
        self.lastfm = FakeLastFm(batch_size=1)
        store = self.store({"pending": {"lastfm": [pending("a"), pending("b")]}})
        original_scrobble = self.lastfm.scrobble

        def flaky(plays: Sequence[Listen]) -> list[ScrobbleResult]:
            if Track(plays[0]["track"]).video_id == "a":
                self.lastfm.calls.append(["a"])
                raise LastFmError("Service Offline")
            return original_scrobble(plays)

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

        def flaky(plays: Sequence[Listen]) -> list[ScrobbleResult]:
            if Track(plays[0]["track"]).video_id == "b":
                self.lastfm.calls.append(["b"])
                raise LastFmError("Service Offline")
            return original_scrobble(plays)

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
