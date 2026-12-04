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
        "cors_origins": [
            o.strip().rstrip("/")
            for o in os.getenv(
                "CORS_ORIGINS",
                "https://avtara-ai-202611.web.app,https://avtara-ai-202611.firebaseapp.com,"
                "http://localhost:8000,http://127.0.0.1:8000",
            ).split(",")
            if o.strip()
        ],
        "platform_admins": {
            e.strip().lower() for e in os.getenv("PLATFORM_ADMIN_EMAILS", "").split(",") if e.strip()
        },
    }


def validate_public_url(raw_url: str, *, allow_http_dev: bool = True) -> str:
    """Reject non-public, loopback, link-local (169.254.169.254), and private-network URLs to prevent SSRF."""
    import ipaddress
    import socket
    from urllib.parse import urlparse

    url = (raw_url or "").strip()
    parsed = urlparse(url)
    scheme = (parsed.scheme or "").lower()
    is_prod = get_settings().get("app_env") == "prod"
    allowed_schemes = ("https",) if (is_prod or not allow_http_dev) else ("https", "http")
    if scheme not in allowed_schemes:
        raise ValueError(f"URL must use {' or '.join(allowed_schemes)}://")
    host = (parsed.hostname or "").strip().lower()
    if not host or host in ("localhost", "metadata.google.internal") or host.endswith((".local", ".internal", ".localhost")):
        raise ValueError("URL host is not allowed.")
    try:
        infos = socket.getaddrinfo(host, parsed.port or (443 if scheme == "https" else 80), proto=socket.IPPROTO_TCP)
    except OSError as exc:
        raise ValueError(f"Could not resolve URL host: {exc}") from exc
    if not infos:
        raise ValueError("URL host resolved to no addresses.")
    for info in infos:
        ip_str = info[4][0].split("%")[0]
        ip = ipaddress.ip_address(ip_str)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
            raise ValueError("URL resolves to a non-public IP address.")
    return url
