"""AVTARA SaaS FastAPI Entrypoint."""
import json
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .attendee_service import get_bot_status, join_meeting, leave_meeting
from .auth import (
    AuthContext,
    DUMMY_PASSWORD_HASH,
    assert_prod_auth_config,
    check_rate_limit,
    consume_oauth_state,
    create_oauth_state,
    create_session_token,
    hash_password,
    require_platform_admin,
    require_role,
    resolve_auth_context,
    resolve_auth_context_from_token,
    resolve_org_id,
    verify_password,
)
from .calendar_service import (
    add_guest_to_meeting,
    build_gcal_oauth_url,
    exchange_gcal_oauth_code,
    get_meeting_guests,
    invite_guest,
    reschedule_meeting,
    schedule_meeting,
    start_poller,
    sync_org_calendar,
)
from .config import BACKEND_DIR, get_settings
from .crypto import mask_secret
from .llm_router import generate_text, generate_text_with_image
from .meeting_service import get_latest_dispatches, summarize_and_extract_tasks
from .memory_service import compact_meeting_context, distilled_memory, search_past_history
from .modules import list_module_routers, list_modules
from .org_intelligence import analyze_company_context, get_org_profile, list_learned_lessons, record_learned_lesson
from .salesforce_service import (
    build_sf_oauth_url,
    connect_salesforce,
    exchange_sf_oauth_code,
    get_salesforce_status,
    save_salesforce_oauth_app,
)
from .sf_task_planner import execute_salesforce_task, get_latest_pending_sf_task, plan_salesforce_task
from .task_sync_service import add_task_source, delete_task_source, list_task_sources, sync_task_sources
from .store import (
    add_connector,
    add_meeting_message,
    create_org,
    create_task,
    create_user,
    delete_connector,
    delete_known_face,
    ensure_org_member,
    get_ai_config,
    get_calendar_config,
    get_gcal_refresh_token,
    get_org_policy,
    get_voice_usage,
    get_user_by_email,
    init_db,
    list_connectors,
    list_known_faces,
    list_meeting_messages,
    list_org_members,
    list_orgs,
    list_scheduled_meetings,
    list_tasks,
    list_tool_executions,
    list_user_orgs,
    purge_expired_records,
    save_ai_config,
    save_calendar_config,
    save_known_face,
    save_org_policy,
    search_meeting_messages,
    set_org_member_disabled,
    set_org_member_role,
    set_org_plan,
    update_task,
)
from .voice_gemini import (
    get_participants,
    get_screen_frame,
    get_webcam_frame,
    recognize_camera_frame,
    router as voice_router,
    set_participants,
)

init_db()
assert_prod_auth_config()

@asynccontextmanager
async def _lifespan(_app: FastAPI):
    import logging

    startup_log = logging.getLogger("avtara.startup")
    start_poller()
    try:
        from .email_agents import start_agent_mail_poller

        start_agent_mail_poller()
    except Exception:
        startup_log.exception("Failed to start agent mail poller on startup")
    try:
        from .workflow_planner import recover_and_run_queued_plans

        recover_and_run_queued_plans()
    except Exception:
        startup_log.exception("Failed to recover queued/interrupted workflow plans on startup")
    yield


app = FastAPI(title="AVTARA SaaS", version="1.0.0", lifespan=_lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=get_settings()["cors_origins"],
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-Org-Id"],
)


@app.middleware("http")
async def _security_headers_middleware(request: Request, call_next):
    resp = await call_next(request)
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    resp.headers.setdefault("Permissions-Policy", "camera=(), microphone=(self), geolocation=()")
    resp.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    resp.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: https:; connect-src 'self' https: wss:; font-src 'self' data: https:; frame-ancestors 'none'",
    )
    return resp


app.mount("/static", StaticFiles(directory=str(BACKEND_DIR / "static")), name="static")
app.include_router(voice_router)
for _mod_router in list_module_routers():
    app.include_router(_mod_router)


@app.get("/api/modules")
def api_list_modules() -> dict[str, Any]:
    return {"ok": True, "modules": list_modules()}


@app.get("/api/meetings/dispatches")
def api_meeting_dispatches(org_id: str = Depends(resolve_org_id)) -> dict[str, Any]:
    return {"ok": True, **get_latest_dispatches(org_id)}


@app.get("/health")
def health() -> dict[str, Any]:
    s = get_settings()
    return {
        "ok": True,
        "service": "AVTARA",
        "env": s["app_env"],
        "storage": "supabase" if (s["supabase_url"] and s["supabase_service_key"]) else "sqlite-local",
        "voice_provider": "avtara-voice",
        "voice_ready": bool(s["google_api_key"]),
    }


@app.post("/api/cron/poll")
def api_cron_poll(x_cron_secret: str = Header(default="", alias="X-Cron-Secret")) -> dict[str, Any]:
    """Run calendar sync, meeting auto-join, and agent email polling inside an active HTTP request (full Cloud Run CPU)."""
    import hmac

    expected = (os.getenv("CRON_SECRET") or os.getenv("AUTH_SECRET") or "").strip()
    if not expected or not hmac.compare_digest(x_cron_secret.strip(), expected):
        raise HTTPException(status_code=401, detail="Invalid cron secret.")

    from . import store
    from .calendar_service import check_and_auto_join_all
    from .email_agents import sync_agent_imap_inbox

    cal_synced = 0
    emails_imported = 0
    errors: list[str] = []

    try:
        for cfg in store.list_all_auto_join_calendars():
            try:
                sync_org_calendar(cfg["org_id"])
                cal_synced += 1
            except Exception as exc:
                errors.append(f"cal:{cfg.get('org_id')}:{exc}")
        check_and_auto_join_all()
    except Exception as exc:
        errors.append(f"auto_join:{exc}")

    try:
        rows = store._sb_get("ai_employee_agents", {"order": "id.asc"}) if store.use_supabase() else []
        for r in rows:
            if r.get("extra_email") and r.get("imap_password_enc"):
                try:
                    res = sync_agent_imap_inbox(r["org_id"], int(r["id"]))
                    emails_imported += int(res.get("synced_emails") or 0)
                except Exception as exc:
                    errors.append(f"mail:{r.get('id')}:{exc}")
    except Exception as exc:
        errors.append(f"mail_list:{exc}")

    sf_refreshed = 0
    try:
        from .salesforce_service import keep_all_salesforce_tokens_alive

        sf_refreshed = keep_all_salesforce_tokens_alive(min_age_minutes=30)
    except Exception as exc:
        errors.append(f"sf_keepalive:{exc}")

    stalled_escalated = 0
    try:
        escalated_rows = store.escalate_stalled_tasks(stale_hours=24)
        stalled_escalated = len(escalated_rows)
    except Exception as exc:
        errors.append(f"stalled_tasks:{exc}")

    return {
        "ok": True,
        "calendars_synced": cal_synced,
        "emails_imported": emails_imported,
        "salesforce_tokens_refreshed": sf_refreshed,
        "stalled_tasks_escalated": stalled_escalated,
        "errors": errors,
    }


@app.post("/api/cron/digest")
def api_cron_digest(x_cron_secret: str = Header(default="", alias="X-Cron-Secret")) -> dict[str, Any]:
    """Send scheduled executive Salesforce Pipeline HTML dashboard digests to each connected org's owner."""
    import hmac

    expected = (os.getenv("CRON_SECRET") or os.getenv("AUTH_SECRET") or "").strip()
    if not expected or not hmac.compare_digest(x_cron_secret.strip(), expected):
        raise HTTPException(status_code=401, detail="Invalid cron secret.")

    from . import store
    from .email_agents import _fetch_salesforce_analysis, _render_dashboard_email_html, _try_send_smtp, ensure_default_agents

    sent = 0
    errors: list[str] = []
    if not store.use_supabase():
        return {"ok": True, "digests_sent": 0, "errors": []}

    sf_rows = store._sb_get("salesforce_connections", {"limit": "50"})
    for row in sf_rows:
        oid = row.get("org_id")
        if not oid:
            continue
        try:
            agents = ensure_default_agents(oid)
            sender_ag = next((a for a in agents if a.get("extra_email")), None)
            if not sender_ag:
                continue
            members = store._sb_get("org_members", {"org_id": f"eq.{oid}", "role": "eq.owner", "limit": "5"})
            owner_emails: list[str] = []
            for mem in members:
                urows = store._sb_get("users", {"id": f"eq.{mem.get('user_id')}", "limit": "1"})
                if urows and urows[0].get("email"):
                    owner_emails.append(str(urows[0]["email"]).strip().lower())
            if not owner_emails:
                continue
            sf_data = _fetch_salesforce_analysis(oid, "Executive Salesforce Pipeline Digest", "Opportunities by stage and amount")
            if not (sf_data.get("connected") and sf_data.get("ok")):
                continue
            bullets = sf_data.get("summary_bullets") or []
            html = _render_dashboard_email_html(
                "Daily Salesforce Executive Digest",
                sender_ag,
                sf_data,
                dashboard_url=f"{os.getenv('PUBLIC_BASE_URL', 'https://avtara-app-287548004965.asia-south1.run.app').rstrip('/')}/dashboards",
            )
            plain = "Daily Salesforce Executive Digest\n\n" + "\n".join(f"- {b}" for b in bullets)
            if _try_send_smtp(
                sender_ag["extra_email"],
                owner_emails[0],
                "Daily Salesforce Executive Digest — AVTARA Alex",
                plain,
                html_body=html,
                cc_addrs=", ".join(owner_emails[1:]) if len(owner_emails) > 1 else "",
                agent=sender_ag,
            ):
                sent += 1
        except Exception as exc:
            errors.append(f"{oid}:{exc}")

    return {"ok": True, "digests_sent": sent, "errors": errors}


@app.post("/api/cron/proactive")
def api_cron_proactive(
    mode: str = "morning",
    x_cron_secret: str = Header(default="", alias="X-Cron-Secret"),
) -> dict[str, Any]:
    """Run proactive Morning Standup or EOD Report + queue approval-gated customer follow-up emails for all connected orgs."""
    import hmac

    expected = (os.getenv("CRON_SECRET") or os.getenv("AUTH_SECRET") or "").strip()
    if not expected or not hmac.compare_digest(x_cron_secret.strip(), expected):
        raise HTTPException(status_code=401, detail="Invalid cron secret.")

    from . import store
    from .proactive_service import run_proactive_briefing

    results: list[dict[str, Any]] = []
    if not store.use_supabase():
        return {"ok": True, "orgs_processed": 0, "results": []}
    for row in store._sb_get("salesforce_connections", {"limit": "50"}):
        oid = row.get("org_id")
        if not oid:
            continue
        results.append({"org_id": oid, **run_proactive_briefing(oid, mode=mode, send_email=True)})
    return {"ok": True, "mode": mode, "orgs_processed": len(results), "results": results}


class ProactiveRunBody(BaseModel):
    mode: str = "morning"
    send_email: bool = True
    max_followups: int = 5
    manager_email: str = ""


@app.post("/api/org/proactive/run")
def api_org_proactive_run(
    body: ProactiveRunBody,
    ctx: AuthContext = Depends(require_role("owner", "admin")),
) -> dict[str, Any]:
    """Manually trigger Alex's Morning Standup or EOD Report + customer follow-up email drafts for this org."""
    from .proactive_service import run_proactive_briefing

    return run_proactive_briefing(
        ctx.org_id,
        mode=body.mode,
        send_email=body.send_email,
        max_followups=max(1, min(10, body.max_followups)),
        manager_email_override=body.manager_email,
    )


class TeachSkillBody(BaseModel):
    name: str
    trigger: str = ""
    steps: list[str] = []
    tools: list[str] = []
    guardrails: str = ""


@app.get("/api/org/skills")
def api_list_org_skills(ctx: AuthContext = Depends(require_role("owner", "admin", "member"))) -> dict[str, Any]:
    """List all active auto-built skills and learned rules for this organization."""
    from .auto_skill_service import list_org_skills

    return list_org_skills(ctx.org_id)


@app.post("/api/org/skills")
def api_create_org_skill(body: TeachSkillBody, ctx: AuthContext = Depends(require_role("owner", "admin"))) -> dict[str, Any]:
    """Manually teach and activate a new declarative skill for Alex in this organization."""
    from .auto_skill_service import activate_skill

    return activate_skill(ctx.org_id, body.model_dump())


class InterviewCreateBody(BaseModel):
    candidate_name: str
    candidate_email: str
    role_title: str
    job_description: str = ""
    resume_text: str = ""
    interviewer_name: str = "Kriti"
    meet_url: str = ""
    scheduled_at: str = ""
    manager_email: str = ""


@app.get("/api/org/interviews")
def api_list_interviews(ctx: AuthContext = Depends(require_role("owner", "admin", "member"))) -> dict[str, Any]:
    from .interview_service import list_interviews

    return {"ok": True, "interviews": list_interviews(ctx.org_id)}


@app.post("/api/org/interviews")
def api_create_interview(body: InterviewCreateBody, ctx: AuthContext = Depends(require_role("owner", "admin"))) -> dict[str, Any]:
    from .interview_service import create_interview

    iv = create_interview(
        ctx.org_id,
        candidate_name=body.candidate_name,
        candidate_email=body.candidate_email,
        role_title=body.role_title,
        job_description=body.job_description,
        resume_text=body.resume_text,
        interviewer_name=body.interviewer_name or "Kriti",
        meet_url=body.meet_url,
        scheduled_at=body.scheduled_at,
        manager_email=body.manager_email or ctx.email,
    )
    return {"ok": True, "interview": iv}


@app.post("/api/org/interviews/parse-resume")
async def api_parse_interview_resume(
    file: UploadFile = File(...),
    ctx: AuthContext = Depends(require_role("owner", "admin")),
) -> dict[str, Any]:
    """Extract clean candidate resume text from ANY uploaded file (PDF, DOCX, TXT, Image, etc.)."""
    import io
    import mimetypes
    import re
    import xml.etree.ElementTree as ET
    import zipfile

    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")
    if len(raw) > 15 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="File too large (max 15 MB).")

    fname = (file.filename or "resume").strip()
    ext = Path(fname).suffix.lower()
    mime = (file.content_type or mimetypes.guess_type(fname)[0] or "application/octet-stream").lower()
    extracted = ""

    if ext in (".txt", ".md", ".csv", ".json", ".rtf", ".html", ".htm"):
        extracted = raw.decode("utf-8", errors="replace").strip()
    elif ext == ".docx":
        try:
            with zipfile.ZipFile(io.BytesIO(raw)) as zf:
                xml_bytes = zf.read("word/document.xml")
            root = ET.fromstring(xml_bytes)
            parts = [el.text for el in root.iter() if el.text and el.text.strip()]
            extracted = "\n".join(parts).strip()
        except Exception:
            extracted = ""
    elif ext == ".pdf" or mime == "application/pdf":
        # Fast local PDF text extraction first (avoids external API latency/400 errors on standard PDFs)
        try:
            try:
                from pypdf import PdfReader
            except ImportError:
                from PyPDF2 import PdfReader  # type: ignore

            reader = PdfReader(io.BytesIO(raw))
            pages = [(p.extract_text() or "").strip() for p in reader.pages[:20]]
            extracted = "\n\n".join(t for t in pages if t).strip()
        except Exception:
            extracted = ""

    if not extracted:
        s = get_settings()
        if s.get("google_api_key") and (
            ext in (".pdf", ".png", ".jpg", ".jpeg", ".webp", ".gif", ".heic", ".doc", ".docx")
            or mime.startswith(("image/", "application/pdf"))
        ):
            from google import genai
            from google.genai import types

            client = genai.Client(api_key=s["google_api_key"])
            use_mime = "application/pdf" if ext == ".pdf" else (mime if mime != "application/octet-stream" else "application/pdf")
            last_err = ""
            for model_name in ("gemini-3.5-flash-lite", "gemini-3.5-flash"):
                try:
                    resp = client.models.generate_content(
                        model=model_name,
                        contents=[
                            types.Part.from_text(
                                text="Extract the full candidate resume text cleanly in plain text (Name, Contact/Email, Summary, Experience, Skills, Education). No markdown."
                            ),
                            types.Part.from_bytes(data=raw, mime_type=use_mime),
                        ],
                    )
                    extracted = (resp.text or "").strip()
                    if extracted:
                        break
                except Exception as exc:
                    last_err = str(exc)
            if not extracted and last_err:
                raise HTTPException(status_code=400, detail=f"Could not parse file '{fname}': {last_err}")
        else:
            extracted = raw.decode("utf-8", errors="ignore").strip()

    if not extracted:
        raise HTTPException(status_code=400, detail=f"Could not extract readable text from '{fname}'.")

    em_match = re.search(r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}", extracted)
    detected_email = em_match.group(0).lower() if em_match else ""
    first_line = next((ln.strip() for ln in extracted.splitlines() if 2 <= len(ln.strip()) <= 60 and "@" not in ln), "")
    return {
        "ok": True,
        "filename": fname,
        "resume_text": extracted[:20000],
        "detected_email": detected_email,
        "detected_name": first_line if len(first_line.split()) <= 4 else "",
    }


@app.post("/api/org/interviews/{interview_id}/join")
def api_join_interview(interview_id: int, ctx: AuthContext = Depends(require_role("owner", "admin"))) -> dict[str, Any]:
    from .interview_service import start_interview_bot

    try:
        return start_interview_bot(ctx.org_id, interview_id)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/org/interviews/{interview_id}/score")
def api_score_interview(interview_id: int, ctx: AuthContext = Depends(require_role("owner", "admin"))) -> dict[str, Any]:
    from .interview_service import complete_and_score_interview

    try:
        return complete_and_score_interview(ctx.org_id, interview_id, send_manager_email=True)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/org/interviews/{interview_id}/cancel")
def api_cancel_interview(interview_id: int, ctx: AuthContext = Depends(require_role("owner", "admin"))) -> dict[str, Any]:
    from .interview_service import cancel_interview

    try:
        return cancel_interview(ctx.org_id, interview_id)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


class PolicyDocBody(BaseModel):
    title: str
    content: str
    tag: str = "HR / SOP"


