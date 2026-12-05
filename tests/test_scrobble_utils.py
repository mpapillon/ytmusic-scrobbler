import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ytscrobbler.models import Scrobble, Track
from ytscrobbler.scrobble_utils import PositionTracker, calculate_scrobble_timestamps


def make_track(video_id: str, title: str, duration_seconds: int | None = None) -> Track:
    json: dict[str, object] = {
        "videoId": video_id,
        "title": title,
        "artists": [{"name": "Artist"}],
        "album": {"name": "Album"},
        "videoType": "MUSIC_VIDEO_TYPE_ATV",
        "played": "Today",
    }
    if duration_seconds is not None:
        json["duration"] = f"{duration_seconds // 60}:{duration_seconds % 60:02d}"
        json["duration_seconds"] = duration_seconds
    return Track(json)


def db_entry(song: Track, array_position: int) -> Scrobble:
    scrobble = Scrobble()
    scrobble.track = song
    scrobble.array_position = array_position
    scrobble.max_array_position = array_position
    return scrobble


class TestTrackDuration(unittest.TestCase):
    def test_duration_seconds_is_read_from_history(self):
        self.assertEqual(make_track("vid-a", "A", 321).duration_seconds, 321)

    def test_missing_duration_is_zero(self):
        self.assertEqual(make_track("vid-a", "A").duration_seconds, 0)

    def test_non_numeric_duration_is_zero(self):
        track = Track({"videoId": "vid-a", "duration_seconds": "5:21"})
        self.assertEqual(track.duration_seconds, 0)


class TestFilterShortPlays(unittest.TestCase):
    """Candidates arrive in history order: most recent first."""

    def detect(
        self, today: list[Track], elapsed: int, database: list[Scrobble] | None = None
    ):
        return PositionTracker.detect_tracks_to_scrobble(
            today,
            database or [],
            is_first_time=False,
            elapsed_since_last_run=elapsed,
        )

    def test_middle_candidate_is_skipped_when_half_duration_does_not_fit(self):
        newest = make_track("vid-1", "Newest", 120)
        middle = make_track("vid-2", "Middle", 120)
        oldest = make_track("vid-3", "Oldest", 120)

        result = self.detect([newest, middle, oldest], elapsed=100)

        self.assertEqual(
            [item.reason for item in result], ["new_song", "skipped", "new_song"]
        )
        self.assertEqual([item.position for item in result], [1, 2, 3])
        self.assertEqual([item.should_scrobble for item in result], [True, False, True])

    def test_most_recent_candidate_is_always_kept(self):
        newest = make_track("vid-1", "Newest", 1000)
        oldest = make_track("vid-2", "Oldest", 1000)

        result = self.detect([newest, oldest], elapsed=1)

        self.assertEqual([item.reason for item in result], ["new_song", "skipped"])

    def test_single_new_song_is_unchanged(self):
        only = make_track("vid-1", "Only", 600)

        result = self.detect([only], elapsed=1)

        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].reason, "new_song")

    def test_long_gap_has_no_effect(self):
        tracks = [make_track(f"vid-{i}", f"Song {i}", 200) for i in range(1, 4)]

        result = self.detect(tracks, elapsed=3600)

        self.assertTrue(all(item.should_scrobble for item in result))

    def test_reproductions_are_filtered_too(self):
        replayed = make_track("vid-1", "Replayed", 1000)
        new_song = make_track("vid-2", "New", 1000)

        result = self.detect(
            [replayed, new_song], elapsed=1, database=[db_entry(replayed, 3)]
        )

        self.assertEqual([item.reason for item in result], ["reproduction", "skipped"])

    def test_negative_elapsed_disables_filtering(self):
        tracks = [make_track(f"vid-{i}", f"Song {i}", 1000) for i in range(1, 3)]

        result = self.detect(tracks, elapsed=-10)

        self.assertTrue(all(item.should_scrobble for item in result))

    def test_track_without_duration_is_skipped(self):
        missing = make_track("vid-1", "Missing")
        oldest = make_track("vid-2", "Oldest", 200)

        result = self.detect([missing, oldest], elapsed=3600)

        self.assertEqual([item.reason for item in result], ["skipped", "new_song"])
        self.assertEqual([item.should_scrobble for item in result], [False, True])

    def test_track_without_duration_is_skipped_even_when_most_recent(self):
        invalid = make_track("vid-1", "Invalid")
        older = make_track("vid-2", "Older", 200)

        result = self.detect([invalid, older], elapsed=1)

        self.assertEqual(result[0].reason, "skipped")
        self.assertFalse(result[0].should_scrobble)

    def test_calibration_never_filters(self):
        tracks = [make_track(f"vid-{i}", f"Song {i}", 1000) for i in range(1, 4)]

        result = PositionTracker.detect_tracks_to_scrobble(
            tracks, [], is_first_time=True, elapsed_since_last_run=1
        )

        self.assertTrue(all(item.reason == "calibration" for item in result))
        self.assertFalse(any(item.should_scrobble for item in result))


