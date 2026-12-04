"""Strict multi-tenant authentication: password hashing, signed JWTs, Supabase Auth, RBAC, bot tokens."""
from __future__ import annotations

import base64
from collections import defaultdict, deque
from dataclasses import dataclass
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
import urllib.request

from fastapi import Depends, Header, HTTPException

from .config import get_settings
from .crypto import decrypt_secret, encrypt_secret, validate_encryption_key
from .store import consume_oauth_nonce, ensure_org, get_org_member_role

DEFAULT_DEMO_ORG = "00000000-0000-0000-0000-000000000001"
_DEV_FALLBACK_SECRET = "avtara-dev-auth-secret-change-in-prod"


@dataclass
class AuthContext:
    user_id: str
    org_id: str
    role: str
    email: str = ""
    auth_mode: str = "dev"


# ---------------------------------------------------------------- secrets / config
def _is_prod() -> bool:
    return get_settings().get("app_env") == "prod"


def _jwt_secret() -> bytes:
    raw = os.getenv("AUTH_SECRET", "").strip()
    if not raw:
        if _is_prod():
            raise RuntimeError("AUTH_SECRET must be set in production (refusing to sign tokens with a dev secret).")
        raw = get_settings().get("encryption_key") or _DEV_FALLBACK_SECRET
    return hashlib.sha256(raw.encode("utf-8")).digest()


def assert_prod_auth_config() -> None:
    """Fail fast at startup if production is missing the secrets that protect tokens and stored API keys."""
    if not _is_prod():
        return
    missing = [k for k in ("AUTH_SECRET", "ENCRYPTION_KEY") if not os.getenv(k, "").strip()]
    if missing:
        raise RuntimeError(f"Production requires these environment variables: {', '.join(missing)}")
    validate_encryption_key()


def _is_strict_auth() -> bool:
    flag = os.getenv("STRICT_AUTH", "").strip().lower()
    if flag in ("1", "true", "yes", "on"):
        return True
    if flag in ("0", "false", "no", "off"):
        return False
    return _is_prod()


def bot_auth_required() -> bool:
    """Meeting-bot websockets/webhooks must carry a signed token whenever strict auth is on."""
    return _is_strict_auth()


# ---------------------------------------------------------------- passwords
_SCRYPT_N, _SCRYPT_R, _SCRYPT_P = 2**14, 8, 1
# Verified against when the email is unknown so response time doesn't reveal which emails exist
DUMMY_PASSWORD_HASH = ""


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P, dklen=32)
    return "scrypt${}${}${}${}${}".format(
        _SCRYPT_N, _SCRYPT_R, _SCRYPT_P, base64.b64encode(salt).decode(), base64.b64encode(digest).decode()
    )


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt_b64, hash_b64 = (stored or "").split("$")
        if scheme != "scrypt":
            return False
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(hash_b64)
        actual = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=int(n), r=int(r), p=int(p), dklen=len(expected))
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


DUMMY_PASSWORD_HASH = hash_password("avtara-dummy-password")


# ---------------------------------------------------------------- rate limiting (per process)
_RATE: dict[str, deque] = defaultdict(deque)
_RATE_LOCK = threading.Lock()


def check_rate_limit(key: str, limit: int, window_seconds: int) -> None:
    """Raise HTTP 429 when `key` exceeds `limit` hits inside the sliding window."""
    now = time.monotonic()
    with _RATE_LOCK:
        q = _RATE[key]
        while q and now - q[0] > window_seconds:
            q.popleft()
        if len(q) >= limit:
            raise HTTPException(status_code=429, detail="Too many attempts. Please wait a few minutes and try again.")
        q.append(now)


# ---------------------------------------------------------------- JWT
def _b64u_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64u_decode(txt: str) -> bytes:
    pad = "=" * (-len(txt) % 4)
    return base64.urlsafe_b64decode(txt + pad)


