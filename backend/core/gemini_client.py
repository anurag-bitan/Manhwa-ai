"""Gemini Flash helpers for grounded context and batched narration.

Uses the Gemini API with GEMINI_API_KEY when set (free Google AI Studio key,
no GCP billing needed); otherwise Vertex AI with the GCP project's credentials.
"""

from __future__ import annotations

import io
import json
import logging
import re
import threading
import time
from typing import Any

from google import genai
from google.genai import errors as genai_errors
from google.genai import types
from PIL import Image

from core.config import settings


logger = logging.getLogger(__name__)

_client: genai.Client | None = None
# Voice clips are made from several threads. Without a lock each thread could
# build its own client, and the discarded ones close their connection while
# still in use ("Cannot send a request, as the client has been closed").
_client_lock = threading.Lock()


def _get_client() -> genai.Client:
    global _client
    if _client is not None:
        return _client
    with _client_lock:
        if _client is None:
            _client = _new_client()
    return _client


def _new_client() -> genai.Client:
    if settings.gemini_api_key:
        return genai.Client(api_key=settings.gemini_api_key)
    else:
        project = settings.vertex_project_id
        if not project:
            raise RuntimeError(
                "Set GEMINI_API_KEY, or GCP_PROJECT_ID/FIREBASE_PROJECT_ID for Vertex AI"
            )
        return genai.Client(
            vertexai=True,
            project=project,
            location=settings.vertex_location,
        )


# Gemini returns 503 ("high demand") and 429 (rate limit) during spikes.
_TRANSIENT_CODES = {429, 500, 503, 504}


# Models whose free daily quota is used up, with when to try them again.
_exhausted_until: dict[str, float] = {}


def _daily_quota_exhausted(exc: Exception) -> bool:
    return "PerDay" in str(exc)


def _models_to_try() -> list[str]:
    models = [settings.gemini_model]
    for name in settings.gemini_fallback_models.split(","):
        name = name.strip()
        if name and name not in models:
            models.append(name)
    return models


def _generate(
    contents: Any,
    config: types.GenerateContentConfig,
    *,
    attempts_per_model: int = 3,
    use_fallbacks: bool = True,
    models: list[str] | None = None,
):
    """generate_content with backoff on overload, then the next fallback model."""
    if models is None:
        models = _models_to_try() if use_fallbacks else [settings.gemini_model]
    last_error: Exception | None = None
    for model in models:
        if time.time() < _exhausted_until.get(model, 0):
            continue
        for attempt in range(attempts_per_model):
            try:
                return _get_client().models.generate_content(
                    model=model, contents=contents, config=config
                )
            except genai_errors.APIError as exc:
                if exc.code not in _TRANSIENT_CODES:
                    raise
                last_error = exc
                if exc.code == 429 and _daily_quota_exhausted(exc):
                    # Retrying won't help until tomorrow: skip this model for 1 h.
                    logger.warning("Gemini %s daily quota used up; skipping it for now", model)
                    _exhausted_until[model] = time.time() + 3600
                    break
                if attempt == attempts_per_model - 1:
                    logger.warning("Gemini %s busy (%s); giving up on this model", model, exc.code)
                    break
                wait = 5 * (2 ** attempt)
                logger.warning(
                    "Gemini %s busy (%s), attempt %d/%d; retrying in %ds",
                    model, exc.code, attempt + 1, attempts_per_model, wait,
                )
                time.sleep(wait)
    if last_error is None:
        raise RuntimeError(f"All Gemini models are over their daily quota: {', '.join(models)}")
    raise last_error


def _truncate_words(text: str, max_words: int = 50) -> str:
    words = text.split()
    return " ".join(words[:max_words])


