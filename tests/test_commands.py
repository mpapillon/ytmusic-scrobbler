import unittest
from typing import Any, cast
from unittest import mock

from common import (
    UNTIL,
    FakeService,
    FakeYTMusic,
    StoreTestCase,
    make_track,
    pending,
)

from ytscrobbler import services
from ytscrobbler.collector import ListenCollector
from ytscrobbler.commands import sync
from ytscrobbler.errors import (
    AuthError,
    LastFmError,
    ListenBrainzError,
    YTMusicAuthError,
)
from ytscrobbler.models import Track
from ytscrobbler.store import DataStore
from ytscrobbler.ytmusic import YTMusicClient


class SyncTestCase(StoreTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.lastfm = FakeService("lastfm", "Last.fm")
        self.listenbrainz = FakeService("listenbrainz", "ListenBrainz")
        self.services: list[FakeService] = [self.lastfm]
        self.ytm = FakeYTMusic()
        patcher = mock.patch.object(services, "get_services", lambda _: self.services)
        patcher.start()
        self.addCleanup(patcher.stop)

    def sync(
        self,
        store: DataStore,
        tracks: list[Track],
        dry_run: bool = False,
    ) -> int:
        self.ytm.tracks = tracks
        collector = ListenCollector(store, cast(YTMusicClient, self.ytm), dry_run)
        return sync(store, collector, UNTIL, dry_run)


class TestSync(SyncTestCase):
    def test_new_listens_are_sent_and_state_saved(self):
        store = self.store(self.known("old"))

        code = self.sync(store, [make_track("new"), make_track("old")])

        self.assertEqual(code, 0)
        self.assertEqual(self.lastfm.calls, [["new"]])
        saved = self.saved()
        self.assertEqual(saved["positions"], {"new": 1, "old": 2})
        self.assertEqual(saved["last_fetch_at"], int(UNTIL.timestamp()))
        self.assertEqual(self.saved_queue("lastfm"), [])

    def test_failed_listens_are_queued_and_fetch_still_advances(self):
        store = self.store(self.known())
        self.lastfm.error = LastFmError("Service Offline")

        code = self.sync(store, [make_track("new")])

        self.assertEqual(code, 75)
        saved = self.saved()
        self.assertEqual(saved["last_fetch_at"], int(UNTIL.timestamp()))
        [listen] = saved["pending"]["lastfm"]
        self.assertEqual(listen["track"]["videoId"], "new")
        self.assertEqual(listen["attempts"], 1)
        self.assertIn("Service Offline", listen["error"])

    def test_queue_is_retried_even_without_new_listens(self):
        store = self.store({**self.known(), "pending": {"lastfm": [pending("old")]}})

        code = self.sync(store, [])

        self.assertEqual(code, 0)
        self.assertEqual(self.lastfm.calls, [["old"]])
        self.assertEqual(self.saved_queue("lastfm"), [])

    def test_pending_and_new_listens_are_sent_together(self):
        store = self.store({**self.known(), "pending": {"lastfm": [pending("old")]}})

        code = self.sync(store, [make_track("new")])

        self.assertEqual(code, 0)
        self.assertEqual(self.lastfm.calls, [["old", "new"]])
        self.assertEqual(self.saved_queue("lastfm"), [])

    def test_dry_run_writes_nothing(self):
        store = self.store(self.known())

        code = self.sync(store, [make_track("new")], dry_run=True)

        self.assertEqual(code, 0)
        self.assertEqual(self.lastfm.calls, [])
        self.assertEqual(self.saved(), self.known())

    def test_unauthenticated_service_aborts_before_fetching(self):
        self.lastfm.authenticated = False
        store = self.store(self.known())

        code = self.sync(store, [make_track("new")])

        self.assertEqual(code, 77)
        self.assertEqual(self.lastfm.calls, [])
        self.assertEqual(self.saved(), self.known())

    def test_auth_error_while_scrobbling_keeps_listens_queued(self):
        store = self.store(self.known())
        self.lastfm.error = AuthError("Invalid session key")

        code = self.sync(store, [make_track("new")])

        self.assertEqual(code, 77)
        self.assertEqual(self.saved_queue("lastfm"), ["new"])

    def test_ytmusic_auth_error_writes_nothing(self):
        store = self.store(self.known())
        self.ytm.error = YTMusicAuthError("Expired cookie")

        code = self.sync(store, [])

        self.assertEqual(code, 77)
        self.assertEqual(self.lastfm.calls, [])
        self.assertEqual(self.saved(), self.known())

    def test_unexpected_error_returns_software_exit_code(self):
        store = self.store(self.known())
        self.ytm.error = RuntimeError("boom")

        code = self.sync(store, [])

        self.assertEqual(code, 70)

    def test_no_service_configured_does_nothing(self):
        self.services = []
        store = self.store()

        code = self.sync(store, [make_track("new")])

        self.assertEqual(code, 0)
        self.assertFalse(self.path.exists())


class TestSyncMultipleServices(SyncTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.services = [self.lastfm, self.listenbrainz]

    def test_listens_are_sent_to_every_service(self):
        store = self.store(self.known())

        code = self.sync(store, [make_track("new")])

        self.assertEqual(code, 0)
        self.assertEqual(self.lastfm.calls, [["new"]])
        self.assertEqual(self.listenbrainz.calls, [["new"]])
        self.assertEqual(self.saved_queue("lastfm"), [])
        self.assertEqual(self.saved_queue("listenbrainz"), [])

    def test_failing_service_does_not_block_the_others(self):
        store = self.store(self.known())
        self.lastfm.error = LastFmError("Service Offline")

        code = self.sync(store, [make_track("new")])

        self.assertEqual(code, 75)
        self.assertEqual(self.listenbrainz.calls, [["new"]])
        self.assertEqual(self.saved_queue("lastfm"), ["new"])
        self.assertEqual(self.saved_queue("listenbrainz"), [])

    def test_auth_error_on_one_service_does_not_block_the_others(self):
        store = self.store(self.known())
        self.lastfm.error = AuthError("Invalid session key")

        code = self.sync(store, [make_track("new")])

        self.assertNotEqual(code, 0)
        self.assertEqual(self.listenbrainz.calls, [["new"]])
        self.assertEqual(self.saved_queue("lastfm"), ["new"])
        self.assertEqual(self.saved_queue("listenbrainz"), [])

    def test_attempts_and_errors_are_tracked_per_service(self):
        self.services = [self.listenbrainz, self.lastfm]
        store = self.store(self.known())
        self.lastfm.error = LastFmError("Service Offline")

        self.sync(store, [make_track("new")])

        [listen] = self.saved()["pending"]["lastfm"]
        self.assertEqual(listen["attempts"], 1)
        self.assertIn("Service Offline", listen["error"])

    def test_failures_on_each_service_keep_their_own_error(self):
        store = self.store(self.known())
        self.lastfm.error = LastFmError("Service Offline")
        self.listenbrainz.error = ListenBrainzError(
            "Rate limited", client_name="ListenBrainz"
        )

        code = self.sync(store, [make_track("new")])

        self.assertEqual(code, 75)
        pending_by_service: dict[str, Any] = self.saved()["pending"]
        [lastfm_listen] = pending_by_service["lastfm"]
        [lb_listen] = pending_by_service["listenbrainz"]
        self.assertEqual(lastfm_listen["attempts"], 1)
        self.assertIn("Service Offline", lastfm_listen["error"])
        self.assertEqual(lb_listen["attempts"], 1)
        self.assertIn("Rate limited", lb_listen["error"])

    def test_each_service_retries_its_own_queue(self):
        store = self.store({**self.known(), "pending": {"lastfm": [pending("old")]}})

        code = self.sync(store, [make_track("new")])

        self.assertEqual(code, 0)
        self.assertEqual(self.lastfm.calls, [["old", "new"]])
        self.assertEqual(self.listenbrainz.calls, [["new"]])
        self.assertEqual(self.saved_queue("lastfm"), [])
        self.assertEqual(self.saved_queue("listenbrainz"), [])


if __name__ == "__main__":
    unittest.main()
