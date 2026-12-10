from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import final

from ytscrobbler import ytmusic
from ytscrobbler.models import PendingListen, Track, TrackToScrobble
from ytscrobbler.scrobble_utils import (
    PositionTracker,
    calculate_listen_timestamps,
    log_info,
    start_of_day,
)
from ytscrobbler.store import DataStore

_PLAYED_TODAY = "Today"
_PLAYED_YESTERDAY = "Yesterday"
_PLAYED_TO_COLLECT = frozenset({_PLAYED_TODAY, _PLAYED_YESTERDAY})


@final
class ListenCollector:
    def __init__(
        self,
        store: DataStore,
        ytm_client: ytmusic.YTMusicClient,
        dry_run: bool = False,
    ):
        self._store = store
        self._ytmusic = ytm_client
        self._dry_run = dry_run

    def collect(self, until: datetime) -> list[PendingListen]:
        last_fetch_at = self._store.data.get("last_fetch_at")
        until_ts = int(until.timestamp())

        log_info("Fetching YouTube Music history...")
        history = self._ytmusic.get_history()
        log_info(f"Retrieved {len(history)} songs from history")

        tracks = [
            track
            for track in history
            if track.played in _PLAYED_TO_COLLECT and track.is_regular_track
        ]
        log_info(f"Found {len(tracks)} songs played")

        if len(tracks) == 0:
            log_info("Nothing to scrobble.")
            if not self._dry_run:
                self._store.data["positions"] = {}
                self._store.data["last_fetch_at"] = until_ts
            return []

        tracks_by_video_id: dict[str, Track] = {}
        for track in tracks:
            tracks_by_video_id.setdefault(track.video_id, track)

        previous_positions = self._store.data.get("positions", {})
        positions = {
            video_id: position
            for video_id, position in previous_positions.items()
            if video_id in tracks_by_video_id
        }
        if removed := len(previous_positions) - len(positions):
            prefix = "[DRY RUN] Would remove" if self._dry_run else "Removing"
            log_info(f"{prefix} {removed} songs no longer in history")

        is_first_time = last_fetch_at is None
        elapsed_since_last_run = 0 if is_first_time else until_ts - last_fetch_at

        tracks_to_process = PositionTracker.detect_tracks_to_scrobble(
            tracks_by_video_id.values(),
            positions,
            is_first_time,
            elapsed_since_last_run,
        )
        tracks_to_scrobble = [s for s in tracks_to_process if s.should_scrobble]

        if is_first_time:
            log_info(
                f"Calibration run: recording {len(tracks_by_video_id)} songs as a baseline, nothing scrobbled. "
                f"Future runs will scrobble new plays going forward."
            )

        log_info(
            f"Processing {len(tracks_to_process)} songs ({len(tracks_to_scrobble)} will be scrobbled)"
        )

        timestamps = self._get_listen_timestamps(
            tracks_to_scrobble, last_fetch_at, until_ts
        )

        for item in tracks_to_process:
            positions[item.track.video_id] = item.position
            if item.reason == "skipped":
                log_info(f'Skipping "{item.track.title}" by {item.track.artist}')

        new_listens: list[PendingListen] = [
            {
                "track": item.track.json,
                "timestamp": timestamps[item.track.video_id],
                "attempts": 0,
                "error": None,
            }
            for item in tracks_to_scrobble
        ]

        if not self._dry_run:
            self._store.data["positions"] = positions
            self._store.data["last_fetch_at"] = until_ts

        return new_listens

    def _get_listen_timestamps(
        self,
        tracks_to_scrobble: Sequence[TrackToScrobble],
        last_fetch_at: int | None,
        until: int,
    ) -> dict[str, int]:
        midnight = start_of_day(until)
        yesterday_midnight = start_of_day(
            datetime.fromtimestamp(until) - timedelta(days=1)
        )
        since = last_fetch_at or yesterday_midnight

        def _get_timestamps_for_played(
            played: str, start: int, end: int
        ) -> dict[str, int]:
            items = [i.track for i in tracks_to_scrobble if i.track.played == played]
            timestamps = calculate_listen_timestamps(
                tracks=items,
                window_start=min(max(since, start), end),
                window_end=end,
            )
            return {
                track.video_id: ts for track, ts in zip(items, timestamps, strict=True)
            }

        today_ts = _get_timestamps_for_played(_PLAYED_TODAY, midnight, until)
        yesterday_ts = _get_timestamps_for_played(
            _PLAYED_YESTERDAY, yesterday_midnight, midnight
        )

        return today_ts | yesterday_ts
