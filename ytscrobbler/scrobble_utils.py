"""
Smart scrobbling utilities with improved timestamp distribution and error handling
Based on ytmusic-scrobbler-web worker implementation
"""

import math
import sys
from datetime import datetime

from ytscrobbler.errors import FailureType, ScrobblerError
from ytscrobbler.models import Scrobble, SongToScrobble, Track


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


class ScrobbleTimestampCalculator:
    """Smart timestamp calculator distributing scrobbles across a real time window"""

    @staticmethod
    def calculate_scrobble_timestamp(
        songs_scrobbled_so_far: int,
        total_songs_to_scrobble: int,
        window_start: int,
        window_end: int,
    ) -> str:
        """
        Calculate timestamp for scrobbling, distributing songs logarithmically across
        [window_start, window_end] (recent songs cluster near window_end, older songs
        spread out toward window_start). The window itself is computed by the caller
        from the real elapsed time since the last successful run, bounded to the
        current calendar day.
        """
        # If only one song, place it 30 seconds before the end of the window
        if total_songs_to_scrobble == 1:
            return str(window_end - 30)

        span = max(window_end - window_start, 0)
        min_offset = min(30, span)  # guard: don't exceed the span on very short windows

        # Calculate position ratio (0 = most recent, 1 = oldest)
        position_ratio = songs_scrobbled_so_far / (total_songs_to_scrobble - 1)

        # Logarithmic scaling: most recent songs cluster near min_offset,
        # older songs spread out across the full window
        log_scale = math.log(1 + position_ratio * (math.e - 1))
        offset = min_offset + (span - min_offset) * log_scale

        return str(int(window_end - offset))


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
    def detect_songs_to_scrobble(
        today_tracks: list[Track],
        database_scrobbles: list[Scrobble],
        is_first_time: bool = False,
    ) -> list[SongToScrobble]:
        """
        Determine which songs should be scrobbled based on position tracking

        Args:
            today_tracks: Songs from today's history (with position index)
            database_songs: Songs already in database with max_array_position
            is_first_time: Whether this is the very first run ever (empty DB) -
                calibrates position tracking without scrobbling anything, so future
                runs can detect genuinely new plays from a known baseline

        Returns:
            List of songs that should be scrobbled with their info
        """
        songs_to_scrobble: list[SongToScrobble] = []

        if is_first_time:
            # First run ever: record today's songs as a baseline, scrobble nothing
            for i, track in enumerate(today_tracks):
                songs_to_scrobble.append(
                    {
                        "song": track,
                        "position": i + 1,
                        "reason": "calibration",
                        "should_scrobble": False,
                    }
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
                    # New song - scrobble it
                    songs_to_scrobble.append(
                        {
                            "song": track,
                            "position": current_position,
                            "reason": "new_song",
                            "should_scrobble": True,
                        }
                    )
                elif current_position < (saved_scrobble.array_position or int("inf")):
                    # Re-reproduction - song moved up in the list (better position than previous session)
                    songs_to_scrobble.append(
                        {
                            "song": track,
                            "position": current_position,
                            "reason": "reproduction",
                            "should_scrobble": True,
                            "previous_position": saved_scrobble.array_position,
                        }
                    )
                else:
                    # Song exists and hasn't moved up - just update position
                    songs_to_scrobble.append(
                        {
                            "song": track,
                            "position": current_position,
                            "reason": "position_update",
                            "should_scrobble": False,
                        }
                    )

        return songs_to_scrobble
