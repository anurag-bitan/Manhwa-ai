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



class EdgeResilienceTests(unittest.TestCase):
    def test_speakable_text_drops_symbols_keeps_hindi(self):
        from core.voice import speakable_text
        self.assertEqual(speakable_text("धड़ाम! 💥 “गेट्स”"), "धड़ाम! गेट्स")
        self.assertEqual(speakable_text("★★★"), "")

    def test_one_unspeakable_line_is_skipped_not_fatal(self):
        from unittest.mock import patch
        import core.voice as voice

        async def fake_once(text, prosody):
            if "bad" in text:
                raise RuntimeError("no audio")
            return tone(500)

        items = [{"segment_id": f"s{i}", "narration_text": "ok line", "emotion": "neutral"} for i in range(3)]
        items.append({"segment_id": "s3", "narration_text": "bad line", "emotion": "neutral"})
        with patch.object(voice, "_edge_once", fake_once), patch.object(voice.asyncio, "sleep", return_value=None):
            clips = voice._synthesize_edge(items)
        self.assertEqual(sorted(clips), ["s0", "s1", "s2"])

    def test_mostly_failing_lines_raise(self):
        from unittest.mock import patch
        import core.voice as voice

        async def always_fail(text, prosody):
            raise RuntimeError("no audio")

        async def no_wait(*_):
            return None

        items = [{"segment_id": f"s{i}", "narration_text": "line", "emotion": "neutral"} for i in range(3)]
        with patch.object(voice, "_edge_once", always_fail), patch.object(voice.asyncio, "sleep", no_wait):
            with self.assertRaises(RuntimeError):
                voice._synthesize_edge(items)


if __name__ == "__main__":
    unittest.main()
