// Demo mode (VITE_DEMO_MODE=true). Chapters listed here were processed once
// ahead of time; their results live in public/demo/. Uploading one of these
// exact PDFs replays the normal progress steps with timed waits, then shows the
// stored video: nothing is uploaded, processed or rendered. Any other PDF goes
// to the real backend when VITE_API_BASE_URL is set; without it, the site
// shows DEMO_ONLY_MESSAGE.

export const DEMO_MODE = import.meta.env.VITE_DEMO_MODE === "true";

const DEMO_CHAPTERS = [
  {
    id: "solo-leveling-ch0",
    // SHA-256 and size of "Solo Leveling - Chapter 0.pdf"
    sha256: "897b3774530d503257b423677f711f1d597e7b4e2519d1b299d0605360e562f5",
    size: 2423612,
    namePattern: /solo\s*leveling/i,
    dataUrl: "/demo/solo-leveling-ch0.json",
  },
];

export const DEMO_ONLY_MESSAGE =
  "This demo has one cached chapter: Solo Leveling – Chapter 0. Upload that PDF to see the full flow.";

// Script stage: about 50 seconds, following the real pipeline's steps.
const SCRIPT_STAGES = [
  { at: 0, status: "QUEUED", progress: 5 },
  { at: 3, status: "PROCESSING", progress: 8 },
  { at: 6, status: "EXTRACTED", progress: 15 },
  { at: 12, status: "PANELS_DETECTED", progress: 30 },
  { at: 20, status: "OCR_COMPLETED", progress: 50 },
  { at: 24, status: "CHAPTER_DETECTED", progress: 55 },
  { at: 28, status: "RESEARCHED", progress: 62 },
  { at: 33, status: "SCENE_BUILDING", progress: 70 },
  { at: 40, status: "SCRIPT_GENERATING", progress: 80 },
];
const SCRIPT_TOTAL_SECONDS = 50;
// Video stage: about 30 seconds of "rendering".
const VIDEO_TOTAL_SECONDS = 30;

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function sha256Hex(file) {
  const digest = await crypto.subtle.digest("SHA-256", await file.arrayBuffer());
  return Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, "0")).join("");
}

async function findChapter(file) {
  const candidates = DEMO_CHAPTERS.filter((chapter) => chapter.size === file.size);
  if (candidates.length === 0) return null;
  const hash = await sha256Hex(file);
  return candidates.find((chapter) => chapter.sha256 === hash) || null;
}

const dataCache = new Map();
async function loadChapterData(chapter) {
  if (!dataCache.has(chapter.id)) {
    dataCache.set(
      chapter.id,
      fetch(chapter.dataUrl).then((response) => {
        if (!response.ok) throw new Error(`Demo data missing (HTTP ${response.status})`);
        return response.json();
      }),
    );
  }
  return dataCache.get(chapter.id);
}

export function isDemoTask(taskId) {
  return typeof taskId === "string" && taskId.startsWith("demo:");
}

// --------------------------------------------------------------- API stand-ins

export async function demoPreviewContext({ manhwaName }) {
  await sleep(1200);
  const chapter = DEMO_CHAPTERS.find((c) => c.namePattern.test(manhwaName || ""));
  if (!chapter) return { context: "", grounded: false, word_count: 0 };
  const data = await loadChapterData(chapter);
  const context = data.intro_blurb || "";
  return { context, grounded: Boolean(context), word_count: context.split(/\s+/).filter(Boolean).length };
}

/** Returns { task_id } for a cached chapter, or null if the PDF isn't one. */
export async function demoStartTask(file) {
  const chapter = file ? await findChapter(file) : null;
  if (!chapter) return null;
  loadChapterData(chapter).catch(() => {}); // warm the cache
  const taskId = `demo:${chapter.id}:${Date.now()}`;
  sessionStorage.setItem(`demoTaskStart:${taskId}`, String(Date.now()));
  await sleep(1500); // "uploading"
  return { task_id: taskId };
}

export async function demoTaskStatus(taskId) {
  const [, chapterId] = taskId.split(":");
  const chapter = DEMO_CHAPTERS.find((c) => c.id === chapterId);
  if (!chapter) return { state: "FAILURE", progress: 0, error: "Unknown demo task" };

  const started = Number(sessionStorage.getItem(`demoTaskStart:${taskId}`)) || Date.now();
  const elapsed = (Date.now() - started) / 1000;
  if (elapsed < SCRIPT_TOTAL_SECONDS) {
    const stage = [...SCRIPT_STAGES].reverse().find((s) => elapsed >= s.at) || SCRIPT_STAGES[0];
    return { state: "PROCESSING", progress: stage.progress, status: stage.status, result: null };
  }

  const data = await loadChapterData(chapter);
  return {
    state: "SUCCESS",
    progress: 100,
    result: {
      ...data,
      // videoMaker sees this marker and plays back the stored video.
      audio_url: data.video_url,
      demo: true,
    },
  };
}

// ----------------------------------------------------------- video stand-in

export function isDemoVideoRequest(audioUrl) {
  return DEMO_MODE && typeof audioUrl === "string" && audioUrl.startsWith("/demo/");
}

export async function demoGenerateVideo({ audioUrl, scenes = [], onProgress, onLog }) {
  const log = (msg) => { if (onLog) onLog(msg); };
  log("[WebCodecs] Starting optimized generation...");
  log("[Download] Fetching assets...");
  const download = fetch(audioUrl).then((response) => {
    if (!response.ok) throw new Error(`Video download failed: HTTP ${response.status}`);
    return response.blob();
  });

  const count = Math.max(1, scenes.length);
  const stepMs = (VIDEO_TOTAL_SECONDS * 1000 * 0.85) / count;
  for (let i = 0; i < count; i++) {
    await sleep(stepMs);
    const scene = scenes[i] || {};
    const seconds = Number(scene.duration) || 0;
    log(`[Render] Scene ${i + 1}/${count}: ${seconds.toFixed(2)}s (${Math.round(seconds * 24)} frames)`);
    if (onProgress) onProgress(((i + 1) / count) * 80);
  }
  log("[Audio] Mixing audio...");
  await sleep(VIDEO_TOTAL_SECONDS * 1000 * 0.1);
  if (onProgress) onProgress(92);
  log("[Finalize] Saving video...");
  const blob = await download;
  await sleep(VIDEO_TOTAL_SECONDS * 1000 * 0.05);
  if (onProgress) onProgress(100);
  log("[Done] Video created!");

  const last = scenes[scenes.length - 1];
  return {
    videoUrl: URL.createObjectURL(blob),
    blob,
    duration: Number(last?.end_time) || 0,
  };
}
