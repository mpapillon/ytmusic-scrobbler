from datetime import datetime
from typing import final

from ytscrobbler import lastfm, ytmusic
from ytscrobbler.errors import (
    AuthError,
    FailureType,
)
from ytscrobbler.scrobble_utils import (
    PositionTracker,
    ScrobbleTimestampCalculator,
    categorize_error,
    compute_scrobble_window,
    format_ts,
    log_error,
    log_info,
    log_warning,
    start_of_day,
)
from ytscrobbler.store import DataStore


@final
class Scrobbler:
    def __init__(
        self,
        store: DataStore,
        ytm_client: ytmusic.YTMusicClient,
        lastfm_client: lastfm.LastFmClient,
        to_datetime: datetime,
        dry_run: bool = False,
        anchor_override: int | None = None,
    ):
        self._ytmusic = ytm_client
        self._lastfm = lastfm_client
        self.to_datetime = to_datetime
        self.dry_run = dry_run
        self.anchor_override = anchor_override

        self.position_tracker = PositionTracker()
        self._store = store

    def execute(self) -> None:
        """Run the full fetch/filter/scrobble flow. Raises ScrobblerError on failure."""
        if self.dry_run:
            log_info("Dry run mode: no songs will actually be scrobbled to Last.fm.\n")

        last_success_at = (
            self.anchor_override
            if self.anchor_override is not None
            else self._store.last_success_at
        )
        if self.anchor_override is not None and self.dry_run:
            log_info(
                f"[DRY RUN] Using last_success_at override: {format_ts(self.anchor_override)}"
            )

        if not self._lastfm.is_authenticated:
            raise AuthError("Last.fm is not authenticated. Run `auth lastfm` first.")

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
            return

        print()

        scrobbles = self._store.get_scrobbles()

        # Clean up database: remove songs not in today's history
        if scrobbles:
            scrobbles_to_delete: list[str] = []
            for scrobble in scrobbles:
                found = False
                for today_song in today_tracks:
                    if today_song.video_id == scrobble.video_id:
                        found = True
                        break

                if not found:
                    scrobbles_to_delete.append(scrobble.video_id)

            if scrobbles_to_delete:
                # Drop these from the in-memory list too, not just the DB table -
                # otherwise a song that legitimately replays later in the day still
                # matches its stale in-memory entry and gets wrongly treated as
                # "already known" instead of a new play.
                scrobbles = [
                    s for s in scrobbles if s.video_id not in scrobbles_to_delete
                ]

                if self.dry_run:
                    log_info(
                        f"[DRY RUN] Would remove {len(scrobbles_to_delete)} songs no longer in today's history"
                    )
                else:
                    log_info(
                        f"Removing {len(scrobbles_to_delete)} songs no longer in today's history"
                    )
                    self._store.delete_scrobbles(scrobbles_to_delete)
                    self._store.save()

        now = int(self.to_datetime.timestamp())
        is_first_time = last_success_at is None or last_success_at < start_of_day(now)

        songs_to_process = self.position_tracker.detect_songs_to_scrobble(
            today_tracks, scrobbles, is_first_time
        )

        # Count how many will actually be scrobbled
        songs_to_scrobble = [s for s in songs_to_process if s["should_scrobble"]]
        total_to_scrobble = len(songs_to_scrobble)

        if is_first_time:
            log_info(
                f"Calibration run: recording {len(today_tracks)} songs as a baseline, nothing scrobbled. "
                f"Future runs will scrobble new plays going forward."
            )

        log_info(
            f"Processing {len(songs_to_process)} songs ({total_to_scrobble} will be scrobbled)"
        )

        window_start, window_end = compute_scrobble_window(last_success_at, now)

        songs_scrobbled = 0
        scrobble_position = 0
        had_fatal_error = False

        for item in songs_to_process:
            song = item["song"]
            position = item["position"]
            should_scrobble = item["should_scrobble"]
            reason = item["reason"]

            try:
                if self.dry_run:
                    if should_scrobble:
                        action = "NEW" if reason == "new_song" else "RE-SCROBBLE"
                        songs_scrobbled += 1
                        log_info(
                            f'[DRY RUN] Would scrobble ({action}): "{song.title}" by {song.artist}'
                        )
                        scrobble_position += 1
                    continue

                existing_scrobble = self._store.find_scrobble(song.video_id)

                if existing_scrobble:
                    new_max = max(
                        existing_scrobble.max_array_position or position, position
                    )
                    self._store.update_scrobble_position(
                        existing_scrobble.video_id, position, new_max
                    )
                else:
                    self._store.insert_scrobble(song, position, position)

                if should_scrobble:
                    timestamp = (
                        ScrobbleTimestampCalculator.calculate_scrobble_timestamp(
                            scrobble_position,
                            total_to_scrobble,
                            window_start,
                            window_end,
                        )
                    )
                    action = "NEW" if reason == "new_song" else "RE-SCROBBLE"

                    result = self._lastfm.scrobble(song, timestamp)

                    if result.is_corrected:
                        log_warning(
                            f'Last.fm corrected "{song.title}" by {song.artist} -> '
                            f'"{result.corrected_track or song.title}" by '
                            f'"{result.corrected_artist or song.artist}"'
                        )
                    if result.ignored_message:
                        log_warning(
                            f'Last.fm ignored "{song.title}" by {song.artist}: '
                            f"{result.ignored_message}"
                        )

                    if result.accepted:
                        songs_scrobbled += 1
                        log_info(f'{action}: "{song.title}" by {song.artist}')
                        scrobble_position += 1
                    else:
                        log_info(
                            f'FAILED: "{song.title}" by {song.artist} (Last.fm rejected)'
                        )

                self._store.save()

            except Exception as error:
                failure_type = categorize_error(error)
                log_error(
                    f'Failed to process "{song.title}" by {song.artist}: {error} ({failure_type.value})'
                )

                # Continue processing other songs unless it's an auth error
                if failure_type == FailureType.AUTH:
                    had_fatal_error = True
                    break

        if not self.dry_run and not had_fatal_error:
            self._store.last_success_at = now
            self._store.save()

        print()
        if self.dry_run:
            log_info(
                f"Run complete: {len(today_tracks)} today, {songs_scrobbled} would be scrobbled"
            )
        else:
            log_info(
                f"Run complete: {len(today_tracks)} today, {songs_scrobbled} scrobbled, "
                f"{len(songs_to_process)} processed"
            )

        if had_fatal_error:
            raise AuthError("Scrobbling aborted after an authentication error.")
