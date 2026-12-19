from langgraph.graph import StateGraph, END
from typing import TypedDict, List, Optional
from db import database, storage
import re
import io

class PipelineState(TypedDict):
    job_id: str
    pdf_storage_path: str
    page_urls: List[dict]
    panels: List[dict]
    ocr_results: List[dict]
    status: str
    series_context: str
    chapter_info: dict
    story_summary: str
    scenes: List[dict]
    panel_descriptions: List[str]
    rolling_summary: str
    narration: List[dict]
    error: Optional[str]
    audio_urls: List[dict]
    combined_audio_path: str
    combined_audio_url: str
    timings: List[dict]
    manhwa_name: str
    genre: str
    season: str
    chapter_number: str
    research: dict
    tts_engine: str

def extract_pages_node(state: PipelineState) -> PipelineState:
    from workers.tasks import extract_pages

    page_urls = extract_pages(state["pdf_storage_path"], state["job_id"])
    state["page_urls"] = page_urls
    state["status"] = "EXTRACTED"
    update_job_status(state["job_id"], state["status"])
    return state

def detect_panels_node(state: PipelineState) -> PipelineState:
    from workers.tasks import detect_panels

    panels_all = [
        detect_panels(page["path"], i)
        for i, page in enumerate(state["page_urls"])
    ]

    all_panels = []
    for page_data in panels_all:
        page_num = page_data["page_number"]
        page_path = state["page_urls"][page_num]["path"]
        boxes = page_data["boxes"]

        if len(boxes) == 0:
            all_panels.append({
                "page_number": page_num,
                "bbox": [0, 0, 1200, 1600],
                "page_path": page_path
            })
        else:
            for box in boxes:
                all_panels.append({
                    "page_number": page_num,
                    "bbox": box,
                    "page_path": page_path
                })

    state["panels"] = all_panels
    state["status"] = "PANELS_DETECTED"
    update_job_status(state["job_id"], state["status"])
    return state


def update_job_status(job_id: str, status: str):
    try:
        database.update_job(job_id, {"status": status})
    except Exception as e:
        print(f"Failed to update job status: {e}")


def crop_and_ocr_node(state: PipelineState) -> PipelineState:
    from workers.tasks import crop_and_ocr

    ocr_results = [
        crop_and_ocr(panel, idx)
        for idx, panel in enumerate(state["panels"])
    ]

    ocr_results.sort(key=lambda x: x["panel_index"])
    state["ocr_results"] = ocr_results
    state["status"] = "OCR_COMPLETED"
    update_job_status(state["job_id"], state["status"])
    return state


def apply_chapter_metadata_node(state: PipelineState) -> PipelineState:
    """Set chapter metadata from user input. Series context comes from upload preview."""
    title = (state.get("manhwa_name") or "").strip() or "Unknown"
    chapter_num = (state.get("chapter_number") or "").strip()
    season = (state.get("season") or "").strip()

    chapter_label = f"Chapter {chapter_num}" if chapter_num else "Chapter ?"
    if season:
        chapter_label = f"Season {season}, {chapter_label}"

    state["chapter_info"] = {
        "title": title,
        "chapter": chapter_label,
        "season": season,
        "is_correct": bool(chapter_num),
    }
    if not state.get("series_context"):
        state["series_context"] = ""

    state["status"] = "CHAPTER_DETECTED"
    update_job_status(state["job_id"], state["status"])
    return state


def research_context_node(state: PipelineState) -> PipelineState:
    """Look up the series and chapter online so the script uses the right names and context."""
    from core.research import build_brief

    chapter_info = state.get("chapter_info", {})
    title = chapter_info.get("title", "")
    state["research"] = build_brief(
        "" if title == "Unknown" else title,
        season=state.get("season", ""),
        chapter=state.get("chapter_number", ""),
        genre=state.get("genre", ""),
    )
    if not state.get("series_context") and state["research"].get("intro_blurb"):
        state["series_context"] = state["research"]["intro_blurb"]
    state["status"] = "RESEARCHED"
    update_job_status(state["job_id"], state["status"])
    return state


# Panels without OCR text are kept as visual beats when they are big enough to
# be real artwork rather than a sliver between gutters (page px at scale 2).
MIN_VISUAL_PANEL_PX = 220


def _is_visual_panel(panel: dict) -> bool:
    x1, y1, x2, y2 = panel.get("bbox", [0, 0, 0, 0])
    return (x2 - x1) >= MIN_VISUAL_PANEL_PX and (y2 - y1) >= MIN_VISUAL_PANEL_PX


def build_scenes_node(state: PipelineState) -> PipelineState:
    SKIP_KEYWORDS = [
        "author", "note", "credit", "disclaimer", "support the official",
        "read this from the official", "free release", "patreon",
        "help us release faster", "more content better quality",
        "artist", "editor", "scanlation", "typeset", "proofread",
        "do not repost", "do not redistribute", "fan translation",
        "this is a fan translation", "unofficial", "non profit",
        "to be continued"
    ]

    scenes = []
    story_index = 0
    for i, ocr in enumerate(state["ocr_results"]):
        text = ocr["text"].lower()
        is_skip = any(keyword in text for keyword in SKIP_KEYWORDS)
        if not text.strip() or text in ["", "44^^^44||"]:
            panel_idx = ocr["panel_index"]
            panel = state["panels"][panel_idx] if panel_idx < len(state["panels"]) else {}
            is_skip = not _is_visual_panel(panel)
        if is_skip:
            scenes.append({
                "scene_index": i,
                "segment_id": f"scene_{i:04d}",
                "panels": [ocr["panel_index"]],
                "text": ocr["text"],
                "is_story": False
            })
        else:
            scenes.append({
                "scene_index": i,
                "story_index": story_index,
                "segment_id": f"scene_{i:04d}",
                "panels": [ocr["panel_index"]],
                "text": ocr["text"],
                "is_story": True
            })
            story_index += 1

    state["scenes"] = scenes
    state["rolling_summary"] = ""
    state["status"] = "SCENE_BUILDING"
    update_job_status(state["job_id"], state["status"])
    return state


