"""Environment-aware settings for AVTARA (staging vs prod)."""
import os
from pathlib import Path
from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parents[2]
BACKEND_DIR = Path(__file__).resolve().parents[1]

# Load .env.<APP_ENV> if present, otherwise .env
APP_ENV = os.getenv("APP_ENV", "staging").strip().lower()
if APP_ENV not in ("staging", "prod", "dev"):
    APP_ENV = "staging"

for candidate in (ROOT_DIR / f".env.{APP_ENV}", ROOT_DIR / ".env", BACKEND_DIR / ".env"):
    if candidate.exists():
        load_dotenv(candidate)
        break


def get_settings() -> dict:
    env = os.getenv("APP_ENV", APP_ENV).strip().lower()
    return {
        "app_env": env,
        "google_api_key": os.getenv("GOOGLE_API_KEY", "").strip(),
        "gemini_live_model": os.getenv("GEMINI_LIVE_MODEL", "gemini-3.8-live").strip(),
        "gemini_voice": os.getenv("GEMINI_VOICE", "Aoede").strip(),
        "supabase_url": os.getenv("SUPABASE_URL", "").strip().rstrip("/"),
        "supabase_anon_key": os.getenv("SUPABASE_ANON_KEY", "").strip(),
        "supabase_service_key": os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip(),
        "encryption_key": os.getenv("ENCRYPTION_KEY", "").strip(),
        "attendee_base_url": os.getenv("ATTENDEE_BASE_URL", "http://localhost:8001").strip().rstrip("/"),
        "attendee_api_key": os.getenv("ATTENDEE_API_KEY", "").strip(),
        "public_base_url": os.getenv("PUBLIC_BASE_URL", "").strip().rstrip("/"),
    }
