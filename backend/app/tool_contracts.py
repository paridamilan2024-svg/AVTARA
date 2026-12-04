"""Strict tool contracts: Pydantic I/O schemas, idempotency keys, deterministic policy & audit gateway."""
from __future__ import annotations

from datetime import datetime
import hashlib
import json
import re
from typing import Any, Literal
import urllib.parse

from pydantic import BaseModel, Field, ValidationError, field_validator

from . import calendar_service
from .salesforce_service import sf_rest_api
from .sf_task_planner import execute_salesforce_task, get_latest_pending_sf_task, plan_salesforce_task
from .store import (
    finalize_tool_execution,
    get_org_policy,
    list_scheduled_meetings,
    record_tool_execution,
    reserve_tool_execution,
    search_meeting_messages,
)

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_SAFE_FILTER_RE = re.compile(r"^[A-Za-z0-9 _.-]{1,40}$")

# Deterministic RBAC policy per tool (enforced outside Gemini)
MUTATING_TOOLS = {
    "schedule_meeting",
    "invite_guest",
    "add_guest_to_meeting",
    "cancel_meeting",
    "execute_approved_salesforce_task",
}
ALLOWED_TOOLS = {
    "get_current_datetime",
    "schedule_meeting",
    "invite_guest",
    "add_guest_to_meeting",
    "cancel_meeting",
    "list_upcoming_meetings",
    "search_past_meetings",
    "get_meeting_guests",
    "query_salesforce",
    "plan_salesforce_task",
    "execute_approved_salesforce_task",
}


