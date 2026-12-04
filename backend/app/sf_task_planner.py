"""Shared Salesforce Task Planner (Analyze -> Ask Approval -> Execute -> Log in /tasks) for Connectors, Chat, and Live Voice."""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from . import store
from .llm_router import generate_text
from .salesforce_service import get_salesforce_status, sf_list_apex_code, sf_list_flows

_SF_ID_RE = re.compile(r"\b(?:00|01|02|0D|0Q|30)[0-9A-Za-z]{13}(?:[0-9A-Za-z]{3})?\b")


def compute_plan_hash(payload: dict[str, Any]) -> str:
    """Compute canonical SHA-256 hash of the exact generated plan / tool payload."""
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def get_latest_pending_sf_task(org_id: str) -> int | None:
    for row in store.list_tasks(org_id, limit=50):
        if row.get("status") == "pending_approval":
            return int(row["id"])
    return None


def plan_salesforce_task(
    org_id: str,
    task_txt: str,
    *,
    actor: str = "",
    correlation_id: str = "",
) -> dict[str, Any]:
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

    approved_payload = {
        "task": clean_task,
        "recommended_method": plan.get("recommended_method", "Flow"),
        "existing_match": plan.get("existing_match", "None"),
        "target_agent": plan.get("target_agent", "sf_admin_agent"),
        "approach": plan.get("approach", ""),
        "understood": plan.get("understood", ""),
        "what_needed": plan.get("what_needed", ""),
        "what_to_develop": plan.get("what_to_develop", ""),
        "steps": plan.get("steps", []),
    }
    plan_hash = compute_plan_hash(approved_payload)
    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    expires_at = (datetime.now(timezone.utc) + timedelta(hours=24)).isoformat(timespec="seconds")
    plan_json = json.dumps(plan, sort_keys=True)
    approved_payload_json = json.dumps(approved_payload, sort_keys=True)
    corr_id = (correlation_id or "").strip() or f"corr_{uuid.uuid4().hex[:16]}"
    clean_actor = (actor or "system").strip()

    saved = store.create_task(
        org_id,
        f"SF Plan: {clean_task[:60]}",
        status="pending_approval",
        result=approved_payload_json,
        original_request=clean_task,
        plan_json=plan_json,
        plan_hash=plan_hash,
        expires_at=expires_at,
        execution_status="pending_approval",
        approved_payload_json=approved_payload_json,
        correlation_id=corr_id,
        actor=clean_actor,
        updated_at=now_iso,
    )
    from .guardrails import evaluate_guardrail
    from .approval_webhook_service import dispatch_approval_webhooks

    gr = evaluate_guardrail(org_id, "sf_plan", clean_task)
    proof_of_work = {
        "guardrail_status": gr.get("status", "passed"),
        "sf_connected": bool(sf_st.get("connected")),
        "existing_match": plan.get("existing_match") or "None",
        "recommended_method": plan.get("recommended_method") or "Flow",
        "plan_hash_short": plan_hash[:12],
        "expires_at": expires_at,
        "dry_run_checks": [
            f"Guardrail policy: {gr.get('status', 'passed')}",
            "Salesforce connection: " + ("connected" if sf_st.get("connected") else "not connected (dry-run)"),
            f"Existing Flow/Trigger check: {plan.get('existing_match') or 'None'}",
            f"Plan hash locked: {plan_hash[:12]}",
        ],
    }
    try:
        webhooks_sent = dispatch_approval_webhooks(
            org_id,
            int(saved["id"]),
            clean_task,
            plan,
            proof_of_work,
            plan_hash,
        )
    except Exception:
        webhooks_sent = 0
    return {
        "ok": True,
        "task_id": saved["id"],
        "sf_connected": bool(sf_st.get("connected")),
        "plan": plan,
        "plan_hash": plan_hash,
        "expires_at": expires_at,
        "execution_status": "pending_approval",
        "correlation_id": corr_id,
        "actor": clean_actor,
        "approved_payload": approved_payload,
        "guardrail": gr,
        "proof_of_work": proof_of_work,
        "approval_webhooks_sent": webhooks_sent,
    }


