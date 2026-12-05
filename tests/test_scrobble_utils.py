import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ytscrobbler.models import Scrobble, Track
from ytscrobbler.scrobble_utils import PositionTracker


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

    def test_missing_duration_is_none(self):
        self.assertIsNone(make_track("vid-a", "A").duration_seconds)

    def test_non_numeric_duration_is_none(self):
        track = Track({"videoId": "vid-a", "duration_seconds": "5:21"})
        self.assertIsNone(track.duration_seconds)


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

    def test_song_without_duration_is_kept(self):
        newest = make_track("vid-1", "Newest", 60)
        oldest = make_track("vid-2", "Oldest")

        result = self.detect([newest, oldest], elapsed=1)

        self.assertEqual([item.reason for item in result], ["new_song", "new_song"])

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

    def test_calibration_never_filters(self):
        tracks = [make_track(f"vid-{i}", f"Song {i}", 1000) for i in range(1, 4)]

        result = PositionTracker.detect_tracks_to_scrobble(
            tracks, [], is_first_time=True, elapsed_since_last_run=1
        )

        self.assertTrue(all(item.reason == "calibration" for item in result))
        self.assertFalse(any(item.should_scrobble for item in result))


if __name__ == "__main__":
    unittest.main()