class ScheduleMeetingIn(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    start_at: str = Field(min_length=10, max_length=40)
    meet_url: str = Field(default="", max_length=300)
    idempotency_key: str = Field(default="", max_length=120)

    @field_validator("start_at")
    @classmethod
    def _valid_iso_dt(cls, v: str) -> str:
        datetime.fromisoformat(v.strip())
        return v.strip()


def normalize_spoken_email(raw: str) -> str:
    """Normalize Indian/English voice-ASR email phrasing like 'at the rate' or 'at the red' into valid emails."""
    s = (raw or "").strip().lower()
    if not s:
        return ""
    s = re.sub(r"\s*(?:at\s+the\s+rate\s+of|at\s+the\s+rate|at\s+the\s+red|at\s+rate|at\s+red)\s*", "@", s)
    s = re.sub(r"\s+at\s+(?=[a-z0-9-]+\.(?:com|in|org|net|co|io|ai|edu))", "@", s)
    s = re.sub(r"\s+dot\s+", ".", s)
    s = re.sub(r"\s*@\s*", "@", s)
    s = re.sub(r"\s*\.\s*", ".", s)
    s = s.replace(" ", "")
    if s.endswith(("@gmai.com", "@gmail.cpm", "@gmail.con")):
        s = s.rsplit("@", 1)[0] + "@gmail.com"
    return s


class InviteGuestIn(ScheduleMeetingIn):
    email: str = Field(min_length=5, max_length=160)

    @field_validator("email")
    @classmethod
    def _valid_email(cls, v: str) -> str:
        clean = normalize_spoken_email(v)
        if not _EMAIL_RE.match(clean):
            raise ValueError("Invalid guest email address")
        return clean


class AddGuestIn(BaseModel):
    email: str = Field(min_length=5, max_length=160)
    title_query: str = Field(default="", max_length=120)
    idempotency_key: str = Field(default="", max_length=120)

    @field_validator("email")
    @classmethod
    def _valid_email(cls, v: str) -> str:
        clean = normalize_spoken_email(v)
        if not _EMAIL_RE.match(clean):
            raise ValueError("Invalid guest email address")
        return clean


class CancelMeetingIn(BaseModel):
    title_query: str = Field(default="", max_length=120)
    date_query: str = Field(default="", max_length=30)
    idempotency_key: str = Field(default="", max_length=120)


class SearchPastMeetingsIn(BaseModel):
    query: str = Field(default="", max_length=120)
    date: str = Field(default="", max_length=20)
    limit: int = Field(default=20, ge=1, le=30)


class QuerySalesforceIn(BaseModel):
    """Strict parameterized Salesforce read contract — NO raw model-generated SOQL allowed."""

    object_name: Literal["Lead", "Opportunity", "Account", "Contact", "Case", "Task"]
    query_type: Literal["count", "list_recent"] = "count"
    date_filter: Literal["ALL", "TODAY", "THIS_WEEK", "THIS_MONTH"] = "ALL"
    status_filter: str = Field(default="", max_length=40)
    has_phone: bool = False
    name_contains: str = Field(default="", max_length=60)
    limit: int = Field(default=10, ge=1, le=25)

    @field_validator("status_filter", "name_contains")
    @classmethod
    def _safe_status(cls, v: str) -> str:
        clean = v.strip()
        if clean and not _SAFE_FILTER_RE.match(clean):
            raise ValueError("filter contains disallowed characters")
        return clean


class PlanSfTaskIn(BaseModel):
    task: str = Field(min_length=3, max_length=500)


class ExecuteSfTaskIn(BaseModel):
    task_id: int = Field(ge=1)
    approved: bool
    idempotency_key: str = Field(default="", max_length=120)


def build_safe_soql(inp: QuerySalesforceIn) -> str:
    """Deterministically compile an allow-listed SOQL query from validated parameters."""
    fields_by_obj = {
        "Lead": "Id, Name, Company, Email, Phone, MobilePhone, Status, CreatedDate",
        "Opportunity": "Id, Name, StageName, Amount, CloseDate",
        "Account": "Id, Name, Phone, Industry, Type",
        "Contact": "Id, Name, Email, Phone, MobilePhone, Title",
        "Case": "Id, CaseNumber, Subject, Status, Priority",
        "Task": "Id, Subject, Status, Priority, ActivityDate",
    }
    status_field_by_obj = {
        "Lead": "Status",
        "Opportunity": "StageName",
        "Case": "Status",
        "Task": "Status",
    }
    clauses: list[str] = []
    if inp.date_filter != "ALL":
        clauses.append(f"CreatedDate = {inp.date_filter}")
    if inp.status_filter and inp.object_name in status_field_by_obj:
        sf_field = status_field_by_obj[inp.object_name]
        clauses.append(f"{sf_field} = '{inp.status_filter}'")
    if inp.has_phone:
        if inp.object_name in ("Contact", "Lead"):
            clauses.append("(Phone != null OR MobilePhone != null)")
        elif inp.object_name == "Account":
            clauses.append("Phone != null")
    if inp.name_contains and inp.object_name in ("Contact", "Lead", "Account", "Opportunity"):
        clauses.append(f"Name LIKE '%{inp.name_contains}%'")
    where_sql = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    if inp.query_type == "count":
        return f"SELECT COUNT() FROM {inp.object_name}{where_sql}"
    fields = fields_by_obj[inp.object_name]
    return f"SELECT {fields} FROM {inp.object_name}{where_sql} ORDER BY CreatedDate DESC LIMIT {inp.limit}"


def _auto_idempotency_key(org_id: str, name: str, args: dict[str, Any]) -> str:
    raw_key = str(args.get("idempotency_key") or "").strip()
    if raw_key:
        return raw_key
    if name not in MUTATING_TOOLS:
        return ""
    canonical = json.dumps({"org_id": org_id, "tool": name, "args": args}, sort_keys=True, default=str)
    return "auto_" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:24]


def _cached_response(row: dict[str, Any], idem_key: str) -> dict[str, Any]:
    try:
        cached = json.loads(row.get("response_json") or "{}")
    except Exception:
        cached = {"ok": True}
    if not isinstance(cached, dict):
        cached = {"ok": True, "result": cached}
    cached["deduplicated"] = True
    cached["idempotency_key"] = idem_key
    return cached