def _build_search_query(
    manhwa_name: str,
    *,
    season: str = "",
    chapter_number: str = "",
    genre: str = "",
) -> str:
    name = manhwa_name.strip()
    if season and chapter_number:
        return f"{name} manhwa season {season.strip()} chapter {chapter_number.strip()} synopsis"
    if chapter_number:
        return f"{name} manhwa chapter {chapter_number.strip()} synopsis"
    if season:
        return f"{name} manhwa season {season.strip()} premise"
    if genre:
        return f"{name} {genre.strip()} manhwa premise"
    return f"{name} manhwa premise"


def fetch_grounded_context(
    manhwa_name: str,
    *,
    season: str = "",
    chapter_number: str = "",
    genre: str = "",
) -> dict[str, Any]:
    """Return a short search-grounded blurb (max 50 words) without invented plot."""
    name = manhwa_name.strip()
    if not name:
        return {"context": "", "grounded": False, "word_count": 0}

    search_query = _build_search_query(
        name,
        season=season,
        chapter_number=chapter_number,
        genre=genre,
    )
    prompt = f"""You are summarizing a manhwa for a video narrator intro.

Search query: {search_query}

STRICT RULES:
- Use ONLY facts from Google Search results. Do not use training-data plot knowledge.
- Write at most 50 words.
- No spoilers beyond what search snippets mention.
- Do not invent character names, events, or chapters not present in search results.
- If search results are empty or irrelevant, respond with exactly: NO_GROUNDED_CONTEXT

Output only the summary text, no title, no bullet points."""

    try:
        response = _generate(
            prompt,
            # Search grounding is not in the free API tier: fail fast.
            attempts_per_model=1,
            use_fallbacks=False,
            config=types.GenerateContentConfig(
                tools=[types.Tool(google_search=types.GoogleSearch())],
                temperature=0.2,
                # Thinking tokens count against this limit, so leave headroom
                # beyond the ~50-word answer.
                max_output_tokens=2048,
            ),
        )
        raw = (response.text or "").strip()
    except Exception as exc:
        # Expected with a free Gemini API key (no search grounding quota).
        logger.warning("Grounded context unavailable for %s: %s", name, str(exc)[:200])
        return {"context": "", "grounded": False, "word_count": 0}

    if not raw or raw == "NO_GROUNDED_CONTEXT" or len(raw) < 10:
        return {"context": "", "grounded": False, "word_count": 0}

    context = _truncate_words(raw, 50)
    return {
        "context": context,
        "grounded": True,
        "word_count": len(context.split()),
    }


def panel_thumbnail_jpeg(page_bytes: bytes, bbox: list[int], max_size: int = 512) -> bytes:
    """Crop a panel from a page image and return a small JPEG for Gemini."""
    page_img = Image.open(io.BytesIO(page_bytes))
    x1, y1, x2, y2 = [int(v) for v in bbox]
    cropped = page_img.crop((x1, y1, x2, y2))
    cropped.thumbnail((max_size, max_size), Image.LANCZOS)
    buffer = io.BytesIO()
    cropped.convert("RGB").save(buffer, format="JPEG", quality=70)
    return buffer.getvalue()


EMOTIONS = (
    "neutral", "excited", "tense", "sad", "angry",
    "mysterious", "hopeful", "shocked", "determined", "funny",
)


def _parse_json_object(raw: str) -> Any:
    cleaned = raw.strip()
    match = re.search(r"\{.*\}", cleaned, re.DOTALL)
    if match:
        cleaned = match.group(0)
    return json.loads(cleaned)


def _parse_narration_json(raw: str, expected_ids: list[str]) -> dict[str, dict[str, str]]:
    data = _parse_json_object(raw)
    items = data.get("narrations", data if isinstance(data, list) else [])
    by_id: dict[str, dict[str, str]] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        segment_id = str(item.get("segment_id", ""))
        if not segment_id:
            scene_index = item.get("scene_index")
            if scene_index is None:
                continue
            segment_id = f"scene_{int(scene_index):04d}"
        if segment_id not in expected_ids or segment_id in by_id:
            continue
        emotion = str(item.get("emotion", "neutral")).strip().lower()
        by_id[segment_id] = {
            "text": str(item.get("narration_text", "")).strip(),
            "emotion": emotion if emotion in EMOTIONS else "neutral",
            "delivery": str(item.get("delivery", "")).strip()[:160],
        }
    return by_id