def _sign_claims(payload: dict) -> str:
    header = {"alg": "HS256", "typ": "JWT"}
    h_b64 = _b64u_encode(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    p_b64 = _b64u_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    signing_input = f"{h_b64}.{p_b64}".encode("ascii")
    sig = hmac.new(_jwt_secret(), signing_input, hashlib.sha256).digest()
    return f"{h_b64}.{p_b64}.{_b64u_encode(sig)}"


def create_session_token(
    user_id: str,
    org_id: str,
    role: str = "owner",
    email: str = "",
    ttl_seconds: int = 86400 * 7,
) -> str:
    """Issue an HMAC-SHA256 signed session JWT bound to user_id, org_id, and role."""
    now = int(time.time())
    return _sign_claims(
        {"sub": user_id, "org_id": org_id, "role": role, "email": email, "iat": now, "exp": now + ttl_seconds}
    )


def create_bot_token(org_id: str, ttl_seconds: int = 86400) -> str:
    """Short-lived token embedded in the URLs we give the meeting bot (Attendee). Cannot act as a user session."""
    now = int(time.time())
    return _sign_claims(
        {"sub": "attendee-bot", "org_id": org_id, "purpose": "attendee", "iat": now, "exp": now + ttl_seconds}
    )


def verify_session_token(token: str) -> dict | None:
    """Verify an AVTARA HS256 JWT; returns claims dict or None if invalid/expired."""
    parts = (token or "").split(".")
    if len(parts) != 3:
        return None
    h_b64, p_b64, s_b64 = parts
    try:
        signing_input = f"{h_b64}.{p_b64}".encode("ascii")
        expected = hmac.new(_jwt_secret(), signing_input, hashlib.sha256).digest()
        actual = _b64u_decode(s_b64)
        if not hmac.compare_digest(expected, actual):
            return None
        claims = json.loads(_b64u_decode(p_b64).decode("utf-8"))
        if int(claims.get("exp", 0)) < int(time.time()):
            return None
        return claims
    except Exception:
        return None


def resolve_bot_context(token: str | None, org_id: str | None) -> AuthContext | None:
    """Return a bot context only for a valid bot token that was issued for exactly this org."""
    claims = verify_session_token(token or "")
    if not claims or claims.get("purpose") != "attendee":
        return None
    token_org = str(claims.get("org_id") or "")
    if not token_org or (org_id and org_id != token_org):
        return None
    return AuthContext(user_id="attendee-bot", org_id=token_org, role="bot", auth_mode="bot")


# ---------------------------------------------------------------- OAuth state + PKCE
def create_oauth_state(
    provider: str,
    org_id: str,
    user_id: str,
    ttl_seconds: int = 600,
    use_pkce: bool = True,
) -> tuple[str, str]:
    """Create a short-lived, single-use signed OAuth state token + optional PKCE S256 challenge."""
    now = time.time()
    nonce = secrets.token_urlsafe(16)
    verifier = secrets.token_urlsafe(48) if use_pkce else ""
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
        if verifier
        else ""
    )
    state_token = _sign_claims(
        {
            "purpose": f"oauth:{provider}",
            "org_id": org_id,
            "sub": user_id,
            "nonce": nonce,
            "pkce": encrypt_secret(verifier) if verifier else "",
            "iat": int(now),
            "exp": int(now) + ttl_seconds,
        }
    )
    return state_token, challenge


def consume_oauth_state(provider: str, state_token: str) -> tuple[str, str, str]:
    """Verify signed OAuth state, enforce single-use nonce in shared DB + admin binding, and return (org_id, user_id, verifier)."""
    claims = verify_session_token(state_token or "")
    if not claims or claims.get("purpose") != f"oauth:{provider}":
        raise HTTPException(status_code=401, detail="Invalid or expired OAuth state.")
    org_id = str(claims.get("org_id") or "").strip()
    user_id = str(claims.get("sub") or "").strip()
    nonce = str(claims.get("nonce") or "").strip()
    if not org_id or not user_id or not nonce:
        raise HTTPException(status_code=401, detail="Malformed OAuth state.")

    if not consume_oauth_nonce(nonce, purpose=f"oauth:{provider}", ttl_seconds=600):
        raise HTTPException(status_code=401, detail="OAuth state expired or already used.")
    pkce_enc = str(claims.get("pkce") or "")
    verifier = decrypt_secret(pkce_enc) if pkce_enc else ""

    if user_id != "dev-local":
        role = get_org_member_role(org_id, user_id)
        if not role or role.lower() not in ("owner", "admin"):
            raise HTTPException(status_code=403, detail="Original OAuth administrator is no longer authorized.")
    return org_id, user_id, verifier