def run_idempotent_operation(
    org_id: str,
    actor: str,
    op_name: str,
    idempotency_key: str,
    payload: dict[str, Any],
    fn: Any,
    stale_after_seconds: int = 120,
) -> dict[str, Any]:
    """Atomically reserve an idempotency key (PENDING -> COMPLETED/FAILED) around any mutating operation."""
    idem_key = (idempotency_key or "").strip()
    if not idem_key:
        canonical = json.dumps({"org_id": org_id, "op": op_name, "payload": payload}, sort_keys=True, default=str)
        idem_key = "auto_" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:24]

    state, row = reserve_tool_execution(
        org_id,
        actor,
        op_name,
        idem_key,
        payload,
        stale_after_seconds=stale_after_seconds,
        reclaim_stale=False,
    )
    if state == "MISMATCH":
        return {
            "ok": False,
            "idempotency_key": idem_key,
            "error": "Idempotency-Key reused with different request parameters.",
        }
    if state == "COMPLETED":
        return _cached_response(row, idem_key)
    if state == "FAILED_LOCKED":
        return {
            "ok": False,
            "idempotency_key": idem_key,
            "error": "Prior execution for this idempotency_key failed; verify external state and retry with a new idempotency_key.",
        }
    if state == "IN_PROGRESS":
        return {
            "ok": False,
            "in_progress": True,
            "deduplicated": True,
            "idempotency_key": idem_key,
            "error": "Operation already in progress for this idempotency_key.",
        }
    try:
        out = fn()
        res_dict = out if isinstance(out, dict) else {"ok": True, "result": out}
        final_status = "COMPLETED" if res_dict.get("ok", True) is not False else "FAILED"
        finalize_tool_execution(org_id, int(row["id"]), final_status, res_dict)
        res_dict["idempotency_key"] = idem_key
        return res_dict
    except Exception as exc:
        finalize_tool_execution(org_id, int(row["id"]), "FAILED", {"ok": False, "error": str(exc)}, error=str(exc))
        raise


