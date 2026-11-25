"""Strict multi-tenant authentication (signed JWT + Supabase Auth), RBAC, and tenant isolation."""
from __future__ import annotations

import base64
from dataclasses import dataclass
import hashlib
import hmac
import json
import os
import time
import urllib.request

from fastapi import Depends, Header, HTTPException

from .config import get_settings
from .store import ensure_org, get_org_member_role

DEFAULT_DEMO_ORG = "00000000-0000-0000-0000-000000000001"


@dataclass
class AuthContext:
    user_id: str
    org_id: str
    role: str
    email: str = ""
    auth_mode: str = "dev"


def _jwt_secret() -> bytes:
    s = get_settings()
    raw = os.getenv("AUTH_SECRET", "").strip() or s.get("encryption_key") or "avtara-dev-auth-secret-change-in-prod"
    return hashlib.sha256(raw.encode("utf-8")).digest()


def _b64u_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64u_decode(txt: str) -> bytes:
    pad = "=" * (-len(txt) % 4)
    return base64.urlsafe_b64decode(txt + pad)


def create_session_token(
    user_id: str,
    org_id: str,
    role: str = "owner",
    email: str = "",
    ttl_seconds: int = 86400 * 7,
) -> str:
    """Issue an HMAC-SHA256 signed session JWT bound to user_id, org_id, and role."""
    now = int(time.time())
    header = {"alg": "HS256", "typ": "JWT"}
    payload = {
        "sub": user_id,
        "org_id": org_id,
        "role": role,
        "email": email,
        "iat": now,
        "exp": now + ttl_seconds,
    }
    h_b64 = _b64u_encode(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    p_b64 = _b64u_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    signing_input = f"{h_b64}.{p_b64}".encode("ascii")
    sig = hmac.new(_jwt_secret(), signing_input, hashlib.sha256).digest()
    return f"{h_b64}.{p_b64}.{_b64u_encode(sig)}"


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


def _is_strict_auth() -> bool:
    s = get_settings()
    flag = os.getenv("STRICT_AUTH", "").strip().lower()
    if flag in ("1", "true", "yes", "on"):
        return True
    if flag in ("0", "false", "no", "off"):
        return False
    return s.get("app_env") == "prod"


def resolve_auth_context_from_token(token: str | None, requested_org_id: str | None = None) -> AuthContext:
    """Verify Bearer/WS token and enforce strict tenant membership (never trust spoofed X-Org-Id)."""
    s = get_settings()
    strict = _is_strict_auth()
    clean_req_org = (requested_org_id or "").strip()

    if token:
        claims = verify_session_token(token)
        if claims:
            uid = str(claims.get("sub") or "")
            token_org = str(claims.get("org_id") or "")
            token_role = str(claims.get("role") or "member").lower()
            email = str(claims.get("email") or "")
            target_org = clean_req_org or token_org
            if not target_org:
                raise HTTPException(status_code=403, detail="No organization bound to session token.")
            if target_org != token_org:
                member_role = get_org_member_role(target_org, uid)
                if not member_role:
                    raise HTTPException(status_code=403, detail="Cross-tenant access denied for this organization.")
                role = member_role
            else:
                role = get_org_member_role(target_org, uid) or token_role
            ensure_org(target_org)
            return AuthContext(user_id=uid, org_id=target_org, role=role, email=email, auth_mode="jwt")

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

    # Staging/local dev fallback when STRICT_AUTH is disabled and no token was supplied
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
