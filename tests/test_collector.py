import unittest
from collections.abc import Sequence
from datetime import datetime
from typing import cast

from common import NOW, UNTIL, FakeService, FakeYTMusic, StoreTestCase, make_track

from ytscrobbler.collector import ListenCollector
from ytscrobbler.models import Listen, Track
from ytscrobbler.scrobble_utils import start_of_day
from ytscrobbler.store import DataStore
from ytscrobbler.ytmusic import YTMusicClient


def timestamps_by_id(listens: Sequence[Listen]) -> dict[str, int]:
    return {Track(l["track"]).video_id: l["timestamp"] for l in listens}


class TestCollector(StoreTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.lastfm = FakeService()

    def collector(
        self, store: DataStore, tracks: list[Track], dry_run: bool = False
    ) -> ListenCollector:
        ytm = cast(YTMusicClient, FakeYTMusic(tracks))
        return ListenCollector(store, ytm, dry_run=dry_run)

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


if __name__ == "__main__":
    unittest.main()