class TestCalculateScrobbleTimestamps(unittest.TestCase):
    END = 1_700_000_000

    def calculate(self, tracks: list[Track], start: int, end: int) -> list[int]:
        return calculate_scrobble_timestamps(tracks, start, end)

    def assert_no_overlap(self, tracks: list[Track], timestamps: list[int]) -> None:
        for i in range(len(timestamps) - 1):
            # track i is more recent than track i + 1
            self.assertLess(timestamps[i + 1], timestamps[i])
            duration = tracks[i + 1].duration_seconds
            self.assertLessEqual(timestamps[i + 1] + duration, timestamps[i])

    def test_single_track_is_unchanged(self):
        result = self.calculate(
            [make_track("v1", "Only", 600)], self.END - 3600, self.END
        )
        self.assertEqual(result, [self.END - 30])

    def test_recent_is_anchored_and_older_tracks_take_their_own_duration(self):
        tracks = [
            make_track("v1", "Newest", 180),
            make_track("v2", "Middle", 300),
            make_track("v3", "Oldest", 120),
        ]

        result = self.calculate(tracks, self.END - 3600, self.END)

        self.assertEqual(
            result, [self.END - 30, self.END - 30 - 300, self.END - 30 - 300 - 120]
        )
        self.assert_no_overlap(tracks, result)

    def test_timestamps_are_monotonic_and_within_the_window(self):
        durations = [200, 400, 90, 300]
        tracks = [
            make_track(f"v{i}", f"Song {i}", duration)
            for i, duration in enumerate(durations, start=1)
        ]
        start = self.END - 3600

        result = self.calculate(tracks, start, self.END)

        self.assertTrue(all(start <= ts <= self.END for ts in result))
        self.assert_no_overlap(tracks, result)

    def test_durations_are_compressed_when_window_is_too_short(self):
        tracks = [make_track(f"v{i}", f"Song {i}", 600) for i in range(1, 5)]
        start = self.END - 300

        result = self.calculate(tracks, start, self.END)

        self.assertGreaterEqual(result[-1], start)
        self.assertLessEqual(result[0], self.END)

        # Durations are scaled by (window - 30 s) / total, then truncated.
        available = self.END - 30 - start
        factor = available / sum(track.duration_seconds for track in tracks)
        scaled = [int(600 * factor)] * len(tracks)
        for i in range(len(result) - 1):
            self.assertEqual(result[i] - result[i + 1], scaled[i + 1])

    def test_missing_duration_is_rejected_by_the_calculator(self):
        newest = make_track("v1", "Newest", 10)
        missing = make_track("v2", "Missing")

        with self.assertRaises(ValueError):
            self.calculate([newest, missing], self.END - 3600, self.END)

    def test_zero_duration_is_rejected_by_the_calculator(self):
        newest = make_track("v1", "Newest", 10)
        zero = make_track("v2", "Zero", 0)

        with self.assertRaises(ValueError):
            self.calculate([newest, zero], self.END - 3600, self.END)

    def test_zero_span_window_places_everything_at_window_end(self):
        tracks = [make_track(f"v{i}", f"Song {i}", 200) for i in range(1, 4)]

        result = self.calculate(tracks, self.END, self.END)

        self.assertEqual(result, [self.END] * 3)

    def test_negative_span_does_not_crash(self):
        tracks = [make_track(f"v{i}", f"Song {i}", 200) for i in range(1, 4)]

        result = self.calculate(tracks, self.END + 3600, self.END)

        self.assertEqual(result, [self.END] * 3)

    def test_manual_anchor_keeps_the_same_relative_layout(self):
        tracks = [make_track(f"v{i}", f"Song {i}", 200) for i in range(1, 4)]

        first = self.calculate(tracks, self.END - 600, self.END)
        second = self.calculate(tracks, self.END + 7200 - 600, self.END + 7200)

        self.assertEqual(
            [ts - self.END for ts in first],
            [ts - (self.END + 7200) for ts in second],
        )


if __name__ == "__main__":
    unittest.main()
