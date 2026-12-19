"""Narration audio: expressive TTS per panel and an exact audio/video timeline."""

from __future__ import annotations

import asyncio
import io
import logging
import re
import threading
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from pydub import AudioSegment
from pydub.silence import detect_leading_silence

from core.config import settings


logger = logging.getLogger(__name__)

# Edge neural voices have no emotion styles for Hindi, so emotion is carried by
# speaking rate, pitch and volume.
EDGE_PROSODY: dict[str, dict[str, str]] = {
    "neutral": {"rate": "+0%", "pitch": "+0Hz", "volume": "+0%"},
    "excited": {"rate": "+12%", "pitch": "+6Hz", "volume": "+10%"},
    "tense": {"rate": "-6%", "pitch": "-3Hz", "volume": "+0%"},
    "sad": {"rate": "-14%", "pitch": "-6Hz", "volume": "-10%"},
    "angry": {"rate": "+8%", "pitch": "+2Hz", "volume": "+15%"},
    "mysterious": {"rate": "-12%", "pitch": "-5Hz", "volume": "-5%"},
    "hopeful": {"rate": "+4%", "pitch": "+4Hz", "volume": "+5%"},
    "shocked": {"rate": "+10%", "pitch": "+8Hz", "volume": "+10%"},
    "determined": {"rate": "+2%", "pitch": "-2Hz", "volume": "+10%"},
    "funny": {"rate": "+8%", "pitch": "+5Hz", "volume": "+5%"},
}

# Longer breath after heavier moments.
EXTRA_PAUSE_MS = {"tense": 250, "sad": 350, "mysterious": 300, "shocked": 200}


def trim_silence(segment: AudioSegment, threshold_db: float = -45.0, keep_ms: int = 60) -> AudioSegment:
    """Cut leading/trailing silence so timings match what is actually spoken."""
    if len(segment) == 0:
        return segment
    start = max(0, detect_leading_silence(segment, silence_threshold=threshold_db) - keep_ms)
    end_trim = detect_leading_silence(segment.reverse(), silence_threshold=threshold_db)
    end = min(len(segment), len(segment) - end_trim + keep_ms)
    if end - start < 200:  # nothing audible: keep the original
        return segment
    return segment[start:end]


# ---------------------------------------------------------------- engines


def _gemini_clip(item: dict[str, Any]) -> AudioSegment:
    from core.gemini_client import synthesize_speech

    pcm = synthesize_speech(
        item["narration_text"],
        emotion=item.get("emotion", "neutral"),
        delivery=item.get("delivery", ""),
    )
    return AudioSegment(data=pcm, sample_width=2, frame_rate=24000, channels=1)


def speakable_text(text: str) -> str:
    """Keep only what a Hindi voice can read: letters (any script), digits,
    spaces and basic punctuation. Emojis, symbols and odd quote marks can make
    Edge TTS return no audio at all."""
    kept = []
    for ch in text:
        cat = unicodedata.category(ch)
        if cat[0] in ("L", "M", "N") or ch.isspace() or ch in ".,!?;:'-\u0964\u0965":
            kept.append(ch)
        else:
            kept.append(" ")
    cleaned = re.sub(r"\s+", " ", "".join(kept)).strip()
    return cleaned


async def _edge_once(text: str, prosody: dict[str, str]) -> AudioSegment:
    import edge_tts

    communicate = edge_tts.Communicate(text, settings.tts_edge_voice, **prosody)
    buffer = io.BytesIO()
    async for chunk in communicate.stream():
        if chunk["type"] == "audio":
            buffer.write(chunk["data"])
    return AudioSegment.from_file(io.BytesIO(buffer.getvalue()), format="mp3")


async def _edge_clip(item: dict[str, Any]) -> AudioSegment | None:
    """One line of speech. Tries the text as written (twice), then a cleaned
    version; returns None if Edge still sends no audio, so one unspeakable line
    leaves its panel silent instead of failing the job."""
    prosody = EDGE_PROSODY.get(item.get("emotion", "neutral"), EDGE_PROSODY["neutral"])
    text = item["narration_text"]
    attempts = [text, text, speakable_text(text)]
    last_error: Exception | None = None
    for attempt, candidate in enumerate(attempts):
        if not candidate:
            continue
        try:
            return await _edge_once(candidate, prosody)
        except Exception as exc:
            last_error = exc
            await asyncio.sleep(1 + attempt)
    logger.warning(
        "Edge TTS gave no audio for %s (%s); leaving that panel silent",
        item.get("segment_id"), str(last_error)[:120],
    )
    return None


