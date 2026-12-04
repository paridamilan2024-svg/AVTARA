"""Multi-tenant Meetings & BYO-AI Task Extraction."""
from __future__ import annotations

import json
import re
from typing import Any

from datetime import datetime, timezone

from . import store
from .llm_router import generate_text
from .store import create_task, list_connectors, list_meeting_messages


def _save_meeting_dispatch(org_id: str, summary: str, routed: dict[str, list[str]]) -> None:
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    if store.use_supabase():
        store._sb_upsert(
            "meeting_dispatches",
            {"org_id": org_id, "summary": summary, "agents_json": json.dumps(routed), "updated_at": now},
            on_conflict="org_id",
        )
        return
    store.init_db()
    with store._lock, store._conn() as c:
        c.execute(
            """INSERT INTO meeting_dispatches (org_id, summary, agents_json, updated_at)
               VALUES (?, ?, ?, ?)
               ON CONFLICT(org_id) DO UPDATE SET
                 summary=excluded.summary, agents_json=excluded.agents_json, updated_at=excluded.updated_at""",
            (org_id, summary, json.dumps(routed), now),
        )


def route_meeting_data_to_agents(org_id: str, summary: str, tasks: list[str]) -> dict[str, list[str]]:
    """Route post-meeting action items to the appropriate AVTARA agent module and notify webhooks."""
    import urllib.request

    routed: dict[str, list[str]] = {"salesforce_ai": [], "sap_ai": [], "meeting_ai": []}
    for t in tasks:
        low = t.lower()
        if any(w in low for w in ("salesforce", "crm", "lead", "pipeline", "deal", "prospect", "zoho")):
            routed["salesforce_ai"].append(t)
        elif any(w in low for w in ("sap", "invoice", "purchase order", "erp", "inventory", "billing")):
            routed["sap_ai"].append(t)
        else:
            routed["meeting_ai"].append(t)

    _save_meeting_dispatch(org_id, summary, routed)

    for conn in list_connectors(org_id):
        if conn.get("url"):
            try:
                body = json.dumps({"event": "meeting.completed", "org_id": org_id, "summary": summary, "agents": routed}).encode("utf-8")
                req = urllib.request.Request(conn["url"], data=body, headers={"Content-Type": "application/json"}, method="POST")
                urllib.request.urlopen(req, timeout=4)
            except Exception:
                pass
    return routed


def get_latest_dispatches(org_id: str) -> dict[str, Any]:
    default = {"summary": "", "agents": {"salesforce_ai": [], "sap_ai": [], "meeting_ai": []}}
    if store.use_supabase():
        rows = store._sb_get("meeting_dispatches", {"org_id": f"eq.{org_id}", "limit": "1"})
        row = rows[0] if rows else None
    else:
        store.init_db()
        with store._lock, store._conn() as c:
            row = c.execute("SELECT summary, agents_json FROM meeting_dispatches WHERE org_id = ?", (org_id,)).fetchone()
    if not row:
        return default
    try:
        agents = json.loads(row["agents_json"] or "{}")
    except Exception:
        agents = default["agents"]
    return {"summary": row["summary"] or "", "agents": agents if isinstance(agents, dict) else default["agents"]}


def summarize_and_extract_tasks(org_id: str) -> dict[str, Any]:
    """Summarize the company's recent meeting transcript and create tasks using their chosen AI."""
    msgs = list_meeting_messages(org_id, limit=50)
    if not msgs:
        return {"ok": False, "summary": "No meeting transcript recorded yet for this organization.", "tasks": []}

    transcript = "\n".join(f"{m['speaker']}: {m['content']}" for m in msgs)
    sys_prompt = (
        "Summarize this meeting and extract concrete action items.\n"
        'Return ONLY JSON: {"summary": "2-3 sentence summary", "tasks": ["task 1", "task 2"]}'
    )
    summary = ""
    extracted: list[str] = []
    ai_meta = {"provider": "fallback", "model": "rules"}

    try:
        llm = generate_text(org_id, transcript, system=sys_prompt, json_mode=True)
        ai_meta = {"provider": llm["provider"], "model": llm["model"]}
        raw = llm["text"]
        m = re.search(r"\{.*\}", raw, re.S)
        data = json.loads(m.group(0) if m else raw)
        summary = (data.get("summary") or "").strip()
        extracted = [str(t).strip() for t in (data.get("tasks") or []) if str(t).strip()]
    except Exception:
        summary = f"Meeting transcript captured ({len(msgs)} turns)."
        extracted = ["Review meeting transcript and follow up with team"]

    dispatches = route_meeting_data_to_agents(org_id, summary, extracted)
    sf_items = set(dispatches.get("salesforce_ai") or [])
    saved: list[dict[str, Any]] = []
    for t in extracted:
        if t in sf_items:
            from .salesforce_service import get_salesforce_status
            from .sf_task_planner import plan_salesforce_task

            if get_salesforce_status(org_id).get("connected"):
                planned = plan_salesforce_task(org_id, t)
                saved.append({"id": planned["task_id"], "title": t, "status": "pending_approval"})
                continue
        saved.append(
            create_task(
                org_id,
                t,
                status="pending",
                result=summary,
                source="meeting",
                owner="Alex (AI)",
                owner_type="agent",
                priority="high",
                next_step="Review extracted action item from meeting",
            )
        )
    return {"ok": True, "ai": ai_meta, "summary": summary, "tasks": saved, "dispatches": dispatches}


