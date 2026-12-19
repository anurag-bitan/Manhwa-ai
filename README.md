# Manhwa AI

Turn a manhwa (Korean webtoon) chapter PDF into a **Hindi-narrated video**: upload one file, get back an MP4 with an emotional voice-over that stays in sync with every panel.

**Live:** https://manhwa-ai-509114.web.app — sign in and upload a chapter PDF. *Solo Leveling – Chapter 0* plays instantly from a cache (see [Demo mode](#demo-mode)); any other chapter runs the full pipeline on Cloud Run (about 3 minutes).

---

## What it does

1. **Reads the chapter** – renders every PDF page, finds the panels, and reads the text with OCR.
2. **Researches the series** – looks it up on AniList, Wikipedia and the series' fan wiki so names and context are right.
3. **Writes the script** – Gemini narrates each panel in Hindi from its image and text, tagging every line with an emotion and a voice direction.
4. **Voices it** – text-to-speech per panel, with emotion carried by pace, pitch and volume.
5. **Builds the video in your browser** – each panel gets zoom or pan motion, timed exactly to its line, encoded with WebCodecs into an MP4.

## Architecture

```
Browser (React)  ── ID token ──▶  FastAPI API  ── starts ──▶  Pipeline worker (LangGraph)
   │  signed links                    │                          │  OCR · research · script · voice
   ▼                                  ▼                          ▼
S3 storage (PDFs, pages, audio)   PostgreSQL (jobs, quotas)   Gemini · AniList · Wikipedia · Fandom · TTS
```

| Layer | Technology |
| --- | --- |
| Frontend | React 19, Vite, Tailwind CSS 4, Firebase Auth, WebCodecs + mp4-muxer |
| API | FastAPI, firebase-admin, psycopg 3, boto3 |
| Pipeline | LangGraph, pypdfium2, OpenCV, PaddleOCR, Google Gen AI SDK, edge-tts, pydub |
| Data | PostgreSQL (Docker locally, Neon in the cloud), S3-compatible storage (SeaweedFS locally, Cloudflare R2 in the cloud) |
| AI | Gemini 3.5 Flash-Lite (research brief, script); Edge TTS or Gemini TTS (voice) |
| Hosting | Firebase Hosting (frontend); Cloud Run service + Cloud Run Job (backend target) |

**Design highlights**

- **No render servers.** The video is encoded in the viewer's browser, so rendering costs nothing and scales with users.
- **Frame-accurate sync.** The worker builds one timeline from the same audio pieces it stitches together; the browser draws each panel until its end time on that clock (measured drift: 0.02 s over a 4-minute video).
- **Files never pass through the API.** Uploads and downloads use short-lived signed links to a private bucket.
- **Race-free quotas.** Per-user and global limits run inside Postgres functions under advisory locks.
- **Resilient AI calls.** Retries with backoff on rate limits and overloads, model fallbacks, and research that never fails a job.

## Repository layout

```
frontend/              React app (pages, API client, video maker, demo mode)
  public/demo/         cached demo chapter (video, pages, timeline)
backend/
  api/routers/         HTTP endpoints: uploads, jobs, series preview
  core/                settings, auth, pipeline graph, research, Gemini, voice
  db/                  Postgres access, S3 storage, schema.sql
  workers/             page rendering, panel detection, OCR, Cloud Run Job entry
  tests/               unit tests
  docker-compose.yml   local Postgres + S3 storage
deploy/                Cloud Run environment templates
docs/                  deployment notes
.github/workflows/     auto-deploy of the website
```

## Run it locally