def _synthesize_gemini(items: list[dict[str, Any]]) -> dict[str, AudioSegment]:
    failed = threading.Event()

    def one(item: dict[str, Any]) -> AudioSegment:
        # Once any clip has failed the job switches to Edge, so stop spending
        # quota and time on the rest.
        if failed.is_set():
            raise RuntimeError("cancelled after an earlier Gemini TTS failure")
        try:
            return _gemini_clip(item)
        except Exception:
            failed.set()
            raise

    with ThreadPoolExecutor(max_workers=max(1, settings.tts_concurrency)) as pool:
        clips = list(pool.map(one, items))
    return {item["segment_id"]: clip for item, clip in zip(items, clips)}


def _synthesize_edge(items: list[dict[str, Any]]) -> dict[str, AudioSegment]:
    async def run() -> list[AudioSegment | None]:
        semaphore = asyncio.Semaphore(max(1, settings.tts_concurrency))

        async def one(item: dict[str, Any]) -> AudioSegment | None:
            async with semaphore:
                return await _edge_clip(item)

        return await asyncio.gather(*(one(item) for item in items))

    clips = asyncio.run(run())
    missing = sum(1 for clip in clips if clip is None)
    if missing * 2 > len(items):
        # Most lines failing means the service itself is down, not bad text.
        raise RuntimeError(f"Edge TTS returned no audio for {missing} of {len(items)} lines")
    return {item["segment_id"]: clip for item, clip in zip(items, clips) if clip is not None}


def synthesize_clips(items: list[dict[str, Any]]) -> tuple[dict[str, AudioSegment], str]:
    """Return {segment_id: trimmed clip} and the engine actually used."""
    if not items:
        return {}, settings.tts_engine
    engine = settings.tts_engine.strip().lower()
    clips: dict[str, AudioSegment] | None = None
    if engine == "gemini":
        try:
            clips = _synthesize_gemini(items)
        except Exception as exc:
            logger.warning(
                "Gemini TTS failed (%s); using the Edge voice for the whole job",
                str(exc)[:200],
            )
            engine = "edge"
    if clips is None:
        engine = "edge"
        clips = _synthesize_edge(items)
    return {sid: trim_silence(clip) for sid, clip in clips.items()}, engine


# ---------------------------------------------------------------- timeline


def build_timeline(
    story_scenes: list[dict[str, Any]],
    narration_by_id: dict[str, dict[str, Any]],
    clips: dict[str, AudioSegment],
) -> tuple[AudioSegment, list[dict[str, Any]]]:
    """Lay every story panel on one continuous timeline.

    Narrated panels last as long as their clip plus a short pause; panels with
    no narration stay up for ``silent_panel_seconds`` over silence. The master
    track is built from exactly these pieces, so the video can use the
    timings as-is and stay in sync to the frame.
    """
    master = AudioSegment.silent(duration=0, frame_rate=24000)
    timings: list[dict[str, Any]] = []
    for scene in story_scenes:
        segment_id = scene["segment_id"]
        clip = clips.get(segment_id)
        start_ms = len(master)
        if clip is not None:
            emotion = narration_by_id.get(segment_id, {}).get("emotion", "neutral")
            pause = settings.panel_pause_ms + EXTRA_PAUSE_MS.get(emotion, 0)
            piece = clip.set_frame_rate(24000).set_channels(1) + AudioSegment.silent(
                duration=pause, frame_rate=24000
            )
        else:
            piece = AudioSegment.silent(
                duration=int(settings.silent_panel_seconds * 1000), frame_rate=24000
            )
        master += piece
        end_ms = len(master)
        timings.append({
            "segment_id": segment_id,
            "scene_index": scene["scene_index"],
            "start_time": start_ms / 1000.0,
            "end_time": end_ms / 1000.0,
            "duration": (end_ms - start_ms) / 1000.0,
            "narrated": clip is not None,
        })
    return master, timings
