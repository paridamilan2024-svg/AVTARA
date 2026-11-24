"""Shared Salesforce Task Planner (Analyze -> Ask Approval -> Execute -> Log in /tasks) for Connectors, Chat, and Live Voice."""
from __future__ import annotations

import json
from typing import Any

from . import store
from .llm_router import generate_text
from .salesforce_service import get_salesforce_status, sf_list_apex_code, sf_list_flows

_PENDING_SF_TASKS: dict[int, dict[str, Any]] = {}
_LATEST_PENDING_BY_ORG: dict[str, int] = {}


def get_latest_pending_sf_task(org_id: str) -> int | None:
    tid = _LATEST_PENDING_BY_ORG.get(org_id)
    if tid and tid in _PENDING_SF_TASKS:
        return tid
    return None


def plan_salesforce_task(org_id: str, task_txt: str) -> dict[str, Any]:
    """Analyze a Salesforce task, explain Alex's approach & prerequisites, and save pending_approval in /tasks."""
    clean_task = (task_txt or "").strip()
    if not clean_task:
        raise ValueError("task is required")
    sf_st = get_salesforce_status(org_id)
    from .org_intelligence import get_org_profile_summary

    org_ctx = get_org_profile_summary(org_id)
    existing_flows: list[str] = []
    existing_triggers: list[str] = []
    if sf_st.get("connected"):
        fl = sf_list_flows(org_id)
        if fl.get("ok"):
            existing_flows = [
                f"{r.get('ApiName')} ({r.get('TriggerType')}, active={r.get('IsActive')})"
                for r in ((fl.get("data") or {}).get("records") or [])[:20]
            ]
        tr = sf_list_apex_code(org_id, kind="ApexTrigger")
        if tr.get("ok"):
            existing_triggers = [
                f"{r.get('Name')} ({r.get('Status')})"
                for r in ((tr.get("data") or {}).get("records") or [])[:15]
            ]

    prompt = (
        f"User Salesforce task: {clean_task}\n"
        f"Salesforce connected: {sf_st.get('connected')} ({sf_st.get('instance_url') or 'not connected'})\n"
        f"Learned Company System Profile:\n{org_ctx}\n"
        f"Existing Flows in org: {', '.join(existing_flows) or 'none'}\n"
        f"Existing Apex Triggers in org: {', '.join(existing_triggers) or 'none'}\n\n"
        "Analyze this task BEFORE executing anything using Salesforce best practices:\n"
        "- Prefer Salesforce Flow whenever Flow can handle it (field updates, emails, scheduled paths, simple record creates). Recommend Apex ONLY if Flow cannot do it cleanly (complex multi-object logic, callouts, heavy bulk rules).\n"
        "- Always check Existing Flows/Triggers above: if a small field update can extend an existing Flow on the same object instead of creating a brand-new Flow, point it out in existing_match.\n"
        "Return ONLY valid JSON with:\n"
        '{"understood": "clear 1-2 sentence summary of what the user wants", '
        '"recommended_method": "Flow" or "Apex", '
        '"existing_match": "matching existing Flow ApiName or Trigger Name that could be updated/reused, or \'None\'", '
        '"target_agent": "one of sf_admin_agent | sf_developer_agent | sf_analytics_agent | sf_crm_agent", '
        '"approach": "Explain Flow vs Apex recommendation (why Flow is better here, or why Apex is needed) and whether to update existing or create new", '
        '"what_needed": "required fields/objects/prerequisites (e.g. AnnualRevenue, Industry, State, Rating, custom fields if missing)", '
        '"what_to_develop": "exact Flow/Apex/Report/Dashboard/Record objects, fields, and logic to create or update", '
        '"steps": ["step 1...", "step 2...", "step 3..."], '
        '"risk_note": "brief impact/best-practice note"}'
    )
    try:
        llm = generate_text(
            org_id,
            prompt,
            system="You are Alex, a senior Salesforce architect. Analyze the request accurately in strict JSON only.",
            json_mode=True,
        )
        raw = (llm.get("text") or "").strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip()
        plan = json.loads(raw)
        if not isinstance(plan, dict):
            raise ValueError("Non-dict plan")
    except Exception:
        plan = {
            "understood": f"Execute Salesforce task: {clean_task}",
            "recommended_method": "Flow",
            "existing_match": existing_flows[0] if existing_flows else "None",
            "target_agent": "sf_admin_agent",
            "approach": "Recommended: Declarative Salesforce Flow (best practice for standard/field updates; use Apex only if complex code logic is required).",
            "what_needed": "Active Salesforce connection and target object/field API names verified via describe",
            "what_to_develop": clean_task,
            "steps": [
                "Inspect target object fields and existing Flows/Triggers to reuse where possible",
                "Build and deploy the requested Salesforce automation or query",
                "Verify activation and log what was created",
            ],
            "risk_note": "Requires an active Salesforce connection; checks existing items before creating duplicates.",
        }

    saved = store.create_task(
        org_id,
        f"SF Plan: {clean_task[:60]}",
        status="pending_approval",
        result=json.dumps(
            {
                "task": clean_task,
                "approach": plan.get("approach", ""),
                "understood": plan.get("understood", ""),
                "what_needed": plan.get("what_needed", ""),
                "what_to_develop": plan.get("what_to_develop", ""),
                "steps": plan.get("steps", []),
            }
        ),
    )
    _PENDING_SF_TASKS[saved["id"]] = {"org_id": org_id, "task": clean_task, "plan": plan}
    _LATEST_PENDING_BY_ORG[org_id] = saved["id"]
    from .guardrails import evaluate_guardrail

    gr = evaluate_guardrail(org_id, "sf_plan", clean_task)
    return {
        "ok": True,
        "task_id": saved["id"],
        "sf_connected": bool(sf_st.get("connected")),
        "plan": plan,
        "guardrail": gr,
    }


