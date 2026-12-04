"""Structured Plan -> Approve -> Execute -> Verify Workflow Engine with resumable state."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import hashlib
import json
import re
import threading
import time
from typing import Any
import uuid

import jsonschema

from . import email_agents, mcp_registry, salesforce_service, store
from .llm_router import generate_text


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


_PLAN_EXEC_LOCKS: dict[int, str] = {}
_PLAN_LOCK_GUARD = threading.Lock()
_PLAN_WORKER_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="avtara-wf")


def _ensure_plan_table() -> None:
    conn = store._conn()
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS workflow_plans (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                org_id TEXT NOT NULL,
                goal TEXT NOT NULL,
                steps_json TEXT NOT NULL,
                plan_hash TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending_approval',
                created_by TEXT NOT NULL DEFAULT '',
                approved_by TEXT NOT NULL DEFAULT '',
                approved_hash TEXT NOT NULL DEFAULT '',
                idempotency_key TEXT NOT NULL DEFAULT '',
                locked_by TEXT NOT NULL DEFAULT '',
                locked_at TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        for col, ddl in (
            ("idempotency_key", "TEXT NOT NULL DEFAULT ''"),
            ("locked_by", "TEXT NOT NULL DEFAULT ''"),
            ("locked_at", "TEXT NOT NULL DEFAULT ''"),
        ):
            try:
                conn.execute(f"ALTER TABLE workflow_plans ADD COLUMN {col} {ddl}")
            except Exception:
                pass
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS workflow_step_executions (
                idempotency_key TEXT PRIMARY KEY,
                org_id TEXT NOT NULL,
                plan_id INTEGER NOT NULL,
                step_id TEXT NOT NULL,
                status TEXT NOT NULL,
                result_json TEXT NOT NULL DEFAULT '{}',
                updated_at TEXT NOT NULL
            )
            """
        )
        conn.commit()
    finally:
        conn.close()


