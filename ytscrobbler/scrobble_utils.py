import sys
from collections.abc import Iterable, Sequence
from datetime import datetime

from ytscrobbler.errors import FailureType, ScrobblerError
from ytscrobbler.models import Track, TrackToScrobble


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


def start_of_day(ts: int | datetime) -> int:
    """Midnight (local time) of the calendar day containing `ts`."""
    dt = datetime.fromtimestamp(ts) if isinstance(ts, int) else ts
    return int(dt.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())


RECENT_TRACK_OFFSET_SECONDS = 30


def calculate_listen_timestamps(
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
        return FailureType.TEMPORARY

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
        candidates: list[TrackToScrobble], elapsed_since_last_run: int
    ) -> list[TrackToScrobble]:
        if elapsed_since_last_run <= 0 or len(candidates) <= 1:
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
        tracks: Iterable[Track],
        positions: dict[str, int],
        is_first_time: bool,
        elapsed_since_last_run: int,
    ) -> list[TrackToScrobble]:
        """
        Determine which tracks should be scrobbled based on position tracking

        Args:
            tracks: Deduplicated history tracks, most recent first (positions are
                their 1-based indices)
            positions: Position of each known track in the previous history, by video id
            is_first_time: Whether no history fetch has been recorded yet - records
                the tracks as a baseline without scrobbling anything, so future runs
                can detect genuinely new plays from a known baseline
            elapsed_since_last_run: Seconds since the last history fetch, used to
                discard candidates that were skipped too quickly. <= 0 disables
                the check.

        Returns:
            One TrackToScrobble per track, in the same order. Callers filter on
            `should_scrobble`; the others carry the reasons used to rebuild the
            positions baseline and log skipped tracks.
        """
        tracks_to_scrobble: list[TrackToScrobble] = []
        candidates: list[TrackToScrobble] = []

        if is_first_time:
            # First run ever: record the collected tracks as a baseline, scrobble nothing
            for i, track in enumerate(tracks):
                tracks_to_scrobble.append(
                    TrackToScrobble(
                        track=track,
                        position=i + 1,
                        reason="calibration",
                    )
                )
        else:
            # Regular processing: check for new songs and re-reproductions
            for i, track in enumerate(tracks):
                current_position = i + 1

                previous_position = positions.get(track.video_id)

                if previous_position is None:
                    # New song - candidate for scrobbling
                    candidate = TrackToScrobble(
                        track=track,
                        position=current_position,
                        reason="new_song",
                    )
                    tracks_to_scrobble.append(candidate)
                    candidates.append(candidate)
                elif current_position < previous_position:
                    # Re-reproduction - song moved up in the list (better position than previous session)
                    candidate = TrackToScrobble(
                        track=track,
                        position=current_position,
                        reason="reproduction",
                        previous_position=previous_position,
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