def condense_research(
    *,
    name: str,
    season: str,
    chapter: str,
    genre: str,
    source_texts: list[str],
) -> dict[str, Any]:
    """Condense raw web sources into a short brief for the narrator (JSON)."""
    sources = "\n\n".join(text[:4000] for text in source_texts)
    chapter_label = f"season {season}, chapter {chapter}" if season else f"chapter {chapter or '?'}"
    prompt = f"""You prepare a research brief for a Hindi narrator who will narrate
{name} ({genre or 'manhwa'}), {chapter_label}, panel by panel.

Use ONLY the sources below. If a source is about a different work, ignore it.
Do not invent facts. Keep spoilers limited to this chapter and earlier.

SOURCES:
{sources}

Return JSON with these keys:
- "intro_blurb": at most 50 English words introducing the series for a viewer.
- "series_summary": at most 80 English words: premise and world.
- "chapter_summary": at most 80 English words about THIS chapter, only if a
  source covers this exact chapter; otherwise "".
- "characters": up to 10 objects {{"name": ..., "role": ...}} for the main
  characters. Use the name spelling the English translation uses (e.g. a wiki's
  "Sung Jin-Woo" rather than a database romanization like "Jin-U Seong"), and a
  short role such as "protagonist, E-rank hunter".
- "tone": a few words describing the mood of the story."""
    response = _generate(
        prompt,
        config=types.GenerateContentConfig(
            temperature=0.2,
            max_output_tokens=4096,
            response_mime_type="application/json",
        ),
    )
    data = _parse_json_object(response.text or "{}")
    if not isinstance(data, dict):
        raise ValueError("Research brief was not a JSON object")
    return data


