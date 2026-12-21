from functools import lru_cache
from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict


ROOT_DIR = Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
    """Application settings loaded from environment variables or .env file."""

    model_config = SettingsConfigDict(
        env_file=str(ROOT_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "Jennifer"
    host: str = "127.0.0.1"
    port: int = 8000
    database_path: str = str(ROOT_DIR / "data" / "ultron.db")
    frontend_url: str = "http://localhost:5173"

    # LLM Brain
    llm_provider: str = "auto"  # auto | gemini | ollama | local
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_embed_model: str = "gemini-embedding-001"
    ollama_base_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "qwen3:4b"

    # Voice / TTS / STT
    tts_provider: str = "edge"  # edge | browser | elevenlabs
    edge_tts_voice: str = "en-US-AnaNeural"
    edge_tts_rate: str = "-2%"
    edge_tts_pitch: str = "+2Hz"
    elevenlabs_api_key: str = ""
    elevenlabs_voice_id: str = ""
    groq_api_key: str = ""
    groq_stt_model: str = "whisper-large-v3-turbo"

    # Autonomy
    default_trusted_auto_mode: bool = False

    # Phase 2: Google OAuth2, IMAP & File Submissions
    google_client_id: str = ""
    google_client_secret: str = ""
    google_redirect_uri: str = "http://127.0.0.1:8000/api/google/oauth/callback"
    gmail_imap_email: str = ""
    gmail_app_password: str = ""
    submissions_watch_dir: str = str(ROOT_DIR / "data" / "submissions_inbox")
    local_drive_sync_dir: str = str(ROOT_DIR / "data" / "drive_sync")

    # Phase 3: Messaging Hub (WhatsApp QR Bridge & Android SMS Bridge)
    whatsapp_bridge_url: str = "http://127.0.0.1:3001"
    whatsapp_default_country_code: str = "91"
    termux_sms_url: str = ""

    # Autonomous Chrome Browser (CDP)
    chrome_debug_port: int = 9222
    chrome_profile_dir: str = str(ROOT_DIR / "data" / "chrome_jennifer_profile")

    # Hybrid Agentic RAG & External Web Grounding
    rag_enabled: bool = True
    rag_storage_dirs: str = ""
    rag_qdrant_path: str = str(ROOT_DIR / "data" / "qdrant_rag")
    rag_qdrant_url: str = ""
    rag_collection: str = "jennifer_hybrid_rag"
    rag_dense_model: str = "BAAI/bge-small-en-v1.5"
    rag_sparse_model: str = "Qdrant/bm25"
    rag_reranker_backend: str = "local"  # local | cohere | jina
    rag_reranker_model: str = "BAAI/bge-reranker-v2-m3"
    cohere_api_key: str = ""
    jina_api_key: str = ""
    tavily_api_key: str = ""
    rag_pii_redact: bool = True
    rag_auto_watch: bool = True


@lru_cache
def get_settings() -> Settings:
    return Settings()