# ---------------------------------------------------------------- request authentication
def resolve_auth_context_from_token(token: str | None, requested_org_id: str | None = None) -> AuthContext:
    """Verify Bearer/WS token and enforce strict tenant membership (never trust spoofed X-Org-Id)."""
    s = get_settings()
    strict = _is_strict_auth()
    clean_req_org = (requested_org_id or "").strip()

    if token:
        claims = verify_session_token(token)
        if claims:
            if claims.get("purpose"):
                raise HTTPException(status_code=401, detail="This token cannot be used as a user session.")
            uid = str(claims.get("sub") or "")
            token_org = str(claims.get("org_id") or "")
            email = str(claims.get("email") or "")
            target_org = clean_req_org or token_org
            if not target_org:
                raise HTTPException(status_code=403, detail="No organization bound to session token.")
            # Membership in the database is authoritative: removing a user revokes access immediately,
            # and the role comes from the database, not from whatever the token said when it was issued.
            member_role = get_org_member_role(target_org, uid)
            if not member_role:
                raise HTTPException(status_code=403, detail="Cross-tenant access denied for this organization.")
            return AuthContext(user_id=uid, org_id=target_org, role=member_role, email=email, auth_mode="jwt")

        if s["supabase_url"] and s["supabase_anon_key"]:
            req = urllib.request.Request(
                f"{s['supabase_url']}/auth/v1/user",
                headers={"apikey": s["supabase_anon_key"], "Authorization": f"Bearer {token}"},
            )
            try:
                with urllib.request.urlopen(req, timeout=10) as resp:
                    if resp.status != 200:
                        raise HTTPException(status_code=401, detail="Invalid or expired session token.")
                    user = json.loads(resp.read().decode("utf-8"))
            except HTTPException:
                raise
            except Exception:
                raise HTTPException(status_code=401, detail="Invalid or expired session token.")
            uid = str(user.get("id") or "")
            email = str(user.get("email") or "")
            target_org = clean_req_org or uid
            member_role = get_org_member_role(target_org, uid)
            if clean_req_org and not member_role and clean_req_org != uid:
                raise HTTPException(status_code=403, detail="Cross-tenant access denied for this organization.")
            ensure_org(target_org)
            return AuthContext(
                user_id=uid,
                org_id=target_org,
                role=member_role or "owner",
                email=email,
                auth_mode="supabase",
            )

        raise HTTPException(status_code=401, detail="Invalid or expired session token.")

    if strict:
        raise HTTPException(status_code=401, detail="Authentication required (missing Bearer token).")

    # Local development only (STRICT_AUTH off and no token supplied)
    org = clean_req_org or DEFAULT_DEMO_ORG
    ensure_org(org)
    return AuthContext(user_id="dev-local", org_id=org, role="owner", auth_mode="dev")


def resolve_auth_context(
    authorization: str | None = Header(default=None),
    x_org_id: str | None = Header(default=None),
) -> AuthContext:
    token: str | None = None
    if authorization:
        if not authorization.lower().startswith("bearer "):
            raise HTTPException(status_code=401, detail="Invalid Authorization header format.")
        token = authorization.split(" ", 1)[1].strip()
    return resolve_auth_context_from_token(token, requested_org_id=x_org_id)


def resolve_org_id(ctx: AuthContext = Depends(resolve_auth_context)) -> str:
    return ctx.org_id


def require_role(*allowed_roles: str):
    """FastAPI dependency factory enforcing RBAC roles on sensitive/admin endpoints."""
    allowed = {r.lower() for r in allowed_roles}

    def _checker(ctx: AuthContext = Depends(resolve_auth_context)) -> AuthContext:
        if ctx.role.lower() not in allowed:
            raise HTTPException(
                status_code=403,
                detail=f"Insufficient permissions: requires one of {sorted(allowed)}, got '{ctx.role}'.",
            )
        return ctx

    return _checker


def require_platform_admin(ctx: AuthContext = Depends(resolve_auth_context)) -> AuthContext:
    """Operator-only actions (e.g. changing a tenant's plan). Customers can never grant themselves a plan."""
    admins = get_settings().get("platform_admins") or set()
    if not ctx.email or ctx.email.lower() not in admins:
        raise HTTPException(
            status_code=403,
            detail="Plan changes are handled through billing and can't be changed from here.",
        )
    return ctx
