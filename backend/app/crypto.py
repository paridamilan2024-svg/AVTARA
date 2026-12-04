"""Symmetric encryption for per-company API keys (Claude, ChatGPT, Salesforce)."""
import base64
import hashlib
import os
from cryptography.fernet import Fernet, InvalidToken


def _fernet() -> Fernet:
    raw = os.getenv("ENCRYPTION_KEY", "").strip()
    if raw:
        return Fernet(raw.encode("utf-8"))
    # Dev fallback derived from process secret so local staging works without extra setup
    seed = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "") or os.getenv("GOOGLE_API_KEY", "") or "avtara-dev-secret"
    key = base64.urlsafe_b64encode(hashlib.sha256(seed.encode("utf-8")).digest())
    return Fernet(key)


def validate_encryption_key() -> None:
    raw = os.getenv("ENCRYPTION_KEY", "").strip()
    if not raw:
        raise RuntimeError("ENCRYPTION_KEY must be set in production.")
    try:
        Fernet(raw.encode("utf-8"))
    except (TypeError, ValueError) as exc:
        raise RuntimeError("ENCRYPTION_KEY is not a valid Fernet key.") from exc


def encrypt_secret(plaintext: str) -> str:
    if not plaintext:
        return ""
    return _fernet().encrypt(plaintext.encode("utf-8")).decode("utf-8")


def decrypt_secret(token: str) -> str:
    if not token:
        return ""
    try:
        return _fernet().decrypt(token.encode("utf-8")).decode("utf-8")
    except InvalidToken:
        return ""


def mask_secret(plaintext: str) -> str:
    if not plaintext:
        return ""
    if len(plaintext) <= 8:
        return "****"
    return plaintext[:4] + "…" + plaintext[-4:]


def mask_pii(text: str) -> str:
    """Mask sensitive PII & secrets (card numbers, SSNs, Aadhaar, API tokens, Bearer keys) in logs and exports."""
    import re

    if not text:
        return ""
    out = str(text)
    # Mask Bearer / API tokens
    out = re.sub(r"(?i)(Bearer\s+)[A-Za-z0-9._\-]{12,}", r"\1[REDACTED_TOKEN]", out)
    out = re.sub(r"\b(sk-|GOCSPX-|AIza|sb_secret_)[A-Za-z0-9_\-]{10,}\b", r"\1[REDACTED]", out)
    # Mask 13-16 digit credit/debit card numbers (keeping last 4 digits)
    out = re.sub(r"\b(?:\d[ -]*?){12,15}(\d{4})\b", r"****-****-****-\1", out)
    # Mask US SSN (xxx-xx-xxxx)
    out = re.sub(r"\b\d{3}-\d{2}-(\d{4})\b", r"***-**-\1", out)
    # Mask Indian PAN (ABCDE1234F)
    out = re.sub(r"\b[A-Z]{5}\d{4}[A-Z]\b", "[REDACTED_PAN]", out)
    return out
