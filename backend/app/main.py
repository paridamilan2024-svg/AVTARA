"""AVTARA SaaS FastAPI Entrypoint."""
import os
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .attendee_service import get_bot_status, join_meeting, leave_meeting
from .auth import AuthContext, create_session_token, require_role, resolve_auth_context, resolve_org_id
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
    delete_connector,
    delete_known_face,
    ensure_org_member,
    get_ai_config,
    get_calendar_config,
    get_gcal_refresh_token,
    get_voice_usage,
    init_db,
    list_connectors,
    list_known_faces,
    list_meeting_messages,
    list_org_members,
    list_orgs,
    list_scheduled_meetings,
    list_tasks,
    list_tool_executions,
    login_or_create_org,
    save_ai_config,
    save_calendar_config,
    save_known_face,
    search_meeting_messages,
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

app = FastAPI(title="AVTARA SaaS", version="1.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("startup")
def _startup() -> None:
    start_poller()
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


@app.get("/")
def home() -> FileResponse:
    return FileResponse(BACKEND_DIR / "static" / "index.html")


@app.get("/meetings")
def meetings_page() -> FileResponse:
    return FileResponse(BACKEND_DIR / "static" / "meetings.html")


@app.get("/agents")
def agents_page() -> FileResponse:
    return FileResponse(BACKEND_DIR / "static" / "agents.html")


@app.get("/tasks")
def tasks_page() -> FileResponse:
    return FileResponse(BACKEND_DIR / "static" / "tasks.html")


@app.get("/settings")
def settings_page() -> FileResponse:
    return FileResponse(BACKEND_DIR / "static" / "settings.html")


@app.get("/connectors")
def connectors_page() -> FileResponse:
    return FileResponse(BACKEND_DIR / "static" / "connectors.html")


@app.get("/billing")
def billing_page() -> FileResponse:
    return FileResponse(BACKEND_DIR / "static" / "billing.html")


@app.get("/login")
def login_page() -> FileResponse:
    return FileResponse(BACKEND_DIR / "static" / "login.html")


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
def api_set_org_plan(body: PlanBody, ctx: AuthContext = Depends(require_role("owner", "admin"))) -> dict:
    org_id = ctx.org_id
    org = set_org_plan(org_id, body.plan)
    return {"ok": True, "org": org, "usage": get_voice_usage(org_id)}


class OrgCreateBody(BaseModel):
    name: str
    owner_key: str = ""


@app.get("/api/orgs")
def api_list_orgs() -> dict:
    return {"orgs": list_orgs()}


@app.post("/api/orgs")
def api_create_org(body: OrgCreateBody) -> dict:
    return {"ok": True, "org": create_org(body.name, owner_key=body.owner_key)}


@app.post("/api/auth/login-org")
def api_login_org(body: OrgCreateBody) -> dict:
    org = login_or_create_org(body.name, owner_key=body.owner_key)
    uid = (body.owner_key or org.get("owner_key") or body.name or org["id"]).strip().lower()
    member = ensure_org_member(org["id"], uid, email=body.owner_key or "", role="owner")
    token = create_session_token(user_id=uid, org_id=org["id"], role=member["role"], email=member.get("email", ""))
    return {"ok": True, "org": org, "role": member["role"], "token": token}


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


@app.get("/api/tasks")
def api_list_tasks(org_id: str = Depends(resolve_org_id)) -> dict:
    return {"org_id": org_id, "tasks": list_tasks(org_id)}


@app.post("/api/tasks/{task_id}/act")
def api_act_task(task_id: int, body: dict, org_id: str = Depends(resolve_org_id)) -> dict:
    """Approve/execute or cancel either a Salesforce plan task or a general/meeting task."""
    approved = bool(body.get("approved", True))
    task = next((t for t in list_tasks(org_id) if int(t["id"]) == int(task_id)), None)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found for this workspace.")
    try:
        parsed = json.loads(task.get("result") or "{}")
    except Exception:
        parsed = {}
    is_sf_plan = isinstance(parsed, dict) and ("understood" in parsed or "approach" in parsed)
    if is_sf_plan and task.get("status") == "pending_approval":
        try:
            return execute_approved_salesforce_task(org_id, task_id=task_id, approved=approved)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
    new_status = "done" if approved else "cancelled"
    updated = update_task(org_id, task_id, status=new_status, result=task.get("result") or "")
    return {
        "ok": True,
        "task": updated,
        "reply": "Task approved and marked done." if approved else "Task cancelled.",
    }


@app.post("/api/tasks/run")
def api_run_task(body: TaskRunBody, org_id: str = Depends(resolve_org_id)) -> dict:
    """Execute a company task using that company's configured AI (Claude/ChatGPT/Gemini)."""
    llm = generate_text(org_id, body.prompt or body.title, system="You are an enterprise AI employee. Be concise and accurate.")
    task = create_task(org_id, body.title, status="completed", result=llm["text"])
    return {"ok": True, "ai": {"provider": llm["provider"], "model": llm["model"]}, "task": task}


@app.get("/api/meetings/messages")
def api_meeting_messages(org_id: str = Depends(resolve_org_id)) -> dict:
    return {"org_id": org_id, "messages": list_meeting_messages(org_id)}


@app.post("/api/meetings/extract-tasks")
def api_extract_tasks(org_id: str = Depends(resolve_org_id)) -> dict:
    return summarize_and_extract_tasks(org_id)


class ParticipantsBody(BaseModel):
    participants: list[dict[str, str]]


@app.get("/api/meetings/participants")
def api_get_participants(org_id: str = Depends(resolve_org_id)) -> dict:
    return {"org_id": org_id, "participants": get_participants(org_id)}


@app.post("/api/meetings/participants")
def api_set_participants(body: ParticipantsBody, org_id: str = Depends(resolve_org_id)) -> dict:
    return {"ok": True, "org_id": org_id, "participants": set_participants(org_id, body.participants)}


class MeetJoinBody(BaseModel):
    meet_url: str
    bot_name: str = "Alex (AVTARA)"
    voice: str = "Aoede"
    screenshare_resolution: str = "720p"


@app.post("/api/meetings/join")
def api_meet_join(body: MeetJoinBody, org_id: str = Depends(resolve_org_id)) -> dict:
    try:
        return {"ok": True, "bot": join_meeting(org_id, body.meet_url, body.bot_name, body.voice, body.screenshare_resolution)}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/meetings/leave")
def api_meet_leave(org_id: str = Depends(resolve_org_id)) -> dict:
    return {"ok": True, "bot": leave_meeting(org_id)}


@app.get("/api/meetings/status")
def api_meet_status(org_id: str = Depends(resolve_org_id)) -> dict:
    return {"org_id": org_id, "bot": get_bot_status(org_id)}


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
def api_save_face(body: FaceEnrollBody, org_id: str = Depends(resolve_org_id)) -> dict:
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
def api_delete_face(face_id: int, org_id: str = Depends(resolve_org_id)) -> dict:
    return {"ok": delete_known_face(org_id, face_id)}


class RecognizeFrameBody(BaseModel):
    frame_b64: str = ""


@app.post("/api/meetings/recognize-frame")
def api_recognize_frame(body: RecognizeFrameBody, org_id: str = Depends(resolve_org_id)) -> dict:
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
def api_chat_command(body: ChatCommandBody, org_id: str = Depends(resolve_org_id)) -> dict:
    """Unified chat endpoint: if the message contains a Meet/Zoom/Teams link, Alex joins automatically."""
    import re

    text = (body.message or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="message is required")

    low_pre = text.lower()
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

    sf_query = any(
        w in low_pre
        for w in (
            "salesforce", "sf ", " sf", "opportunit", "pipeline", "soql", "crm",
            "lead", "apex", "trigger", "lwc", "report", "dashboard", "sobject", "flow",
            "field", "industry", "indurstry", "record",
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

    if body.use_adk or os.getenv("AVTARA_USE_ADK_CHAT", "").lower() == "true" or (
        sf_query and get_salesforce_status(org_id).get("connected")
    ):
        from app.adk_runner import run_adk_chat

        try:
            adk_res = run_adk_chat(org_id, text)
            add_meeting_message(org_id, "chat", "User", text)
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

    parts = [p for p in (mem, sched_ctx, past_ctx, f"Meeting context:\n{ctx}" if ctx else "", f"User message: {text}") if p]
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

    return {
        "ok": True,
        "config": get_calendar_config(org_id),
        "meetings": list_scheduled_meetings(org_id, limit=20),
        "gcal_connected": bool(get_gcal_refresh_token(org_id)),
        "gcal_oauth_ready": bool(os.getenv("GOOGLE_CLIENT_ID") and os.getenv("GOOGLE_CLIENT_SECRET")),
    }


@app.get("/api/org/calendar/oauth/start")
def api_gcal_oauth_start(request: Request, org_id: str = "") -> RedirectResponse:
    oid = org_id.strip() or "00000000-0000-0000-0000-000000000001"
    redirect_uri = str(request.url_for("api_gcal_oauth_callback"))
    try:
        url = build_gcal_oauth_url(oid, redirect_uri)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return RedirectResponse(url)


@app.get("/api/org/calendar/oauth/callback", name="api_gcal_oauth_callback")
def api_gcal_oauth_callback(request: Request, code: str = "", state: str = "") -> RedirectResponse:
    if not code:
        raise HTTPException(status_code=400, detail="Missing OAuth code")
    oid = state.strip() or "00000000-0000-0000-0000-000000000001"
    redirect_uri = str(request.url_for("api_gcal_oauth_callback"))
    exchange_gcal_oauth_code(oid, code, redirect_uri)
    return RedirectResponse("/connectors?gcal=connected")


@app.post("/api/org/calendar")
def api_save_calendar(body: CalendarConfigIn, org_id: str = Depends(resolve_org_id)) -> dict[str, Any]:
    cfg = save_calendar_config(
        org_id,
        body.ical_url.strip(),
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
def api_sync_calendar(org_id: str = Depends(resolve_org_id)) -> dict[str, Any]:
    res = sync_org_calendar(org_id)
    return {
        **res,
        "meetings": list_scheduled_meetings(org_id, limit=20),
    }


@app.post("/api/org/calendar/meetings")
def api_schedule_meeting(body: ScheduleMeetingIn, org_id: str = Depends(resolve_org_id)) -> dict[str, Any]:
    if not body.meet_url.strip() or not body.start_at.strip():
        raise HTTPException(status_code=400, detail="meet_url and start_at are required")
    res = schedule_meeting(org_id, body.title, body.meet_url, body.start_at)
    return {**res, "meetings": list_scheduled_meetings(org_id, limit=20)}


@app.post("/api/org/calendar/invite")
def api_invite_guest(body: InviteGuestIn, org_id: str = Depends(resolve_org_id)) -> dict[str, Any]:
    if not body.email.strip() or not body.start_at.strip():
        raise HTTPException(status_code=400, detail="email and start_at are required")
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


@app.get("/api/org/salesforce/oauth/start")
def api_sf_oauth_start(
    request: Request,
    org_id: str = "",
    resolved_org_id: str = Depends(resolve_org_id),
) -> RedirectResponse:
    target_org = org_id.strip() or resolved_org_id
    callback = str(request.url_for("api_sf_oauth_callback"))
    try:
        return RedirectResponse(url=build_sf_oauth_url(target_org, callback))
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
    org_id = state or "00000000-0000-0000-0000-000000000001"
    callback = str(request.url_for("api_sf_oauth_callback"))
    try:
        exchange_sf_oauth_code(org_id, code, callback)
    except Exception as exc:
        return RedirectResponse(url=f"/connectors?sf_error={str(exc)[:120]}")
    return RedirectResponse(url="/connectors?sf=connected")


class SalesforceTaskPlanBody(BaseModel):
    task: str


class SalesforceTaskExecuteBody(BaseModel):
    task_id: int
    approved: bool = True


@app.post("/api/org/salesforce/task/plan")
def api_plan_salesforce_task(body: SalesforceTaskPlanBody, org_id: str = Depends(resolve_org_id)) -> dict[str, Any]:
    """Analyze a Salesforce task and return what Alex understood + development plan for user approval."""
    try:
        return plan_salesforce_task(org_id, body.task)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/org/salesforce/task/execute")
def api_execute_salesforce_task(body: SalesforceTaskExecuteBody, org_id: str = Depends(resolve_org_id)) -> dict[str, Any]:
    """Execute or cancel a previously analyzed Salesforce task after explicit user approval."""
    try:
        return execute_salesforce_task(org_id, body.task_id, approved=body.approved)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


class TaskSourceIn(BaseModel):
    platform: str = "google_sheets"
    name: str = "Google Sheet Tasks"
    url: str


@app.get("/api/tasks/sources")
def api_list_task_sources(org_id: str = Depends(resolve_org_id)) -> dict[str, Any]:
    return {"ok": True, "sources": list_task_sources(org_id)}


@app.post("/api/tasks/sources")
def api_add_task_source(body: TaskSourceIn, org_id: str = Depends(resolve_org_id)) -> dict[str, Any]:
    try:
        src = add_task_source(org_id, body.platform, body.name, body.url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    sync_res = sync_task_sources(org_id, source_id=src["id"])
    return {"ok": True, "source": src, "sync": sync_res}


@app.post("/api/tasks/sync")
def api_sync_tasks(source_id: int | None = None, org_id: str = Depends(resolve_org_id)) -> dict[str, Any]:
    return sync_task_sources(org_id, source_id=source_id)


@app.delete("/api/tasks/sources/{sid}")
def api_delete_task_source(sid: int, org_id: str = Depends(resolve_org_id)) -> dict[str, Any]:
    if not delete_task_source(org_id, sid):
        raise HTTPException(status_code=404, detail="Task source not found")
    return {"ok": True, "deleted": sid}


@app.get("/api/org/profile")
def api_get_org_profile(org_id: str = Depends(resolve_org_id)) -> dict[str, Any]:
    """Return Alex's learned company business rules, Flows, Apex, Validation Rules & task history."""
    return get_org_profile(org_id)


@app.post("/api/org/profile/analyze")
def api_analyze_org_profile(org_id: str = Depends(resolve_org_id)) -> dict[str, Any]:
    """Re-scan and learn the organization's live Salesforce configuration and business rules."""
    return analyze_company_context(org_id)


class LearnRuleBody(BaseModel):
    rule: str
    category: str = "preference"


@app.post("/api/org/profile/learn")
def api_learn_org_rule(body: LearnRuleBody, org_id: str = Depends(resolve_org_id)) -> dict[str, Any]:
    """Teach Alex a persistent company business rule or preference."""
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
def api_save_guardrails(body: GuardrailsBody, org_id: str = Depends(resolve_org_id)) -> dict[str, Any]:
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
def api_save_workflow(body: WorkflowBody, org_id: str = Depends(resolve_org_id)) -> dict[str, Any]:
    from app.workflow_engine import save_org_workflow

    return {"ok": True, **save_org_workflow(org_id, body.name, body.nodes, body.edges, body.published)}


@app.post("/api/org/workflow/preview")
def api_preview_workflow(body: WorkflowPreviewBody, org_id: str = Depends(resolve_org_id)) -> dict[str, Any]:
    from app.workflow_engine import run_workflow_preview

    return run_workflow_preview(org_id, body.message, dry_run=body.dry_run)


@app.post("/api/org/evals/run")
def api_run_evals(body: EvalsBody | None = None, org_id: str = Depends(resolve_org_id)) -> dict[str, Any]:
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
def api_save_custom_flow(body: CustomFlowIn, org_id: str = Depends(resolve_org_id)) -> dict[str, Any]:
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
def api_delete_custom_flow(flow_id: int, org_id: str = Depends(resolve_org_id)) -> dict[str, Any]:
    from app.workflow_engine import delete_custom_flow

    if not delete_custom_flow(org_id, flow_id):
        raise HTTPException(status_code=404, detail="Custom flow not found")
    return {"ok": True, "deleted": flow_id}


@app.post("/api/org/flows/{flow_id}/run")
def api_run_custom_flow(flow_id: int, body: CustomFlowRunIn | None = None, org_id: str = Depends(resolve_org_id)) -> dict[str, Any]:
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
def api_deploy_custom_flow_sf(flow_id: int, org_id: str = Depends(resolve_org_id)) -> dict[str, Any]:
    from app.workflow_engine import deploy_custom_flow_to_salesforce

    try:
        return deploy_custom_flow_to_salesforce(org_id, flow_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
