from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    # PostgreSQL connection string (local Docker or Neon; Neon needs ?sslmode=require).
    database_url: str = ""
    # S3-compatible object storage (local SeaweedFS or Cloudflare R2).
    s3_endpoint_url: str = ""
    s3_access_key_id: str = ""
    s3_secret_access_key: str = ""
    s3_bucket: str = "manhwa"
    s3_region: str = "auto"
    firebase_project_id: str = ""
    # Set GEMINI_API_KEY (Google AI Studio) to use Gemini without GCP billing;
    # leave it empty to use Vertex AI with the GCP project's credentials.
    gemini_api_key: str = ""
    vertex_location: str = "europe-west1"
    gemini_model: str = "gemini-3.5-flash-lite"
    # Tried in order when the main model is overloaded (HTTP 503/429).
    gemini_fallback_models: str = "gemini-3.5-flash,gemini-flash-latest"
    cors_allowed_origins: str = "http://localhost:5173,http://127.0.0.1:5173"
    storage_signed_url_ttl_seconds: int = 7200
    max_pdf_bytes: int = 50 * 1024 * 1024
    pipeline_execution_mode: str = "local"
    gcp_project_id: str = ""
    gcp_region: str = "europe-west1"
    cloud_run_job_name: str = "manhwa-pipeline"
    cloud_run_job_timeout_seconds: int = 7200
    max_pipeline_starts_per_user_30d: int = 3
    max_pipeline_starts_global_30d: int = 10
    max_pending_uploads_per_user: int = 2
    max_pending_uploads_global: int = 5
    narration_batch_size: int = 12
    # Look up the series/chapter on AniList, Wikipedia and Fandom before scripting.
    research_enabled: bool = True
    # Voice: "edge" (Microsoft Edge neural voice, free and unlimited, emotion via
    # speed/pitch/volume) or "gemini" (expressive, follows emotion directions;
    # needs billing: the free tier allows only 10 voice requests/day per model,
    # a chapter needs ~40). If Gemini TTS fails for any panel the whole job
    # falls back to "edge" so the video keeps one consistent voice.
    tts_engine: str = "edge"
    tts_gemini_model: str = "gemini-3.1-flash-tts-preview"
    tts_gemini_fallback_models: str = "gemini-2.5-flash-preview-tts"
    tts_gemini_voice: str = "Charon"
    tts_edge_voice: str = "hi-IN-MadhurNeural"
    tts_concurrency: int = 3
    # Timeline: pause after each narrated panel, and how long a panel with no
    # narration stays on screen (silence is added to the audio to match).
    panel_pause_ms: int = 350
    silent_panel_seconds: float = 1.5

    @property
    def cors_origins(self) -> list[str]:
        return [
            origin.strip().rstrip("/")
            for origin in self.cors_allowed_origins.split(",")
            if origin.strip()
        ]

    @property
    def cloud_run_job_resource(self) -> str:
        if not self.gcp_project_id or not self.gcp_region or not self.cloud_run_job_name:
            return ""
        return (
            f"projects/{self.gcp_project_id}/locations/{self.gcp_region}"
            f"/jobs/{self.cloud_run_job_name}"
        )

    @property
    def vertex_project_id(self) -> str:
        return self.gcp_project_id or self.firebase_project_id

    class Config:
        env_file = ".env"
        env_file_encoding = "utf-8"
        extra = "allow"


settings = Settings()