def execute_controlled_tool(
    org_id: str,
    name: str,
    args: dict[str, Any],
    *,
    actor: str = "system",
    role: str = "owner",
    stale_after_seconds: int = 120,
    reclaim_stale: bool = False,
) -> dict[str, Any]:
    """Validate strict schema, enforce RBAC + policy, atomically reserve idempotency, execute, and audit."""
    clean_args = dict(args or {})
    idem_key = _auto_idempotency_key(org_id, name, clean_args)

    # 1. Tool allow-list & per-org admin policy check
    if name not in ALLOWED_TOOLS:
        out = {"ok": False, "error": f"Tool '{name}' is not allowed by policy."}
        record_tool_execution(org_id, actor, name, "BLOCKED", clean_args, out, idempotency_key="", error=out["error"])
        return out
    org_pol = get_org_policy(org_id)
    if name in (org_pol.get("blocked_tools") or []):
        out = {"ok": False, "error": f"Tool '{name}' is disabled by organization admin policy."}
        record_tool_execution(org_id, actor, name, "BLOCKED", clean_args, out, idempotency_key="", error=out["error"])
        return out

    # 2. Deterministic RBAC check outside Gemini
    if name in MUTATING_TOOLS and (role or "").lower() not in ("owner", "admin", "member", "bot"):
        out = {"ok": False, "error": f"Permission denied: role '{role}' cannot execute mutating tool '{name}'."}
        record_tool_execution(org_id, actor, name, "BLOCKED", clean_args, out, idempotency_key="", error=out["error"])
        return out

    # 3. Validate strict Pydantic input schema before reserving idempotency key
    try:
        validated: Any = None
        if name == "schedule_meeting":
            validated = ScheduleMeetingIn(**clean_args)
        elif name == "invite_guest":
            validated = InviteGuestIn(**clean_args)
        elif name == "add_guest_to_meeting":
            validated = AddGuestIn(**clean_args)
        elif name == "cancel_meeting":
            validated = CancelMeetingIn(**clean_args)
        elif name == "search_past_meetings":
            validated = SearchPastMeetingsIn(**clean_args)
        elif name == "query_salesforce":
            if "soql" in clean_args:
                raise ValueError("Raw SOQL is blocked by security policy. Use object_name, query_type, and date_filter.")
            validated = QuerySalesforceIn(**clean_args)
        elif name == "plan_salesforce_task":
            validated = PlanSfTaskIn(**clean_args)
        elif name == "execute_approved_salesforce_task":
            validated = ExecuteSfTaskIn(**clean_args)
    except (ValidationError, ValueError) as exc:
        out = {"ok": False, "error": f"Contract validation failed: {exc}"}
        record_tool_execution(org_id, actor, name, "BLOCKED", clean_args, out, idempotency_key="", error=str(exc))
        return out

    # 4. Atomic idempotency reservation BEFORE executing any external side-effect
    reserved_row: dict[str, Any] | None = None
    if idem_key:
        state, row = reserve_tool_execution(
            org_id,
            actor,
            name,
            idem_key,
            clean_args,
            stale_after_seconds=stale_after_seconds,
            reclaim_stale=reclaim_stale,
        )
        if state == "MISMATCH":
            return {
                "ok": False,
                "idempotency_key": idem_key,
                "error": "Idempotency-Key reused with different request parameters.",
            }
        if state == "COMPLETED":
            return _cached_response(row, idem_key)
        if state == "FAILED_LOCKED":
            return {
                "ok": False,
                "idempotency_key": idem_key,
                "error": "Prior execution for this idempotency_key failed; verify external state and retry with a new idempotency_key.",
            }
        if state == "IN_PROGRESS":
            return {
                "ok": False,
                "in_progress": True,
                "deduplicated": True,
                "idempotency_key": idem_key,
                "error": "Operation already in progress for this idempotency_key.",
            }
        reserved_row = row

    # 5. Execute tool and finalize PENDING -> COMPLETED / FAILED
    try:
        if name == "get_current_datetime":
            out = {"ok": True, "now": datetime.now().astimezone().isoformat(timespec="seconds")}

        elif name == "schedule_meeting":
            out = calendar_service.schedule_meeting(org_id, validated.title, validated.meet_url, validated.start_at)

        elif name == "invite_guest":
            out = calendar_service.invite_guest(org_id, validated.email, validated.title, validated.meet_url, validated.start_at)

        elif name == "add_guest_to_meeting":
            out = calendar_service.add_guest_to_meeting(org_id, validated.email, validated.title_query)

        elif name == "cancel_meeting":
            out = calendar_service.cancel_meeting(org_id, validated.title_query, validated.date_query)

        elif name == "list_upcoming_meetings":
            out = {"ok": True, "meetings": list_scheduled_meetings(org_id, limit=20, upcoming_only=True)}

        elif name == "search_past_meetings":
            rows = search_meeting_messages(org_id, query=validated.query, date_prefix=validated.date, limit=validated.limit)
            out = {"ok": True, "count": len(rows), "messages": rows}

        elif name == "get_meeting_guests":
            tq = str(clean_args.get("title_query") or "")[:120]
            out = calendar_service.get_meeting_guests(org_id, tq)

        elif name == "query_salesforce":
            safe_soql = build_safe_soql(validated)
            res = sf_rest_api(org_id, "GET", f"/services/data/v61.0/query/?q={urllib.parse.quote(safe_soql)}")
            out = {"compiled_soql": safe_soql, **(res if isinstance(res, dict) else {"result": res})}

        elif name == "plan_salesforce_task":
            out = plan_salesforce_task(org_id, validated.task)

        elif name == "execute_approved_salesforce_task":
            tid = validated.task_id or get_latest_pending_sf_task(org_id) or 0
            out = execute_salesforce_task(org_id, int(tid), approved=validated.approved)

        else:
            out = {"ok": False, "error": f"Unhandled tool: {name}"}

    except Exception as exc:
        out = {"ok": False, "error": str(exc)}
        if reserved_row:
            finalize_tool_execution(org_id, int(reserved_row["id"]), "FAILED", out, error=str(exc))
        else:
            record_tool_execution(org_id, actor, name, "FAILED", clean_args, out, idempotency_key="", error=str(exc))
        return out

    status = "COMPLETED" if out.get("ok", True) is not False else "FAILED"
    if reserved_row:
        finalize_tool_execution(org_id, int(reserved_row["id"]), status, out)
    else:
        record_tool_execution(org_id, actor, name, status, clean_args, out, idempotency_key="")
    if idem_key and isinstance(out, dict):
        out["idempotency_key"] = idem_key
    return out