def _hash_steps(steps: list[dict[str, Any]]) -> str:
    # Hash only immutable plan definition fields (step_id, tool_name, arguments, depends_on)
    core = [
        {
            "step_id": s.get("step_id"),
            "tool_name": s.get("tool_name"),
            "arguments": s.get("arguments") or {},
            "depends_on": s.get("depends_on") or [],
        }
        for s in steps
    ]
    canonical = json.dumps(core, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def get_discoverable_tool_catalog(org_id: str) -> list[dict[str, Any]]:
    """Return consistent, discoverable tool contracts (schema, permissions, side_effects, verification_method)."""
    catalog: list[dict[str, Any]] = [
        {
            "tool_name": "sf_create_custom_field",
            "input_schema": {
                "type": "object",
                "required": ["object_api_name", "field_label", "field_api_name", "field_type"],
                "properties": {
                    "object_api_name": {"type": "string"},
                    "field_label": {"type": "string"},
                    "field_api_name": {"type": "string"},
                    "field_type": {"type": "string"},
                    "picklist_values": {"type": "string"},
                },
            },
            "output_schema": {"type": "object", "required": ["ok", "data"]},
            "permissions": ["owner", "admin"],
            "side_effects": "mutating",
            "verification_method": "check_ok_and_id",
        },
        {
            "tool_name": "sf_create_opportunity",
            "input_schema": {
                "type": "object",
                "required": ["name", "stage_name", "close_date"],
                "properties": {
                    "name": {"type": "string"},
                    "stage_name": {"type": "string"},
                    "close_date": {"type": "string"},
                    "amount": {"type": "number"},
                    "account_id": {"type": "string"},
                    "extra_fields_json": {"type": "string"},
                },
            },
            "output_schema": {"type": "object", "required": ["ok", "data"]},
            "permissions": ["owner", "admin"],
            "side_effects": "mutating",
            "verification_method": "check_ok_and_id",
        },
        {
            "tool_name": "sf_create_after_save_task_flow",
            "input_schema": {
                "type": "object",
                "required": ["flow_api_name", "label", "object_name"],
                "properties": {
                    "flow_api_name": {"type": "string"},
                    "label": {"type": "string"},
                    "object_name": {"type": "string"},
                    "criteria_conditions": {"type": "array"},
                    "task_subject": {"type": "string"},
                    "due_date_field": {"type": "string"},
                    "activate": {"type": "boolean"},
                },
            },
            "output_schema": {"type": "object", "required": ["ok"]},
            "permissions": ["owner", "admin"],
            "side_effects": "mutating",
            "verification_method": "check_ok",
        },
        {
            "tool_name": "sf_create_report",
            "input_schema": {
                "type": "object",
                "required": ["name", "report_type"],
                "properties": {
                    "name": {"type": "string"},
                    "report_type": {"type": "string"},
                    "columns": {"type": "array"},
                    "report_filters": {"type": "array"},
                },
            },
            "output_schema": {"type": "object", "required": ["ok", "id"]},
            "permissions": ["owner", "admin"],
            "side_effects": "mutating",
            "verification_method": "check_ok_and_id",
        },
        {
            "tool_name": "sf_create_multi_component_dashboard",
            "input_schema": {
                "type": "object",
                "required": ["name", "components"],
                "properties": {
                    "name": {"type": "string"},
                    "components": {"type": "array"},
                },
            },
            "output_schema": {"type": "object", "required": ["ok"]},
            "permissions": ["owner", "admin"],
            "side_effects": "mutating",
            "verification_method": "check_ok",
        },
        {
            "tool_name": "send_workflow_summary_email",
            "input_schema": {
                "type": "object",
                "required": ["to_email", "subject"],
                "properties": {
                    "to_email": {"type": "string"},
                    "subject": {"type": "string"},
                    "report_ids": {"type": "array"},
                    "dashboard_url": {"type": "string"},
                    "opportunity_ids": {"type": "array"},
                    "flow_name": {"type": "string"},
                    "flow_status": {"type": "string"},
                },
            },
            "output_schema": {"type": "object", "required": ["ok"]},
            "permissions": ["owner", "admin"],
            "side_effects": "mutating",
            "verification_method": "check_ok",
        },
        {
            "tool_name": "sf_deploy_lwc",
            "input_schema": {
                "type": "object",
                "required": ["component_name", "html_body", "js_body"],
                "properties": {
                    "component_name": {"type": "string"},
                    "html_body": {"type": "string"},
                    "js_body": {"type": "string"},
                    "meta_xml": {"type": "string"},
                    "targets": {"type": "array"},
                    "is_exposed": {"type": "boolean"},
                    "description": {"type": "string"},
                },
            },
            "output_schema": {"type": "object", "required": ["ok", "bundle_id"]},
            "permissions": ["owner", "admin"],
            "side_effects": "mutating",
            "verification_method": "check_ok_and_id",
        },
        {
            "tool_name": "sf_read_lwc",
            "input_schema": {
                "type": "object",
                "required": ["component_name"],
                "properties": {"component_name": {"type": "string"}},
            },
            "output_schema": {"type": "object", "required": ["ok", "resources"]},
            "permissions": ["owner", "admin", "member"],
            "side_effects": "read_only",
            "verification_method": "check_ok",
        },
        {
            "tool_name": "sf_delete_lwc",
            "input_schema": {
                "type": "object",
                "required": ["component_name"],
                "properties": {"component_name": {"type": "string"}},
            },
            "output_schema": {"type": "object", "required": ["ok"]},
            "permissions": ["owner", "admin"],
            "side_effects": "mutating",
            "verification_method": "check_ok",
        },
        {
            "tool_name": "sf_delete_record",
            "input_schema": {
                "type": "object",
                "required": ["object_name", "record_id"],
                "properties": {"object_name": {"type": "string"}, "record_id": {"type": "string"}},
            },
            "output_schema": {"type": "object", "required": ["ok"]},
            "permissions": ["owner", "admin"],
            "side_effects": "mutating",
            "verification_method": "check_ok",
        },
        {
            "tool_name": "sf_undelete_record",
            "input_schema": {
                "type": "object",
                "required": ["object_name", "record_id"],
                "properties": {"object_name": {"type": "string"}, "record_id": {"type": "string"}},
            },
            "output_schema": {"type": "object", "required": ["ok"]},
            "permissions": ["owner", "admin"],
            "side_effects": "mutating",
            "verification_method": "check_ok",
        },
        {
            "tool_name": "sf_bulk_records",
            "input_schema": {
                "type": "object",
                "required": ["object_name", "operation"],
                "properties": {
                    "object_name": {"type": "string"},
                    "operation": {"type": "string"},
                    "records": {"type": "array"},
                    "record_ids": {"type": "array"},
                    "all_or_none": {"type": "boolean"},
                },
            },
            "output_schema": {"type": "object", "required": ["ok", "ids"]},
            "permissions": ["owner", "admin"],
            "side_effects": "mutating",
            "verification_method": "check_ok",
        },
        {
            "tool_name": "sf_validate_soql_fields",
            "input_schema": {
                "type": "object",
                "required": ["object_name", "field_names"],
                "properties": {"object_name": {"type": "string"}, "field_names": {"type": "array"}},
            },
            "output_schema": {"type": "object", "required": ["ok", "valid_fields"]},
            "permissions": ["owner", "admin", "member"],
            "side_effects": "read_only",
            "verification_method": "check_ok",
        },
        {
            "tool_name": "sf_run_apex_tests",
            "input_schema": {
                "type": "object",
                "properties": {
                    "class_names": {"type": "array"},
                    "test_suite_names": {"type": "array"},
                },
            },
            "output_schema": {"type": "object", "required": ["ok", "num_tests_run"]},
            "permissions": ["owner", "admin", "member"],
            "side_effects": "read_only",
            "verification_method": "check_ok",
        },
        {
            "tool_name": "sf_get_apex_test_results",
            "input_schema": {
                "type": "object",
                "properties": {"async_job_id": {"type": "string"}},
            },
            "output_schema": {"type": "object", "required": ["ok", "test_results"]},
            "permissions": ["owner", "admin", "member"],
            "side_effects": "read_only",
            "verification_method": "check_ok",
        },
    ]

    reg = mcp_registry.list_registry_tools(org_id)
    for t in reg.get("tools") or []:
        if not t.get("enabled"):
            continue
        catalog.append(
            {
                "tool_name": t["qualified_name"],
                "input_schema": t.get("input_schema") or {"type": "object", "properties": {}},
                "output_schema": {"type": "object", "required": ["ok"]},
                "permissions": t.get("allowed_roles") or ["owner", "admin", "member"],
                "side_effects": "mutating" if t.get("approval_required") else "read_only",
                "verification_method": "check_ok",
            }
        )
    return catalog


def create_workflow_plan(
    org_id: str,
    goal: str,
    *,
    steps: list[dict[str, Any]] | None = None,
    created_by: str = "user",
    idempotency_key: str = "",
) -> dict[str, Any]:
    """Create and persist a structured Plan -> Approve -> Execute -> Verify workflow."""
    _ensure_plan_table()
    clean_idem = (idempotency_key or "").strip()
    if clean_idem:
        if store.use_supabase():
            existing = store._sb_get(
                "workflow_plans",
                {"org_id": f"eq.{org_id}", "idempotency_key": f"eq.{clean_idem}", "limit": "1"},
            )
            if existing:
                return get_workflow_plan(org_id, int(existing[0]["id"]))
        else:
            conn = store._conn()
            try:
                row = conn.execute(
                    "SELECT id FROM workflow_plans WHERE org_id=? AND idempotency_key=?",
                    (org_id, clean_idem),
                ).fetchone()
                if row:
                    return get_workflow_plan(org_id, int(row["id"]))
            finally:
                conn.close()
    catalog = {c["tool_name"]: c for c in get_discoverable_tool_catalog(org_id)}

    if steps is None:
        tool_list_txt = json.dumps(
            [{"tool_name": k, "input_schema": v["input_schema"], "side_effects": v["side_effects"]} for k, v in catalog.items()],
            indent=2,
        )
        prompt = f"""Create an ordered JSON execution plan for this goal using ONLY tools from the catalog.
Goal: {goal}

Tool Catalog:
{tool_list_txt}

Return ONLY a JSON array of objects, each with:
- "step_id": short unique id like "step_1"
- "tool_name": exact tool_name from catalog
- "arguments": dict matching input_schema
- "depends_on": list of prior step_ids
- "expected_result": short description of expected verified outcome"""
        llm = generate_text(org_id, prompt, system="Return strictly valid JSON array only.")
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", (llm.get("text") or "[]").strip())
        steps = json.loads(raw)

    normalized: list[dict[str, Any]] = []
    seen_step_ids: set[str] = set()
    for idx, s in enumerate(steps or []):
        step_id = str(s.get("step_id") or f"step_{idx + 1}").strip()
        if step_id in seen_step_ids:
            raise ValueError(f"Duplicate step_id '{step_id}' in workflow plan.")
        tname = str(s.get("tool_name") or "").strip()
        if tname not in catalog:
            raise ValueError(f"Tool '{tname}' is not in the discoverable tool catalog.")
        meta = catalog[tname]
        args = dict(s.get("arguments") or {})
        try:
            jsonschema.validate(instance=args, schema=meta["input_schema"])
        except jsonschema.ValidationError as exc:
            path = ".".join(str(p) for p in exc.absolute_path) or "<root>"
            raise ValueError(f"Step '{step_id}' ({tname}) argument validation failed at '{path}': {exc.message}") from exc

        deps = list(s.get("depends_on") or [])
        missing_deps = [d for d in deps if d not in seen_step_ids]
        if missing_deps:
            raise ValueError(
                f"Step '{step_id}' has invalid/forward/cyclic depends_on {missing_deps}; "
                "dependencies must reference earlier steps in the plan."
            )
        seen_step_ids.add(step_id)
        normalized.append(
            {
                "step_id": step_id,
                "tool_name": tname,
                "arguments": args,
                "depends_on": deps,
                "requires_approval": meta["side_effects"] == "mutating",
                "verification_method": meta["verification_method"],
                "expected_result": str(s.get("expected_result") or ""),
                "status": "pending",
                "result": {},
                "error": "",
            }
        )

    p_hash = _hash_steps(normalized)
    now = _now()
    needs_appr = any(s["requires_approval"] for s in normalized)
    status = "pending_approval" if needs_appr else "approved"
    if store.use_supabase():
        rows = store._sb_post(
            "workflow_plans",
            {
                "org_id": org_id,
                "goal": goal.strip(),
                "steps_json": normalized,
                "plan_hash": p_hash,
                "status": status,
                "created_by": created_by,
                "approved_by": "",
                "approved_hash": "",
                "idempotency_key": clean_idem,
                "created_at": now,
                "updated_at": now,
            },
        )
        return get_workflow_plan(org_id, int(rows[0]["id"]))
    conn = store._conn()
    try:
        cur = conn.execute(
            """INSERT INTO workflow_plans
               (org_id, goal, steps_json, plan_hash, status, created_by, approved_by, approved_hash, idempotency_key, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, '', '', ?, ?, ?)""",
            (org_id, goal.strip(), json.dumps(normalized), p_hash, status, created_by, clean_idem, now, now),
        )
        conn.commit()
        pid = int(cur.lastrowid)
    finally:
        conn.close()
    return get_workflow_plan(org_id, pid)


def list_workflow_plans(org_id: str, limit: int = 20) -> list[dict[str, Any]]:
    _ensure_plan_table()
    if store.use_supabase():
        rows = store._sb_get("workflow_plans", {"org_id": f"eq.{org_id}", "order": "id.desc", "limit": str(limit)})
        out = []
        for r in rows:
            d = dict(r)
            raw_steps = d.pop("steps_json", "[]")
            d["steps"] = raw_steps if isinstance(raw_steps, list) else json.loads(raw_steps or "[]")
            out.append(d)
        return out
    conn = store._conn()
    try:
        rows = conn.execute(
            "SELECT * FROM workflow_plans WHERE org_id=? ORDER BY id DESC LIMIT ?", (org_id, limit)
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["steps"] = json.loads(d.pop("steps_json") or "[]")
            out.append(d)
        return out
    finally:
        conn.close()


def get_workflow_plan(org_id: str, plan_id: int) -> dict[str, Any]:
    _ensure_plan_table()
    if store.use_supabase():
        rows = store._sb_get("workflow_plans", {"org_id": f"eq.{org_id}", "id": f"eq.{plan_id}", "limit": "1"})
        if not rows:
            raise ValueError(f"Workflow plan #{plan_id} not found.")
        d = dict(rows[0])
        raw_steps = d.pop("steps_json", "[]")
        d["steps"] = raw_steps if isinstance(raw_steps, list) else json.loads(raw_steps or "[]")
        return d
    conn = store._conn()
    try:
        r = conn.execute("SELECT * FROM workflow_plans WHERE org_id=? AND id=?", (org_id, plan_id)).fetchone()
        if not r:
            raise ValueError(f"Workflow plan #{plan_id} not found.")
        d = dict(r)
        d["steps"] = json.loads(d.pop("steps_json") or "[]")
        return d
    finally:
        conn.close()


def approve_workflow_plan(org_id: str, plan_id: int, *, actor: str, actor_role: str) -> dict[str, Any]:
    """Bind owner/admin approval to the exact immutable plan_hash."""
    if (actor_role or "").lower() not in ("owner", "admin"):
        raise PermissionError("Only an organization owner or admin can approve workflow plans.")
    plan = get_workflow_plan(org_id, plan_id)
    cur_hash = _hash_steps(plan["steps"])
    if cur_hash != plan["plan_hash"]:
        raise ValueError("Plan integrity mismatch: steps were modified after creation.")
    if store.use_supabase():
        store._sb_patch(
            "workflow_plans",
            {"org_id": f"eq.{org_id}", "id": f"eq.{plan_id}"},
            {"status": "approved", "approved_by": actor, "approved_hash": cur_hash, "updated_at": _now()},
        )
        return get_workflow_plan(org_id, plan_id)
    conn = store._conn()
    try:
        conn.execute(
            "UPDATE workflow_plans SET status='approved', approved_by=?, approved_hash=?, updated_at=? WHERE org_id=? AND id=?",
            (actor, cur_hash, _now(), org_id, plan_id),
        )
        conn.commit()
    finally:
        conn.close()
    return get_workflow_plan(org_id, plan_id)


def _verify_step_result(method: str, res: dict[str, Any]) -> tuple[bool, str]:
    if not isinstance(res, dict) or not res.get("ok"):
        return False, str((res or {}).get("error") or "Step returned ok=False")
    if method == "check_ok_and_id":
        data = res.get("data") if isinstance(res.get("data"), dict) else {}
        rec_id = res.get("id") or data.get("id") or res.get("dashboard_id")
        if not rec_id:
            return False, "Verification failed: expected Salesforce record ID in tool output."
    return True, ""


_REF_PATTERN = re.compile(r"\{\{\s*steps\.([A-Za-z0-9_-]+)\.([A-Za-z0-9_.-]+)\s*\}\}")


def _extract_path(obj: Any, path: str) -> Any:
    cur = obj
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            raise ValueError(f"Reference path '{path}' not found in step result.")
    return cur


def _resolve_step_references(val: Any, results_by_step: dict[str, dict[str, Any]]) -> Any:
    """Resolve {{steps.<step_id>.<field_path>}} placeholders from verified prior step outputs."""
    if isinstance(val, dict):
        return {k: _resolve_step_references(v, results_by_step) for k, v in val.items()}
    if isinstance(val, list):
        return [_resolve_step_references(v, results_by_step) for v in val]
    if not isinstance(val, str) or "{{" not in val:
        return val
    # Exact single-placeholder string preserves non-string types (e.g. numbers/lists)
    full_m = re.fullmatch(r"\s*\{\{\s*steps\.([A-Za-z0-9_-]+)\.([A-Za-z0-9_.-]+)\s*\}\}\s*", val)
    if full_m:
        sid, path = full_m.group(1), full_m.group(2)
        if sid not in results_by_step:
            raise ValueError(f"Referenced step '{sid}' has not produced a verified result yet.")
        resolved = _extract_path(results_by_step[sid], path)
        if resolved in (None, ""):
            raise ValueError(f"Referenced value 'steps.{sid}.{path}' is empty.")
        return resolved

    def _repl(m: re.Match[str]) -> str:
        sid, path = m.group(1), m.group(2)
        if sid not in results_by_step:
            raise ValueError(f"Referenced step '{sid}' has not produced a verified result yet.")
        resolved = _extract_path(results_by_step[sid], path)
        if resolved in (None, ""):
            raise ValueError(f"Referenced value 'steps.{sid}.{path}' is empty.")
        return str(resolved)

    return _REF_PATTERN.sub(_repl, val)


def cancel_workflow_plan(org_id: str, plan_id: int, *, actor: str, actor_role: str) -> dict[str, Any]:
    """Cancel a workflow plan so no further steps can execute."""
    if (actor_role or "").lower() not in ("owner", "admin"):
        raise PermissionError("Only an organization owner or admin can cancel workflow plans.")
    plan = get_workflow_plan(org_id, plan_id)
    if plan["status"] == "completed":
        raise ValueError(f"Workflow plan #{plan_id} is already completed.")
    now = _now()
    if store.use_supabase():
        store._sb_patch(
            "workflow_plans",
            {"org_id": f"eq.{org_id}", "id": f"eq.{plan_id}"},
            {"status": "cancelled", "updated_at": now},
        )
        return get_workflow_plan(org_id, plan_id)
    conn = store._conn()
    try:
        conn.execute(
            "UPDATE workflow_plans SET status='cancelled', locked_by='', locked_at='', updated_at=? WHERE org_id=? AND id=?",
            (now, org_id, plan_id),
        )
        conn.commit()
    finally:
        conn.close()
    return get_workflow_plan(org_id, plan_id)


def _acquire_plan_lock(org_id: str, plan_id: int, worker_id: str, ttl_seconds: int = 300) -> None:
    """Atomically claim a plan execution lock in the database (SQLite or Supabase)."""
    now_dt = datetime.now(timezone.utc)
    now_str = now_dt.isoformat(timespec="seconds")
    stale_before = (now_dt - timedelta(seconds=ttl_seconds)).isoformat(timespec="seconds")

    if store.use_supabase():
        try:
            claimed = store._sb_rpc(
                "claim_workflow_plan_lock",
                {
                    "p_org_id": org_id,
                    "p_plan_id": plan_id,
                    "p_worker_id": worker_id,
                    "p_now": now_str,
                    "p_stale_before": stale_before,
                },
            )
            if not claimed:
                raise RuntimeError(f"Workflow plan #{plan_id} is currently locked by another worker.")
            return
        except RuntimeError:
            raise
        except Exception:
            # Fallback to atomic conditional PostgREST PATCH if RPC is not yet applied
            patched = store._sb_patch(
                "workflow_plans",
                {
                    "org_id": f"eq.{org_id}",
                    "id": f"eq.{plan_id}",
                    "or": f"(locked_by.eq.,locked_at.lt.{stale_before})",
                },
                {"locked_by": worker_id, "locked_at": now_str},
            )
            if not patched:
                raise RuntimeError(f"Workflow plan #{plan_id} is currently locked by another worker.")
            return

    conn = store._conn()
    try:
        cur = conn.execute(
            """UPDATE workflow_plans
               SET locked_by = ?, locked_at = ?
               WHERE org_id = ? AND id = ? AND (locked_by = '' OR locked_at < ?)""",
            (worker_id, now_str, org_id, plan_id, stale_before),
        )
        conn.commit()
        if cur.rowcount != 1:
            raise RuntimeError(f"Workflow plan #{plan_id} is currently locked by another worker.")
    finally:
        conn.close()


def _release_plan_lock(org_id: str, plan_id: int, worker_id: str) -> None:
    if store.use_supabase():
        try:
            store._sb_patch(
                "workflow_plans",
                {"org_id": f"eq.{org_id}", "id": f"eq.{plan_id}", "locked_by": f"eq.{worker_id}"},
                {"locked_by": "", "locked_at": ""},
            )
        except Exception:
            pass
        return
    conn = store._conn()
    try:
        conn.execute(
            "UPDATE workflow_plans SET locked_by='', locked_at='' WHERE org_id=? AND id=? AND locked_by=?",
            (org_id, plan_id, worker_id),
        )
        conn.commit()
    finally:
        conn.close()


def _renew_plan_lock(org_id: str, plan_id: int, worker_id: str) -> None:
    """Renew lock heartbeat so long-running workflows do not lose their lock."""
    now_str = _now()
    if store.use_supabase():
        patched = store._sb_patch(
            "workflow_plans",
            {"org_id": f"eq.{org_id}", "id": f"eq.{plan_id}", "locked_by": f"eq.{worker_id}"},
            {"locked_at": now_str},
        )
        if not patched:
            raise RuntimeError(f"Lost worker lock for workflow plan #{plan_id}.")
        return
    conn = store._conn()
    try:
        cur = conn.execute(
            "UPDATE workflow_plans SET locked_at=? WHERE org_id=? AND id=? AND locked_by=?",
            (now_str, org_id, plan_id, worker_id),
        )
        conn.commit()
        if cur.rowcount != 1:
            raise RuntimeError(f"Lost worker lock for workflow plan #{plan_id}.")
    finally:
        conn.close()


def _is_plan_cancelled(org_id: str, plan_id: int) -> bool:
    """Fail-closed cancellation check: propagates DB errors instead of assuming not cancelled."""
    return get_workflow_plan(org_id, plan_id).get("status") == "cancelled"


def _get_step_execution(org_id: str, idem_key: str) -> dict[str, Any] | None:
    if store.use_supabase():
        rows = store._sb_get(
            "workflow_step_executions",
            {"org_id": f"eq.{org_id}", "idempotency_key": f"eq.{idem_key}", "limit": "1"},
        )
        if not rows:
            return None
        r = dict(rows[0])
        if isinstance(r.get("result_json"), str):
            r["result_json"] = json.loads(r["result_json"] or "{}")
        return r
    _ensure_plan_table()
    conn = store._conn()
    try:
        row = conn.execute(
            "SELECT * FROM workflow_step_executions WHERE org_id=? AND idempotency_key=?",
            (org_id, idem_key),
        ).fetchone()
        if not row:
            return None
        d = dict(row)
        d["result_json"] = json.loads(d.get("result_json") or "{}")
        return d
    finally:
        conn.close()


def _mark_step_execution(
    org_id: str,
    plan_id: int,
    step_id: str,
    idem_key: str,
    status: str,
    result: dict[str, Any],
) -> None:
    now_ts = _now()
    if store.use_supabase():
        store._sb_upsert(
            "workflow_step_executions",
            {
                "idempotency_key": idem_key,
                "org_id": org_id,
                "plan_id": plan_id,
                "step_id": step_id,
                "status": status,
                "result_json": result,
                "updated_at": now_ts,
            },
            on_conflict="idempotency_key",
        )
        return
    _ensure_plan_table()
    conn = store._conn()
    try:
        conn.execute(
            """INSERT INTO workflow_step_executions
               (idempotency_key, org_id, plan_id, step_id, status, result_json, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(idempotency_key) DO UPDATE SET
                   status=excluded.status,
                   result_json=excluded.result_json,
                   updated_at=excluded.updated_at""",
            (idem_key, org_id, plan_id, step_id, status, json.dumps(result), now_ts),
        )
        conn.commit()
    finally:
        conn.close()


def recover_and_run_queued_plans(org_id: str | None = None, *, stale_seconds: int = 300) -> int:
    """Recover persisted 'queued' and interrupted 'in_progress' plans and submit to workers."""
    _ensure_plan_table()
    stale_before = (datetime.now(timezone.utc) - timedelta(seconds=stale_seconds)).isoformat(timespec="seconds")
    rows: list[dict[str, Any]] = []
    if store.use_supabase():
        q_filters: dict[str, str] = {"status": "eq.queued"}
        ip_filters: dict[str, str] = {
            "status": "eq.in_progress",
            "or": f"(locked_by.eq.,locked_at.lt.{stale_before})",
        }
        if org_id:
            q_filters["org_id"] = f"eq.{org_id}"
            ip_filters["org_id"] = f"eq.{org_id}"
        rows.extend(store._sb_get("workflow_plans", q_filters))
        rows.extend(store._sb_get("workflow_plans", ip_filters))
    else:
        conn = store._conn()
        try:
            sql = """SELECT id, org_id, approved_by FROM workflow_plans
                     WHERE (status='queued' OR (status='in_progress' AND (locked_by='' OR locked_at < ?)))"""
            params: list[Any] = [stale_before]
            if org_id:
                sql += " AND org_id=?"
                params.append(org_id)
            rows = [dict(r) for r in conn.execute(sql, tuple(params)).fetchall()]
        finally:
            conn.close()
    seen: set[int] = set()
    submitted = 0
    for r in rows:
        pid = int(r["id"])
        if pid in seen:
            continue
        seen.add(pid)
        _PLAN_WORKER_POOL.submit(
            execute_and_verify_plan,
            str(r["org_id"]),
            pid,
            actor=str(r.get("approved_by") or "recovery-worker"),
            actor_role="admin",
        )
        submitted += 1
    return submitted


def enqueue_workflow_plan(
    org_id: str,
    plan_id: int,
    *,
    actor: str,
    actor_role: str,
    dry_run_email: bool = False,
    step_timeout_seconds: float = 120.0,
) -> dict[str, Any]:
    """Queue an approved workflow plan for asynchronous background execution."""
    if (actor_role or "").lower() not in ("owner", "admin"):
        raise PermissionError("Only an organization owner or admin can execute workflow plans.")
    plan = get_workflow_plan(org_id, plan_id)
    if plan["status"] == "cancelled":
        raise PermissionError(f"Workflow plan #{plan_id} has been cancelled.")
    cur_hash = _hash_steps(plan["steps"])
    if any(s.get("requires_approval") for s in plan["steps"]):
        if plan["status"] not in ("approved", "paused_on_error") or plan["approved_hash"] != cur_hash:
            raise PermissionError("Workflow plan is not approved for its exact current payload.")

    now = _now()
    if store.use_supabase():
        store._sb_patch(
            "workflow_plans",
            {"org_id": f"eq.{org_id}", "id": f"eq.{plan_id}"},
            {"status": "queued", "updated_at": now},
        )
    else:
        conn = store._conn()
        try:
            conn.execute(
                "UPDATE workflow_plans SET status='queued', updated_at=? WHERE org_id=? AND id=?",
                (now, org_id, plan_id),
            )
            conn.commit()
        finally:
            conn.close()

    future = _PLAN_WORKER_POOL.submit(
        execute_and_verify_plan,
        org_id,
        plan_id,
        actor=actor,
        actor_role=actor_role,
        dry_run_email=dry_run_email,
        step_timeout_seconds=step_timeout_seconds,
    )
    return {"ok": True, "queued": True, "plan_id": plan_id, "status": "queued", "future": future}


def execute_and_verify_plan(
    org_id: str,
    plan_id: int,
    *,
    actor: str,
    actor_role: str,
    dry_run_email: bool = False,
    step_timeout_seconds: float = 120.0,
    heartbeat_interval_seconds: float = 60.0,
) -> dict[str, Any]:
    """Execute approved plan steps in dependency order with worker locking, heartbeat renewal, checkpoints, timeouts, and resume."""
    if (actor_role or "").lower() not in ("owner", "admin"):
        raise PermissionError("Only an organization owner or admin can execute workflow plans.")
    plan = get_workflow_plan(org_id, plan_id)
    if plan["status"] == "cancelled":
        raise PermissionError(f"Workflow plan #{plan_id} has been cancelled.")
    steps: list[dict[str, Any]] = plan["steps"]
    cur_hash = _hash_steps(steps)
    if any(s.get("requires_approval") for s in steps):
        if plan["status"] not in ("approved", "paused_on_error", "queued", "in_progress") or plan["approved_hash"] != cur_hash:
            raise PermissionError("Workflow plan is not approved for its exact current payload.")

    worker_id = f"{actor}:{uuid.uuid4().hex[:8]}"
    _acquire_plan_lock(org_id, plan_id, worker_id)
    stop_hb = threading.Event()
    lock_lost = threading.Event()
    lock_lost_err: list[str] = []

    def _heartbeat_loop() -> None:
        interval = max(0.02, float(heartbeat_interval_seconds))
        while not stop_hb.wait(interval):
            try:
                _renew_plan_lock(org_id, plan_id, worker_id)
            except Exception as exc:
                lock_lost_err.append(str(exc))
                lock_lost.set()
                break

    def _assert_lock_held() -> None:
        if lock_lost.is_set():
            raise RuntimeError(lock_lost_err[0] if lock_lost_err else f"Lost worker lock for workflow plan #{plan_id}.")

    hb_thread = threading.Thread(target=_heartbeat_loop, name=f"avtara-hb-{plan_id}", daemon=True)
    hb_thread.start()
    try:
        def _save(status: str) -> None:
            now_ts = _now()
            if store.use_supabase():
                patched = store._sb_patch(
                    "workflow_plans",
                    {
                        "org_id": f"eq.{org_id}",
                        "id": f"eq.{plan_id}",
                        "status": "neq.cancelled",
                        "locked_by": f"eq.{worker_id}",
                    },
                    {"steps_json": steps, "status": status, "locked_at": now_ts, "updated_at": now_ts},
                )
                if not patched and not _is_plan_cancelled(org_id, plan_id):
                    raise RuntimeError(f"Lost worker lock while saving workflow plan #{plan_id}.")
                return
            conn = store._conn()
            try:
                cur = conn.execute(
                    """UPDATE workflow_plans
                       SET steps_json=?, status=?, locked_at=?, updated_at=?
                       WHERE org_id=? AND id=? AND status!='cancelled' AND locked_by=?""",
                    (json.dumps(steps), status, now_ts, now_ts, org_id, plan_id, worker_id),
                )
                conn.commit()
                if cur.rowcount != 1 and not _is_plan_cancelled(org_id, plan_id):
                    raise RuntimeError(f"Lost worker lock while saving workflow plan #{plan_id}.")
            finally:
                conn.close()

        verified_ids = {s["step_id"] for s in steps if s.get("status") == "verified"}
        results_by_step: dict[str, dict[str, Any]] = {
            s["step_id"]: (s.get("result") or {})
            for s in steps
            if s.get("status") == "verified" and isinstance(s.get("result"), dict)
        }
        for step in steps:
            _assert_lock_held()
            if _is_plan_cancelled(org_id, plan_id):
                return get_workflow_plan(org_id, plan_id)
            if step["status"] == "verified":
                continue
            _renew_plan_lock(org_id, plan_id, worker_id)
            missing_deps = [d for d in (step.get("depends_on") or []) if d not in verified_ids]
            if missing_deps:
                step["status"] = "failed"
                step["error"] = f"Blocked by unverified dependencies: {missing_deps}"
                _save("paused_on_error")
                return get_workflow_plan(org_id, plan_id)

            tname = step["tool_name"]
            step_idem_key = f"wf:{org_id}:{plan_id}:{step['step_id']}"
            is_mutating = bool(step.get("requires_approval"))
            reused_res: dict[str, Any] | None = None
            if is_mutating:
                prior = _get_step_execution(org_id, step_idem_key)
                if prior and prior.get("status") == "completed":
                    reused_res = dict(prior.get("result_json") or {})
                elif prior and prior.get("status") in ("started", "ambiguous"):
                    step["status"] = "failed"
                    step["error"] = (
                        f"Ambiguous or interrupted write for step '{step['step_id']}' "
                        f"(status={prior.get('status')}, idempotency_key={step_idem_key}); "
                        "manual verification required before retry to prevent duplicate external write."
                    )
                    _save("paused_on_error")
                    return get_workflow_plan(org_id, plan_id)

            t_limit = float(step.get("timeout_seconds") or step_timeout_seconds)
            started = time.monotonic()
            if reused_res is not None:
                res = reused_res
            else:
                if is_mutating:
                    _mark_step_execution(org_id, plan_id, step["step_id"], step_idem_key, "started", {})
                try:
                    args = _resolve_step_references(dict(step.get("arguments") or {}), results_by_step)
                    if tname == "send_workflow_summary_email":
                        res = email_agents.send_workflow_summary_email(org_id, dry_run=dry_run_email, **args)
                    elif tname.startswith("mcp:") or tname.startswith("openapi:"):
                        res = mcp_registry.execute_registry_tool(
                            org_id, tname, args, actor_role=actor_role, actor=actor, skip_approval=True
                        )
                    elif tname in salesforce_service.MUTATING_SF_TOOLS:
                        res = salesforce_service.execute_approved_sf_write(
                            org_id, tname, args, actor=actor, actor_role=actor_role
                        )
                    elif hasattr(salesforce_service, tname):
                        res = getattr(salesforce_service, tname)(org_id, **args)
                    else:
                        res = salesforce_service.execute_approved_sf_write(
                            org_id, tname, args, actor=actor, actor_role=actor_role
                        )
                except Exception as exc:
                    res = {"ok": False, "error": str(exc)}

            _assert_lock_held()
            elapsed = time.monotonic() - started
            step["duration_ms"] = round(elapsed * 1000.0, 1)
            if elapsed > t_limit:
                res = {"ok": False, "error": f"Step '{step['step_id']}' exceeded timeout ({elapsed:.2f}s > {t_limit:.2f}s)."}

            ok, err = _verify_step_result(step.get("verification_method") or "check_ok", res)
            step["result"] = res
            if is_mutating and reused_res is None:
                if ok:
                    exec_status = "completed"
                else:
                    sc = res.get("status") or res.get("status_code")
                    # Only treat deterministic pre-commit rejections as safely retryable ('failed'):
                    # - explicit blocked / pending_approval / no_side_effect=True
                    # - Salesforce 400/422 validation rejections (Salesforce rolls back DML on 400/422)
                    # Other 4xx (e.g. 408/409/429 or unknown external connectors) stay 'ambiguous'.
                    is_sf_validation_4xx = tname.startswith("sf_") and isinstance(sc, int) and sc in (400, 422)
                    is_pre_commit = bool(
                        res.get("blocked")
                        or res.get("pending_approval")
                        or res.get("no_side_effect") is True
                        or is_sf_validation_4xx
                    )
                    exec_status = "failed" if is_pre_commit else "ambiguous"
                _mark_step_execution(org_id, plan_id, step["step_id"], step_idem_key, exec_status, res)
            if _is_plan_cancelled(org_id, plan_id):
                # Persist step result without overwriting 'cancelled' status
                if not store.use_supabase():
                    conn = store._conn()
                    try:
                        conn.execute(
                            "UPDATE workflow_plans SET steps_json=?, updated_at=? WHERE org_id=? AND id=?",
                            (json.dumps(steps), _now(), org_id, plan_id),
                        )
                        conn.commit()
                    finally:
                        conn.close()
                return get_workflow_plan(org_id, plan_id)
            if ok:
                step["status"] = "verified"
                step["error"] = ""
                verified_ids.add(step["step_id"])
                results_by_step[step["step_id"]] = res
                _save("in_progress")
            else:
                step["status"] = "failed"
                step["error"] = err
                _save("paused_on_error")
                return get_workflow_plan(org_id, plan_id)

        if _is_plan_cancelled(org_id, plan_id):
            return get_workflow_plan(org_id, plan_id)
        _save("completed")
        return get_workflow_plan(org_id, plan_id)
    finally:
        stop_hb.set()
        hb_thread.join(timeout=1.0)
        _release_plan_lock(org_id, plan_id, worker_id)