def execute_salesforce_task(
    org_id: str,
    task_id: int,
    approved: bool = True,
    method_override: str = "",
) -> dict[str, Any]:
    """Execute or cancel a previously analyzed Salesforce task after explicit user approval."""
    if not task_id or task_id <= 0:
        task_id = get_latest_pending_sf_task(org_id) or 0
    entry = _PENDING_SF_TASKS.get(task_id) if task_id > 0 else None
    if not entry:
        # Fallback to SQLite task record so approvals & retries still work after a server restart or failure
        allowed_statuses = {"pending_approval", "failed", "in_progress"} if task_id > 0 else {"pending_approval"}
        for row in store.list_tasks(org_id, limit=100):
            if row.get("status") in allowed_statuses and (task_id <= 0 or row.get("id") == task_id):
                task_id = int(row["id"])
                try:
                    saved_plan = json.loads(row.get("result") or "{}")
                except Exception:
                    saved_plan = {}
                entry = {
                    "org_id": org_id,
                    "task": saved_plan.get("task") or row.get("title", ""),
                    "plan": saved_plan,
                }
                break
    if not entry or entry.get("org_id") != org_id:
        raise KeyError("Pending Salesforce task not found for this org")

    _PENDING_SF_TASKS.pop(task_id, None)
    if _LATEST_PENDING_BY_ORG.get(org_id) == task_id:
        _LATEST_PENDING_BY_ORG.pop(org_id, None)

    plan = entry["plan"]
    if not approved:
        try:
            from .org_intelligence import record_learned_lesson

            record_learned_lesson(
                org_id,
                "preference",
                f"User cancelled '{entry['task'][:60]}' (proposed: {plan.get('recommended_method', 'Flow')} / {plan.get('approach', '')[:60]})",
            )
        except Exception:
            pass
        cancel_payload = json.dumps({"task": entry["task"], "approach": plan.get("approach", ""), "created": "Cancelled by user."})
        if not store.update_task(org_id, task_id, title=f"SF Cancelled: {entry['task'][:60]}", status="cancelled", result=cancel_payload):
            store.create_task(org_id, f"SF Cancelled: {entry['task'][:60]}", status="cancelled", result=cancel_payload)
        return {"ok": True, "status": "cancelled", "tools_used": [], "reply": "Task cancelled. No changes were made to Salesforce."}

    from .adk_runner import run_adk_chat

    store.update_task(org_id, task_id, status="in_progress")
    chosen_method = method_override.strip() or plan.get("recommended_method") or "Flow"
    target_agent = "sf_developer_agent" if chosen_method.lower() == "apex" else (plan.get("target_agent") or "sf_admin_agent")
    exec_prompt = (
        f"The user has REVIEWED and APPROVED this Salesforce task plan. Execute it now:\n"
        f"- Original request: {entry['task']}\n"
        f"- Chosen implementation: {chosen_method}\n"
        f"- Target agent: {target_agent}\n"
        f"- Existing match to consider reusing/updating: {plan.get('existing_match') or 'None'}\n"
        f"- Approach: {plan.get('approach')}\n"
        f"- Approved scope: {plan.get('what_to_develop')}\n"
        f"- Steps: {'; '.join(plan.get('steps') or [])}\n"
        "Proceed immediately with the required tools and report the exact IDs/names created or updated."
    )
    try:
        res = run_adk_chat(org_id, exec_prompt, session_id=f"sf_task_{org_id}_{task_id}")
    except Exception as exc:
        res = {"ok": False, "degraded": True, "tools_used": [], "reply": f"Execution error: {exc}"}
    try:
        from .org_intelligence import analyze_company_context, record_learned_lesson

        if method_override.strip():
            record_learned_lesson(org_id, "preference", f"For '{entry['task'][:60]}', user preferred {chosen_method}.")
        if res.get("ok") and not res.get("degraded"):
            tools_s = ", ".join(res.get("tools_used") or []) or "none"
            record_learned_lesson(org_id, "pattern", f"Solved '{entry['task'][:60]}' via {chosen_method} (tools: {tools_s}).")
        else:
            record_learned_lesson(org_id, "error_fix", f"Issue on '{entry['task'][:60]}': {(res.get('reply') or '')[:100]}")
        analyze_company_context(org_id)
    except Exception:
        pass
    final_status = "completed" if (res.get("ok") and not res.get("degraded")) else "failed"
    exec_payload = json.dumps(
        {
            "task": entry["task"],
            "approach": plan.get("approach", ""),
            "understood": plan.get("understood", ""),
            "what_needed": plan.get("what_needed", ""),
            "what_to_develop": plan.get("what_to_develop", ""),
            "steps": plan.get("steps", []),
            "tools_used": res.get("tools_used", []),
            "created": res.get("reply", ""),
        }
    )
    if not store.update_task(org_id, task_id, title=f"SF Executed: {entry['task'][:60]}", status=final_status, result=exec_payload):
        store.create_task(org_id, f"SF Executed: {entry['task'][:60]}", status=final_status, result=exec_payload)
    return {
        "ok": bool(res.get("ok", True)) and not res.get("degraded"),
        "status": final_status,
        "tools_used": res.get("tools_used", []),
        "reply": res.get("reply", ""),
    }
