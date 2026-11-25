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
    get_tool_execution_by_key,
    list_scheduled_meetings,
    record_tool_execution,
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


class InviteGuestIn(ScheduleMeetingIn):
    email: str = Field(min_length=5, max_length=160)

    @field_validator("email")
    @classmethod
    def _valid_email(cls, v: str) -> str:
        clean = v.strip().lower()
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
        clean = v.strip().lower()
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
    limit: int = Field(default=10, ge=1, le=25)

    @field_validator("status_filter")
    @classmethod
    def _safe_status(cls, v: str) -> str:
        clean = v.strip()
        if clean and not _SAFE_FILTER_RE.match(clean):
            raise ValueError("status_filter contains disallowed characters")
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
        "Lead": "Id, Name, Company, Status, CreatedDate",
        "Opportunity": "Id, Name, StageName, Amount, CloseDate",
        "Account": "Id, Name, Industry, Type",
        "Contact": "Id, Name, Email, Title",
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


def execute_controlled_tool(
    org_id: str,
    name: str,
    args: dict[str, Any],
    *,
    actor: str = "system",
    role: str = "owner",
) -> dict[str, Any]:
    """Validate strict schema, enforce RBAC + policy, check idempotency, execute, and audit."""
    clean_args = dict(args or {})
    idem_key = _auto_idempotency_key(org_id, name, clean_args)

    # 1. Tool allow-list check
    if name not in ALLOWED_TOOLS:
        out = {"ok": False, "error": f"Tool '{name}' is not allowed by policy."}
        record_tool_execution(org_id, actor, name, "BLOCKED", clean_args, out, idempotency_key=idem_key, error=out["error"])
        return out

    # 2. Deterministic RBAC check outside Gemini
    if name in MUTATING_TOOLS and (role or "").lower() not in ("owner", "admin", "member"):
        out = {"ok": False, "error": f"Permission denied: role '{role}' cannot execute mutating tool '{name}'."}
        record_tool_execution(org_id, actor, name, "BLOCKED", clean_args, out, idempotency_key=idem_key, error=out["error"])
        return out

    # 3. Idempotency / duplicate-action check for mutating tools
    if idem_key:
        prev = get_tool_execution_by_key(org_id, idem_key)
        if prev:
            try:
                cached = json.loads(prev.get("response_json") or "{}")
            except Exception:
                cached = {"ok": True}
            if isinstance(cached, dict):
                cached["deduplicated"] = True
                cached["idempotency_key"] = idem_key
                return cached

    # 4. Strict schema validation + execution
    try:
        if name == "get_current_datetime":
            out = {"ok": True, "now": datetime.now().astimezone().isoformat(timespec="seconds")}

        elif name == "schedule_meeting":
            inp = ScheduleMeetingIn(**clean_args)
            out = calendar_service.schedule_meeting(org_id, inp.title, inp.meet_url, inp.start_at)

        elif name == "invite_guest":
            inp = InviteGuestIn(**clean_args)
            out = calendar_service.invite_guest(org_id, inp.email, inp.title, inp.meet_url, inp.start_at)

        elif name == "add_guest_to_meeting":
            inp = AddGuestIn(**clean_args)
            out = calendar_service.add_guest_to_meeting(org_id, inp.email, inp.title_query)

        elif name == "cancel_meeting":
            inp = CancelMeetingIn(**clean_args)
            out = calendar_service.cancel_meeting(org_id, inp.title_query, inp.date_query)

        elif name == "list_upcoming_meetings":
            out = {"ok": True, "meetings": list_scheduled_meetings(org_id, limit=20, upcoming_only=True)}

        elif name == "search_past_meetings":
            inp = SearchPastMeetingsIn(**clean_args)
            rows = search_meeting_messages(org_id, query=inp.query, date_prefix=inp.date, limit=inp.limit)
            out = {"ok": True, "count": len(rows), "messages": rows}

        elif name == "get_meeting_guests":
            tq = str(clean_args.get("title_query") or "")[:120]
            out = calendar_service.get_meeting_guests(org_id, tq)

        elif name == "query_salesforce":
            if "soql" in clean_args:
                raise ValueError("Raw SOQL is blocked by security policy. Use object_name, query_type, and date_filter.")
            inp = QuerySalesforceIn(**clean_args)
            safe_soql = build_safe_soql(inp)
            res = sf_rest_api(org_id, "GET", f"/services/data/v61.0/query/?q={urllib.parse.quote(safe_soql)}")
            out = {"compiled_soql": safe_soql, **(res if isinstance(res, dict) else {"result": res})}

        elif name == "plan_salesforce_task":
            inp = PlanSfTaskIn(**clean_args)
            out = plan_salesforce_task(org_id, inp.task)

        elif name == "execute_approved_salesforce_task":
            inp = ExecuteSfTaskIn(**clean_args)
            tid = inp.task_id or get_latest_pending_sf_task(org_id) or 0
            out = execute_salesforce_task(org_id, int(tid), approved=inp.approved)

        else:
            out = {"ok": False, "error": f"Unhandled tool: {name}"}

    except (ValidationError, ValueError) as exc:
        out = {"ok": False, "error": f"Contract validation failed: {exc}"}
        record_tool_execution(org_id, actor, name, "BLOCKED", clean_args, out, idempotency_key=idem_key, error=str(exc))
        return out
    except Exception as exc:
        out = {"ok": False, "error": str(exc)}
        record_tool_execution(org_id, actor, name, "FAILED", clean_args, out, idempotency_key=idem_key, error=str(exc))
        return out

    status = "COMPLETED" if out.get("ok", True) is not False else "FAILED"
    record_tool_execution(org_id, actor, name, status, clean_args, out, idempotency_key=idem_key)
    if idem_key and isinstance(out, dict):
        out["idempotency_key"] = idem_key
    return out
