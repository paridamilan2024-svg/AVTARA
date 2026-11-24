"""Multi-tenant authentication helper (Supabase Auth JWT + local dev X-Org-Id)."""
import json
import urllib.request
from fastapi import Header, HTTPException

from .config import get_settings
from .store import ensure_org

DEFAULT_DEMO_ORG = "00000000-0000-0000-0000-000000000001"


def resolve_org_id(
    authorization: str | None = Header(default=None),
    x_org_id: str | None = Header(default=None),
) -> str:
    """Resolve the active company (org_id).

    - When Supabase is configured and a Bearer JWT is passed, verifies the user via Supabase Auth
      and scopes to `x_org_id` (or the user's id as default personal org).
    - In local/staging dev without Supabase Auth tokens, uses `x_org_id` or DEFAULT_DEMO_ORG.
    """
    s = get_settings()
    org = (x_org_id or "").strip() or DEFAULT_DEMO_ORG

    if s["supabase_url"] and s["supabase_anon_key"] and authorization and authorization.lower().startswith("bearer "):
        token = authorization.split(" ", 1)[1].strip()
        req = urllib.request.Request(
            f"{s['supabase_url']}/auth/v1/user",
            headers={"apikey": s["supabase_anon_key"], "Authorization": f"Bearer {token}"},
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                if resp.status != 200:
                    raise HTTPException(status_code=401, detail="Invalid or expired Supabase session token.")
                user = json.loads(resp.read().decode("utf-8"))
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(status_code=401, detail="Invalid or expired Supabase session token.")
        if not x_org_id:
            org = user.get("id") or DEFAULT_DEMO_ORG

    ensure_org(org)
    return org
