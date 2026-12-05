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
    # Any OpenAI-compatible provider works. Point OPENAI_BASE_URL at Gemini or
    # Groq and put that provider's key in OPENAI_API_KEY — no code change.
    openai_api_key: str = os.getenv("OPENAI_API_KEY", "")
    openai_base_url: str = os.getenv("OPENAI_BASE_URL", "")
    openai_model: str = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
    cors_origins: str = os.getenv("CORS_ORIGINS", "*")


settings = Settings()
