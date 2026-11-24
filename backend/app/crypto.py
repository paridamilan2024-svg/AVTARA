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