def _build_panel_thumbnails(state: PipelineState, story_scenes: list[dict]) -> dict[str, bytes]:
    from core.gemini_client import panel_thumbnail_jpeg

    page_cache: dict[str, bytes] = {}
    thumbnails: dict[str, bytes] = {}

    for scene in story_scenes:
        segment_id = scene["segment_id"]
        panel_idx = scene["panels"][0]
        if panel_idx >= len(state["panels"]):
            continue
        panel = state["panels"][panel_idx]
        page_path = panel["page_path"]
        if page_path not in page_cache:
            page_cache[page_path] = storage.download("pages", page_path)
        try:
            thumbnails[segment_id] = panel_thumbnail_jpeg(
                page_cache[page_path],
                panel["bbox"],
            )
        except Exception as exc:
            print(f"Thumbnail failed for {segment_id}: {exc}")

    return thumbnails


def generate_narration_node(state: PipelineState) -> PipelineState:
    """Hindi narration with an emotion and voice direction for every story panel."""
    from core.gemini_client import generate_narration_batch
    from core.research import brief_as_prompt_text

    story_scenes = [
        {
            "scene_index": scene["scene_index"],
            "segment_id": scene["segment_id"],
            "text": scene["text"],
            "panels": scene["panels"],
        }
        for scene in state["scenes"]
        if scene.get("is_story")
    ]

    panel_thumbnails = _build_panel_thumbnails(state, story_scenes)
    narration_by_id = generate_narration_batch(
        series_context=state.get("series_context", ""),
        research_text=brief_as_prompt_text(state.get("research") or {}),
        chapter_info=state.get("chapter_info", {}),
        story_scenes=story_scenes,
        panel_thumbnails=panel_thumbnails,
    )

    narrations = []
    for scene in state["scenes"]:
        segment_id = scene["segment_id"]
        item = narration_by_id.get(segment_id) if scene.get("is_story") else None
        text = re.sub(r"\([^)]*\)", "", (item or {}).get("text", "")).strip()
        narrations.append({
            "scene_index": scene["scene_index"],
            "segment_id": segment_id,
            "narration_text": text,
            "emotion": (item or {}).get("emotion", "neutral"),
            "delivery": (item or {}).get("delivery", ""),
        })

    state["narration"] = narrations
    state["status"] = "SCRIPT_GENERATING"
    update_job_status(state["job_id"], state["status"])
    return state


def synthesize_audio_node(state: PipelineState) -> PipelineState:
    """Expressive voice per panel, then one master track on an exact timeline."""
    from core.voice import build_timeline, synthesize_clips

    story_scenes = [scene for scene in state["scenes"] if scene.get("is_story")]
    narration_by_id = {item["segment_id"]: item for item in state["narration"]}
    to_speak = [
        narration_by_id[scene["segment_id"]]
        for scene in story_scenes
        if narration_by_id.get(scene["segment_id"], {}).get("narration_text", "").strip()
    ]

    clips, engine = synthesize_clips(to_speak)

    audio_urls: list[dict] = []
    for segment_id, clip in clips.items():
        buffer = io.BytesIO()
        clip.export(buffer, format="mp3", bitrate="96k")
        path = f"{state['job_id']}/audio/{segment_id}.mp3"
        storage.upload("audio", path, buffer.getvalue(), "audio/mpeg")
        audio_urls.append({"segment_id": segment_id, "path": path})

    master, timings = build_timeline(story_scenes, narration_by_id, clips)
    if len(master) > 0 and clips:
        combined = io.BytesIO()
        master.export(combined, format="mp3", bitrate="128k")
        combined_path = f"{state['job_id']}/audio/combined.mp3"
        storage.upload("audio", combined_path, combined.getvalue(), "audio/mpeg")
        state["combined_audio_path"] = combined_path
    else:
        state["combined_audio_path"] = ""
    state["combined_audio_url"] = ""

    state["audio_urls"] = audio_urls
    state["timings"] = timings
    state["tts_engine"] = engine
    state["status"] = "TTS_COMPLETED"
    update_job_status(state["job_id"], state["status"])
    return state


def build_pipeline_graph():
    graph = StateGraph(PipelineState)

    graph.add_node("extract_pages", extract_pages_node)
    graph.add_node("detect_panels", detect_panels_node)
    graph.add_node("crop_and_ocr", crop_and_ocr_node)
    graph.add_node("apply_chapter_metadata", apply_chapter_metadata_node)
    graph.add_node("research_context", research_context_node)
    graph.add_node("build_scenes", build_scenes_node)
    graph.add_node("generate_narration", generate_narration_node)
    graph.add_node("synthesize_audio", synthesize_audio_node)

    graph.set_entry_point("extract_pages")
    graph.add_edge("extract_pages", "detect_panels")
    graph.add_edge("detect_panels", "crop_and_ocr")
    graph.add_edge("crop_and_ocr", "apply_chapter_metadata")
    graph.add_edge("apply_chapter_metadata", "research_context")
    graph.add_edge("research_context", "build_scenes")
    graph.add_edge("build_scenes", "generate_narration")
    graph.add_edge("generate_narration", "synthesize_audio")
    graph.add_edge("synthesize_audio", END)

    return graph.compile()


def run_pipeline(state: PipelineState):
    graph = build_pipeline_graph()
    final_state = graph.invoke(state)
    return final_state