**Prerequisites:** Docker Desktop, Node.js 20+, [uv](https://docs.astral.sh/uv/) (for Python 3.11), ffmpeg, a Firebase project with Google and Email/Password sign-in, and a free [Gemini API key](https://aistudio.google.com/apikey).

```bash
# 1. Settings
cp backend/.env.example backend/.env       # add FIREBASE_PROJECT_ID and GEMINI_API_KEY
cp frontend/.env.example frontend/.env     # add your Firebase web app config

# 2. Database + file storage
cd backend
docker compose up -d

# 3. Python environment (once)
uv venv .venv --python 3.11 --seed
uv pip install --python .venv/bin/python -r requirements-worker.txt
uv pip install --python .venv/bin/python paddlepaddle==2.6.2 paddleocr==2.7.3

# 4. Website + API together
cd ../frontend
npm ci
npm start            # website on http://localhost:5173, API on http://localhost:8000
```

> **Windows:** use `.venv\Scripts\python.exe`, then also run `uv pip install --python .venv\Scripts\python.exe "protobuf>=6.33.5,<7"` — PaddlePaddle pins an old protobuf on Windows only. `npm start` already sets `PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION=python`, which PaddleOCR then needs.

**Tests**

```bash
cd backend
python -m unittest discover tests
```

## Configuration

Backend settings live in `backend/core/config.py` and are read from `backend/.env`. The most useful ones:

| Setting | Default | Purpose |
| --- | --- | --- |
| `GEMINI_API_KEY` | – | Free AI Studio key (leave empty to use Vertex AI) |
| `GEMINI_MODEL` | `gemini-3.5-flash-lite` | Model for research and script |
| `TTS_ENGINE` | `edge` | `edge` (free, unlimited) or `gemini` (most expressive; needs billing) |
| `RESEARCH_ENABLED` | `true` | Look up the series before writing the script |
| `MAX_PIPELINE_STARTS_PER_USER_30D` | `3` | Jobs per user per 30 days |
| `PIPELINE_EXECUTION_MODE` | `local` | `local` (in the API process) or `cloud_run` |

## Demo mode

The live site is built with `npm run build:demo`. Uploading a cached chapter (matched by size and SHA-256) replays the real processing stages with timed steps, then plays the stored video, with no backend work or quota used. Any other PDF goes to the real backend set in `VITE_API_BASE_URL`; without one, it gets a friendly "only the sample is cached" message. Sign-in is always real Firebase.

## Deployment

Every push to `main` that touches the website rebuilds the demo and deploys it to Firebase Hosting through GitHub Actions (`.github/workflows/deploy.yml`). It needs one repository secret, `FIREBASE_SERVICE_ACCOUNT`: the JSON key of a Google Cloud service account allowed to deploy Firebase Hosting.

Manual deploy: `cd frontend && npm run deploy:demo`.

**Backend** (Google Cloud, `europe-west1`):

| Part | Service |
| --- | --- |
| API | Cloud Run service `manhwa-api` (1 vCPU, 512 MiB, scales 0 to 1) |
| Pipeline | Cloud Run Job `manhwa-pipeline` (2 vCPU, 4 GiB), one execution per chapter |
| Database | Neon (PostgreSQL, Frankfurt) |
| Files | Cloudflare R2 bucket with CORS for the site's origins |
| Secrets | Secret Manager: `database-url`, `r2-secret-access-key`, `gemini-api-key` |

Build and deploy from `backend/`:

```bash
gcloud builds submit --config cloudbuild.yaml --substitutions=_REGION=europe-west1,_REPOSITORY=manhwa .
gcloud run jobs update manhwa-pipeline --image europe-west1-docker.pkg.dev/<project>/manhwa/manhwa-worker:latest --region europe-west1
gcloud run deploy manhwa-api --image europe-west1-docker.pkg.dev/<project>/manhwa/manhwa-api:latest --region europe-west1
```

Settings come from `deploy/api.env.yaml` and `deploy/worker.env.yaml` (copy the `.example` files). Use a Gemini key from a Google Cloud project **without** billing: a key from a billed project switches to prepaid AI Studio credits.

**Worker image note:** PaddlePaddle 2.6 bundles its own zlib, so the image loads Python's `zlib` at interpreter start (a `.pth` file) and pins `pyclipper==1.3.0.post6`; otherwise OCR crashes on Linux.

## Roadmap

- A queue with parallel workers instead of one job at a time.
- Cache results by PDF hash; clean up old files automatically.
- A learned panel detector for art that runs edge to edge.
