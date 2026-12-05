from datetime import datetime
from typing import final

from ytscrobbler import lastfm, ytmusic
from ytscrobbler.errors import (
    AuthError,
    FailureType,
)
from ytscrobbler.models import Scrobble, Track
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
        until: datetime,
        dry_run: bool = False,
        anchor_override: int | None = None,
    ):
        self._ytmusic = ytm_client
        self._lastfm = lastfm_client
        self._until = until
        self._dry_run = dry_run
        self._anchor_override = anchor_override

        self._position_tracker = PositionTracker()
        self._store = store

    def execute(self) -> None:
        """Run the full fetch/filter/scrobble flow. Raises ScrobblerError on failure."""
        if self._dry_run:
            log_info("Dry run mode: no songs will actually be scrobbled to Last.fm.\n")

        last_success_at = (
            self._anchor_override
            if self._anchor_override is not None
            else self._store.last_success_at
        )
        if self._anchor_override is not None and self._dry_run:
            log_info(
                f"[DRY RUN] Using last_success_at override: {format_ts(self._anchor_override)}"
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

                if self._dry_run:
                    log_info(
                        f"[DRY RUN] Would remove {len(scrobbles_to_delete)} songs no longer in today's history"
                    )
                else:
                    log_info(
                        f"Removing {len(scrobbles_to_delete)} songs no longer in today's history"
                    )
                    self._store.delete_scrobbles(scrobbles_to_delete)
                    self._save_store()

        now = int(self._until.timestamp())
        is_first_time = last_success_at is None or last_success_at < start_of_day(now)
        elapsed_since_last_run = (
            now - last_success_at if last_success_at is not None else None
        )

        songs_to_process = self._position_tracker.detect_tracks_to_scrobble(
            today_tracks, scrobbles, is_first_time, elapsed_since_last_run
        )

        # Count how many will actually be scrobbled
        songs_to_scrobble = [s for s in songs_to_process if s.should_scrobble]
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
        had_fatal_error = False
        # Sent to Last.fm in one go once positions are stored
        pending: list[Scrobble] = []

        for item in songs_to_process:
            song = item.track
            position = item.position
            should_scrobble = item.should_scrobble

            if item.reason == "skipped":
                log_info(
                    f'Skipping "{song.title}": not played long enough since last run'
                )

            if self._dry_run:
                if should_scrobble:
                    songs_scrobbled += 1
                    reason = "new" if item.reason == "new_song" else "replay"
                    log_info(
                        f'[DRY RUN] Would scrobble ({reason}): "{song.title}" by {song.artist}'
                    )
                continue

            if (scrobble := self._store.find_scrobble(song.video_id)) is not None:
                scrobble.array_position = position
                scrobble.max_array_position = max(
                    scrobble.max_array_position or position, position
                )
            else:
                scrobble = Scrobble()
                scrobble.track = song
                scrobble.array_position = scrobble.max_array_position = position

            if should_scrobble:
                status = scrobble.service(self._lastfm.name)
                status["error"] = None
                status["processed_at"] = None
                scrobble.timestamp = (
                    ScrobbleTimestampCalculator.calculate_scrobble_timestamp(
                        len(pending), total_to_scrobble, window_start, window_end
                    )
                )
                pending.append(scrobble)

            self._store.upsert_scrobble(scrobble)

        self._save_store()

        if pending:
            try:
                results = self._lastfm.scrobble(pending)
            except Exception as e:
                failure_type = categorize_error(e)
                log_error(
                    f"Failed to scrobble {len(pending)} songs: {e} ({failure_type.value})"
                )
                had_fatal_error = failure_type == FailureType.AUTH
                for scrobble in pending:
                    scrobble.service(self._lastfm.name)["error"] = (
                        f"(code: {failure_type.value}) {e}"
                    )
                    self._store.upsert_scrobble(scrobble)
            else:
                for scrobble, result in zip(pending, results, strict=True):
                    scrobble.service(self._lastfm.name)["processed_at"] = (
                        datetime.now().isoformat()
                    )
                    songs_scrobbled += self._report(scrobble.track, result)
                    self._store.upsert_scrobble(scrobble)

        if not self._dry_run and not had_fatal_error:
            self._store.last_success_at = now

        self._save_store()

        print()
        if self._dry_run:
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

    def _save_store(self) -> None:
        if not self._dry_run:
            self._store.save()

    @staticmethod
    def _report(song: Track, result: lastfm.ScrobbleResult) -> bool:
        """Log the outcome of one scrobble. Returns True if it was accepted."""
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
            log_info(f'Scrobbled: "{song.title}" by {song.artist}')
        else:
            log_info(f'FAILED: "{song.title}" by {song.artist} (Last.fm rejected)')
        return result.accepted