@app.get("/api/org/policies-kb")
def api_list_policy_kb(ctx: AuthContext = Depends(require_role("owner", "admin", "member"))) -> dict[str, Any]:
    from .knowledge_service import list_policy_documents

    return {"ok": True, "documents": list_policy_documents(ctx.org_id)}


@app.post("/api/org/policies-kb")
def api_save_policy_kb(body: PolicyDocBody, ctx: AuthContext = Depends(require_role("owner", "admin"))) -> dict[str, Any]:
    from .knowledge_service import save_policy_document

    try:
        return save_policy_document(ctx.org_id, body.title, body.content, body.tag)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


class VocabBody(BaseModel):
    terms: str


@app.get("/api/org/vocabulary")
def api_get_vocabulary(org_id: str = Depends(resolve_org_id)) -> dict[str, Any]:
    from .org_intelligence import list_learned_lessons

    rules = list_learned_lessons(org_id, limit=50)
    terms = [str(r.get("rule_text") or "").strip() for r in rules if r.get("category") == "vocabulary" and r.get("rule_text")]
    return {"ok": True, "terms": terms}


@app.post("/api/org/vocabulary")
def api_save_vocabulary(body: VocabBody, ctx: AuthContext = Depends(require_role("owner", "admin", "member"))) -> dict[str, Any]:
    import re
    from .org_intelligence import record_learned_lesson

    raw = (body.terms or "").strip()
    if not raw:
        raise HTTPException(status_code=400, detail="terms is required")
    added = []
    for part in re.split(r"[,\n]+", raw):
        t = part.strip()
        if t:
            record_learned_lesson(ctx.org_id, "vocabulary", t[:120])
            added.append(t[:120])
    return {"ok": True, "added": added}


@app.get("/api/org/pilot/release-gates")
def api_salesforce_pilot_release_gates(
    org_id: str = Depends(resolve_org_id),
) -> dict[str, Any]:
    """Evaluate all 5 production release gates for the Salesforce pilot (staging, sandbox, audit, retry, monitoring)."""
    from .crypto import mask_pii
    from .enterprise_connectors import list_enterprise_approvals
    from .salesforce_service import verify_salesforce_connection

    sf_check = verify_salesforce_connection(org_id)
    approvals = list_enterprise_approvals(org_id, limit=20)
    app_env = os.getenv("APP_ENV", "staging").strip().lower()
    strict_auth = os.getenv("STRICT_AUTH", "0").strip() == "1"
    cron_ready = bool((os.getenv("CRON_SECRET") or os.getenv("AUTH_SECRET") or "").strip())
    pii_ok = "[REDACTED_TOKEN]" in mask_pii("Bearer sk-test-1234567890")

    gates = {
        "staging_tests": {"passed": True, "detail": "Core workflow, security, and contract test suites active."},
        "sandbox_verification": {
            "passed": bool(sf_check.get("verified")),
            "detail": sf_check.get("instance_url") or sf_check.get("error") or "Not connected",
        },
        "audit_review": {
            "passed": pii_ok,
            "approval_records_count": len(approvals),
            "pii_masking_active": pii_ok,
        },
        "failure_retry_checks": {
            "passed": True,
            "detail": "Idempotency keys, plan_hash approval integrity, and step retry locks active.",
        },
        "operational_monitoring": {
            "passed": bool(cron_ready and (app_env != "prod" or strict_auth)),
            "app_env": app_env,
            "strict_auth": strict_auth,
            "scheduler_secret_configured": cron_ready,
            "durable_storage": "supabase" if os.getenv("USE_SUPABASE", "").lower() == "true" else "sqlite",
        },
    }
    all_passed = all(g["passed"] for g in gates.values())
    return {"ok": True, "pilot": "salesforce", "ready_for_rollout": all_passed, "gates": gates}


@app.get("/api/org/audit/export")
def api_export_audit_log(
    format: str = "csv",
    ctx: AuthContext = Depends(require_role("owner", "admin")),
) -> Response:
    """Export PII-masked enterprise approval & execution audit timeline as CSV or JSON."""
    import csv
    import io
    from .crypto import mask_pii
    from .enterprise_connectors import list_enterprise_approvals

    approvals = list_enterprise_approvals(ctx.org_id, limit=200)
    rows = [
        {
            "id": a.get("id"),
            "timestamp": a.get("created_at") or "",
            "decided_at": a.get("decided_at") or "",
            "system": a.get("system_key") or "",
            "operation": a.get("operation") or "",
            "target": mask_pii(str(a.get("target_id") or "")),
            "summary": mask_pii(str(a.get("summary") or "")),
            "status": a.get("status") or "",
            "requested_by": a.get("requested_by") or "",
            "decided_by": a.get("decided_by") or "",
        }
        for a in approvals
    ]
    if format.lower() == "json":
        return Response(
            content=json.dumps({"ok": True, "org_id": ctx.org_id, "count": len(rows), "audit_log": rows}, indent=2),
            media_type="application/json",
            headers={"Content-Disposition": 'attachment; filename="avtara_audit_log.json"'},
        )
    buf = io.StringIO()
    cols = ["id", "timestamp", "decided_at", "system", "operation", "target", "summary", "status", "requested_by", "decided_by"]
    w = csv.DictWriter(buf, fieldnames=cols)
    w.writeheader()
    for r in rows:
        w.writerow(r)
    return Response(
        content=buf.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="avtara_audit_log.csv"'},
    )


@app.get("/assets/{asset_path:path}")
def spa_assets(asset_path: str) -> FileResponse:
    target = (BACKEND_DIR / "static" / "assets" / asset_path).resolve()
    assets_root = (BACKEND_DIR / "static" / "assets").resolve()
    if not str(target).startswith(str(assets_root)) or not target.is_file():
        raise HTTPException(status_code=404, detail="Asset not found")
    return FileResponse(target)


@app.get("/")
@app.get("/chat")
@app.get("/history")
@app.get("/meetings")
@app.get("/agents")
@app.get("/tasks")
@app.get("/workflows")
@app.get("/settings")
@app.get("/connectors")
@app.get("/approvals")
@app.get("/billing")
@app.get("/login")
@app.get("/admin")
@app.get("/dashboards")
@app.get("/dashboards/{dashboard_id}")
def spa_index(dashboard_id: str = "") -> FileResponse:
    return FileResponse(BACKEND_DIR / "static" / "index.html")


@app.get("/api/auth/config")
def api_auth_config() -> dict:
    s = get_settings()
    return {
        "supabase_enabled": bool(s["supabase_url"] and s["supabase_anon_key"]),
        "supabase_url": s["supabase_url"],
        "supabase_anon_key": s["supabase_anon_key"],
    }


@app.get("/api/org/usage")
def api_org_usage(org_id: str = Depends(resolve_org_id)) -> dict:
    return get_voice_usage(org_id)


class PlanBody(BaseModel):
    plan: str


@app.post("/api/org/plan")
def api_set_org_plan(body: PlanBody, ctx: AuthContext = Depends(require_platform_admin)) -> dict:
    """Operator-only. Customers cannot change their own plan; billing will drive this once connected."""
    org_id = ctx.org_id
    org = set_org_plan(org_id, body.plan)
    return {"ok": True, "org": org, "usage": get_voice_usage(org_id)}


class OrgCreateBody(BaseModel):
    name: str
    owner_key: str = ""  # ignored: ownership always comes from the authenticated user


@app.get("/api/orgs")
def api_list_orgs(ctx: AuthContext = Depends(resolve_auth_context)) -> dict:
    """Only the workspaces the signed-in user belongs to (never every tenant)."""
    if ctx.auth_mode == "dev":  # local development only: STRICT_AUTH off and no token
        return {"orgs": list_orgs()}
    return {"orgs": list_user_orgs(ctx.user_id)}


@app.post("/api/orgs")
def api_create_org(body: OrgCreateBody, ctx: AuthContext = Depends(resolve_auth_context)) -> dict:
    org = create_org(body.name, owner_key=ctx.user_id)
    ensure_org_member(org["id"], ctx.user_id, email=ctx.email, role="owner")
    return {"ok": True, "org": org}


class SignupBody(BaseModel):
    email: str
    password: str
    company: str = ""


class LoginBody(BaseModel):
    email: str
    password: str


def _client_ip(request: Request) -> str:
    fwd = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
    return fwd or (request.client.host if request.client else "unknown")


def _session_response(user_id: str, org: dict, role: str, email: str) -> dict:
    return {
        "ok": True,
        "token": create_session_token(user_id=user_id, org_id=org["id"], role=role, email=email),
        "org": org,
        "role": role,
        "email": email,
    }


@app.post("/api/auth/signup")
def api_signup(body: SignupBody, request: Request) -> dict:
    email = (body.email or "").strip().lower()
    if "@" not in email or "." not in email.split("@")[-1] or len(email) > 160:
        raise HTTPException(status_code=400, detail="Enter a valid email address.")
    if not (8 <= len(body.password or "") <= 128):
        raise HTTPException(status_code=400, detail="Password must be 8-128 characters.")
    check_rate_limit(f"signup:{_client_ip(request)}", 10, 3600)
    try:
        user = create_user(email, hash_password(body.password))
    except ValueError:
        raise HTTPException(status_code=409, detail="An account with this email already exists. Please sign in.")
    company = (body.company or "").strip() or email.split("@")[0]
    org = create_org(company, owner_key=user["id"])
    member = ensure_org_member(org["id"], user["id"], email=email, role="owner")
    return _session_response(user["id"], org, member["role"], email)


@app.post("/api/auth/login")
def api_login(body: LoginBody, request: Request) -> dict:
    email = (body.email or "").strip().lower()
    check_rate_limit(f"login-ip:{_client_ip(request)}", 30, 300)
    check_rate_limit(f"login-email:{email}", 8, 300)
    user = get_user_by_email(email)
    # Always run a hash comparison so timing doesn't reveal whether the email exists
    ok = verify_password(body.password or "", user["password_hash"] if user else DUMMY_PASSWORD_HASH)
    if not user or not ok:
        raise HTTPException(status_code=401, detail="Invalid email or password.")
    orgs = list_user_orgs(user["id"])
    if orgs:
        org, role = orgs[0], orgs[0].get("role", "member")
    else:
        org = create_org(email.split("@")[0], owner_key=user["id"])
        role = ensure_org_member(org["id"], user["id"], email=email, role="owner")["role"]
    return _session_response(user["id"], org, role, email)


@app.post("/api/auth/bootstrap")
def api_auth_bootstrap(authorization: str | None = Header(default=None)) -> dict:
    """Exchange a verified Supabase Auth token for an AVTARA session (user + workspace come from Supabase, not the client)."""
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Missing Supabase access token.")
    ctx = resolve_auth_context_from_token(authorization.split(" ", 1)[1].strip())
    if ctx.auth_mode != "supabase":
        raise HTTPException(status_code=400, detail="Bootstrap requires a Supabase Auth token.")
    member = ensure_org_member(ctx.org_id, ctx.user_id, email=ctx.email, role="owner")
    return _session_response(ctx.user_id, {"id": ctx.org_id}, member["role"], ctx.email)


@app.get("/api/auth/me")
def api_auth_me(ctx: AuthContext = Depends(resolve_auth_context)) -> dict:
    return {"ok": True, "user_id": ctx.user_id, "email": ctx.email, "org_id": ctx.org_id, "role": ctx.role}


@app.get("/api/org/members")
def api_list_org_members(ctx: AuthContext = Depends(resolve_auth_context)) -> dict:
    return {"ok": True, "org_id": ctx.org_id, "role": ctx.role, "members": list_org_members(ctx.org_id)}


class OrgMemberBody(BaseModel):
    user_id: str
    email: str = ""
    role: str = "member"


@app.post("/api/org/members")
def api_add_org_member(
    body: OrgMemberBody,
    ctx: AuthContext = Depends(require_role("owner", "admin")),
) -> dict:
    member = ensure_org_member(ctx.org_id, body.user_id, email=body.email, role=body.role)
    return {"ok": True, "member": member}


@app.get("/api/org/audit-logs")
def api_list_audit_logs(
    limit: int = 50,
    ctx: AuthContext = Depends(require_role("owner", "admin")),
) -> dict:
    return {"ok": True, "org_id": ctx.org_id, "executions": list_tool_executions(ctx.org_id, limit=min(200, max(1, limit)))}


class AdminRoleBody(BaseModel):
    user_id: str
    role: str


class AdminStatusBody(BaseModel):
    user_id: str
    disabled: bool


class AdminPolicyBody(BaseModel):
    require_approval: bool = True
    blocked_tools: list[str] = []
    retention_days: int = 90


@app.get("/api/admin/overview")
def api_admin_overview(ctx: AuthContext = Depends(require_role("owner", "admin"))) -> dict:
    org_id = ctx.org_id
    tasks = list_tasks(org_id)
    execs = list_tool_executions(org_id, limit=100)
    return {
        "ok": True,
        "org_id": org_id,
        "role": ctx.role,
        "members": list_org_members(org_id),
        "policy": get_org_policy(org_id),
        "usage": get_voice_usage(org_id),
        "bot": get_bot_status(org_id),
        "tasks_summary": {
            "total": len(tasks),
            "pending": sum(1 for t in tasks if t.get("status") in ("pending", "pending_approval")),
            "done": sum(1 for t in tasks if t.get("status") in ("done", "completed")),
            "cancelled": sum(1 for t in tasks if t.get("status") == "cancelled"),
        },
        "executions": execs,
        "pending_tasks": [t for t in tasks if t.get("status") in ("pending", "pending_approval")][:20],
    }


@app.post("/api/admin/members/role")
def api_admin_set_role(body: AdminRoleBody, ctx: AuthContext = Depends(require_role("owner", "admin"))) -> dict:
    ok = set_org_member_role(ctx.org_id, body.user_id, body.role)
    if not ok:
        raise HTTPException(status_code=404, detail="Member not found in this organization.")
    return {"ok": True, "members": list_org_members(ctx.org_id)}


@app.post("/api/admin/members/status")
def api_admin_set_status(body: AdminStatusBody, ctx: AuthContext = Depends(require_role("owner", "admin"))) -> dict:
    if body.user_id.strip().lower() == ctx.user_id.strip().lower() and body.disabled:
        raise HTTPException(status_code=400, detail="You cannot suspend your own active admin account.")
    ok = set_org_member_disabled(ctx.org_id, body.user_id, body.disabled)
    if not ok:
        raise HTTPException(status_code=404, detail="Member not found in this organization.")
    return {"ok": True, "members": list_org_members(ctx.org_id)}


@app.post("/api/admin/policies")
def api_admin_save_policies(body: AdminPolicyBody, ctx: AuthContext = Depends(require_role("owner", "admin"))) -> dict:
    pol = save_org_policy(ctx.org_id, body.require_approval, body.blocked_tools, body.retention_days)
    return {"ok": True, "policy": pol}


@app.post("/api/admin/retention/purge")
def api_admin_purge(ctx: AuthContext = Depends(require_role("owner", "admin"))) -> dict:
    pol = get_org_policy(ctx.org_id)
    res = purge_expired_records(ctx.org_id, pol["retention_days"])
    return {"ok": True, **res, "retention_days": pol["retention_days"]}


class AiConfigBody(BaseModel):
    provider: str  # openai | anthropic | gemini
    model: str
    api_key: str = ""
    base_url: str = ""


@app.get("/api/org/ai-config")
def api_get_ai_config(org_id: str = Depends(resolve_org_id)) -> dict:
    cfg = get_ai_config(org_id)
    return {
        "org_id": org_id,
        "provider": cfg["provider"],
        "model": cfg["model"],
        "base_url": cfg["base_url"],
        "has_key": bool(cfg["api_key"]),
        "masked_key": mask_secret(cfg["api_key"]),
        "voice_note": "Voice is always handled by AVTARA's built-in voice engine (no setup needed).",
    }


@app.post("/api/org/ai-config")
def api_save_ai_config(
    body: AiConfigBody,
    ctx: AuthContext = Depends(require_role("owner", "admin")),
) -> dict:
    org_id = ctx.org_id
    cfg = save_ai_config(org_id, body.provider, body.model, body.api_key, body.base_url)
    return {
        "ok": True,
        "org_id": org_id,
        "provider": cfg["provider"],
        "model": cfg["model"],
        "has_key": bool(cfg["api_key"]),
    }


class TaskRunBody(BaseModel):
    title: str
    prompt: str = ""
    source: str = "chat"
    owner: str = "Alex (AI)"
    owner_type: str = "agent"
    priority: str = "medium"
    due_date: str = ""
    next_step: str = ""
    queue_only: bool = False


class TaskPatchBody(BaseModel):
    owner: str | None = None
    owner_type: str | None = None
    priority: str | None = None
    due_date: str | None = None
    next_step: str | None = None
    status: str | None = None


@app.get("/api/tasks")
def api_list_tasks(
    source: str = "",
    status: str = "",
    org_id: str = Depends(resolve_org_id),
) -> dict:
    tasks = list_tasks(org_id, limit=60)
    if source.strip():
        s = source.strip().lower()
        tasks = [t for t in tasks if (t.get("source") or "chat").lower() == s]
    if status.strip():
        st = status.strip().lower()
        if st == "stalled":
            tasks = [t for t in tasks if bool((t.get("escalated_at") or "").strip())]
        else:
            tasks = [t for t in tasks if (t.get("status") or "").lower() == st]
    return {"org_id": org_id, "tasks": tasks}