def execute_salesforce_task(
    org_id: str,
    task_id: int,
    approved: bool = True,
    method_override: str = "",
    approver: str = "",
    expected_plan_hash: str = "",
) -> dict[str, Any]:
    """Execute or cancel a previously analyzed Salesforce task after explicit user approval."""
    row: dict[str, Any] | None = None
    if task_id and task_id > 0:
        row = store.get_task(org_id, task_id)
    else:
        for candidate in store.list_tasks(org_id, limit=100):
            if candidate.get("status") == "pending_approval":
                row = candidate
                task_id = int(candidate["id"])
                break

    if not row or row.get("org_id") != org_id:
        raise KeyError("Pending Salesforce task not found for this org")
    if row.get("status") not in ("pending_approval", "failed", "in_progress"):
        raise KeyError("Pending Salesforce task not found for this org")

    expires_at = str(row.get("expires_at") or "").strip()
    if expires_at:
        try:
            exp_dt = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
            if exp_dt.tzinfo is None:
                exp_dt = exp_dt.replace(tzinfo=timezone.utc)
            if datetime.now(timezone.utc) > exp_dt:
                store.update_task(org_id, task_id, status="expired", execution_status="expired")
                raise PermissionError("Approval plan has expired; generate a new plan.")
        except ValueError:
            pass

    stored_hash = str(row.get("plan_hash") or "").strip()
    raw_approved_payload = str(row.get("approved_payload_json") or row.get("result") or "{}")
    try:
        saved_plan = json.loads(raw_approved_payload)
    except Exception:
        saved_plan = {}
    if not isinstance(saved_plan, dict):
        saved_plan = {}

    if stored_hash:
        actual_hash = compute_plan_hash(saved_plan)
        if actual_hash != stored_hash:
            raise ValueError("Plan hash mismatch: approved payload was altered.")
        if expected_plan_hash and expected_plan_hash.strip() != stored_hash:
            raise ValueError("Plan hash mismatch: caller hash does not match approved plan.")

    entry = {
        "org_id": org_id,
        "task": saved_plan.get("task") or row.get("title", ""),
        "plan": saved_plan,
    }
    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    clean_approver = (approver or "system").strip()
    corr_id = str(row.get("correlation_id") or "").strip() or f"corr_{uuid.uuid4().hex[:16]}"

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
        store.update_task(
            org_id,
            task_id,
            title=f"SF Cancelled: {entry['task'][:60]}",
            status="cancelled",
            result=cancel_payload,
            approved_by=clean_approver,
            approved_at=now_iso,
            execution_status="rejected",
            rollback_info="Cancelled before execution; no Salesforce changes applied.",
            correlation_id=corr_id,
            updated_at=now_iso,
        )
        return {
            "ok": True,
            "status": "cancelled",
            "execution_status": "rejected",
            "plan_hash": stored_hash,
            "approved_by": clean_approver,
            "approved_at": now_iso,
            "expires_at": expires_at,
            "correlation_id": corr_id,
            "tools_used": [],
            "reply": "Task cancelled. No changes were made to Salesforce.",
        }

    from .adk_runner import run_adk_chat

    store.update_task(
        org_id,
        task_id,
        status="in_progress",
        approved_by=clean_approver,
        approved_at=now_iso,
        execution_status="executing",
    )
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
    reply_text = str(res.get("reply") or "")
    sf_ids = sorted(set(_SF_ID_RE.findall(reply_text)))
    sf_ids_json = json.dumps(sf_ids)
    tool_resp_json = json.dumps(
        {"ok": res.get("ok"), "degraded": res.get("degraded"), "tools_used": res.get("tools_used", []), "reply": reply_text[:2000]}
    )
    err_info = "" if final_status == "completed" else reply_text[:500]
    rb_info = "" if final_status == "completed" else "Execution failed or degraded; review sf_ids before retrying."
    done_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    exec_payload = json.dumps(
        {
            "task": entry["task"],
            "approach": plan.get("approach", ""),
            "understood": plan.get("understood", ""),
            "what_needed": plan.get("what_needed", ""),
            "what_to_develop": plan.get("what_to_develop", ""),
            "steps": plan.get("steps", []),
            "tools_used": res.get("tools_used", []),
            "sf_ids": sf_ids,
            "created": reply_text,
        }
    )
    if not store.update_task(
        org_id,
        task_id,
        title=f"SF Executed: {entry['task'][:60]}",
        status=final_status,
        result=exec_payload,
        execution_status=final_status,
        sf_ids_json=sf_ids_json,
        error_info=err_info,
        rollback_info=rb_info,
        correlation_id=corr_id,
        updated_at=done_iso,
        tool_responses_json=tool_resp_json,
    ):
        store.create_task(
            org_id,
            f"SF Executed: {entry['task'][:60]}",
            status=final_status,
            result=exec_payload,
            original_request=entry["task"],
            plan_hash=stored_hash,
            approved_by=clean_approver,
            approved_at=now_iso,
            expires_at=expires_at,
            execution_status=final_status,
            approved_payload_json=raw_approved_payload,
            sf_ids_json=sf_ids_json,
            error_info=err_info,
            rollback_info=rb_info,
            correlation_id=corr_id,
            actor=str(row.get("actor") or clean_approver),
            updated_at=done_iso,
            tool_responses_json=tool_resp_json,
        )
    return {
        "ok": bool(res.get("ok", True)) and not res.get("degraded"),
        "status": final_status,
        "execution_status": final_status,
        "plan_hash": stored_hash,
        "approved_by": clean_approver,
        "approved_at": now_iso,
        "expires_at": expires_at,
        "correlation_id": corr_id,
        "sf_ids": sf_ids,
        "error_info": err_info,
        "rollback_info": rb_info,
        "tools_used": res.get("tools_used", []),
        "reply": reply_text,
    }