def _parse_iso_utc(raw: str) -> datetime | None:
    s = (raw or "").strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00").replace(" ", "T"))
        if dt.tzinfo is None:
            dt = dt.astimezone()
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def _messages_for_meeting(org_id: str, meeting: dict[str, Any]) -> list[dict[str, Any]]:
    """Return transcript messages belonging to a specific scheduled meeting by time window."""
    from datetime import timedelta

    all_msgs = list_meeting_messages(org_id, limit=300)
    if not all_msgs:
        return []
    start_dt = _parse_iso_utc(str(meeting.get("start_at") or ""))
    end_dt = _parse_iso_utc(str(meeting.get("end_at") or ""))
    if not start_dt:
        return all_msgs[-30:]

    win_start = start_dt - timedelta(minutes=15)
    win_end = (end_dt + timedelta(minutes=60)) if end_dt else (start_dt + timedelta(minutes=90))
    matched: list[dict[str, Any]] = []
    for m in all_msgs:
        mdt = _parse_iso_utc(str(m.get("created_at") or ""))
        if mdt and win_start <= mdt <= win_end:
            matched.append(m)
    return matched


def get_per_meeting_summary(org_id: str, meeting_id: int, *, refresh: bool = False) -> dict[str, Any]:
    """Return structured per-meeting brief: summary, agenda, participants (what each said), and conclusion."""
    from .org_intelligence import list_learned_lessons, record_learned_lesson

    meetings = store.list_scheduled_meetings(org_id, limit=100)
    meeting = next((m for m in meetings if int(m.get("id") or 0) == int(meeting_id)), None)
    if not meeting:
        return {"ok": False, "error": "Meeting not found."}

    cache_prefix = f"meeting_brief:{meeting_id}:"
    if not refresh:
        try:
            for row in list_learned_lessons(org_id, limit=100):
                if row.get("category") == "meeting_brief" and str(row.get("lesson") or "").startswith(cache_prefix):
                    cached = json.loads(str(row["lesson"])[len(cache_prefix):])
                    if isinstance(cached, dict) and cached.get("summary"):
                        return {"ok": True, "meeting_id": meeting_id, "title": meeting.get("title") or "", "cached": True, **cached}
        except Exception:
            pass

    msgs = _messages_for_meeting(org_id, meeting)
    if not msgs:
        return {
            "ok": True,
            "meeting_id": meeting_id,
            "title": meeting.get("title") or "Scheduled Meeting",
            "message_count": 0,
            "summary": "No live transcript was captured for this meeting yet.",
            "agenda": [meeting.get("title") or "General discussion"],
            "participants": [],
            "conclusion": "No conclusion recorded yet — join this meeting with Alex to capture live notes.",
        }

    # Build deterministic speaker map as ground truth & fallback
    by_speaker: dict[str, list[str]] = {}
    for m in msgs:
        sp = (m.get("speaker") or "Participant").strip()
        txt = (m.get("content") or "").strip()
        if txt:
            by_speaker.setdefault(sp, []).append(txt)

    transcript = "\n".join(f"{m.get('speaker', 'Speaker')}: {m.get('content', '')}" for m in msgs[-80:])
    sys_prompt = (
        "You are an enterprise meeting analyst. Analyze ONLY the transcript below and return STRICT JSON:\n"
        "{\n"
        '  "summary": "2-3 sentence executive summary of the meeting",\n'
        '  "agenda": ["topic 1", "topic 2"],\n'
        '  "participants": [{"name": "Speaker Name", "said": "1-2 sentences summarizing what this participant said, asked, or contributed"}],\n'
        '  "conclusion": "Clear final outcome, decisions made, and next steps"\n'
        "}\n"
        "Do not invent participants or facts not present in the transcript."
    )
    brief: dict[str, Any] = {}
    try:
        llm = generate_text(org_id, f"Meeting title: {meeting.get('title') or ''}\n\nTranscript:\n{transcript}", system=sys_prompt, json_mode=True)
        raw = llm.get("text") or ""
        match = re.search(r"\{.*\}", raw, re.S)
        data = json.loads(match.group(0) if match else raw)
        brief = {
            "summary": str(data.get("summary") or "").strip(),
            "agenda": [str(a).strip() for a in (data.get("agenda") or []) if str(a).strip()][:8],
            "participants": [
                {"name": str(p.get("name") or "").strip(), "said": str(p.get("said") or "").strip()}
                for p in (data.get("participants") or [])
                if isinstance(p, dict) and (p.get("name") or "").strip()
            ][:15],
            "conclusion": str(data.get("conclusion") or "").strip(),
            "message_count": len(msgs),
        }
    except Exception:
        brief = {}

    if not brief.get("summary"):
        brief = {
            "summary": f"Captured {len(msgs)} transcript entries across {len(by_speaker)} participant(s) for '{meeting.get('title') or 'Meeting'}'.",
            "agenda": [meeting.get("title") or "Team Discussion"],
            "participants": [
                {"name": sp, "said": " ".join(lines[:3])[:260]}
                for sp, lines in by_speaker.items()
            ],
            "conclusion": "Review participant notes and follow-up action items in Tasks.",
            "message_count": len(msgs),
        }

    try:
        record_learned_lesson(org_id, "meeting_brief", cache_prefix + json.dumps(brief), source=f"meeting:{meeting_id}")
    except Exception:
        pass

    return {"ok": True, "meeting_id": meeting_id, "title": meeting.get("title") or "", "cached": False, **brief}