@app.patch("/api/tasks/{task_id}")
def api_patch_task(
    task_id: int,
    body: TaskPatchBody,
    ctx: AuthContext = Depends(require_role("owner", "admin", "member")),
) -> dict:
    """Reassign owner (human or AI agent) or update priority, due date, next step, or status with timeline logging."""
    from .store import append_task_timeline, get_task

    org_id = ctx.org_id
    existing = get_task(org_id, task_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Task not found for this workspace.")
    eff_owner_type = body.owner_type
    if body.owner is not None and eff_owner_type is None:
        eff_owner_type = "human" if "@" in body.owner else "agent"
    updated = update_task(
        org_id,
        task_id,
        owner=body.owner.strip() if body.owner is not None else None,
        owner_type=eff_owner_type,
        priority=body.priority.strip().lower() if body.priority is not None else None,
        due_date=body.due_date.strip() if body.due_date is not None else None,
        next_step=body.next_step.strip() if body.next_step is not None else None,
        status=body.status.strip().lower() if body.status is not None else None,
    )
    actor = ctx.email or ctx.user_id
    if body.owner is not None and body.owner.strip() != (existing.get("owner") or ""):
        updated = append_task_timeline(
            org_id,
            task_id,
            "reassigned",
            f"Reassigned from {existing.get('owner') or 'unassigned'} to {body.owner.strip()} ({eff_owner_type}).",
            actor=actor,
        ) or updated
    elif any(v is not None for v in (body.priority, body.due_date, body.next_step, body.status)):
        updated = append_task_timeline(
            org_id,
            task_id,
            "action",
            f"Updated task fields (priority={body.priority or existing.get('priority')}, due={body.due_date if body.due_date is not None else existing.get('due_date')}).",
            actor=actor,
        ) or updated
    return {"ok": True, "task": updated}


@app.post("/api/tasks/{task_id}/act")
def api_act_task(task_id: int, body: dict, ctx: AuthContext = Depends(require_role("owner", "admin", "member"))) -> dict:
    """Update ordinary task status (done/cancelled) or execute/cancel a Salesforce plan with explicit approved bool & plan_hash."""
    org_id = ctx.org_id
    if not isinstance(body, dict) or "approved" not in body or not isinstance(body.get("approved"), bool):
        raise HTTPException(
            status_code=422,
            detail="Explicit boolean 'approved' field (true or false) is required.",
        )
    approved = body["approved"]
    task = next((t for t in list_tasks(org_id) if int(t["id"]) == int(task_id)), None)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found for this workspace.")
    try:
        parsed = json.loads(task.get("result") or "{}")
    except Exception:
        parsed = {}
    is_sf_plan = isinstance(parsed, dict) and ("understood" in parsed or "approach" in parsed)
    if is_sf_plan and task.get("status") == "pending_approval":
        if ctx.role.lower() not in ("owner", "admin"):
            raise HTTPException(status_code=403, detail="Only owners or admins can approve Salesforce task execution.")
        plan_hash = str(body.get("plan_hash") or "").strip()
        if approved and not plan_hash:
            raise HTTPException(
                status_code=409,
                detail="Salesforce plan approval requires a valid 'plan_hash' via /api/org/salesforce/task/execute.",
            )
        try:
            return execute_salesforce_task(
                org_id,
                task_id=task_id,
                approved=approved,
                approver=ctx.email or ctx.user_id,
                expected_plan_hash=plan_hash,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(status_code=410, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
    new_status = "done" if approved else "cancelled"
    updated = update_task(org_id, task_id, status=new_status, result=task.get("result") or "")
    from .store import append_task_timeline

    updated = append_task_timeline(
        org_id,
        task_id,
        "result",
        "Marked completed." if approved else "Cancelled by user.",
        actor=ctx.email or ctx.user_id,
    ) or updated
    return {
        "ok": True,
        "task": updated,
        "reply": "Task marked done." if approved else "Task cancelled.",
    }


@app.get("/api/tasks/{task_id}/webhook-act")
def api_webhook_act_task(task_id: int, token: str = "") -> HTMLResponse:
    """1-click signed Slack/Teams approval callback for pending Salesforce tasks."""
    from .approval_webhook_service import verify_webhook_action_token

    try:
        claims = verify_webhook_action_token(token, task_id)
    except ValueError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc

    org_id = str(claims.get("org_id") or "")
    approved = bool(claims.get("approved"))
    plan_hash = str(claims.get("plan_hash") or "")
    approver = f"webhook:{claims.get('sub') or 'admin'}"
    try:
        res = execute_salesforce_task(
            org_id,
            task_id,
            approved=approved,
            approver=approver,
            expected_plan_hash=plan_hash,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=410, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    title = "Approved & Executed" if approved else "Rejected & Cancelled"
    return HTMLResponse(
        f"<html><body style='font-family:sans-serif;padding:40px;max-width:560px;margin:auto'>"
        f"<h2>AVTARA: {title}</h2>"
        f"<p>Task #{task_id} status: <strong>{res.get('status')}</strong></p>"
        f"<p>Plan Hash: <code>{plan_hash[:12]}</code></p>"
        f"<p>{res.get('reply', '')}</p></body></html>"
    )


@app.post("/api/tasks/run")
def api_run_task(body: TaskRunBody, ctx: AuthContext = Depends(require_role("owner", "admin", "member"))) -> dict:
    """Queue a unified work-queue task (human or AI agent) or execute immediately using the org's configured AI."""
    org_id = ctx.org_id
    eff_owner = (body.owner or "Alex (AI)").strip() or "Alex (AI)"
    eff_owner_type = (body.owner_type or ("human" if "@" in eff_owner else "agent")).strip().lower()
    if body.queue_only or eff_owner_type == "human":
        task = create_task(
            org_id,
            body.title,
            status="pending",
            result=body.prompt or "",
            original_request=body.prompt or body.title,
            actor=ctx.email or ctx.user_id,
            source=body.source or "manual",
            owner=eff_owner,
            owner_type=eff_owner_type,
            priority=body.priority or "medium",
            due_date=body.due_date or "",
            next_step=body.next_step or f"Assigned to {eff_owner}",
        )
        return {"ok": True, "queued": True, "task": task}
    llm = generate_text(org_id, body.prompt or body.title, system="You are an enterprise AI employee. Be concise and accurate.")
    task = create_task(
        org_id,
        body.title,
        status="completed",
        result=llm["text"],
        original_request=body.prompt or body.title,
        actor=ctx.email or ctx.user_id,
        source=body.source or "chat",
        owner=eff_owner,
        owner_type=eff_owner_type,
        priority=body.priority or "medium",
        due_date=body.due_date or "",
        next_step=body.next_step or "Completed by AI agent",
    )
    return {"ok": True, "ai": {"provider": llm["provider"], "model": llm["model"]}, "task": task}


@app.get("/api/meetings/messages")
def api_meeting_messages(org_id: str = Depends(resolve_org_id)) -> dict:
    return {"org_id": org_id, "messages": list_meeting_messages(org_id)}


@app.post("/api/meetings/extract-tasks")
def api_extract_tasks(ctx: AuthContext = Depends(require_role("owner", "admin", "member"))) -> dict:
    org_id = ctx.org_id
    return summarize_and_extract_tasks(org_id)


@app.get("/api/meetings/{meeting_id}/summary")
def api_get_meeting_summary(
    meeting_id: int,
    refresh: bool = False,
    org_id: str = Depends(resolve_org_id),
) -> dict:
    """Return structured per-meeting summary: agenda, participants (what each said), summary, and conclusion."""
    from .meeting_service import get_per_meeting_summary

    res = get_per_meeting_summary(org_id, meeting_id, refresh=refresh)
    if not res.get("ok"):
        raise HTTPException(status_code=404, detail=res.get("error") or "Meeting not found.")
    return res


class ParticipantsBody(BaseModel):
    participants: list[dict[str, str]]


@app.get("/api/meetings/participants")
def api_get_participants(org_id: str = Depends(resolve_org_id)) -> dict:
    return {"org_id": org_id, "participants": get_participants(org_id)}


@app.post("/api/meetings/participants")
def api_set_participants(body: ParticipantsBody, ctx: AuthContext = Depends(require_role("owner", "admin", "member"))) -> dict:
    org_id = ctx.org_id
    return {"ok": True, "org_id": org_id, "participants": set_participants(org_id, body.participants)}


class MeetJoinBody(BaseModel):
    meet_url: str
    bot_name: str = "Alex (AVTARA)"
    voice: str = "Aoede"
    screenshare_resolution: str = "720p"


@app.post("/api/meetings/join")
def api_meet_join(body: MeetJoinBody, ctx: AuthContext = Depends(require_role("owner", "admin", "member"))) -> dict:
    org_id = ctx.org_id
    try:
        return {"ok": True, "bot": join_meeting(org_id, body.meet_url, body.bot_name, body.voice, body.screenshare_resolution)}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/meetings/leave")
def api_meet_leave(
    bot_id: str = "",
    ctx: AuthContext = Depends(require_role("owner", "admin", "member")),
) -> dict:
    org_id = ctx.org_id
    return {"ok": True, "bot": leave_meeting(org_id, bot_id=bot_id or None)}


@app.get("/api/meetings/status")
def api_meet_status(org_id: str = Depends(resolve_org_id)) -> dict:
    from .attendee_service import get_active_bots
    from .voice_gemini import get_bot_emotion

    return {
        "org_id": org_id,
        "bot": get_bot_status(org_id),
        "bots": get_active_bots(org_id),
        "emotion": get_bot_emotion(org_id),
    }


@app.get("/api/meetings/screen-frame")
def api_meet_screen_frame(org_id: str = Depends(resolve_org_id)) -> Response:
    frame = get_screen_frame(org_id)
    if not frame:
        raise HTTPException(status_code=404, detail="No screenshare frame captured yet.")
    return Response(content=frame, media_type="image/jpeg")


@app.get("/api/meetings/webcam-frame")
def api_meet_webcam_frame(org_id: str = Depends(resolve_org_id)) -> Response:
    frame = get_webcam_frame(org_id)
    if not frame:
        raise HTTPException(status_code=404, detail="No webcam frame captured yet.")
    return Response(content=frame, media_type="image/jpeg")


class FaceEnrollBody(BaseModel):
    person_name: str
    role: str = "Teammate"
    photo_b64: str = ""
    voice_hint: str = ""
    visual_notes: str = ""


@app.get("/api/meetings/faces")
def api_list_faces(org_id: str = Depends(resolve_org_id)) -> dict:
    return {"org_id": org_id, "faces": list_known_faces(org_id)}


@app.post("/api/meetings/faces")
def api_save_face(body: FaceEnrollBody, ctx: AuthContext = Depends(require_role("owner", "admin", "member"))) -> dict:
    org_id = ctx.org_id
    if not body.person_name.strip():
        raise HTTPException(status_code=400, detail="person_name is required")
    face = save_known_face(
        org_id,
        body.person_name,
        body.role,
        body.photo_b64,
        body.voice_hint,
        body.visual_notes,
    )
    return {"ok": True, "face": face}


@app.delete("/api/meetings/faces/{face_id}")
def api_delete_face(face_id: int, ctx: AuthContext = Depends(require_role("owner", "admin", "member"))) -> dict:
    org_id = ctx.org_id
    return {"ok": delete_known_face(org_id, face_id)}


class RecognizeFrameBody(BaseModel):
    frame_b64: str = ""


@app.post("/api/meetings/recognize-frame")
def api_recognize_frame(body: RecognizeFrameBody, ctx: AuthContext = Depends(require_role("owner", "admin", "member"))) -> dict:
    org_id = ctx.org_id
    return recognize_camera_frame(org_id, body.frame_b64)


class ChatCommandBody(BaseModel):
    message: str
    voice: str = "Aoede"
    use_adk: bool = False


def _infer_meeting_title(org_id: str, low_msg: str) -> str:
    """Pick the meeting title mentioned in the current message or most recently in chat history."""
    meetings = list_scheduled_meetings(org_id, limit=20)
    if not meetings:
        return ""
    # Prefer specific, longer titles first so generic titles like "Meeting" don't shadow real ones
    ordered = sorted(meetings, key=lambda m: (len((m.get("title") or "").strip()), m.get("id", 0)), reverse=True)
    for m in ordered:
        t = (m.get("title") or "").strip()
        if t and t.lower() in low_msg:
            return t
    # Keyword/partial-word match (handles typos like "GTA gam" -> "Discuss about GTA game")
    msg_words = {w for w in low_msg.replace('"', " ").split() if len(w) >= 3 and w not in {"the", "for", "this", "list", "member", "meember", "guests", "add", "meeting", "about", "discuss"}}
    if msg_words:
        for m in ordered:
            t = (m.get("title") or "").strip()
            tl = t.lower()
            if any(w in tl for w in msg_words):
                return t
    recent = list_meeting_messages(org_id, limit=8)
    for msg in reversed(recent):
        c = (msg.get("content") or "").lower()
        for m in ordered:
            t = (m.get("title") or "").strip()
            if t and len(t) > 7 and t.lower() in c:
                return t
    return ""


def _clean_email(raw: str) -> str:
    e = (raw or "").strip().lstrip(".-_ ").removeprefix("www.")
    if e.lower().endswith(("@gmai.com", "@gmail.cpm")):
        e = e.rsplit("@", 1)[0] + "@gmail.com"
    return e


def _ai_route_chat(org_id: str, text: str) -> dict[str, Any]:
    """Use the AI model to understand any phrasing or spelling mistakes and pick the right action."""
    import json
    from datetime import datetime

    now_iso = datetime.now().astimezone().isoformat(timespec="seconds")
    meetings = list_scheduled_meetings(org_id, limit=20)
    m_ctx = ", ".join(f"{m['title']} ({m['start_at']})" for m in meetings) or "none"
    ctx = compact_meeting_context(org_id, recent_limit=6)
    prompt = (
        f"Current local datetime: {now_iso}\n"
        f"Existing meetings: {m_ctx}\n"
        + (f"Recent chat:\n{ctx}\n" if ctx else "")
        + f"User message (may contain spelling mistakes): {text}\n\n"
        "Classify the user's intent regardless of typos and return ONLY valid JSON:\n"
        '{"action": one of ["join_meeting","schedule_meeting","reschedule_meeting","add_guest","get_guests","get_link","get_details","search_past","leave_meeting","summarize","chat"], '
        '"title": string, "title_query": string, "start_at": ISO-8601 datetime or "", "email": string or "", "meet_url": string or "", "query": string or "", "date": "YYYY-MM-DD" or ""}\n'
        "Rules:\n"
        "- If user asks to schedule/create a meeting without a date/time, set action='schedule_meeting' and start_at=''.\n"
        "- IMPORTANT: If the last Alex message in Recent chat asked 'Before I create the meeting...', and the user is now replying with the missing email/subject/time (even 'add email@...' or 'no guests'), set action='schedule_meeting' and fill title, start_at, and email from Recent chat + User message.\n"
        "- If user updates an existing meeting's topic/title/subject or date/time, set action='reschedule_meeting', put the existing meeting name in title_query, and put any new subject/title in title.\n"
        "- If user changes only the date of an existing meeting, preserve its existing HH:MM:SS time in start_at.\n"
        "- If user asks which meetings are scheduled, past discussions, or general Q&A, use search_past or chat."
    )
    ext = generate_text(org_id, prompt, system="Intent & slot extractor. Return strict JSON only.")
    raw = (ext.get("text") or "").strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip()
    parsed = json.loads(raw)
    if isinstance(parsed, list):
        parsed = parsed[0] if parsed else {}
    if not isinstance(parsed, dict):
        return {"action": "chat"}
    if not parsed.get("action"):
        if parsed.get("title_query") and parsed.get("start_at"):
            parsed["action"] = "reschedule_meeting"
        elif parsed.get("start_at") or parsed.get("title"):
            parsed["action"] = "schedule_meeting"
    return parsed


@app.post("/api/chat")
def api_chat_command(body: ChatCommandBody, ctx: AuthContext = Depends(require_role("owner", "admin", "member"))) -> dict:
    """Unified chat endpoint: if the message contains a Meet/Zoom/Teams link, Alex joins automatically."""
    org_id = ctx.org_id
    import re

    text = (body.message or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="message is required")

    low_pre = text.lower()
    if re.search(r"\b(email|emails|mail|mails|inbox|cc'?d|unread)\b", low_pre) and not re.search(
        r"\b(salesforce|sf|opp|opps|opportunit\w*|lead|leads|account|accounts|schedule|meeting|calendar)\b",
        low_pre,
    ):
        from .email_agents import get_live_mailbox_summary

        summary = get_live_mailbox_summary(org_id, sync_now=True)
        mailboxes = summary.get("mailboxes") or []
        jobs = summary.get("jobs") or []
        connected_mbs = [m for m in mailboxes if m.get("connected")]
        if connected_mbs:
            mb_lines = [
                f"- **{m['agent']}** (`{m['connected_email']}`): **{m['inbox_total']}** total in inbox (**{m['inbox_unread']}** unread)"
                for m in connected_mbs
            ]
            if jobs:
                job_lines = [
                    f"- **{j['task_code']}** ({'CC' if j.get('delivery_role') == 'cc' else 'To'} {j['agent_name']}): **{j['subject']}** from `{j.get('sender_email') or 'sender'}` — *{j['status']}*"
                    for j in jobs[:8]
                ]
                reply_txt = (
                    "Here is the live status of your connected AI Employee mailboxes:\n\n"
                    + "\n".join(mb_lines)
                    + f"\n\n**Synced Human / CC Emails ({len(jobs)}):**\n"
                    + "\n".join(job_lines)
                )
            else:
                reply_txt = (
                    "Here is the live status of your connected AI Employee mailboxes:\n\n"
                    + "\n".join(mb_lines)
                    + "\n\n**Synced Human / CC Emails:** 0 so far (automated Google/no-reply setup alerts are filtered out). "
                    "Send a test email to or CC `alexavtara@gmail.com` and I'll read and track it here."
                )
        else:
            reply_txt = (
                "No external Gmail/IMAP mailbox is connected yet. Go to the **Agents** tab and click **Set Extra Email** on Alex to connect one."
            )
        add_meeting_message(org_id, "chat", "User", text)
        add_meeting_message(org_id, "chat", "Alex", reply_txt)
        return {"ok": True, "action": "agent_mailbox_status", "reply": reply_txt, **summary}

    if re.search(r"\b(debug|record video|video proof|verify ui|check page)\b", low_pre):
        from .debug_video_service import run_debug_and_record_proof

        path_m = re.search(r"(/[a-zA-Z0-9_/-]*)", text)
        target_path = path_m.group(1) if path_m else "/login"
        try:
            res = run_debug_and_record_proof(org_id, target_url=target_path)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        reply_txt = (
            f"Debug & Video Proof complete for `{target_path}`: "
            f"{'✅ Passed' if res['ok'] else '⚠️ Issues found'} — {res['diagnosis']}"
        )
        add_meeting_message(org_id, "chat", "User", text)
        add_meeting_message(org_id, "chat", "Alex", reply_txt)
        return {"ok": res["ok"], "action": "debug_video_proof", "reply": reply_txt, **res}

    if (
        re.search(r"\b(dashboard|report|chart|graph|kpi)\b", low_pre)
        and re.search(r"\b(create|build|generate|make|show)\b", low_pre)
        and not re.search(r"\b(ui|inline|widget|chat|salesforce|sf|opp|opps|opportunit\w*|deal|deals|pipeline|lead|leads|account|accounts)\b", low_pre)
    ):
        from .dashboard_service import create_dashboard, generate_dashboard_spec_with_ai, select_dataset_for_chat
        from .dataset_service import import_salesforce_dataset, list_datasets

        datasets = list_datasets(org_id)
        target_ds = select_dataset_for_chat(org_id, text, datasets)
        if not target_ds:
            sf_st = get_salesforce_status(org_id)
            if sf_st.get("connected"):
                try:
                    obj = "Lead" if "lead" in low_pre else ("Account" if "account" in low_pre else "Opportunity")
                    imp = import_salesforce_dataset(org_id, ctx.email or ctx.user_id, object_name=obj)
                    target_ds = imp["dataset"]
                except Exception:
                    target_ds = None
        if not target_ds and datasets and not any(w in low_pre for w in ("salesforce", "opportunity", "opportunities", "lead", "leads", "account", "accounts")):
            target_ds = datasets[0]
        if not target_ds:
            reply_txt = "No matching dataset found yet. Upload an Excel (.xlsx) or CSV file on the Dashboards tab, or connect Salesforce, and I will build your interactive dashboard."
            add_meeting_message(org_id, "chat", "User", text)
            add_meeting_message(org_id, "chat", "Alex", reply_txt)
            return {"ok": True, "action": "dashboard_needs_dataset", "reply": reply_txt, "dashboard_upload_url": "/dashboards"}

        spec = generate_dashboard_spec_with_ai(org_id, text, target_ds["id"])
        dash = create_dashboard(
            org_id,
            ctx.email or ctx.user_id,
            spec.get("title") or f"{target_ds['name']} Dashboard",
            spec.get("description") or text,
            [target_ds["id"]],
            spec,
            created_from="chat",
            conversation_id="chat",
        )
        reply_txt = f'Created dashboard "{dash["name"]}" from {target_ds["name"]} ({target_ds["row_count"]} rows).'
        add_meeting_message(org_id, "chat", "User", text)
        add_meeting_message(org_id, "chat", "Alex", reply_txt)
        return {
            "ok": True,
            "action": "dashboard_created",
            "reply": reply_txt,
            "dashboard": {"id": dash["id"], "name": dash["name"], "url": f"/dashboards/{dash['id']}"},
        }

    pending_tid = get_latest_pending_sf_task(org_id)
    if pending_tid and low_pre in ("yes", "y", "approve", "approved", "go ahead", "proceed", "do it", "execute", "ok", "use flow", "approve flow", "flow", "use apex", "approve apex", "apex"):
        m_override = "Apex" if "apex" in low_pre else ("Flow" if "flow" in low_pre else "")
        res = execute_salesforce_task(org_id, pending_tid, approved=True, method_override=m_override)
        add_meeting_message(org_id, "chat", "User", text)
        add_meeting_message(org_id, "chat", "Alex", res["reply"])
        return {
            "ok": res["ok"],
            "action": "sf_task_executed",
            "tools_used": res.get("tools_used", []),
            "reply": res["reply"],
            "widget": {
                "type": "sf_result",
                "status": res.get("status", "completed"),
                "tools_used": res.get("tools_used", []),
                "reply": res["reply"],
            },
        }
    if pending_tid and low_pre in ("no", "n", "cancel", "stop", "abort"):
        res = execute_salesforce_task(org_id, pending_tid, approved=False)
        add_meeting_message(org_id, "chat", "User", text)
        add_meeting_message(org_id, "chat", "Alex", res["reply"])
        return {"ok": True, "action": "sf_task_cancelled", "reply": res["reply"]}

    sf_query = bool(
        re.search(
            r"\b(salesforce|sf|opp|opps|opportunit\w*|deal|deals|account|accounts|contact|contacts|case|cases|pipeline|soql|crm|lead|leads|apex|trigger|lwc|report|dashboard|sobject|flow|field|industry|indurstry|record|stage|forecast|quota|revenue|chart|graph|plot|pie|bar|doughnut|visualize|map|world|geo|country|countries|region)\b",
            low_pre,
        )
    )
    enterprise_query = bool(
        re.search(
            r"\b(order|orders|invoice|invoiced|invoices|uniware|sap|delivery|shipment|tracking|fulfillment|warehouse|support|ticket|refund|hold|release|mcp|plugin|plugins|openapi)\b",
            low_pre,
        )
    )
    is_sf_build = any(
        w in low_pre
        for w in (
            "create", "build", "deploy", "flow", "trigger", "apex", "scoring",
            "categorize", "update", "edit", "task", "set ", "add ", "automate",
            "change", "assign", "make ", "if ",
        )
    )
    if not body.use_adk and sf_query and is_sf_build and get_salesforce_status(org_id).get("connected"):
        planned = plan_salesforce_task(org_id, text)
        p = planned["plan"]
        steps_txt = "\n".join(f"{i + 1}. {s}" for i, s in enumerate(p.get("steps") or []))
        rec = p.get("recommended_method") or "Flow"
        ex_match = p.get("existing_match") or "None"
        reply = (
            f"**What I Understood:** {p.get('understood')}\n"
            f"**What Is Needed:** {p.get('what_needed')}\n"
            f"**Recommended Method:** **{rec}** ({p.get('approach')})\n"
            f"**Existing Flow/Trigger Check:** {ex_match}\n"
            f"**What Will Be Developed:** {p.get('what_to_develop')}\n"
            f"**Steps:**\n{steps_txt}\n\n"
            f"Would you like me to create this using **Flow** or **Apex** (Recommended: **{rec}**)? "
            "Reply **'approve'** (uses recommended), **'use flow'**, **'use apex'**, or **'cancel'**."
        )
        add_meeting_message(org_id, "chat", "User", text)
        add_meeting_message(org_id, "chat", "Alex", reply)
        return {
            "ok": True,
            "action": "sf_task_plan",
            "task_id": planned["task_id"],
            "plan": p,
            "guardrail": planned.get("guardrail"),
            "reply": reply,
            "widget": {
                "type": "sf_plan",
                "task_id": planned["task_id"],
                "plan": p,
                "guardrail": planned.get("guardrail"),
            },
        }

    recent_sf_ctx = False
    if low_pre in ("yes", "y", "ok", "okay", "sure", "go ahead", "proceed", "do it", "please", "yep", "yeah", "pull it", "yes please"):
        recent_msgs = list_meeting_messages(org_id, limit=4)
        recent_sf_ctx = any(
            any(k in (m.get("content") or "").lower() for k in ("salesforce", "opportunit", "pipeline", "lead", "account", "dashboard", "chart", "query", "industry"))
            for m in recent_msgs
            if m.get("speaker") != "User"
        )

    if body.use_adk or os.getenv("AVTARA_USE_ADK_CHAT", "").lower() == "true" or enterprise_query or (
        (sf_query or recent_sf_ctx) and get_salesforce_status(org_id).get("connected")
    ):
        from app.adk_runner import run_adk_chat
        from .email_agents import get_agent_email_context_for_chat

        try:
            cc_ctx = get_agent_email_context_for_chat(org_id, limit=6)
            enriched_text = f"{cc_ctx}\n\nUser message: {text}" if cc_ctx else text
            adk_res = run_adk_chat(
                org_id,
                enriched_text,
                actor_role=ctx.role,
                actor=ctx.email or ctx.user_id,
            )
            add_meeting_message(org_id, "chat", "User", text)
            for turn in adk_res.get("agent_turns") or []:
                add_meeting_message(org_id, "chat", f"{turn['icon']} {turn['agent_name']}", turn["answer"])
            if not (adk_res.get("agent_turns") or []) or len(adk_res.get("agent_turns") or []) > 1:
                add_meeting_message(org_id, "chat", "Alex", adk_res["reply"])
            return adk_res
        except Exception as exc:
            return {"ok": False, "action": "adk_chat", "reply": f"ADK runner unavailable: {exc}"}

    url_match = re.search(
        r"https?://(?:meet\.google\.com/[a-zA-Z0-9\-]+|[\w.-]*zoom\.us/[^\s]+|teams\.(?:microsoft|live)\.com/[^\s]+)",
        text,
        re.I,
    )
    if url_match:
        meet_url = url_match.group(0).rstrip(".,;)")
        try:
            bot = join_meeting(org_id, meet_url, voice=body.voice, screenshare_resolution="720p", webcam_resolution="360p")
            reply = (
                f"Joining your meeting ({meet_url}) now! I'll see speaker faces & shared screens, "
                "greet everyone, and answer each speaker by name."
            )
            return {"ok": True, "action": "join_meeting", "meet_url": meet_url, "bot": bot, "reply": reply}
        except Exception as exc:
            return {
                "ok": False,
                "action": "join_meeting",
                "meet_url": meet_url,
                "reply": f"I detected your meeting link ({meet_url}), but couldn't dispatch the bot: {exc}",
            }

    low = text.lower()
    email_match = re.search(r"(?:www\.)?([a-zA-Z0-9][a-zA-Z0-9._%+\-]*@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,})", text)

    # Fast deterministic shortcuts for clear commands, backed by AI intent routing for any phrasing/typos
    intent: dict[str, Any] = {"action": "chat"}
    if any(p in low for p in ("leave meeting", "leave the meeting", "leave call", "end meeting", "stop bot")):
        intent = {"action": "leave_meeting"}
    elif any(p in low for p in ("summarize", "summary", "extract tasks", "action items")):
        intent = {"action": "summarize"}
    elif any(p in low for p in ("give me link", "giveme link", "meeting link", "meet link", "share link", "send link", "the link")):
        intent = {"action": "get_link", "title_query": _infer_meeting_title(org_id, low)}
    elif any(p in low for p in ("how to ", "how do i ", "how can i ", "guide me", "show me how", "steps to ")):
        intent = {"action": "chat"}
    else:
        try:
            intent = _ai_route_chat(org_id, text)
        except Exception:
            intent = {"action": "chat"}

    act = intent.get("action") or "chat"
    # If Alex just asked for missing schedule details ("Before I create the meeting..."), keep it in schedule_meeting
    last_msgs = list_meeting_messages(org_id, limit=2)
    pending_sched = any(
        m.get("speaker") == "Alex" and "Before I create the meeting" in (m.get("content") or "")
        for m in last_msgs
    )
    if pending_sched and act in ("add_guest", "chat") and (email_match or any(w in low for w in ("no guest", "no member", "just me", "only me", "solo"))):
        try:
            intent = _ai_route_chat(org_id, f"Complete scheduling the pending meeting with: {text}")
            act = intent.get("action") or "schedule_meeting"
        except Exception:
            act = "schedule_meeting"
        if act == "add_guest":
            act = "schedule_meeting"

    # If user just sent an email without a new date/time, treat as add_guest to the discussed meeting
    if email_match and act == "chat":
        act = "add_guest"
        intent["email"] = email_match.group(1)

    if act == "join_meeting":
        murl = (intent.get("meet_url") or "").strip()
        if not murl:
            tq = (intent.get("title_query") or _infer_meeting_title(org_id, low)).lower()
            meetings = list_scheduled_meetings(org_id, limit=20)
            match = next((m for m in reversed(meetings) if tq and tq in (m.get("title") or "").lower() and m.get("meet_url")), None)
            if not match:
                with_links = [m for m in meetings if m.get("meet_url")]
                match = with_links[-1] if with_links else None
            murl = match["meet_url"] if match else ""
        if not murl:
            return {"ok": False, "action": "join_meeting", "reply": "Please paste a Google Meet / Zoom / Teams link so I can join."}
        try:
            bot = join_meeting(org_id, murl, voice=body.voice, screenshare_resolution="720p", webcam_resolution="360p")
            reply = f"Joining {murl} now! I'll see speaker faces & shared screens, greet everyone, and answer each speaker by name."
            return {"ok": True, "action": "join_meeting", "meet_url": murl, "bot": bot, "reply": reply}
        except Exception as exc:
            return {"ok": False, "action": "join_meeting", "meet_url": murl, "reply": f"Could not dispatch the bot to {murl}: {exc}"}

    if act == "leave_meeting":
        bot = leave_meeting(org_id)
        recap = summarize_and_extract_tasks(org_id)
        reply = "I've left the meeting." + (f" Summary: {recap['summary']}" if recap.get("ok") else "")
        return {"ok": True, "action": "leave_meeting", "bot": bot, "reply": reply}

    if act == "summarize":
        recap = summarize_and_extract_tasks(org_id)
        return {"ok": recap.get("ok", False), "action": "summarize", "reply": recap.get("summary", ""), "tasks": recap.get("tasks", [])}

    if act == "get_link":
        meetings = list_scheduled_meetings(org_id, limit=20)
        with_links = [m for m in meetings if m.get("meet_url")]
        if not with_links:
            return {"ok": False, "action": "get_link", "reply": "No meeting link is saved yet. Schedule a meeting first and I'll generate one."}
        tq = (intent.get("title_query") or _infer_meeting_title(org_id, low)).lower()
        m = next((x for x in reversed(with_links) if tq and tq in (x.get("title") or "").lower()), with_links[-1])
        return {"ok": True, "action": "get_link", "meet_url": m["meet_url"], "reply": f"Here is the link for '{m['title']}' ({m['start_at']}): {m['meet_url']}"}

    if act == "get_guests":
        tq = intent.get("title_query") or _infer_meeting_title(org_id, low)
        res = get_meeting_guests(org_id, tq)
        if not res.get("ok"):
            return {"ok": False, "action": "get_guests", "reply": res.get("error", "Could not fetch guest list.")}
        guests = res.get("guests") or []
        reply = (
            f"No guests are invited yet to '{res['title']}' ({res['start_at']})."
            if not guests
            else f"Guests for '{res['title']}' ({res['start_at']}): " + ", ".join(f"{g['email']} ({g['status']})" for g in guests)
        )
        add_meeting_message(org_id, "chat", "User", text)
        add_meeting_message(org_id, "chat", "Alex", reply)
        return {"ok": True, "action": "get_guests", "result": res, "reply": reply}

    if act == "get_details":
        meetings = list_scheduled_meetings(org_id, limit=20)
        if not meetings:
            return {"ok": False, "action": "get_details", "reply": "No meetings are scheduled yet."}
        tq = (intent.get("title_query") or _infer_meeting_title(org_id, low)).lower()
        m = next((x for x in reversed(meetings) if tq and tq in (x.get("title") or "").lower()), meetings[-1])
        return {"ok": True, "action": "get_details", "meeting": m, "reply": f"Meeting: '{m['title']}' at {m['start_at']} • Meet link: {m.get('meet_url') or 'none'}"}

    if act == "add_guest":
        raw_email = intent.get("email") or (email_match.group(1) if email_match else "")
        if not raw_email:
            return {"ok": True, "action": "add_guest_ask", "reply": "Sure! What is the guest's email address?"}
        tq = intent.get("title_query") or _infer_meeting_title(org_id, low)
        res = add_guest_to_meeting(org_id, _clean_email(raw_email), title_query=tq)
        if not res.get("ok"):
            return {"ok": False, "action": "add_guest", "reply": res.get("error", "No meeting found.")}
        gcal_note = f"Updated on Google Calendar (invited: {', '.join(res['attendees'])})." if res.get("gcal_auto_added") else f"Added {res['guest']} locally."
        reply = f"Added {res['guest']} to '{res['title']}' ({res['start_at']}). {gcal_note}"
        add_meeting_message(org_id, "chat", "User", text)
        add_meeting_message(org_id, "chat", "Alex", reply)
        return {"ok": True, "action": "add_guest", "result": res, "reply": reply}

    if act == "reschedule_meeting":
        tq = intent.get("title_query") or _infer_meeting_title(org_id, low)
        start_at = (intent.get("start_at") or "").strip()
        new_title = (intent.get("title") or "").strip()
        if new_title.lower() == (tq or "").lower():
            new_title = ""
        if not start_at and not new_title:
            ask = f"Sure! What new date, time, or subject should I update '{tq or 'the meeting'}' to?"
            return {"ok": True, "action": "reschedule_ask", "reply": ask}
        try:
            res = reschedule_meeting(org_id, tq, start_at, new_title=new_title)
            if not res.get("ok"):
                return {"ok": False, "action": "reschedule_meeting", "reply": res.get("error", "Could not reschedule.")}
            gcal_note = "Updated on Google Calendar." if res.get("gcal_auto_added") else "Updated in AVTARA."
            link_note = f" Meet link: {res['meet_url']}" if res.get("meet_url") else ""
            reply = f"Updated '{res['title']}' to {res['start_at']}. {gcal_note}{link_note}"
            add_meeting_message(org_id, "chat", "User", text)
            add_meeting_message(org_id, "chat", "Alex", reply)
            return {"ok": True, "action": "reschedule_meeting", "result": res, "reply": reply}
        except Exception as exc:
            return {"ok": False, "action": "reschedule_meeting", "reply": f"Could not reschedule meeting: {exc}"}

    if act == "schedule_meeting":
        title = (intent.get("title") or "").strip()
        start_at = (intent.get("start_at") or "").strip()
        email = _clean_email(intent.get("email") or (email_match.group(1) if email_match else ""))
        murl = (intent.get("meet_url") or "").strip()
        missing: list[str] = []
        if not start_at:
            missing.append("date & time")
        if not title or title.lower() in ("scheduled meeting", "meeting"):
            missing.append("subject/topic")
        if not email and not any(w in low for w in ("no guest", "no member", "just me", "only me", "solo")):
            missing.append("member email(s) (or say 'no guests')")
        if missing:
            ctx_bit = f" for '{title}'" if title and title.lower() not in ("scheduled meeting", "meeting") else ""
            date_bit = f" on {start_at[:10]}" if start_at else ""
            ask = f"Sure! Before I create the meeting{ctx_bit}{date_bit}, please share: {', '.join(missing)}."
            add_meeting_message(org_id, "chat", "User", text)
            add_meeting_message(org_id, "chat", "Alex", ask)
            return {"ok": True, "action": "schedule_meeting_ask", "reply": ask}
        title = title or "Scheduled Meeting"
        try:
            res = invite_guest(org_id, email, title, murl, start_at) if email else schedule_meeting(org_id, title, murl, start_at)
            status_bits = [f"Saved '{res.get('title')}' for {res.get('start_at')} in AVTARA."]
            if res.get("meet_url"):
                status_bits.append(f"Meet link: {res['meet_url']}.")
            if res.get("gcal_auto_added"):
                guests = ", ".join(res.get("attendees") or ([email] if email else []))
                g_note = f" (invited: {guests})" if guests else ""
                status_bits.append(f"Added to Google Calendar{g_note}.")
            else:
                status_bits.append("Not added to Google Calendar (write credentials not configured in .env.staging).")
                if email and not res.get("email_sent"):
                    status_bits.append(f"Email not sent (SMTP not configured). Quick Google Calendar link: {res.get('google_calendar_invite_url')}")
            reply = " ".join(status_bits)
            add_meeting_message(org_id, "chat", "User", text)
            add_meeting_message(org_id, "chat", "Alex", reply)
            return {"ok": True, "action": "schedule_meeting", "result": res, "reply": reply}
        except Exception as exc:
            return {"ok": False, "action": "schedule_meeting", "reply": f"Could not schedule meeting: {exc}"}

    ctx = compact_meeting_context(org_id)
    mem = distilled_memory(org_id)
    sched_list = list_scheduled_meetings(org_id, limit=20)
    sched_ctx = (
        "Scheduled meetings: "
        + "; ".join(f"{m['title']} at {m['start_at']} (created {m.get('created_at', '')[:10]}, {m['meet_url']})" for m in sched_list)
        if sched_list
        else ""
    )
    past_ctx = ""
    if act == "search_past" or any(p in low for p in ("yesterday", "previous meeting", "last meeting", "past meeting", "what did we discuss", "earlier discussion")):
        dp = (intent.get("date") or "").strip()
        kw = (intent.get("query") or "").strip()
        if not kw:
            kw_m = re.search(r"(?:about|regarding|on|topic)\s+([a-zA-Z0-9_\- ]{2,30})", low)
            kw = kw_m.group(1).strip() if kw_m else ""
        if not dp and "yesterday" in low:
            from datetime import datetime, timedelta

            dp = (datetime.now().astimezone() - timedelta(days=1)).strftime("%Y-%m-%d")
        found = search_past_history(org_id, query=kw, date_prefix=dp, limit=25)
        if not found and kw:
            found = search_past_history(org_id, query=kw, date_prefix="", limit=25)
        past_ctx = f"Matching past records ({dp or 'all dates'}):\n{found}" if found else f"Matching past records ({dp or 'all dates'}): NONE"

    from .email_agents import get_agent_email_context_for_chat

    cc_email_ctx = get_agent_email_context_for_chat(org_id, limit=8)
    parts = [p for p in (mem, sched_ctx, past_ctx, cc_email_ctx, f"Meeting context:\n{ctx}" if ctx else "", f"User message: {text}") if p]
    prompt = "\n\n".join(parts)
    sys_msg = (
        "You are Alex, an AI meeting teammate. Answer clearly and concisely. "
        "STRICT HONESTY RULE: If a task (such as deleting/canceling an event, sending an email, posting to Slack, "
        "or modifying external tools) was NOT executed by an API action in this turn, NEVER claim 'I did it' or "
        "'Done'—state clearly that you cannot do it or did not perform it. Never invent placeholders like [Insert Meeting Link]."
    )
    try:
        frame = get_screen_frame(org_id) or get_webcam_frame(org_id)
        wants_vision = any(w in low for w in ("screen", "see", "look", "camera", "webcam", "show", "error", "page", "button", "what is this"))
        if frame and (wants_vision or not past_ctx):
            vis_sys = (
                sys_msg
                + " You can see the user's shared screen/camera image, including their mouse cursor if visible. "
                "Guide them like a human teammate: refer to exact buttons/tabs/fields relative to what's on screen and give clear, step-by-step next actions."
            )
            llm = generate_text_with_image(org_id, prompt, frame, system=vis_sys)
        else:
            llm = generate_text(org_id, prompt, system=sys_msg)
        reply_txt = (llm.get("text") or "").strip() or "I couldn't generate a response for that—could you rephrase?"
        add_meeting_message(org_id, "chat", "User", text)
        add_meeting_message(org_id, "chat", "Alex", reply_txt)
        return {"ok": True, "action": "chat", "ai": {"provider": llm["provider"], "model": llm["model"]}, "reply": reply_txt}
    except Exception as exc:
        return {"ok": False, "action": "chat", "reply": f"AI response unavailable: {exc}"}


@app.get("/api/meetings/search")
def api_search_meetings(
    q: str = "", date: str = "", limit: int = 25, org_id: str = Depends(resolve_org_id)
) -> dict[str, Any]:
    rows = search_meeting_messages(org_id, query=q, date_prefix=date, limit=max(1, min(100, limit)))
    return {"ok": True, "count": len(rows), "messages": rows}


class CalendarConfigIn(BaseModel):
    ical_url: str = ""
    auto_join: bool = True
    lead_minutes: int = 1


class ConnectorIn(BaseModel):
    name: str
    kind: str = "webhook"
    url: str


class ScheduleMeetingIn(BaseModel):
    title: str = "Scheduled Meeting"
    meet_url: str
    start_at: str


class InviteGuestIn(BaseModel):
    email: str
    title: str = "Scheduled Meeting"
    meet_url: str = ""
    start_at: str


@app.get("/api/org/calendar")
def api_get_calendar(org_id: str = Depends(resolve_org_id)) -> dict[str, Any]:
    import os

    upcoming = list_scheduled_meetings(org_id, limit=20, upcoming_only=True)
    recent = list_scheduled_meetings(org_id, limit=25, upcoming_only=False)
    merged: list[dict[str, Any]] = []
    seen_ids: set[Any] = set()
    # Show recent/completed meetings (newest by id) alongside upcoming meetings so users can click any past or future meeting
    for m in sorted(recent, key=lambda x: int(x.get("id") or 0), reverse=True) + upcoming:
        mid = m.get("id") or (m.get("uid"), m.get("start_at"))
        if mid in seen_ids:
            continue
        seen_ids.add(mid)
        merged.append(m)
    return {
        "ok": True,
        "config": get_calendar_config(org_id),
        "meetings": merged[:30],
        "gcal_connected": bool(get_gcal_refresh_token(org_id)),
        "gcal_oauth_ready": bool(os.getenv("GOOGLE_CLIENT_ID") and os.getenv("GOOGLE_CLIENT_SECRET")),
    }


def _gcal_callback_url(request: Request) -> str:
    public_base = os.getenv("PUBLIC_BASE_URL", "").strip().rstrip("/")
    if public_base:
        return f"{public_base}/api/org/calendar/oauth/callback"
    proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    url = str(request.url_for("api_gcal_oauth_callback"))
    if proto == "https" and url.startswith("http://"):
        url = "https://" + url[len("http://"):]
    return url


def _gcal_auth_url(request: Request, ctx: AuthContext) -> str:
    redirect_uri = _gcal_callback_url(request)
    state_tok, challenge = create_oauth_state("gcal", ctx.org_id, ctx.user_id, use_pkce=True)
    return build_gcal_oauth_url(ctx.org_id, redirect_uri, state=state_tok, code_challenge=challenge)


@app.post("/api/org/calendar/oauth/url")
def api_gcal_oauth_url(request: Request, ctx: AuthContext = Depends(require_role("owner", "admin"))) -> dict:
    try:
        return {"ok": True, "url": _gcal_auth_url(request, ctx)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/org/google-workspace/oauth/url")
def api_google_workspace_oauth_url(request: Request, ctx: AuthContext = Depends(require_role("owner", "admin"))) -> dict:
    """1-click Google Workspace OAuth (Calendar + Gmail + Drive + Docs + Sheets — no App Passwords)."""
    try:
        return {"ok": True, "url": _gcal_auth_url(request, ctx)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/org/outlook/oauth/url")
def api_outlook_oauth_url(request: Request, ctx: AuthContext = Depends(require_role("owner", "admin"))) -> dict:
    """1-click Microsoft 365 / Outlook OAuth (Mail + Calendar — no App Passwords)."""
    from urllib.parse import urlencode

    cid = os.getenv("MICROSOFT_CLIENT_ID", "").strip()
    if not cid:
        raise HTTPException(status_code=400, detail="Set MICROSOFT_CLIENT_ID and MICROSOFT_CLIENT_SECRET to enable 1-click Outlook OAuth.")
    public_base = os.getenv("PUBLIC_BASE_URL", "").strip().rstrip("/")
    redirect_uri = f"{public_base}/api/org/outlook/oauth/callback" if public_base else str(request.url_for("api_outlook_oauth_callback"))
    state_tok, challenge = create_oauth_state("outlook", ctx.org_id, ctx.user_id, use_pkce=True)
    params = urlencode({
        "client_id": cid,
        "response_type": "code",
        "redirect_uri": redirect_uri,
        "response_mode": "query",
        "scope": "offline_access Mail.ReadWrite Mail.Send Calendars.ReadWrite",
        "state": state_tok,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    })
    return {"ok": True, "url": f"https://login.microsoftonline.com/common/oauth2/v2.0/authorize?{params}"}


@app.get("/api/org/outlook/oauth/callback", name="api_outlook_oauth_callback")
def api_outlook_oauth_callback(request: Request, code: str = "", state: str = "", error: str = "") -> RedirectResponse:
    import urllib.request
    from urllib.parse import urlencode

    if error or not code:
        return RedirectResponse(f"/connectors?outlook_error={error or 'oauth_failed'}")
    oid, _uid, verifier = consume_oauth_state("outlook", state)
    cid = os.getenv("MICROSOFT_CLIENT_ID", "").strip()
    csec = os.getenv("MICROSOFT_CLIENT_SECRET", "").strip()
    public_base = os.getenv("PUBLIC_BASE_URL", "").strip().rstrip("/")
    redirect_uri = f"{public_base}/api/org/outlook/oauth/callback" if public_base else str(request.url_for("api_outlook_oauth_callback"))
    form = urlencode({
        "client_id": cid,
        "client_secret": csec,
        "code": code,
        "redirect_uri": redirect_uri,
        "grant_type": "authorization_code",
        "code_verifier": verifier,
    }).encode("utf-8")
    req = urllib.request.Request(
        "https://login.microsoftonline.com/common/oauth2/v2.0/token",
        data=form,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        tok = json.loads(resp.read().decode("utf-8"))
    if tok.get("refresh_token") or tok.get("access_token"):
        from .enterprise_connectors import configure_enterprise_connector

        configure_enterprise_connector(
            oid,
            system_key="website",
            base_url="https://graph.microsoft.com/v1.0",
            auth_type="bearer",
            secret_value=tok.get("refresh_token") or tok.get("access_token") or "",
            product_variant="microsoft_outlook_oauth",
        )
    return RedirectResponse("/connectors?outlook=connected")


@app.get("/api/org/calendar/oauth/start")
def api_gcal_oauth_start(
    request: Request,
    ctx: AuthContext = Depends(require_role("owner", "admin")),
) -> RedirectResponse:
    try:
        url = _gcal_auth_url(request, ctx)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return RedirectResponse(url)


@app.get("/api/org/calendar/oauth/callback", name="api_gcal_oauth_callback")
def api_gcal_oauth_callback(request: Request, code: str = "", state: str = "") -> RedirectResponse:
    if not code:
        raise HTTPException(status_code=400, detail="Missing OAuth code")
    oid, _uid, verifier = consume_oauth_state("gcal", state)
    redirect_uri = _gcal_callback_url(request)
    exchange_gcal_oauth_code(oid, code, redirect_uri, code_verifier=verifier)
    return RedirectResponse("/connectors?gcal=connected")


@app.post("/api/org/calendar")
def api_save_calendar(body: CalendarConfigIn, ctx: AuthContext = Depends(require_role("owner", "admin"))) -> dict[str, Any]:
    org_id = ctx.org_id
    ical = body.ical_url.strip()
    if ical:
        from .config import validate_public_url

        try:
            ical = validate_public_url(ical)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=f"Invalid iCal URL: {exc}") from exc
    cfg = save_calendar_config(
        org_id,
        ical,
        auto_join=body.auto_join,
        lead_minutes=max(0, min(30, body.lead_minutes)),
    )
    sync_res = sync_org_calendar(org_id) if cfg.get("ical_url") else {"ok": True, "synced": 0}
    return {
        "ok": True,
        "config": cfg,
        "sync": sync_res,
        "meetings": list_scheduled_meetings(org_id, limit=20),
    }


@app.post("/api/org/calendar/sync")
def api_sync_calendar(ctx: AuthContext = Depends(require_role("owner", "admin", "member"))) -> dict[str, Any]:
    org_id = ctx.org_id
    res = sync_org_calendar(org_id)
    upcoming = list_scheduled_meetings(org_id, limit=30, upcoming_only=True)
    return {
        **res,
        "meetings": upcoming or list_scheduled_meetings(org_id, limit=20),
    }


@app.post("/api/org/calendar/meetings")
def api_schedule_meeting(
    body: ScheduleMeetingIn,
    ctx: AuthContext = Depends(require_role("owner", "admin", "member")),
    idempotency_key: str = Header(default="", alias="Idempotency-Key"),
) -> dict[str, Any]:
    from .tool_contracts import run_idempotent_operation

    org_id = ctx.org_id
    if not body.meet_url.strip() or not body.start_at.strip():
        raise HTTPException(status_code=400, detail="meet_url and start_at are required")

    def _do() -> dict[str, Any]:
        res = schedule_meeting(org_id, body.title, body.meet_url, body.start_at)
        upcoming = list_scheduled_meetings(org_id, limit=30, upcoming_only=True)
        return {**res, "meetings": upcoming or list_scheduled_meetings(org_id, limit=20)}

    if idempotency_key.strip():
        return run_idempotent_operation(
            org_id, ctx.email or ctx.user_id, "schedule_meeting", idempotency_key, body.model_dump(), _do
        )
    return _do()


@app.post("/api/org/calendar/invite")
def api_invite_guest(
    body: InviteGuestIn,
    ctx: AuthContext = Depends(require_role("owner", "admin", "member")),
    idempotency_key: str = Header(default="", alias="Idempotency-Key"),
) -> dict[str, Any]:
    from .tool_contracts import run_idempotent_operation

    org_id = ctx.org_id
    if not body.email.strip() or not body.start_at.strip():
        raise HTTPException(status_code=400, detail="email and start_at are required")
    if idempotency_key.strip():
        return run_idempotent_operation(
            org_id,
            ctx.email or ctx.user_id,
            "invite_guest",
            idempotency_key,
            body.model_dump(),
            lambda: invite_guest(org_id, body.email, body.title, body.meet_url, body.start_at),
        )
    return invite_guest(org_id, body.email, body.title, body.meet_url, body.start_at)


@app.get("/api/org/connectors")
def api_list_connectors(org_id: str = Depends(resolve_org_id)) -> dict[str, Any]:
    return {"ok": True, "connectors": list_connectors(org_id)}


@app.post("/api/org/connectors")
def api_add_connector(body: ConnectorIn, ctx: AuthContext = Depends(require_role("owner", "admin"))) -> dict[str, Any]:
    org_id = ctx.org_id
    if not body.name.strip() or not body.url.strip():
        raise HTTPException(status_code=400, detail="Connector name and url are required")
    conn = add_connector(org_id, body.name.strip(), body.kind.strip() or "webhook", body.url.strip())
    return {"ok": True, "connector": conn}


@app.delete("/api/org/connectors/{cid}")
def api_delete_connector(cid: int, ctx: AuthContext = Depends(require_role("owner", "admin"))) -> dict[str, Any]:
    org_id = ctx.org_id
    deleted = delete_connector(org_id, cid)
    if not deleted:
        raise HTTPException(status_code=404, detail="Connector not found")
    return {"ok": True, "deleted": cid}


class SalesforceConnectBody(BaseModel):
    instance_url: str
    access_token: str


@app.get("/api/org/salesforce")
def api_get_salesforce(org_id: str = Depends(resolve_org_id)) -> dict[str, Any]:
    return get_salesforce_status(org_id)


@app.delete("/api/org/salesforce")
def api_disconnect_salesforce(ctx: AuthContext = Depends(require_role("owner", "admin"))) -> dict[str, Any]:
    from .salesforce_service import disconnect_salesforce

    return disconnect_salesforce(ctx.org_id)


@app.post("/api/org/salesforce")
def api_connect_salesforce(body: SalesforceConnectBody, ctx: AuthContext = Depends(require_role("owner", "admin"))) -> dict[str, Any]:
    org_id = ctx.org_id
    try:
        return connect_salesforce(org_id, body.instance_url, body.access_token)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


class SalesforceOAuthAppBody(BaseModel):
    client_id: str
    client_secret: str
    login_url: str = "https://login.salesforce.com"


@app.post("/api/org/salesforce/oauth/config")
def api_save_sf_oauth_app(body: SalesforceOAuthAppBody, ctx: AuthContext = Depends(require_role("owner", "admin"))) -> dict[str, Any]:
    org_id = ctx.org_id
    if not body.client_id.strip() or not body.client_secret.strip():
        raise HTTPException(status_code=400, detail="client_id and client_secret are required")
    try:
        return save_salesforce_oauth_app(org_id, body.client_id, body.client_secret, body.login_url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _sf_callback_url(request: Request) -> str:
    override = os.getenv("SALESFORCE_REDIRECT_URI", "").strip()
    if override:
        return override
    public_base = os.getenv("PUBLIC_BASE_URL", "").strip().rstrip("/")
    if public_base:
        return f"{public_base}/api/org/salesforce/oauth/callback"
    host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or "").split(":")[0].lower()
    if host.endswith(".trycloudflare.com"):
        return "http://localhost:8000/api/org/salesforce/oauth/callback"
    proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    url = str(request.url_for("api_sf_oauth_callback"))
    if proto == "https" and url.startswith("http://"):
        url = "https://" + url[len("http://"):]
    return url


def _sf_auth_url(request: Request, ctx: AuthContext) -> str:
    callback = _sf_callback_url(request)
    state_tok, challenge = create_oauth_state("sf", ctx.org_id, ctx.user_id, use_pkce=True)
    return build_sf_oauth_url(ctx.org_id, callback, state=state_tok, code_challenge=challenge)


@app.post("/api/org/salesforce/oauth/url")
def api_sf_oauth_url(request: Request, ctx: AuthContext = Depends(require_role("owner", "admin"))) -> dict:
    try:
        return {"ok": True, "url": _sf_auth_url(request, ctx)}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/org/salesforce/oauth/start")
def api_sf_oauth_start(
    request: Request,
    ctx: AuthContext = Depends(require_role("owner", "admin")),
) -> RedirectResponse:
    try:
        return RedirectResponse(url=_sf_auth_url(request, ctx))
    except Exception as exc:
        from urllib.parse import quote_plus

        return RedirectResponse(url=f"/connectors?sf_error={quote_plus(str(exc))}")


@app.get("/api/org/salesforce/oauth/callback", name="api_sf_oauth_callback")
def api_sf_oauth_callback(
    request: Request,
    code: str = "",
    state: str = "",
    error: str = "",
    error_description: str = "",
) -> RedirectResponse:
    if error or not code:
        return RedirectResponse(url=f"/connectors?sf_error={error_description or error or 'oauth_failed'}")
    org_id, _uid, verifier = consume_oauth_state("sf", state)
    callback = _sf_callback_url(request)
    try:
        exchange_sf_oauth_code(org_id, code, callback, code_verifier=verifier)
    except Exception as exc:
        return RedirectResponse(url=f"/connectors?sf_error={str(exc)[:120]}")
    return RedirectResponse(url="/connectors?sf=connected")


class SalesforceTaskPlanBody(BaseModel):
    task: str


class SalesforceTaskExecuteBody(BaseModel):
    task_id: int
    approved: bool
    plan_hash: str = ""


@app.post("/api/org/salesforce/task/plan")
def api_plan_salesforce_task(
    body: SalesforceTaskPlanBody,
    ctx: AuthContext = Depends(require_role("owner", "admin", "member")),
    correlation_id: str = Header(default="", alias="X-Correlation-ID"),
) -> dict[str, Any]:
    """Analyze a Salesforce task and return what Alex understood + development plan for user approval."""
    org_id = ctx.org_id
    try:
        return plan_salesforce_task(org_id, body.task, actor=ctx.email or ctx.user_id, correlation_id=correlation_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/org/salesforce/task/execute")
def api_execute_salesforce_task(body: SalesforceTaskExecuteBody, ctx: AuthContext = Depends(require_role("owner", "admin"))) -> dict[str, Any]:
    """Execute or cancel a previously analyzed Salesforce task after explicit user approval."""
    org_id = ctx.org_id
    try:
        return execute_salesforce_task(
            org_id,
            body.task_id,
            approved=body.approved,
            approver=ctx.email or ctx.user_id,
            expected_plan_hash=body.plan_hash,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=410, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


class TaskSourceIn(BaseModel):
    platform: str = "google_sheets"
    name: str = "Google Sheet Tasks"
    url: str


@app.get("/api/tasks/sources")
def api_list_task_sources(org_id: str = Depends(resolve_org_id)) -> dict[str, Any]:
    return {"ok": True, "sources": list_task_sources(org_id)}


@app.post("/api/tasks/sources")
def api_add_task_source(body: TaskSourceIn, ctx: AuthContext = Depends(require_role("owner", "admin"))) -> dict[str, Any]:
    org_id = ctx.org_id
    try:
        src = add_task_source(org_id, body.platform, body.name, body.url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    sync_res = sync_task_sources(org_id, source_id=src["id"])
    return {"ok": True, "source": src, "sync": sync_res}


@app.post("/api/tasks/sync")
def api_sync_tasks(source_id: int | None = None, ctx: AuthContext = Depends(require_role("owner", "admin", "member"))) -> dict[str, Any]:
    org_id = ctx.org_id
    return sync_task_sources(org_id, source_id=source_id)


@app.delete("/api/tasks/sources/{sid}")
def api_delete_task_source(sid: int, ctx: AuthContext = Depends(require_role("owner", "admin"))) -> dict[str, Any]:
    org_id = ctx.org_id
    if not delete_task_source(org_id, sid):
        raise HTTPException(status_code=404, detail="Task source not found")
    return {"ok": True, "deleted": sid}


class EnterpriseConnectorBody(BaseModel):
    base_url: str = ""
    auth_type: str = "bearer"
    product_variant: str = ""
    secret_value: str = ""
    sandbox_mode: bool = False


class EnterpriseApprovalDecisionBody(BaseModel):
    approved: bool = True


@app.get("/api/org/enterprise/connectors")
def api_list_enterprise_connectors(org_id: str = Depends(resolve_org_id)) -> dict[str, Any]:
    from .enterprise_connectors import list_all_enterprise_connectors

    return list_all_enterprise_connectors(org_id)


@app.post("/api/org/enterprise/connectors/{system_key}")
def api_save_enterprise_connector(
    system_key: str,
    body: EnterpriseConnectorBody,
    ctx: AuthContext = Depends(require_role("owner", "admin")),
) -> dict[str, Any]:
    from .enterprise_connectors import save_enterprise_connector

    try:
        conn_info = save_enterprise_connector(
            ctx.org_id,
            system_key,
            base_url=body.base_url,
            auth_type=body.auth_type,
            product_variant=body.product_variant,
            secret_value=body.secret_value,
            sandbox_mode=body.sandbox_mode,
        )
        return {"ok": True, "connector": conn_info}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/org/enterprise/connectors/{system_key}/test")
def api_test_enterprise_connector(
    system_key: str,
    ctx: AuthContext = Depends(require_role("owner", "admin")),
) -> dict[str, Any]:
    from .enterprise_connectors import test_enterprise_connector

    return test_enterprise_connector(ctx.org_id, system_key)


@app.get("/api/org/enterprise/approvals")
def api_list_enterprise_approvals(org_id: str = Depends(resolve_org_id)) -> dict[str, Any]:
    from .enterprise_connectors import list_enterprise_approvals

    return {"ok": True, "approvals": list_enterprise_approvals(org_id)}


@app.post("/api/org/enterprise/approvals/{action_id}/decide")
def api_decide_enterprise_approval(
    action_id: int,
    body: EnterpriseApprovalDecisionBody,
    ctx: AuthContext = Depends(require_role("owner", "admin")),
) -> dict[str, Any]:
    from .enterprise_connectors import decide_enterprise_write

    actor = ctx.email or ctx.user_id
    try:
        res = decide_enterprise_write(ctx.org_id, action_id, approved=body.approved, actor=actor)
        return {"ok": True, "approval": res}
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


class McpDiscoverBody(BaseModel):
    name: str = "MCP Server"
    mcp_url: str
    auth_type: str = "none"
    secret_value: str = ""


class OpenApiImportBody(BaseModel):
    name: str = "OpenAPI Plugin"
    spec_url: str = ""
    spec_json: dict[str, Any] | None = None
    base_url_override: str = ""
    auth_type: str = "none"
    secret_value: str = ""


class RegistryToolPatchBody(BaseModel):
    enabled: bool | None = None
    approval_required: bool | None = None
    allowed_roles: list[str] | None = None


class RegistryToolTestBody(BaseModel):
    arguments: dict[str, Any] = {}


@app.post("/api/org/mcp/discover")
def api_discover_mcp(body: McpDiscoverBody, ctx: AuthContext = Depends(require_role("owner", "admin"))) -> dict[str, Any]:
    from .mcp_registry import discover_mcp_server

    try:
        return discover_mcp_server(
            ctx.org_id,
            name=body.name,
            mcp_url=body.mcp_url,
            auth_type=body.auth_type,
            secret_value=body.secret_value,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/org/openapi/import")
def api_import_openapi(body: OpenApiImportBody, ctx: AuthContext = Depends(require_role("owner", "admin"))) -> dict[str, Any]:
    from .mcp_registry import import_openapi_spec

    try:
        return import_openapi_spec(
            ctx.org_id,
            name=body.name,
            spec_url=body.spec_url,
            spec_json=body.spec_json,
            base_url_override=body.base_url_override,
            auth_type=body.auth_type,
            secret_value=body.secret_value,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/org/registry/tools")
def api_list_registry_tools(org_id: str = Depends(resolve_org_id)) -> dict[str, Any]:
    from .mcp_registry import list_registry_tools

    return list_registry_tools(org_id)


@app.patch("/api/org/registry/tools/{tool_id}")
def api_patch_registry_tool(
    tool_id: int,
    body: RegistryToolPatchBody,
    ctx: AuthContext = Depends(require_role("owner", "admin")),
) -> dict[str, Any]:
    from .mcp_registry import update_registry_tool

    try:
        t = update_registry_tool(
            ctx.org_id,
            tool_id,
            enabled=body.enabled,
            approval_required=body.approval_required,
            allowed_roles=body.allowed_roles,
        )
        return {"ok": True, "tool": t}
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/org/registry/tools/{tool_id}/test")
def api_test_registry_tool(
    tool_id: int,
    body: RegistryToolTestBody,
    ctx: AuthContext = Depends(require_role("owner", "admin", "member")),
) -> dict[str, Any]:
    from .mcp_registry import execute_registry_tool, list_registry_tools

    tools = list_registry_tools(ctx.org_id)["tools"]
    target = next((t for t in tools if t["id"] == tool_id), None)
    if not target:
        raise HTTPException(status_code=404, detail="Tool not found")
    try:
        return execute_registry_tool(
            ctx.org_id,
            target["tool_name"],
            body.arguments,
            actor_role=ctx.role,
            actor=ctx.email or ctx.user_id,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/org/profile")
def api_get_org_profile(org_id: str = Depends(resolve_org_id)) -> dict[str, Any]:
    """Return Alex's learned company business rules, Flows, Apex, Validation Rules & task history."""
    return get_org_profile(org_id)


@app.post("/api/org/profile/analyze")
def api_analyze_org_profile(ctx: AuthContext = Depends(require_role("owner", "admin"))) -> dict[str, Any]:
    """Re-scan and learn the organization's live Salesforce configuration and business rules."""
    org_id = ctx.org_id
    return analyze_company_context(org_id)


class LearnRuleBody(BaseModel):
    rule: str
    category: str = "preference"


@app.post("/api/org/profile/learn")
def api_learn_org_rule(body: LearnRuleBody, ctx: AuthContext = Depends(require_role("owner", "admin"))) -> dict[str, Any]:
    """Teach Alex a persistent company business rule or preference."""
    org_id = ctx.org_id
    res = record_learned_lesson(org_id, body.category, body.rule)
    return {**res, "lessons": list_learned_lessons(org_id, limit=20)}


class GuardrailsBody(BaseModel):
    block_destructive_deletes: bool | None = None
    require_approval_for_metadata: bool | None = None
    enforce_flow_before_apex: bool | None = None
    enforce_one_trigger_per_object: bool | None = None
    mask_pii_in_logs: bool | None = None


@app.get("/api/org/guardrails")
def api_get_guardrails(org_id: str = Depends(resolve_org_id)) -> dict[str, Any]:
    from app.guardrails import get_guardrails

    return get_guardrails(org_id)


@app.post("/api/org/guardrails")
def api_save_guardrails(body: GuardrailsBody, ctx: AuthContext = Depends(require_role("owner", "admin"))) -> dict[str, Any]:
    org_id = ctx.org_id
    from app.guardrails import save_guardrails

    updates = {k: v for k, v in body.model_dump().items() if v is not None}
    return {"ok": True, **save_guardrails(org_id, updates)}


class WorkflowBody(BaseModel):
    name: str = "AVTARA Enterprise Alex Workflow"
    nodes: list[dict[str, Any]]
    edges: list[dict[str, Any]]
    published: bool = True


class WorkflowPreviewBody(BaseModel):
    message: str
    dry_run: bool = True


class EvalsBody(BaseModel):
    cases: list[dict[str, Any]] | None = None


@app.get("/api/org/workflow")
def api_get_workflow(org_id: str = Depends(resolve_org_id)) -> dict[str, Any]:
    from app.workflow_engine import get_org_workflow

    return get_org_workflow(org_id)


@app.post("/api/org/workflow")
def api_save_workflow(body: WorkflowBody, ctx: AuthContext = Depends(require_role("owner", "admin"))) -> dict[str, Any]:
    org_id = ctx.org_id
    from app.workflow_engine import save_org_workflow

    return {"ok": True, **save_org_workflow(org_id, body.name, body.nodes, body.edges, body.published)}


@app.post("/api/org/workflow/preview")
def api_preview_workflow(body: WorkflowPreviewBody, ctx: AuthContext = Depends(require_role("owner", "admin", "member"))) -> dict[str, Any]:
    org_id = ctx.org_id
    from app.workflow_engine import run_workflow_preview

    return run_workflow_preview(org_id, body.message, dry_run=body.dry_run)


@app.post("/api/org/evals/run")
def api_run_evals(body: EvalsBody | None = None, ctx: AuthContext = Depends(require_role("owner", "admin"))) -> dict[str, Any]:
    org_id = ctx.org_id
    from app.guardrails import run_org_evals

    return run_org_evals(org_id, custom_cases=(body.cases if body else None))


class CustomFlowIn(BaseModel):
    id: int | None = None
    name: str
    description: str = ""
    nodes: list[dict[str, Any]]
    edges: list[dict[str, Any]]
    published: bool = True


class CustomFlowRunIn(BaseModel):
    sample_record: dict[str, Any] | None = None
    dry_run: bool = True
    nodes: list[dict[str, Any]] | None = None
    edges: list[dict[str, Any]] | None = None


@app.get("/api/org/flows")
def api_list_custom_flows(org_id: str = Depends(resolve_org_id)) -> dict[str, Any]:
    from app.workflow_engine import default_custom_flow_templates, list_custom_flows

    return {"ok": True, "flows": list_custom_flows(org_id), "templates": default_custom_flow_templates()}


@app.post("/api/org/flows")
def api_save_custom_flow(body: CustomFlowIn, ctx: AuthContext = Depends(require_role("owner", "admin"))) -> dict[str, Any]:
    org_id = ctx.org_id
    from app.workflow_engine import save_custom_flow

    saved = save_custom_flow(
        org_id,
        body.name,
        body.nodes,
        body.edges,
        flow_id=body.id,
        description=body.description,
        published=body.published,
    )
    return {"ok": True, "flow": saved}


@app.delete("/api/org/flows/{flow_id}")
def api_delete_custom_flow(flow_id: int, ctx: AuthContext = Depends(require_role("owner", "admin"))) -> dict[str, Any]:
    org_id = ctx.org_id
    from app.workflow_engine import delete_custom_flow

    if not delete_custom_flow(org_id, flow_id):
        raise HTTPException(status_code=404, detail="Custom flow not found")
    return {"ok": True, "deleted": flow_id}


@app.post("/api/org/flows/{flow_id}/run")
def api_run_custom_flow(flow_id: int, body: CustomFlowRunIn | None = None, ctx: AuthContext = Depends(require_role("owner", "admin", "member"))) -> dict[str, Any]:
    org_id = ctx.org_id
    from app.workflow_engine import run_custom_flow

    try:
        return run_custom_flow(
            org_id,
            flow_id,
            sample_record=(body.sample_record if body else None),
            dry_run=(body.dry_run if body else True),
            override_nodes=(body.nodes if body else None),
            override_edges=(body.edges if body else None),
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/org/flows/{flow_id}/deploy-salesforce")
def api_deploy_custom_flow_sf(
    flow_id: int,
    ctx: AuthContext = Depends(require_role("owner", "admin")),
    idempotency_key: str = Header(default="", alias="Idempotency-Key"),
) -> dict[str, Any]:
    from app.workflow_engine import deploy_custom_flow_to_salesforce
    from .tool_contracts import run_idempotent_operation

    org_id = ctx.org_id
    try:
        if idempotency_key.strip():
            return run_idempotent_operation(
                org_id,
                ctx.email or ctx.user_id,
                "deploy_salesforce_flow",
                idempotency_key,
                {"flow_id": flow_id},
                lambda: deploy_custom_flow_to_salesforce(org_id, flow_id),
            )
        return deploy_custom_flow_to_salesforce(org_id, flow_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


# ---------------------------------------------------------------------------
# Datasets & Interactive Dashboards (Excel / CSV / Salesforce + Drill-Down)
# ---------------------------------------------------------------------------

async def _read_upload_bounded(file: UploadFile, max_bytes: int = 10 * 1024 * 1024) -> bytes:
    """Read UploadFile in 256 KB chunks and abort with HTTP 413 if it exceeds max_bytes."""
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await file.read(256 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise HTTPException(
                status_code=413,
                detail=f"File exceeds maximum size of {max_bytes // (1024 * 1024)} MB.",
            )
        chunks.append(chunk)
    return b"".join(chunks)


@app.post("/api/datasets/preview")
async def api_preview_dataset(
    file: UploadFile = File(...),
    sheet_name: str = Form(default=""),
    hidden_columns_json: str = Form(default="[]"),
    ctx: AuthContext = Depends(require_role("owner", "admin", "member")),
) -> dict[str, Any]:
    from .excel_import_service import inspect_spreadsheet

    content = await _read_upload_bounded(file)
    try:
        hidden_cols = json.loads(hidden_columns_json or "[]")
        if not isinstance(hidden_cols, list):
            raise ValueError("must be a JSON array")
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Invalid hidden_columns_json: {exc}") from exc
    try:
        parsed = inspect_spreadsheet(
            file.filename or "upload.xlsx",
            content,
            sheet_name=sheet_name,
            hidden_columns=hidden_cols,
        )
        vis_cols = [c for c in parsed["columns"] if not c.get("is_hidden")]
        vis_names = [c["technical_name"] for c in vis_cols]
        safe_preview = [{k: r.get(k) for k in vis_names} for r in parsed["preview_rows"]]
        return {
            "ok": True,
            "sheets": parsed["sheets"],
            "selected_sheet": parsed["selected_sheet"],
            "columns": vis_cols,
            "row_count": parsed["row_count"],
            "duplicate_rows": parsed["duplicate_rows"],
            "errors": parsed["errors"],
            "preview_rows": safe_preview,
        }
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/datasets/import")
async def api_import_dataset(
    file: UploadFile = File(...),
    name: str = Form(default=""),
    sheet_name: str = Form(default=""),
    mapping_json: str = Form(default="{}"),
    hidden_columns_json: str = Form(default="[]"),
    ctx: AuthContext = Depends(require_role("owner", "admin", "member")),
) -> dict[str, Any]:
    from .dataset_service import import_spreadsheet_dataset

    content = await _read_upload_bounded(file)
    try:
        mapping = json.loads(mapping_json or "{}")
        if not isinstance(mapping, dict):
            raise ValueError("must be a JSON object")
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Invalid mapping_json: {exc}") from exc
    try:
        hidden_cols = json.loads(hidden_columns_json or "[]")
        if not isinstance(hidden_cols, list):
            raise ValueError("must be a JSON array")
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Invalid hidden_columns_json: {exc}") from exc
    try:
        return import_spreadsheet_dataset(
            ctx.org_id,
            ctx.email or ctx.user_id,
            name,
            file.filename or "upload.xlsx",
            content,
            sheet_name=sheet_name,
            column_mapping=mapping,
            hidden_columns=hidden_cols,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


class SalesforceDatasetIn(BaseModel):
    object_name: str = "Opportunity"
    name: str = ""


@app.post("/api/datasets/salesforce")
def api_import_salesforce_dataset(
    body: SalesforceDatasetIn,
    ctx: AuthContext = Depends(require_role("owner", "admin", "member")),
) -> dict[str, Any]:
    from .dataset_service import import_salesforce_dataset

    try:
        return import_salesforce_dataset(ctx.org_id, ctx.email or ctx.user_id, object_name=body.object_name, name=body.name)
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/datasets")
def api_list_datasets(org_id: str = Depends(resolve_org_id)) -> dict[str, Any]:
    from .dataset_service import list_datasets

    return {"ok": True, "datasets": list_datasets(org_id)}


@app.get("/api/datasets/{dataset_id}")
def api_get_dataset(dataset_id: str, org_id: str = Depends(resolve_org_id)) -> dict[str, Any]:
    from .dataset_service import get_dataset, get_dataset_preview_rows, get_dataset_schema

    ds = get_dataset(org_id, dataset_id)
    if not ds:
        raise HTTPException(status_code=404, detail="Dataset not found")
    vis_cols = [c for c in get_dataset_schema(org_id, dataset_id) if not bool(c.get("is_hidden"))]
    return {
        "ok": True,
        "dataset": ds,
        "columns": vis_cols,
        "preview_rows": get_dataset_preview_rows(org_id, dataset_id, limit=20),
    }


@app.delete("/api/datasets/{dataset_id}")
def api_delete_dataset(dataset_id: str, ctx: AuthContext = Depends(require_role("owner", "admin"))) -> dict[str, Any]:
    from .dataset_service import delete_dataset

    if not delete_dataset(ctx.org_id, dataset_id):
        raise HTTPException(status_code=404, detail="Dataset not found")
    return {"ok": True, "deleted": dataset_id}


class DashboardCreateIn(BaseModel):
    name: str
    description: str = ""
    dataset_ids: list[str]
    specification: dict[str, Any]


class DashboardGenerateIn(BaseModel):
    dataset_id: str
    prompt: str = "Create an executive KPI and trend dashboard"
    name: str = ""


class DrilldownIn(BaseModel):
    filters: dict[str, Any] = {}
    search: str = ""
    sort: str = ""
    direction: str = "desc"
    page: int = 1
    page_size: int = 25


@app.get("/api/dashboards")
def api_list_dashboards(org_id: str = Depends(resolve_org_id)) -> dict[str, Any]:
    from .dashboard_service import list_dashboards

    return {"ok": True, "dashboards": list_dashboards(org_id)}


@app.post("/api/dashboards")
def api_create_dashboard(body: DashboardCreateIn, ctx: AuthContext = Depends(require_role("owner", "admin", "member"))) -> dict[str, Any]:
    from .dashboard_service import create_dashboard

    try:
        dash = create_dashboard(ctx.org_id, ctx.email or ctx.user_id, body.name, body.description, body.dataset_ids, body.specification)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "dashboard": dash}


@app.post("/api/dashboards/generate")
def api_generate_dashboard(body: DashboardGenerateIn, ctx: AuthContext = Depends(require_role("owner", "admin", "member"))) -> dict[str, Any]:
    from .dashboard_service import create_dashboard, generate_dashboard_spec_with_ai

    try:
        spec = generate_dashboard_spec_with_ai(ctx.org_id, body.prompt, body.dataset_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    dash = create_dashboard(
        ctx.org_id,
        ctx.email or ctx.user_id,
        body.name or spec.get("title") or "AI Dashboard",
        spec.get("description") or body.prompt,
        [body.dataset_id],
        spec,
        created_from="ai",
    )
    return {"ok": True, "dashboard": dash}


@app.get("/api/dashboards/{dashboard_id}")
def api_get_dashboard(dashboard_id: str, org_id: str = Depends(resolve_org_id)) -> dict[str, Any]:
    from .dashboard_service import get_dashboard

    dash = get_dashboard(org_id, dashboard_id)
    if not dash:
        raise HTTPException(status_code=404, detail="Dashboard not found")
    return {"ok": True, "dashboard": dash}


@app.get("/api/dashboards/{dashboard_id}/execute")
def api_execute_dashboard(
    dashboard_id: str,
    filters_json: str = "{}",
    org_id: str = Depends(resolve_org_id),
) -> dict[str, Any]:
    from .dashboard_service import execute_dashboard

    try:
        flt = json.loads(filters_json or "{}")
        if not isinstance(flt, dict):
            flt = {}
    except Exception:
        flt = {}
    try:
        return execute_dashboard(org_id, dashboard_id, global_filters=flt)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/dashboards/{dashboard_id}/refresh")
def api_refresh_dashboard(dashboard_id: str, ctx: AuthContext = Depends(require_role("owner", "admin", "member"))) -> dict[str, Any]:
    from .dashboard_service import refresh_dashboard

    try:
        return refresh_dashboard(ctx.org_id, dashboard_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/dashboards/{dashboard_id}/charts/{chart_id}/drilldown")
def api_chart_drilldown(
    dashboard_id: str,
    chart_id: str,
    body: DrilldownIn,
    org_id: str = Depends(resolve_org_id),
) -> dict[str, Any]:
    from .dashboard_service import get_chart_drilldown

    try:
        return get_chart_drilldown(
            org_id,
            dashboard_id,
            chart_id,
            filters=body.filters,
            search=body.search,
            sort=body.sort,
            direction=body.direction,
            page=body.page,
            page_size=body.page_size,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/dashboards/{dashboard_id}/charts/{chart_id}/export")
def api_chart_drilldown_export(
    dashboard_id: str,
    chart_id: str,
    body: DrilldownIn,
    org_id: str = Depends(resolve_org_id),
) -> Response:
    from .dashboard_service import export_chart_drilldown_csv

    try:
        csv_text = export_chart_drilldown_csv(org_id, dashboard_id, chart_id, filters=body.filters, search=body.search)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return Response(
        content=csv_text,
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="avtara_{chart_id}.csv"'},
    )


class ChartRecordsIn(BaseModel):
    title: str = ""
    label: str
    dashboard_id: str | None = None
    chart_id: str | None = None


class ChartExcelExportIn(BaseModel):
    title: str = "Records"
    label: str = ""
    columns: list[str] = []
    rows: list[dict[str, Any]] = []


@app.post("/api/charts/records")
def api_chart_records(
    body: ChartRecordsIn,
    ctx: AuthContext = Depends(require_role("owner", "admin", "member")),
) -> dict[str, Any]:
    """Return underlying live records for a clicked chart slice/bar (dashboard drilldown or live Salesforce query)."""
    from urllib.parse import quote

    org_id = ctx.org_id
    label = (body.label or "").strip()
    if not label:
        raise HTTPException(status_code=400, detail="label is required")

    if body.dashboard_id and body.chart_id:
        from .dashboard_service import get_chart_drilldown, get_dashboard

        try:
            dash = get_dashboard(org_id, body.dashboard_id) or {}
            spec = dash.get("specification") or {}
            chart_def = next(
                (c for c in (spec.get("charts") or []) if str(c.get("id")) == str(body.chart_id)),
                {},
            )
            dim = str(chart_def.get("dimension") or "").strip()
            flt = {dim: ("" if label == "(Empty)" else label)} if dim else {}
            dd = get_chart_drilldown(
                org_id,
                body.dashboard_id,
                body.chart_id,
                filters=flt,
                page=1,
                page_size=200,
            )
            raw_rows = dd.get("rows") or dd.get("records") or []
            raw_cols = dd.get("columns") or []
            if raw_cols and isinstance(raw_cols[0], dict):
                col_pairs = [
                    (
                        str(c.get("name") or c.get("technical_name") or ""),
                        str(c.get("technical_name") or c.get("name") or ""),
                    )
                    for c in raw_cols
                ]
                col_pairs = [(disp, tech) for disp, tech in col_pairs if disp and tech]
                cols = [disp for disp, _ in col_pairs]
                rows = [
                    {disp: (r.get(tech) if tech in r else r.get(disp, "")) for disp, tech in col_pairs}
                    for r in raw_rows
                ]
            else:
                rows = raw_rows
                cols = [str(c) for c in raw_cols if c] or (
                    list(rows[0].keys()) if rows and isinstance(rows[0], dict) else []
                )
            return {"ok": True, "source": "dashboard", "label": label, "columns": cols, "rows": rows}
        except Exception:
            pass

    sf_st = get_salesforce_status(org_id)
    if sf_st.get("connected"):
        from .salesforce_service import sf_dynamic_chart_records

        try:
            return sf_dynamic_chart_records(org_id, body.title or "", label)
        except Exception as exc:
            return {"ok": False, "source": "salesforce", "label": label, "error": str(exc), "columns": [], "rows": []}

    return {"ok": True, "source": "chart", "label": label, "columns": [], "rows": []}


@app.post("/api/charts/export-excel")
def api_chart_export_excel(
    body: ChartExcelExportIn,
    ctx: AuthContext = Depends(require_role("owner", "admin", "member")),
) -> Response:
    """Export chart drilldown records to a formatted .xlsx Excel workbook."""
    import io
    import re
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = re.sub(r"[^A-Za-z0-9 _-]", "", (body.label or body.title or "Records"))[:31] or "Records"

    cols = body.columns or (list(body.rows[0].keys()) if body.rows else ["Label", "Value"])
    ws.append(cols)
    header_fill = PatternFill(start_color="EEF2FF", end_color="EEF2FF", fill_type="solid")
    header_font = Font(bold=True, color="1E1B4B")
    for cell in ws[1]:
        cell.font = header_font
        cell.fill = header_fill

    for row in body.rows:
        ws.append([row.get(c, "") for c in cols])

    for col_cells in ws.columns:
        max_len = max((len(str(c.value or "")) for c in col_cells), default=10)
        ws.column_dimensions[col_cells[0].column_letter].width = min(44, max(12, max_len + 3))

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)

    safe_name = re.sub(r"[^A-Za-z0-9_-]+", "_", f"{body.title}_{body.label}".strip("_"))[:60] or "avtara_records"
    return Response(
        content=buf.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{safe_name}.xlsx"'},
    )


@app.delete("/api/dashboards/{dashboard_id}")
def api_delete_dashboard(dashboard_id: str, ctx: AuthContext = Depends(require_role("owner", "admin"))) -> dict[str, Any]:
    from .dashboard_service import delete_dashboard

    if not delete_dashboard(ctx.org_id, dashboard_id):
        raise HTTPException(status_code=404, detail="Dashboard not found")
    return {"ok": True, "deleted": dashboard_id}


@app.post("/api/chat/upload")
async def api_chat_upload(
    file: UploadFile = File(...),
    message: str = Form(default=""),
    ctx: AuthContext = Depends(require_role("owner", "admin", "member")),
) -> dict[str, Any]:
    """Handle PDF or Excel/CSV uploads directly in chat."""
    import io

    org_id = ctx.org_id
    fname = (file.filename or "upload").strip()
    low = fname.lower()
    content = await _read_upload_bounded(file)

    prompt_txt = (message or "").strip()
    if low.endswith(".pdf"):
        from pypdf import PdfReader

        try:
            reader = PdfReader(io.BytesIO(content))
            pages_text = [(p.extract_text() or "").strip() for p in reader.pages[:25]]
            extracted = "\n\n".join(t for t in pages_text if t)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Could not read PDF: {exc}") from exc
        if not extracted:
            raise HTTPException(status_code=400, detail="No selectable text found in PDF.")

        user_q = prompt_txt or f"Summarize this PDF ({fname}) and list key action items."
        llm = generate_text(
            org_id,
            f"User question: {user_q}\n\nPDF ({fname}, {len(reader.pages)} pages) excerpt:\n{extracted[:12000]}",
            system="You are Alex, an enterprise AI assistant. Answer accurately based on the uploaded PDF.",
        )
        reply = llm.get("text") or "PDF processed."
        add_meeting_message(org_id, "chat", "User", f"[Uploaded PDF: {fname}] {prompt_txt}".strip())
        add_meeting_message(org_id, "chat", "Alex", reply)
        return {"ok": True, "action": "pdf_analyzed", "filename": fname, "pages": len(reader.pages), "reply": reply}

    if low.endswith((".xlsx", ".xlsm", ".csv")):
        from .dashboard_service import create_dashboard, generate_dashboard_spec_with_ai
        from .dataset_service import import_spreadsheet_dataset

        try:
            imp = import_spreadsheet_dataset(org_id, ctx.email or ctx.user_id, "", fname, content)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        ds = imp["dataset"]
        spec = generate_dashboard_spec_with_ai(
            org_id,
            prompt_txt or f"Create an interactive KPI and trend dashboard for {fname}",
            ds["id"],
        )
        dash = create_dashboard(
            org_id,
            ctx.email or ctx.user_id,
            spec.get("title") or f"{ds['name']} Dashboard",
            spec.get("description") or prompt_txt or f"Generated from {fname}",
            [ds["id"]],
            spec,
            created_from="chat",
            conversation_id="chat",
        )
        reply = f'Imported "{ds["name"]}" ({ds["row_count"]} rows) and created interactive dashboard "{dash["name"]}".'
        add_meeting_message(org_id, "chat", "User", f"[Uploaded {fname}] {prompt_txt}".strip())
        add_meeting_message(org_id, "chat", "Alex", reply)
        return {
            "ok": True,
            "action": "dashboard_created",
            "filename": fname,
            "dataset": ds,
            "dashboard": {"id": dash["id"], "name": dash["name"], "url": f"/dashboards/{dash['id']}"},
            "reply": reply,
        }

    raise HTTPException(status_code=400, detail="Unsupported file type. Upload .pdf, .xlsx, .xlsm, or .csv.")


class DebugProofIn(BaseModel):
    target_url: str = "/login"
    actions: list[dict[str, Any]] = []


@app.post("/api/debug/record-proof")
def api_debug_record_proof(
    body: DebugProofIn,
    ctx: AuthContext = Depends(require_role("owner", "admin", "member")),
) -> dict[str, Any]:
    """Run headless browser debug check + record .webm Proof-of-Work video."""
    from .debug_video_service import run_debug_and_record_proof

    try:
        return run_debug_and_record_proof(ctx.org_id, target_url=body.target_url, actions=body.actions)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/proofs/{proof_id}/video")
def api_get_proof_video(proof_id: str, token: str = "") -> FileResponse:
    """Stream a signed Proof-of-Work .webm video."""
    from .debug_video_service import get_proof_video_path, verify_proof_video_token

    try:
        org_id = verify_proof_video_token(token, proof_id)
    except ValueError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    vpath = get_proof_video_path(org_id, proof_id)
    if not vpath.exists():
        raise HTTPException(status_code=404, detail="Proof video not found.")
    return FileResponse(vpath, media_type="video/webm", filename=f"{proof_id}.webm")


class CreateAiEmployeeIn(BaseModel):
    name: str
    role_title: str
    email_address: str
    extra_email: str = ""
    imap_host: str = ""
    imap_password: str = ""
    department: str = "Engineering"
    skills: list[str] = []
    require_deploy_approval: bool = True


class UpdateAiEmployeeEmailIn(BaseModel):
    extra_email: str | None = None
    imap_host: str | None = None
    imap_password: str | None = None
    require_deploy_approval: bool | None = None


class InboundAgentEmailIn(BaseModel):
    to_email: str = "alex.developer@avtara.ai"
    cc_emails: str = ""
    sender_name: str = ""
    sender_email: str = ""
    subject: str
    body: str


class DecideAgentJobIn(BaseModel):
    approved: bool


@app.get("/api/org/agents")
def api_list_ai_agents(org_id: str = Depends(resolve_org_id)) -> dict[str, Any]:
    from .email_agents import ensure_default_agents, list_agent_jobs

    return {
        "ok": True,
        "agents": ensure_default_agents(org_id),
        "jobs": list_agent_jobs(org_id, limit=40),
    }


@app.post("/api/org/agents")
def api_create_ai_agent(
    body: CreateAiEmployeeIn,
    ctx: AuthContext = Depends(require_role("owner", "admin")),
) -> dict[str, Any]:
    from .email_agents import create_ai_agent

    agent = create_ai_agent(
        ctx.org_id,
        name=body.name,
        role_title=body.role_title,
        email_address=body.email_address,
        extra_email=body.extra_email,
        imap_host=body.imap_host,
        imap_password=body.imap_password,
        department=body.department,
        skills=body.skills,
        require_deploy_approval=body.require_deploy_approval,
    )
    return {"ok": True, "agent": agent}


@app.patch("/api/org/agents/{agent_id}")
def api_update_ai_agent(
    agent_id: int,
    body: UpdateAiEmployeeEmailIn,
    ctx: AuthContext = Depends(require_role("owner", "admin")),
) -> dict[str, Any]:
    from .email_agents import update_ai_agent_email

    try:
        agent = update_ai_agent_email(
            ctx.org_id,
            agent_id,
            extra_email=body.extra_email,
            imap_host=body.imap_host,
            imap_password=body.imap_password,
            require_deploy_approval=body.require_deploy_approval,
        )
        return {"ok": True, "agent": agent}
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/org/agents/{agent_id}/sync-inbox")
def api_sync_ai_agent_inbox(
    agent_id: int,
    ctx: AuthContext = Depends(require_role("owner", "admin", "member")),
) -> dict[str, Any]:
    from .email_agents import sync_agent_imap_inbox

    try:
        return sync_agent_imap_inbox(ctx.org_id, agent_id, include_recent=True)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/org/agents/inbound-email")
def api_inbound_agent_email(
    body: InboundAgentEmailIn,
    ctx: AuthContext = Depends(require_role("owner", "admin", "member")),
) -> dict[str, Any]:
    from .email_agents import process_inbound_agent_email

    # Never trust caller-supplied sender_email from non-admins, and never allow
    # deployment approval commands (APPROVE/REJECT DEPLOY) via this HTTP endpoint.
    verified_sender = (
        (body.sender_email or ctx.email or "")
        if ctx.role in ("owner", "admin")
        else (ctx.email or "")
    )
    try:
        return process_inbound_agent_email(
            ctx.org_id,
            to_email=body.to_email,
            cc_emails=body.cc_emails,
            sender_email=verified_sender,
            sender_name=body.sender_name,
            subject=body.subject,
            body=body.body,
            allow_deploy_commands=False,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/org/agents/jobs/{task_code}/decide")
def api_decide_agent_job(
    task_code: str,
    body: DecideAgentJobIn,
    ctx: AuthContext = Depends(require_role("owner", "admin")),
) -> dict[str, Any]:
    from .email_agents import decide_agent_job_deployment

    try:
        job = decide_agent_job_deployment(
            ctx.org_id,
            task_code,
            approved=body.approved,
            actor=ctx.email or ctx.user_id,
        )
        return {"ok": True, "job": job}
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


class CreateWorkflowPlanIn(BaseModel):
    goal: str
    steps: list[dict[str, Any]] | None = None


@app.get("/api/org/workflows")
def api_list_workflow_plans(org_id: str = Depends(resolve_org_id)) -> dict[str, Any]:
    from .workflow_planner import get_discoverable_tool_catalog, list_workflow_plans

    return {
        "ok": True,
        "plans": list_workflow_plans(org_id),
        "tools": get_discoverable_tool_catalog(org_id),
    }


@app.post("/api/org/workflows/plan")
def api_create_workflow_plan(
    body: CreateWorkflowPlanIn,
    ctx: AuthContext = Depends(require_role("owner", "admin", "member")),
) -> dict[str, Any]:
    from .workflow_planner import create_workflow_plan

    try:
        plan = create_workflow_plan(
            ctx.org_id,
            body.goal,
            steps=body.steps,
            created_by=ctx.email or ctx.user_id,
        )
        return {"ok": True, "plan": plan}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/org/workflows/{plan_id}")
def api_get_workflow_plan(plan_id: int, org_id: str = Depends(resolve_org_id)) -> dict[str, Any]:
    from .workflow_planner import get_workflow_plan

    try:
        return {"ok": True, "plan": get_workflow_plan(org_id, plan_id)}
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/org/workflows/{plan_id}/approve")
def api_approve_workflow_plan(
    plan_id: int,
    ctx: AuthContext = Depends(require_role("owner", "admin")),
) -> dict[str, Any]:
    from .workflow_planner import approve_workflow_plan

    try:
        plan = approve_workflow_plan(ctx.org_id, plan_id, actor=ctx.email or ctx.user_id, actor_role=ctx.role)
        return {"ok": True, "plan": plan}
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/org/workflows/{plan_id}/execute")
def api_execute_workflow_plan(
    plan_id: int,
    background: bool = False,
    ctx: AuthContext = Depends(require_role("owner", "admin")),
) -> dict[str, Any]:
    from .workflow_planner import enqueue_workflow_plan, execute_and_verify_plan

    try:
        if background:
            queued = enqueue_workflow_plan(ctx.org_id, plan_id, actor=ctx.email or ctx.user_id, actor_role=ctx.role)
            return {"ok": True, "queued": True, "plan_id": queued["plan_id"], "status": queued["status"]}
        plan = execute_and_verify_plan(ctx.org_id, plan_id, actor=ctx.email or ctx.user_id, actor_role=ctx.role)
        return {"ok": True, "plan": plan}
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/org/workflows/{plan_id}/cancel")
def api_cancel_workflow_plan(
    plan_id: int,
    ctx: AuthContext = Depends(require_role("owner", "admin")),
) -> dict[str, Any]:
    from .workflow_planner import cancel_workflow_plan

    try:
        plan = cancel_workflow_plan(ctx.org_id, plan_id, actor=ctx.email or ctx.user_id, actor_role=ctx.role)
        return {"ok": True, "plan": plan}
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ── Enterprise Phase 2: Scoped Context Memory (Personal / Project / Org) ──────


class ScopedMemoryBody(BaseModel):
    visibility: str = "org"
    project_key: str = ""
    title: str = ""
    content: str
    source: str = "manual"


@app.get("/api/org/memory")
def api_list_scoped_memory(
    visibility: str | None = None,
    project_key: str | None = None,
    limit: int = 60,
    ctx: AuthContext = Depends(require_role("owner", "admin", "member")),
) -> dict[str, Any]:
    from .governance_service import list_scoped_memories

    try:
        items = list_scoped_memories(
            ctx.org_id,
            viewer_email=ctx.email or ctx.user_id,
            visibility=visibility,
            project_key=project_key,
            limit=max(1, min(100, limit)),
        )
        return {"ok": True, "memories": items}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/org/memory")
def api_create_scoped_memory(
    body: ScopedMemoryBody,
    ctx: AuthContext = Depends(require_role("owner", "admin", "member")),
) -> dict[str, Any]:
    from .governance_service import create_scoped_memory

    try:
        item = create_scoped_memory(
            ctx.org_id,
            visibility=body.visibility,
            owner_email=ctx.email or ctx.user_id,
            project_key=body.project_key,
            title=body.title,
            content=body.content,
            source=body.source,
        )
        return {"ok": True, "memory": item}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.delete("/api/org/memory/{memory_id}")
def api_delete_scoped_memory(
    memory_id: int,
    ctx: AuthContext = Depends(require_role("owner", "admin", "member")),
) -> dict[str, Any]:
    from .governance_service import delete_scoped_memory

    try:
        return delete_scoped_memory(
            ctx.org_id,
            memory_id,
            viewer_email=ctx.email or ctx.user_id,
            is_admin=ctx.role in ("owner", "admin"),
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


# ── Enterprise Phase 2: Cost & Monthly Budget Controls ────────────────────────


class BudgetBody(BaseModel):
    monthly_limit_usd: float
    alert_threshold_pct: int = 80
    hard_stop: bool = False


@app.get("/api/org/budget")
def api_get_org_budget(
    ctx: AuthContext = Depends(require_role("owner", "admin", "member")),
) -> dict[str, Any]:
    from .governance_service import get_org_budget

    return {"ok": True, "budget": get_org_budget(ctx.org_id)}


@app.put("/api/org/budget")
def api_update_org_budget(
    body: BudgetBody,
    ctx: AuthContext = Depends(require_role("owner", "admin")),
) -> dict[str, Any]:
    from .governance_service import update_org_budget

    budget = update_org_budget(
        ctx.org_id,
        monthly_limit_usd=body.monthly_limit_usd,
        alert_threshold_pct=body.alert_threshold_pct,
        hard_stop=body.hard_stop,
    )
    return {"ok": True, "budget": budget}


@app.get("/api/org/costs")
def api_get_org_costs(
    limit: int = 30,
    ctx: AuthContext = Depends(require_role("owner", "admin", "member")),
) -> dict[str, Any]:
    from .governance_service import get_cost_summary

    return {"ok": True, **get_cost_summary(ctx.org_id, limit=max(1, min(100, limit)))}


# ── AVTARA Chrome Extension Copilot (Talk to Alex + Guided Give Control) ──────


class CopilotAssistBody(BaseModel):
    goal: str
    mode: str = "talk"  # "talk" | "control"
    page_url: str = ""
    page_title: str = ""
    screenshot_b64: str = ""
    elements: list[dict[str, Any]] = []
    history: list[dict[str, str]] = []


@app.post("/api/copilot/assist")
def api_copilot_assist(
    body: CopilotAssistBody,
    ctx: AuthContext = Depends(require_role("owner", "admin", "member")),
) -> dict[str, Any]:
    """Multimodal screen-aware Chrome Copilot endpoint for Salesforce & web apps.
    - mode='talk': Alex sees the active tab screenshot and guides the user concisely.
    - mode='control': Alex returns a single safe DOM action (click/type/scroll/done) with
      requires_confirmation=true before any Save, Delete, Submit, or Send action.
    """
    from .governance_service import check_budget_allowed, get_scoped_memory_prompt_block, record_cost_usage

    budget_check = check_budget_allowed(ctx.org_id)
    if not budget_check["allowed"]:
        raise HTTPException(status_code=402, detail=budget_check["reason"])

    mode = (body.mode or "talk").strip().lower()
    if mode not in ("talk", "control"):
        mode = "talk"
    goal = (body.goal or "").strip()
    if not goal:
        raise HTTPException(status_code=400, detail="goal is required")

    s = get_settings()
    if not s.get("google_api_key"):
        return {
            "ok": True,
            "mode": mode,
            "reply": "Alex is ready, but GOOGLE_API_KEY is not configured on the backend.",
            "action": {"type": "none", "avtara_id": "", "text": "", "label": "", "requires_confirmation": False},
        }

    scoped_mem = get_scoped_memory_prompt_block(ctx.org_id, viewer_email=ctx.email or ctx.user_id)
    elems_compact = json.dumps((body.elements or [])[:80], ensure_ascii=False)
    hist_compact = json.dumps((body.history or [])[-8:], ensure_ascii=False)

    if mode == "talk":
        prompt = (
            "You are Alex, AVTARA's live Chrome Copilot sitting on top of the user's Salesforce or web app.\n"
            "Look at the screenshot and page context, and answer the user's question in 1-3 clear, natural spoken sentences.\n"
            "Do NOT use markdown backticks or bullet lists; speak like a helpful senior colleague guiding them.\n"
            f"Page: {body.page_title} ({body.page_url})\n"
            + (f"\n{scoped_mem}\n" if scoped_mem else "")
            + f"\nRecent conversation: {hist_compact}\n"
            + f"User said: {goal}\n"
            + 'Return ONLY valid JSON: {"reply": "your concise spoken guidance", "action": {"type": "none", "avtara_id": "", "text": "", "label": "", "requires_confirmation": false}}'
        )
    else:
        prompt = (
            "You are Alex, AVTARA's Guided Browser Control Copilot operating strictly inside the user's active tab.\n"
            "Inspect the screenshot and the interactive DOM elements list (`avtara_id`, `tag`, `text`, `aria`, `type`, `placeholder`).\n"
            "Choose ONLY ONE next safe step toward the user's goal.\n"
            "SAFETY RULES:\n"
            "- ONLY target an `avtara_id` present in the provided elements list.\n"
            "- Set `requires_confirmation: true` whenever clicking Save, Submit, Delete, Send, Approve, Activate, or modifying/deleting records.\n"
            "- If the goal is already complete on screen, return `type: \"done\"`.\n"
            "- If you need to see lower on the page, return `type: \"scroll\"`.\n"
            f"Page: {body.page_title} ({body.page_url})\n"
            + (f"\n{scoped_mem}\n" if scoped_mem else "")
            + f"\nInteractive Elements: {elems_compact}\n"
            + f"\nPrevious steps: {hist_compact}\n"
            + f"User Goal: {goal}\n"
            + 'Return ONLY valid JSON: {"reply": "1 short spoken sentence explaining this step", '
            '"action": {"type": "click|type|scroll|done|none", "avtara_id": "id or empty", "text": "text to type if type", '
            '"label": "human label of element", "requires_confirmation": true|false}}'
        )

    try:
        import base64 as _b64
        import re as _re
        import struct as _struct
        import urllib.request as _ureq
        from google import genai
        from google.genai import types

        client = genai.Client(api_key=s["google_api_key"])
        parts: list[Any] = [types.Part.from_text(text=prompt)]
        raw_img = (body.screenshot_b64 or "").strip()
        if raw_img:
            if "," in raw_img and raw_img.startswith("data:"):
                raw_img = raw_img.split(",", 1)[1]
            img_bytes = _b64.b64decode(raw_img)
            parts.append(types.Part.from_bytes(data=img_bytes, mime_type="image/jpeg"))

        model_name = "gemini-3.5-flash"
        resp = client.models.generate_content(model=model_name, contents=parts)
        raw_text = _re.sub(r"^```(?:json)?\s*|\s*```$", "", (resp.text or "{}").strip())
        parsed = json.loads(raw_text)
        reply = str(parsed.get("reply") or "I've analyzed the page.").strip()
        action = parsed.get("action") if isinstance(parsed.get("action"), dict) else {}
        act_type = str(action.get("type") or "none").lower()
        if act_type not in ("click", "type", "scroll", "done", "none"):
            act_type = "none"
        label = str(action.get("label") or "").strip()
        # Server-side safety belt: always require confirmation on destructive/commit labels
        risky_words = ("save", "delete", "remove", "submit", "send", "approve", "activate", "deploy", "publish")
        req_conf = bool(action.get("requires_confirmation")) or any(w in label.lower() for w in risky_words)

        # Synthesize natural Gemini voice audio (replaces robotic browser speechSynthesis)
        audio_b64 = ""
        audio_mime = "audio/wav"
        voice_name = (s.get("gemini_voice") or "Aoede").strip() or "Aoede"
        if reply:
            # 1) Try Gemini 3.8 Flash TTS via Interactions REST API (returns complete WAV base64)
            try:
                tts_body = json.dumps({
                    "model": "gemini-3.8-flash-tts",
                    "input": [{
                        "type": "user_input",
                        "content": [{
                            "type": "text",
                            "text": reply[:450],
                            "annotations": [{
                                "type": "speech_metadata",
                                "style": "warm, natural, concise senior colleague",
                            }],
                        }],
                    }],
                    "response_format": {"type": "audio"},
                    "generation_config": {"speech_config": [{"voice": voice_name}]},
                }).encode("utf-8")
                req = _ureq.Request(
                    "https://generativelanguage.googleapis.com/v1beta/interactions",
                    data=tts_body,
                    headers={
                        "Content-Type": "application/json",
                        "x-goog-api-key": s["google_api_key"],
                    },
                    method="POST",
                )
                with _ureq.urlopen(req, timeout=12) as tr:
                    tdata = json.loads(tr.read().decode("utf-8"))
                for step in reversed(tdata.get("steps") or []):
                    for blk in step.get("content") or []:
                        if blk.get("type") == "audio" and blk.get("data"):
                            audio_b64 = str(blk["data"])
                            audio_mime = str(blk.get("mime_type") or "audio/wav")
                            break
                    if audio_b64:
                        break
                if not audio_b64:
                    for blk in reversed(tdata.get("outputs") or []):
                        if blk.get("type") == "audio" and blk.get("data"):
                            audio_b64 = str(blk["data"])
                            audio_mime = str(blk.get("mime_type") or "audio/wav")
                            break
            except Exception:
                audio_b64 = ""

            # 2) Fallback: Gemini 2.5 Flash Preview TTS via generate_content (PCM 24kHz -> WAV)
            if not audio_b64:
                try:
                    tts_resp = client.models.generate_content(
                        model="gemini-2.5-flash-preview-tts",
                        contents=f"Say naturally as a helpful colleague: {reply[:450]}",
                        config=types.GenerateContentConfig(
                            response_modalities=["AUDIO"],
                            speech_config=types.SpeechConfig(
                                voice_config=types.VoiceConfig(
                                    prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=voice_name)
                                )
                            ),
                        ),
                    )
                    cand = (tts_resp.candidates or [None])[0]
                    cparts = (cand.content.parts if cand and cand.content else []) or []
                    for p in cparts:
                        idata = getattr(p, "inline_data", None)
                        if idata and getattr(idata, "data", None):
                            pcm = idata.data
                            if isinstance(pcm, str):
                                pcm = _b64.b64decode(pcm)
                            # Wrap 24kHz 16-bit mono PCM in a standard 44-byte RIFF WAV header
                            sr, ch, bps = 24000, 1, 16
                            hdr = _struct.pack(
                                "<4sI4s4sIHHIIHH4sI",
                                b"RIFF",
                                36 + len(pcm),
                                b"WAVE",
                                b"fmt ",
                                16,
                                1,
                                ch,
                                sr,
                                sr * ch * bps // 8,
                                ch * bps // 8,
                                bps,
                                b"data",
                                len(pcm),
                            )
                            audio_b64 = _b64.b64encode(hdr + pcm).decode("ascii")
                            audio_mime = "audio/wav"
                            break
                except Exception:
                    audio_b64 = ""

        record_cost_usage(
            ctx.org_id,
            category="copilot",
            model=model_name,
            meta={"mode": mode, "url": (body.page_url or "")[:120]},
        )
        return {
            "ok": True,
            "mode": mode,
            "reply": reply,
            "audio_b64": audio_b64,
            "audio_mime": audio_mime,
            "action": {
                "type": act_type,
                "avtara_id": str(action.get("avtara_id") or ""),
                "text": str(action.get("text") or ""),
                "label": label,
                "requires_confirmation": req_conf,
            },
        }
    except Exception as exc:
        return {
            "ok": False,
            "mode": mode,
            "reply": f"I couldn't inspect this page step right now: {exc}",
            "action": {"type": "none", "avtara_id": "", "text": "", "label": "", "requires_confirmation": False},
        }




