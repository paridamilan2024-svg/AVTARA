"""Multi-tenant Meetings & BYO-AI Task Extraction."""
from __future__ import annotations

import json
import re
from typing import Any

from .llm_router import generate_text
from .store import create_task, list_connectors, list_meeting_messages

_ORG_DISPATCHES: dict[str, dict[str, Any]] = {}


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

    _ORG_DISPATCHES[org_id] = {"summary": summary, "agents": routed}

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
    return _ORG_DISPATCHES.get(org_id, {"summary": "", "agents": {"salesforce_ai": [], "sap_ai": [], "meeting_ai": []}})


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
        saved.append(create_task(org_id, t, status="pending", result=summary))
    return {"ok": True, "ai": ai_meta, "summary": summary, "tasks": saved, "dispatches": dispatches}
