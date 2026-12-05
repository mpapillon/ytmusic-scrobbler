"""
Smart scrobbling utilities with improved timestamp distribution and error handling
Based on ytmusic-scrobbler-web worker implementation
"""

import sys
from collections.abc import Sequence
from datetime import datetime

from ytscrobbler.errors import FailureType, ScrobblerError
from ytscrobbler.models import Scrobble, Track, TrackToScrobble


def format_ts(ts: int | None) -> str:
    if ts is None:
        return "never"
    local = datetime.fromtimestamp(ts, tz=datetime.now().astimezone().tzinfo)
    return local.strftime("%Y-%m-%d %H:%M:%S")


def log_info(message: str) -> None:
    print(message)


def log_warning(message: str) -> None:
    print(f"Warning: {message}", file=sys.stderr)


def log_error(message: str) -> None:
    print(f"Error: {message}", file=sys.stderr)


def start_of_day(now: int) -> int:
    """Midnight (local time) of the calendar day containing `now`."""
    return int(
        datetime.fromtimestamp(now)
        .replace(hour=0, minute=0, second=0, microsecond=0)
        .timestamp()
    )


def compute_scrobble_window(last_success_at: int | None, now: int) -> tuple[int, int]:
    """
    Compute the [window_start, now] range fake timestamps get distributed across.

    window_start is the later of the last successful run and the start of the
    current calendar day (local time, derived from `now`) - so a short gap since
    the last run keeps the window tight, a long gap (outage recovery) widens it to
    cover the real elapsed time, and a multi-day gap still never reaches back past
    today (there's no reliable timestamp for anything YouTube Music files under
    "Yesterday" or older).
    """
    window_start = (
        max(last_success_at, start_of_day(now))
        if last_success_at
        else start_of_day(now)
    )
    return window_start, now


RECENT_TRACK_OFFSET_SECONDS = 30


def calculate_scrobble_timestamps(
    tracks: Sequence[Track], window_start: int, window_end: int
) -> list[int]:
    """Return one timestamp per track, in the same (most recent first) order."""
    if not tracks:
        return []

    durations: list[int] = []
    for track in tracks:
        duration = track.duration_seconds
        if duration <= 0:
            raise ValueError(f"Track {track.video_id!r} has no usable duration")
        durations.append(duration)

    if len(tracks) == 1:
        return [window_end - RECENT_TRACK_OFFSET_SECONDS]

    span = max(window_end - window_start, 0)
    effective_start = window_end - span
    anchor = window_end - min(RECENT_TRACK_OFFSET_SECONDS, span)

    total = sum(durations)
    available = anchor - effective_start
    if total > available:
        factor = available / total
        durations = [int(duration * factor) for duration in durations]

    timestamps = [anchor]
    for duration in durations[1:]:
        timestamps.append(timestamps[-1] - duration)
    return timestamps


def categorize_error(error: Exception) -> FailureType:
    """Categorize error type.

    Typed `ScrobblerError` subclasses hold their category directly. Anything
    else (requests, xml parsing, etc.) is guessed from the message string as
    a fallback.
    """
    if isinstance(error, ScrobblerError):
        return error.failure_type

    error_message = str(error)

    # Authentication errors
    if any(
        keyword in error_message
        for keyword in [
            "401",
            "UNAUTHENTICATED",
            "authentication credential",
            "Headers.append",
            "invalid header value",
            "__Secure-3PAPISID",
        ]
    ):
        return FailureType.AUTH

    # Temporary service errors (503, 502, 429, rate limits)
    if any(
        keyword in error_message
        for keyword in [
            "503",
            "Service Unavailable",
            "502",
            "Bad Gateway",
            "429",
            "Too Many Requests",
            "rate limit",
            "temporarily unavailable",
            "try again later",
        ]
    ):
        return FailureType.TEMPORARY

    # Network/YouTube Music errors
    if any(
        keyword in error_message
        for keyword in [
            "Failed to fetch",
            "network",
            "timeout",
            "ECONNRESET",
            "ENOTFOUND",
            "ConnectionError",
        ]
    ):
        return FailureType.NETWORK

    # Last.fm specific errors
    if any(
        keyword in error_message
        for keyword in ["audioscrobbler", "last.fm", "scrobble"]
    ):
        return FailureType.LASTFM

    return FailureType.UNKNOWN


