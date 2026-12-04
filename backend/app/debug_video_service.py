"""AI Debug & Playwright Video Proof-of-Work Service."""
from __future__ import annotations

import os
import time
import urllib.parse
import uuid
from pathlib import Path
from typing import Any

from .auth import _sign_claims, verify_session_token
from .config import BACKEND_DIR, get_settings
from .llm_router import generate_text

PROOF_DIR = BACKEND_DIR / "data" / "proof_videos"


def _resolve_safe_url(target_url: str, base_url: str = "") -> str:
    """Allow only relative paths or explicitly allowed AVTARA origins (prevents SSRF)."""
    raw = (target_url or "/").strip()
    default_base = (base_url or get_settings().get("public_base_url") or "http://127.0.0.1:8000").rstrip("/")
    if raw.startswith("/"):
        return f"{default_base}{raw}"
    parsed = urllib.parse.urlparse(raw)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("Invalid target URL.")
    allowed_hosts = {"localhost:8000", "127.0.0.1:8000", "avtara-ai-202611.web.app", "avtara-ai-202611.firebaseapp.com"}
    pub = get_settings().get("public_base_url") or ""
    if pub:
        pub_host = urllib.parse.urlparse(pub).netloc
        if pub_host:
            allowed_hosts.add(pub_host)
    if parsed.netloc.lower() not in allowed_hosts:
        raise ValueError(f"Host '{parsed.netloc}' is not in the allowed debug origins.")
    return raw


def create_proof_video_token(org_id: str, proof_id: str, ttl_seconds: int = 86400) -> str:
    now = int(time.time())
    return _sign_claims(
        {
            "purpose": "proof_video",
            "org_id": org_id,
            "proof_id": proof_id,
            "iat": now,
            "exp": now + ttl_seconds,
        }
    )


def verify_proof_video_token(token: str, proof_id: str) -> str:
    claims = verify_session_token(token or "")
    if not claims or claims.get("purpose") != "proof_video":
        raise ValueError("Invalid or expired video proof token.")
    if str(claims.get("proof_id") or "") != proof_id:
        raise ValueError("Token does not match proof_id.")
    return str(claims.get("org_id") or "")


def get_proof_video_path(org_id: str, proof_id: str) -> Path:
    safe_org = "".join(c for c in org_id if c.isalnum() or c in "-_")
    safe_id = "".join(c for c in proof_id if c.isalnum() or c in "-_")
    return PROOF_DIR / safe_org / f"{safe_id}.webm"


def run_debug_and_record_proof(
    org_id: str,
    target_url: str = "/",
    actions: list[dict[str, Any]] | None = None,
    *,
    base_url: str = "http://127.0.0.1:8000",
) -> dict[str, Any]:
    """Open URL in headless Chromium, capture console/network errors, run actions, and record .webm video proof."""
    full_url = _resolve_safe_url(target_url, base_url=base_url)

    from playwright.sync_api import sync_playwright
    proof_id = f"prf_{uuid.uuid4().hex[:12]}"
    safe_org = "".join(c for c in org_id if c.isalnum() or c in "-_")
    org_dir = PROOF_DIR / safe_org
    org_dir.mkdir(parents=True, exist_ok=True)

    console_errors: list[str] = []
    page_errors: list[str] = []
    failed_requests: list[str] = []
    raw_video_path: Path | None = None

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            viewport={"width": 1280, "height": 720},
            record_video_dir=str(org_dir),
            record_video_size={"width": 1280, "height": 720},
        )
        page = context.new_page()
        page.on("console", lambda m: console_errors.append(m.text[:300]) if m.type == "error" else None)
        page.on("pageerror", lambda err: page_errors.append(str(err)[:300]))
        page.on(
            "response",
            lambda r: failed_requests.append(f"{r.status} {r.url}")
            if r.status >= 400 and not r.url.endswith("/favicon.ico")
            else None,
        )

        page.goto(full_url, wait_until="networkidle", timeout=20000)
        for step in (actions or [])[:20]:
            if isinstance(step, dict):
                if "click" in step:
                    page.click(str(step["click"]), timeout=5000)
                elif "fill" in step and isinstance(step["fill"], (list, tuple)) and len(step["fill"]) == 2:
                    page.fill(str(step["fill"][0]), str(step["fill"][1]), timeout=5000)
                elif "wait_ms" in step:
                    page.wait_for_timeout(min(5000, max(100, int(step["wait_ms"]))))
        page.wait_for_timeout(600)
        if page.video:
            raw_video_path = Path(page.video.path())
        context.close()
        browser.close()

    final_path = get_proof_video_path(org_id, proof_id)
    if raw_video_path and raw_video_path.exists():
        os.replace(raw_video_path, final_path)

    ok = len(console_errors) == 0 and len(page_errors) == 0 and len(failed_requests) == 0
    diagnosis = "All checks passed with 0 console errors and 0 failed requests."
    if not ok:
        try:
            llm = generate_text(
                org_id,
                f"URL: {full_url}\nConsole errors: {console_errors[:5]}\nPage errors: {page_errors[:5]}\nHTTP >=400: {failed_requests[:5]}",
                system="Diagnose the root cause and exact fix in 2 concise sentences.",
            )
            diagnosis = llm.get("text") or diagnosis
        except Exception:
            diagnosis = f"Found {len(console_errors) + len(page_errors)} JS errors and {len(failed_requests)} failed HTTP requests."

    tok = create_proof_video_token(org_id, proof_id)
    return {
        "ok": ok,
        "proof_id": proof_id,
        "url": full_url,
        "console_errors": console_errors,
        "page_errors": page_errors,
        "failed_requests": failed_requests,
        "diagnosis": diagnosis,
        "video_available": final_path.exists(),
        "video_url": f"/api/proofs/{proof_id}/video?token={tok}",
    }
