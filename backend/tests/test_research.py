import unittest

from core.gemini_client import _parse_narration_json
from core.research import _fandom_candidates, _slugs, brief_as_prompt_text


class FandomCandidateTests(unittest.TestCase):
    def test_exact_chapter_page_ranks_first_and_spinoffs_are_dropped(self):
        hits = [
            "Chapter 1 (Ragnarok Webtoon)",
            "Volumes and Chapters",
            "Episode 1",
            "Chapter 10",
            "Chapter 1",
        ]
        ranked = _fandom_candidates(hits, "1", "")
        self.assertEqual(ranked[0], "Chapter 1")
        self.assertNotIn("Chapter 10", ranked)
        self.assertNotIn("Chapter 1 (Ragnarok Webtoon)", ranked)

    def test_slugs(self):
        self.assertEqual(_slugs("Solo Leveling"), ["solo-leveling", "sololeveling"])
        self.assertEqual(_slugs("  "), [])


class BriefTextTests(unittest.TestCase):
    def test_empty_brief(self):
        self.assertEqual(brief_as_prompt_text({}), "No research available.")

    def test_brief_lists_characters(self):
        text = brief_as_prompt_text({
            "series_summary": "Hunters fight monsters.",
            "characters": [{"name": "Sung Jinwoo", "role": "protagonist"}],
        })
        self.assertIn("Sung Jinwoo (protagonist)", text)


class NarrationParsingTests(unittest.TestCase):
    def test_unknown_emotion_becomes_neutral_and_unexpected_ids_are_ignored(self):
        raw = """{"narrations": [
            {"segment_id": "scene_0001", "narration_text": "नमस्ते", "emotion": "EXCITED", "delivery": "fast"},
            {"segment_id": "scene_0002", "narration_text": "दूसरा", "emotion": "furious"},
            {"segment_id": "scene_9999", "narration_text": "extra"}
        ]}"""
        parsed = _parse_narration_json(raw, ["scene_0001", "scene_0002"])
        self.assertEqual(parsed["scene_0001"]["emotion"], "excited")
        self.assertEqual(parsed["scene_0002"]["emotion"], "neutral")
        self.assertNotIn("scene_9999", parsed)

    def test_scene_index_fallback(self):
        parsed = _parse_narration_json(
            '{"narrations": [{"scene_index": 3, "narration_text": "x"}]}', ["scene_0003"]
        )
        self.assertEqual(parsed["scene_0003"]["text"], "x")


if __name__ == "__main__":
    unittest.main()
