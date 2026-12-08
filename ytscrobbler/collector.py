from datetime import datetime
from typing import final

from ytscrobbler import ytmusic
from ytscrobbler.models import PendingListen
from ytscrobbler.scrobble_utils import (
    PositionTracker,
    calculate_scrobble_timestamps,
    compute_scrobble_window,
    log_info,
    start_of_day,
)
from ytscrobbler.store import DataStore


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

        today_tracks = [
            track
            for track in history
            if track.was_played_today and track.is_regular_track
        ]
        log_info(f"Found {len(today_tracks)} songs played today")

        if len(today_tracks) == 0:
            log_info("Nothing to scrobble.")
            if not self._dry_run:
                self._store.data["positions"] = {}
                self._store.data["last_fetch_at"] = until_ts
            return []

        today_ids = {track.video_id for track in today_tracks}
        previous_positions = self._store.data.get("positions", {})
        positions = {
            video_id: position
            for video_id, position in previous_positions.items()
            if video_id in today_ids
        }
        if removed := len(previous_positions) - len(positions):
            prefix = "[DRY RUN] Would remove" if self._dry_run else "Removing"
            log_info(f"{prefix} {removed} songs no longer in today's history")

        is_first_time = last_fetch_at is None or last_fetch_at < start_of_day(until_ts)
        elapsed_since_last_run = (
            until_ts - last_fetch_at if last_fetch_at is not None else None
        )

        tracks_to_process = PositionTracker.detect_tracks_to_scrobble(
            today_tracks, positions, is_first_time, elapsed_since_last_run
        )
        tracks_to_scrobble = [s for s in tracks_to_process if s.should_scrobble]

        if is_first_time:
            log_info(
                f"Calibration run: recording {len(today_tracks)} songs as a baseline, nothing scrobbled. "
                f"Future runs will scrobble new plays going forward."
            )

        log_info(
            f"Processing {len(tracks_to_process)} songs ({len(tracks_to_scrobble)} will be scrobbled)"
        )

        window_start, window_end = compute_scrobble_window(last_fetch_at, until_ts)
        timestamps = calculate_scrobble_timestamps(
            [item.track for item in tracks_to_scrobble], window_start, window_end
        )

        for item in tracks_to_process:
            positions[item.track.video_id] = item.position
            if item.reason == "skipped":
                log_info(f'Skipping "{item.track.title}" by {item.track.artist}')

        new_listens: list[PendingListen] = [
            {
                "track": item.track.json,
                "timestamp": timestamp,
                "attempts": 0,
                "error": None,
            }
            for item, timestamp in zip(tracks_to_scrobble, timestamps, strict=True)
        ]

        if not self._dry_run:
            self._store.data["positions"] = positions
            self._store.data["last_fetch_at"] = until_ts

        return new_listens