def generate_narration_batch(
    *,
    series_context: str,
    research_text: str,
    chapter_info: dict[str, Any],
    story_scenes: list[dict[str, Any]],
    panel_thumbnails: dict[str, bytes],
) -> dict[str, dict[str, str]]:
    """Generate Hindi narration with an emotion and voice direction per panel.

    Returns {segment_id: {"text", "emotion", "delivery"}}.
    """
    if not story_scenes:
        return {}

    chapter = chapter_info.get("chapter", "")
    title = chapter_info.get("title", "")
    system_instruction = (
        "You are a gripping Hindi YouTube storyteller who narrates manhwa (webtoon) "
        "chapters panel by panel for a video. You write natural, spoken Hindi in "
        "Devanagari, with the energy of a dramatic recap channel: short punchy "
        "sentences, suspense, rhetorical questions, and pauses written as '...'. "
        "Describe only what the panel's text and image show; research is background "
        "for names and context, never a source of events the panels don't show. "
        "No stage directions, brackets, emojis or English sentences."
    )

    blurb = series_context.strip() or "None."
    all_results: dict[str, dict[str, str]] = {}
    previous_lines: list[str] = []
    batch_size = max(1, settings.narration_batch_size)

    for offset in range(0, len(story_scenes), batch_size):
        chunk = story_scenes[offset : offset + batch_size]
        expected_ids = [scene["segment_id"] for scene in chunk]
        continuity = "\n".join(previous_lines[-3:]) or "This is the start of the chapter."

        prompt = f"""Narrate the next panels of this manhwa chapter in Hindi.

Manhwa: {title}
Chapter: {chapter}
User's note about the series: {blurb}

RESEARCH (background only):
{research_text}

STORY SO FAR (your last lines, continue naturally from here):
{continuity}

Each panel below comes as a label, its OCR text, then its image.
For each panel write:
- "narration_text": spoken Hindi in Devanagari. Panels with dialogue or
  captions: 2-3 sentences that retell the dialogue as narration. Panels with
  no text: 1 short sentence about the visible action or mood, or "" if the
  panel adds nothing (blank, credits, a tiny fragment).
  Write character names in Devanagari as they appear in the panel text
  (e.g. "Sung Jinwoo" -> सुंग जिनवू); research may spell the same person
  differently (e.g. Jin-U Seong), so match them up and follow the panels. Keep sound effects only as feeling
  (e.g. "धड़ाम!"), never spell them in English.
- "emotion": one of {", ".join(EMOTIONS)}.
- "delivery": a short English direction for the voice actor, e.g.
  "whispering, slow, full of dread" or "fast and excited, rising voice".

Rules: do not repeat earlier lines; vary sentence openings; the very first
panel of the chapter may open with one hook sentence about the series.

Respond ONLY with JSON:
{{"narrations": [{{"segment_id": "...", "narration_text": "...", "emotion": "...", "delivery": "..."}}]}}"""

        parts: list[types.Part] = [types.Part.from_text(text=prompt)]
        for scene in chunk:
            ocr_text = (scene.get("text") or "").strip() or "(no text)"
            parts.append(types.Part.from_text(
                text=f'\nPANEL segment_id="{scene["segment_id"]}" OCR: "{ocr_text[:500]}"'
            ))
            thumb = panel_thumbnails.get(scene["segment_id"])
            if thumb:
                parts.append(types.Part.from_bytes(data=thumb, mime_type="image/jpeg"))

        response = _generate(
            parts,
            config=types.GenerateContentConfig(
                system_instruction=system_instruction,
                temperature=0.8,
                max_output_tokens=8192,
                response_mime_type="application/json",
            ),
        )
        parsed = _parse_narration_json(response.text or "", expected_ids)
        for segment_id in expected_ids:
            item = parsed.get(segment_id) or {"text": "", "emotion": "neutral", "delivery": ""}
            all_results[segment_id] = item
            if item["text"]:
                previous_lines.append(item["text"])

    return all_results


# ---------------------------------------------------------------- voice


def synthesize_speech(text: str, *, emotion: str, delivery: str) -> bytes:
    """Expressive Hindi speech from Gemini TTS. Returns 16-bit mono PCM at 24 kHz."""
    direction = delivery or f"{emotion} tone"
    prompt = (
        "You are a dramatic Hindi storyteller narrating a manhwa recap video. "
        f"Read the following Hindi line {direction}. Emotion: {emotion}. "
        "Sound natural and expressive, not robotic.\n\n"
        f"{text}"
    )
    models = [settings.tts_gemini_model] + [
        m.strip() for m in settings.tts_gemini_fallback_models.split(",") if m.strip()
    ]
    config = types.GenerateContentConfig(
        response_modalities=["AUDIO"],
        speech_config=types.SpeechConfig(
            voice_config=types.VoiceConfig(
                prebuilt_voice_config=types.PrebuiltVoiceConfig(
                    voice_name=settings.tts_gemini_voice
                )
            )
        ),
    )
    # The TTS models now and then answer with no audio at all (empty content,
    # finish_reason OTHER). That is random, so retry the same line a few times.
    last_reason = ""
    for attempt in range(3):
        response = _generate(prompt, models=models, attempts_per_model=4, config=config)
        candidate = (response.candidates or [None])[0]
        parts = candidate.content.parts if candidate and candidate.content else None
        data = parts[0].inline_data.data if parts and parts[0].inline_data else None
        if data:
            return data
        last_reason = str(getattr(candidate, "finish_reason", "") or "no candidate")
        logger.warning("Gemini TTS returned no audio (%s), retry %d/3", last_reason, attempt + 1)
        time.sleep(2)
    raise ValueError(f"Gemini TTS returned no audio ({last_reason})")