class PositionTracker:
    """Track song positions for detecting re-reproductions"""

    def __init__(self):
        pass

    @staticmethod
    def _filter_invalid_tracks(
        candidates: list[TrackToScrobble],
    ) -> list[TrackToScrobble]:
        """Discard tracks the history returned without a usable duration."""
        filtered: list[TrackToScrobble] = []
        for item in candidates:
            duration = item.track.duration_seconds
            if duration <= 0:
                filtered.append(
                    TrackToScrobble(
                        track=item.track,
                        position=item.position,
                        reason="skipped",
                        previous_position=item.previous_position,
                    )
                )
            else:
                filtered.append(item)
        return filtered

    @staticmethod
    def _filter_short_plays(
        candidates: list[TrackToScrobble], elapsed_since_last_run: int | None
    ) -> list[TrackToScrobble]:
        if (
            elapsed_since_last_run is None
            or elapsed_since_last_run <= 0
            or len(candidates) <= 1
        ):
            return candidates

        remaining = float(elapsed_since_last_run)
        filtered: list[TrackToScrobble] = []

        for item in reversed(candidates[1:]):
            duration = item.track.duration_seconds
            if remaining - duration / 2 > 0:
                filtered.append(item)
                remaining -= duration / 2
            else:
                filtered.append(
                    TrackToScrobble(
                        track=item.track,
                        position=item.position,
                        reason="skipped",
                        previous_position=item.previous_position,
                    )
                )

        filtered.append(candidates[0])
        filtered.reverse()
        return filtered

    @staticmethod
    def detect_tracks_to_scrobble(
        today_tracks: list[Track],
        database_scrobbles: list[Scrobble],
        is_first_time: bool = False,
        elapsed_since_last_run: int | None = None,
    ) -> list[TrackToScrobble]:
        """
        Determine which tracks should be scrobbled based on position tracking

        Args:
            today_tracks: Tracks from today's history (with position index)
            database_songs: Tracks already in database with max_array_position
            is_first_time: Whether this is the very first run ever (empty DB) -
                calibrates position tracking without scrobbling anything, so future
                runs can detect genuinely new plays from a known baseline
            elapsed_since_last_run: Seconds since the last successful run, used to
                discard candidates that were skipped too quickly. None disables
                the check.

        Returns:
            List of songs that should be scrobbled with their info
        """
        tracks_to_scrobble: list[TrackToScrobble] = []
        candidates: list[TrackToScrobble] = []

        if is_first_time:
            # First run ever: record today's songs as a baseline, scrobble nothing
            for i, track in enumerate(today_tracks):
                tracks_to_scrobble.append(
                    TrackToScrobble(
                        track=track,
                        position=i + 1,
                        reason="calibration",
                    )
                )
        else:
            # Regular processing: check for new songs and re-reproductions
            for i, track in enumerate(today_tracks):
                current_position = i + 1

                # Find matching song in database
                saved_scrobble: Scrobble | None = None
                for scrobble in database_scrobbles:
                    if scrobble.video_id == track.video_id:
                        saved_scrobble = scrobble
                        break

                if not saved_scrobble:
                    # New song - candidate for scrobbling
                    candidate = TrackToScrobble(
                        track=track,
                        position=current_position,
                        reason="new_song",
                    )
                    tracks_to_scrobble.append(candidate)
                    candidates.append(candidate)
                elif current_position < (saved_scrobble.array_position or int("inf")):
                    # Re-reproduction - song moved up in the list (better position than previous session)
                    candidate = TrackToScrobble(
                        track=track,
                        position=current_position,
                        reason="reproduction",
                        previous_position=saved_scrobble.array_position,
                    )
                    tracks_to_scrobble.append(candidate)
                    candidates.append(candidate)
                else:
                    # Song exists and hasn't moved up - just update position
                    tracks_to_scrobble.append(
                        TrackToScrobble(
                            track=track,
                            position=current_position,
                            reason="position_update",
                        )
                    )

        candidates = PositionTracker._filter_invalid_tracks(candidates)
        filtered = PositionTracker._filter_short_plays(
            candidates, elapsed_since_last_run
        )
        filtered_iter = iter(filtered)
        return [
            next(filtered_iter) if item.should_scrobble else item
            for item in tracks_to_scrobble
        ]
