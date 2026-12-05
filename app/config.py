import os
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()


@dataclass(frozen=True)
class Settings:
    victim_url: str = os.getenv("VICTIM_URL", "http://localhost:8080")
    victim_admin_token: str = os.getenv("VICTIM_ADMIN_TOKEN", "demo-token")
    db_path: str = os.getenv("DB_PATH", "sentinel.db")
    poll_seconds: float = float(os.getenv("POLL_SECONDS", "2"))
    mem_warn_pct: float = float(os.getenv("MEM_WARN_PCT", "80"))
    latency_warn_ms: float = float(os.getenv("LATENCY_WARN_MS", "1200"))
    verify_timeout_s: float = float(os.getenv("VERIFY_TIMEOUT_S", "45"))
    action_mode: str = os.getenv("ACTION_MODE", "http_reset")  # http_reset | render | command
    action_command: str = os.getenv("ACTION_COMMAND", "")
    render_api_key: str = os.getenv("RENDER_API_KEY", "")
    render_service_id: str = os.getenv("RENDER_SERVICE_ID", "")
    # Any OpenAI-compatible provider works. Point OPENAI_BASE_URL at Gemini,
    # Groq, or Adaption and put that provider's key in OPENAI_API_KEY.
    openai_api_key: str = os.getenv("OPENAI_API_KEY", "")
    openai_base_url: str = os.getenv("OPENAI_BASE_URL", "")
    openai_model: str = os.getenv("OPENAI_MODEL", "gemini-3.5-flash-lite")
    # Adaption AI: Adaptive Data corpus + Responses API file_search.
    adaption_api_key: str = os.getenv("ADAPTION_API_KEY", "")
    adaption_dataset_id: str = os.getenv("ADAPTION_DATASET_ID", "")
    adaption_model: str = os.getenv("ADAPTION_MODEL", "deepseek-v4-flash")
    adaption_timeout_s: float = float(os.getenv("ADAPTION_TIMEOUT_S", "35"))
    cors_origins: str = os.getenv("CORS_ORIGINS", "*")


settings = Settings()
