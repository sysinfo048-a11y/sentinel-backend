import os
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()


@dataclass(frozen=True)
class Settings:
    # monitored service
    victim_url: str = os.getenv("VICTIM_URL", "http://localhost:8080")
    victim_admin_token: str = os.getenv("VICTIM_ADMIN_TOKEN", "demo-token")
    service_id: str = os.getenv("SERVICE_ID", "shopeasy-victim")
    service_name: str = os.getenv("SERVICE_NAME", "ShopEasy")
    service_region: str = os.getenv("SERVICE_REGION", "US West (Oregon)")
    service_region_code: str = os.getenv("SERVICE_REGION_CODE", "US")
    service_flag: str = os.getenv("SERVICE_FLAG", "US")
    service_version: str = os.getenv("SERVICE_VERSION", "v1.4.0")
    service_role: str = os.getenv("SERVICE_ROLE", "Storefront - FastAPI")

    # storage + loop
    db_path: str = os.getenv("DB_PATH", "sentinel.db")
    poll_seconds: float = float(os.getenv("POLL_SECONDS", "2"))
    mem_warn_pct: float = float(os.getenv("MEM_WARN_PCT", "75"))
    latency_warn_ms: float = float(os.getenv("LATENCY_WARN_MS", "1200"))
    verify_timeout_s: float = float(os.getenv("VERIFY_TIMEOUT_S", "45"))

    # remediation
    action_mode: str = os.getenv("ACTION_MODE", "http_reset")  # http_reset | render | command
    action_command: str = os.getenv("ACTION_COMMAND", "")
    render_api_key: str = os.getenv("RENDER_API_KEY", "")
    render_service_id: str = os.getenv("RENDER_SERVICE_ID", "")

    # diagnosis — any OpenAI-compatible provider (Gemini, Groq, OpenAI)
    openai_api_key: str = os.getenv("OPENAI_API_KEY", "")
    openai_base_url: str = os.getenv("OPENAI_BASE_URL", "")
    openai_model: str = os.getenv("OPENAI_MODEL", "gemini-3.5-flash-lite")

    cors_origins: str = os.getenv("CORS_ORIGINS", "*")


settings = Settings()
