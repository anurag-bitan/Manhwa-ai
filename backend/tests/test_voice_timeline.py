import unittest

from pydub import AudioSegment
from pydub.generators import Sine

from core.config import settings
from core.voice import EXTRA_PAUSE_MS, build_timeline, trim_silence


def tone(ms: int) -> AudioSegment:
    return Sine(440).to_audio_segment(duration=ms).set_frame_rate(24000).set_channels(1)


class TimelineTests(unittest.TestCase):
    def setUp(self):
        self.scenes = [
            {"segment_id": "scene_0000", "scene_index": 0},
            {"segment_id": "scene_0002", "scene_index": 2},
            {"segment_id": "scene_0003", "scene_index": 3},
        ]
        self.narration = {
            "scene_0000": {"emotion": "neutral"},
            "scene_0002": {"emotion": "neutral"},
            "scene_0003": {"emotion": "sad"},
        }

    def test_timeline_is_continuous_and_matches_audio_length(self):
        clips = {"scene_0000": tone(2000), "scene_0003": tone(1500)}
        master, timings = build_timeline(self.scenes, self.narration, clips)

        self.assertEqual([t["segment_id"] for t in timings], ["scene_0000", "scene_0002", "scene_0003"])
        for previous, current in zip(timings, timings[1:]):
            self.assertAlmostEqual(previous["end_time"], current["start_time"], places=3)
        self.assertAlmostEqual(timings[-1]["end_time"], len(master) / 1000, places=3)

    def test_unnarrated_panel_gets_silent_hold(self):
        clips = {"scene_0000": tone(2000), "scene_0003": tone(1500)}
        _, timings = build_timeline(self.scenes, self.narration, clips)
        silent = timings[1]
        self.assertFalse(silent["narrated"])
        self.assertAlmostEqual(silent["duration"], settings.silent_panel_seconds, places=2)

    def test_pause_follows_emotion(self):
        clips = {"scene_0000": tone(2000), "scene_0003": tone(1500)}
        _, timings = build_timeline(self.scenes, self.narration, clips)
        expected = (1500 + settings.panel_pause_ms + EXTRA_PAUSE_MS["sad"]) / 1000
        self.assertAlmostEqual(timings[2]["duration"], expected, places=2)


class TrimSilenceTests(unittest.TestCase):
    def test_removes_leading_and_trailing_silence(self):
        padded = AudioSegment.silent(800, frame_rate=24000) + tone(1000) + AudioSegment.silent(900, frame_rate=24000)
        trimmed = trim_silence(padded)
        self.assertLess(len(trimmed), 1300)
        self.assertGreaterEqual(len(trimmed), 1000)

    def test_keeps_all_silent_clip(self):
        silent = AudioSegment.silent(500, frame_rate=24000)
        self.assertEqual(len(trim_silence(silent)), 500)


if __name__ == "__main__":
    unittest.main()
