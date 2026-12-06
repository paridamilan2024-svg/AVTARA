"""Gradual Google ADK runner integration for /api/chat with authenticated org_id binding."""
from __future__ import annotations

import asyncio
import inspect
import os
import random
import sys
from pathlib import Path
from typing import Any, Callable

AVTARA_ROOT = Path(__file__).resolve().parents[2]
if str(AVTARA_ROOT) not in sys.path:
    sys.path.insert(0, str(AVTARA_ROOT))

from adk_agent import agent as adk_agent_mod  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.store import get_ai_config  # noqa: E402

_ADK_TOOLS_BASE = (
    adk_agent_mod.join_meeting,
    adk_agent_mod.leave_meeting,
    adk_agent_mod.summarize_meeting,
    adk_agent_mod.sync_calendar,
    adk_agent_mod.list_upcoming_meetings,
    adk_agent_mod.get_current_datetime,
    adk_agent_mod.schedule_meeting,
    adk_agent_mod.invite_guest,
    adk_agent_mod.reschedule_meeting,
    adk_agent_mod.add_guest_to_meeting,
    adk_agent_mod.cancel_meeting,
    adk_agent_mod.search_past_meetings,
    adk_agent_mod.get_meeting_guests,
    adk_agent_mod.wf_create_plan,
    adk_agent_mod.wf_get_plan,
    adk_agent_mod.wf_approve_plan,
    adk_agent_mod.wf_execute_or_resume_plan,
    adk_agent_mod.excel_get_skill,
)

_RUNNERS: dict[tuple[str, str], Any] = {}


def _bind_org_tool(fn: Callable[..., Any], org_id: str) -> Callable[..., Any]:
    """Wrap an adk_agent tool so org_id is fixed to the authenticated org and hidden from the LLM schema."""
    sig = inspect.signature(fn)
    if "org_id" not in sig.parameters:
        return fn

    kept_params = [p for name, p in sig.parameters.items() if name != "org_id"]

    def _wrapped(*args: Any, **kwargs: Any) -> Any:
        kwargs["org_id"] = org_id
        return fn(*args, **kwargs)

    _wrapped.__name__ = fn.__name__
    _wrapped.__doc__ = fn.__doc__
    _wrapped.__signature__ = sig.replace(parameters=kept_params)  # type: ignore[attr-defined]
    ann = dict(getattr(fn, "__annotations__", {}))
    ann.pop("org_id", None)
    _wrapped.__annotations__ = ann
    return _wrapped


def build_org_tools(org_id: str) -> list[Callable[..., Any]]:
    """Return all adk_agent tools bound to the authenticated org_id."""
    return [_bind_org_tool(fn, org_id) for fn in _ADK_TOOLS_BASE]


def build_org_sub_agents(org_id: str, model_name: str | None = None) -> list[Any]:
    """Return the 3 Salesforce ADK sub-agents bound to the authenticated org_id."""
    from google.adk.agents import Agent

    chosen = model_name or os.getenv("ADK_MODEL", "gemini-3.5-flash-lite")
    templates = (
        adk_agent_mod.sf_crm_agent,
        adk_agent_mod.sf_admin_agent,
        adk_agent_mod.sf_analytics_agent,
        adk_agent_mod.sf_developer_agent,
    )
    return [
        Agent(
            name=tpl.name,
            model=chosen,
            description=tpl.description,
            instruction=tpl.instruction,
            tools=[_bind_org_tool(fn, org_id) for fn in (tpl.tools or [])],
        )
        for tpl in templates
    ]


def build_org_review_loop(org_id: str, model_name: str | None = None) -> Any:
    """Build an org-isolated Loop & Critic agent (sf_admin_builder + sf_critic_reviewer, max 2 iterations)."""
    from google.adk.agents import Agent, LoopAgent

    chosen = model_name or os.getenv("ADK_MODEL", "gemini-3.5-flash-lite")
    admin_tpl = adk_agent_mod.sf_admin_agent
    critic_tpl = adk_agent_mod.sf_critic_agent
    return LoopAgent(
        name="sf_build_review_loop",
        description=adk_agent_mod.sf_build_review_loop.description,
        max_iterations=2,
        sub_agents=[
            Agent(
                name="sf_admin_builder",
                model=chosen,
                description=admin_tpl.description,
                instruction=admin_tpl.instruction,
                tools=[_bind_org_tool(fn, org_id) for fn in (admin_tpl.tools or [])],
            ),
            Agent(
                name="sf_critic_reviewer",
                model=chosen,
                description=critic_tpl.description,
                instruction=critic_tpl.instruction,
                tools=[adk_agent_mod.exit_review_loop],
            ),
        ],
    )


def build_org_enterprise_agent(org_id: str, model_name: str | None = None) -> Any:
    """Build the Enterprise Ops specialist agent with allow-listed Uniware, SAP, Website, and Salesforce tools."""
    from google.adk.agents import Agent
    from . import enterprise_connectors as ec

    chosen = model_name or os.getenv("ADK_MODEL", "gemini-3.5-flash-lite")

    def lookup_order_across_systems(order_id: str) -> dict[str, Any]:
        """Look up an order across Uniware, SAP, Salesforce, and Company Website API, returning sources, timestamps, and discrepancies."""
        return ec.lookup_order_across_systems(org_id, order_id)

    def get_uniware_order_status(order_id: str) -> dict[str, Any]:
        """Allow-listed read: get order fulfillment status from Uniware."""
        return ec.get_uniware_order_status(org_id, order_id)

    def get_sap_invoice_status(order_id: str) -> dict[str, Any]:
        """Allow-listed read: get delivery and invoice status from SAP."""
        return ec.get_sap_invoice_status(org_id, order_id)

    def get_website_support_case(order_id: str) -> dict[str, Any]:
        """Allow-listed read: get support case status from Company Website API."""
        return ec.get_website_support_case(org_id, order_id)

    def find_salesforce_customer(query_text: str) -> dict[str, Any]:
        """Allow-listed read: find matching Salesforce Account/Opportunity records."""
        return ec.find_salesforce_customer(org_id, query_text)

    def propose_enterprise_write(
        system_key: str,
        operation: str,
        target_id: str,
        summary: str,
        payload_json: str = "{}",
    ) -> dict[str, Any]:
        """Propose a sensitive write action in Uniware/SAP/Website/Salesforce for explicit human approval (never executes directly)."""
        import json as _json

        try:
            payload = _json.loads(payload_json) if payload_json else {}
        except Exception:
            payload = {"raw": payload_json}
        return ec.propose_enterprise_write(
            org_id,
            system_key=system_key,
            operation=operation,
            target_id=target_id,
            summary=summary,
            payload=payload if isinstance(payload, dict) else {"value": payload},
            requested_by="alex_adk",
        )

    return Agent(
        name="enterprise_ops_agent",
        model=chosen,
        description="Enterprise Operations specialist for Uniware (orders/fulfillment), SAP (delivery/invoices), Company Website (support cases), and cross-system lookups.",
        instruction=(
            "You are AVTARA's Enterprise Operations specialist. Use ONLY your allow-listed tools to query Uniware, SAP, Salesforce, and the Company Website API. "
            "Never invent URLs, SQL, or SOQL. Always report which system each fact came from and its checked_at timestamp. "
            "If systems disagree (discrepancies), report the discrepancy explicitly without guessing. "
            "For ANY write/change to an order, invoice, or record, ALWAYS call propose_enterprise_write(...) and ask for human approval."
        ),
        tools=[
            lookup_order_across_systems,
            get_uniware_order_status,
            get_sap_invoice_status,
            get_website_support_case,
            find_salesforce_customer,
            propose_enterprise_write,
        ],
    )


def build_org_plugin_agent(org_id: str, model_name: str | None = None) -> Any:
    """Build a specialist agent that discovers and executes dynamically registered MCP & OpenAPI plugin tools."""
    from google.adk.agents import Agent
    from . import mcp_registry as mr

    chosen = model_name or os.getenv("ADK_MODEL", "gemini-3.5-flash-lite")

    def list_registered_plugins() -> dict[str, Any]:
        """List all enabled MCP and OpenAPI tools registered for this organization."""
        reg = mr.list_registry_tools(org_id)
        return {"ok": True, "tools": [t for t in reg["tools"] if t["enabled"]]}

    def call_registered_plugin(tool_name: str, arguments_json: str = "{}") -> dict[str, Any]:
        """Execute an enabled MCP or OpenAPI tool by name (automatically enforces approval gates for mutating tools)."""
        import json as _json
        from .salesforce_service import _SF_ACTOR_CTX

        try:
            args = _json.loads(arguments_json) if arguments_json else {}
        except Exception:
            args = {}
        actor_info = _SF_ACTOR_CTX.get()
        return mr.execute_registry_tool(
            org_id,
            tool_name,
            args if isinstance(args, dict) else {},
            actor_role=actor_info.get("role") or "member",
            actor=actor_info.get("actor") or "alex_adk",
        )

    return Agent(
        name="plugin_registry_agent",
        model=chosen,
        description="Dynamic Plugin & MCP specialist that lists and runs custom company MCP servers and OpenAPI REST tools.",
        instruction=(
            "You are AVTARA's Dynamic Plugin & MCP specialist. Call list_registered_plugins() first to see what custom MCP "
            "and OpenAPI tools the company has installed, then invoke call_registered_plugin(tool_name, arguments_json). "
            "If a tool returns status='approval_required', inform the user that an approval card has been created."
        ),
        tools=[list_registered_plugins, call_registered_plugin],
    )


def build_org_email_agent(org_id: str, model_name: str | None = None) -> Any:
    """Build an org-bound Email & Threading specialist agent."""
    from google.adk.agents import Agent

    chosen = model_name or os.getenv("ADK_MODEL", "gemini-3.5-flash-lite")
    email_tools = [
        _bind_org_tool(fn, org_id)
        for fn in (
            adk_agent_mod.email_sync_inbox,
            adk_agent_mod.email_list_jobs,
            adk_agent_mod.email_test_inbound_reply,
            adk_agent_mod.email_send_salesforce_report,
            adk_agent_mod.email_send_dashboard,
            adk_agent_mod.excel_get_skill,
        )
    ]
    return Agent(
        name="email_agent",
        model=chosen,
        description=adk_agent_mod.email_agent.description,
        instruction=adk_agent_mod.email_agent.instruction,
        tools=email_tools,
    )


def build_org_agent_tools(org_id: str, model_name: str | None = None) -> list[Any]:
    """Wrap org-bound specialist agents and the Loop & Critic workflow as AgentTools (Agent-as-Tool pattern)."""
    from google.adk.agents import Agent
    from google.adk.tools.agent_tool import AgentTool

    chosen = model_name or os.getenv("ADK_MODEL", "gemini-3.5-flash-lite")
    specialists = build_org_sub_agents(org_id, model_name=chosen)
    email_spec = build_org_email_agent(org_id, model_name=chosen)
    enterprise_ops = build_org_enterprise_agent(org_id, model_name=chosen)
    plugin_agent = build_org_plugin_agent(org_id, model_name=chosen)
    review_loop = build_org_review_loop(org_id, model_name=chosen)
    critic = Agent(
        name="sf_critic_agent",
        model=chosen,
        description=adk_agent_mod.sf_critic_agent.description,
        instruction=adk_agent_mod.sf_critic_agent.instruction,
        tools=[adk_agent_mod.exit_review_loop],
    )
    return [AgentTool(agent=ag) for ag in (*specialists, email_spec, enterprise_ops, plugin_agent, review_loop, critic)]


_AGENT_META: dict[str, dict[str, str]] = {
    "sf_crm_agent": {"name": "CRM Agent (Salesforce)", "icon": "🤝", "color": "#2563eb"},
    "sf_analytics_agent": {"name": "Analytics Agent", "icon": "📊", "color": "#7c3aed"},
    "sf_admin_agent": {"name": "Admin & Flow Agent", "icon": "⚙️", "color": "#059669"},
    "sf_developer_agent": {"name": "Developer Agent (Apex/LWC)", "icon": "💻", "color": "#d97706"},
    "email_agent": {"name": "Email & Threading Agent", "icon": "📧", "color": "#0ea5e9"},
    "enterprise_ops_agent": {"name": "Enterprise Ops (Uniware/SAP/Web)", "icon": "🏭", "color": "#0891b2"},
    "plugin_registry_agent": {"name": "Plugin & MCP Agent", "icon": "🔌", "color": "#6366f1"},
    "sf_build_review_loop": {"name": "Build & Critic Loop", "icon": "🔁", "color": "#0f766e"},
    "sf_critic_agent": {"name": "Architect Critic", "icon": "🛡️", "color": "#dc2626"},
}


def render_chart(
    title: str,
    labels: list[str],
    values: list[float],
    chart_type: str = "bar",
    unit: str = "",
) -> dict[str, Any]:
    """Render a colorful interactive visual chart (bar, pie, or line) directly inside the chat UI."""
    clean_labels = [str(x) for x in (labels or [])]
    clean_values = [float(v) for v in (values or [])]
    n = min(len(clean_labels), len(clean_values))
    return {
        "ok": True,
        "chart": {
            "title": str(title or "Chart"),
            "chart_type": (chart_type or "bar").lower(),
            "labels": clean_labels[:n],
            "values": clean_values[:n],
            "unit": str(unit or ""),
        },
    }


def _safe_num(val: Any) -> float | None:
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val or "").strip().replace(",", "").replace("$", "").replace("%", "")
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def render_dashboard_ui(
    title: str,
    subtitle: str = "",
    kpis: list[dict[str, Any]] | None = None,
    charts: list[dict[str, Any]] | None = None,
    table: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Render an interactive React + Chart.js dashboard UI (KPIs, multiple charts, and table) directly inside chat."""
    clean_kpis = []
    for k in (kpis or [])[:6]:
        if isinstance(k, dict):
            clean_kpis.append({
                "label": str(k.get("label") or k.get("title") or ""),
                "value": str(k.get("value") or "0"),
                "sub": str(k.get("sub") or k.get("subtitle") or ""),
                "color": str(k.get("color") or "#2563eb"),
            })
    clean_charts = []
    for c in (charts or [])[:4]:
        if isinstance(c, dict):
            lbls = [str(x) for x in (c.get("labels") or [])]
            raw_vals = c.get("values") or []
            if not lbls and isinstance(c.get("data"), list):
                lbls = [str(d.get("label") or d.get("name") or d.get("x") or "") for d in c["data"] if isinstance(d, dict)]
                raw_vals = [
                    d.get("value") if d.get("value") is not None else (d.get("y") if d.get("y") is not None else 0)
                    for d in c["data"]
                    if isinstance(d, dict)
                ]
            vals = [_safe_num(v) or 0.0 for v in raw_vals]
            n = min(len(lbls), len(vals))
            if n > 0:
                clean_charts.append({
                    "title": str(c.get("title") or "Chart"),
                    "chart_type": str(c.get("chart_type") or c.get("type") or "bar").lower(),
                    "labels": lbls[:n],
                    "values": vals[:n],
                    "unit": str(c.get("unit") or ""),
                })
    clean_table = None
    if isinstance(table, dict) and table.get("columns") and table.get("rows"):
        clean_table = {
            "title": str(table.get("title") or "Details"),
            "columns": [str(col) for col in table["columns"]],
            "rows": [[str(cell) for cell in row] for row in (table.get("rows") or [])[:50]],
        }
    if not clean_charts and clean_table and len(clean_table["columns"]) >= 2 and clean_table["rows"]:
        cols = clean_table["columns"]
        rows = clean_table["rows"][:12]
        lbls = [str(r[0] if len(r) > 0 else "") for r in rows]
        for ci in range(1, len(cols)):
            if len(clean_charts) >= 2:
                break
            parsed = [_safe_num(r[ci] if len(r) > ci else "") for r in rows]
            if any(v is not None for v in parsed):
                vals = [v if v is not None else 0.0 for v in parsed]
                col_name = cols[ci]
                is_curr = any("$" in str(r[ci] if len(r) > ci else "") for r in rows) or any(
                    w in col_name.lower() for w in ("amount", "revenue", "value", "price", "sales")
                )
                clean_charts.append({
                    "title": f"{col_name} by {cols[0]}",
                    "chart_type": "doughnut" if len(clean_charts) == 1 else "bar",
                    "labels": lbls,
                    "values": vals,
                    "unit": "$" if is_curr else "",
                })
    return {
        "ok": True,
        "dashboard_ui": {
            "title": str(title or "Analytics Dashboard"),
            "subtitle": str(subtitle or ""),
            "kpis": clean_kpis,
            "charts": clean_charts,
            "table": clean_table,
        },
    }


def render_world_map(
    title: str,
    countries: list[str],
    values: list[float],
    unit: str = "",
) -> dict[str, Any]:
    """Render an interactive colorful World Map (choropleth) directly inside the chat UI."""
    clean_c = [str(c) for c in (countries or [])]
    clean_v = [float(v) for v in (values or [])]
    n = min(len(clean_c), len(clean_v))
    return {
        "ok": True,
        "world_map": {
            "title": str(title or "Global Distribution"),
            "countries": clean_c[:n],
            "values": clean_v[:n],
            "unit": str(unit or ""),
        },
    }


def _extract_response_text(resp: Any) -> str:
    if isinstance(resp, dict):
        for k in ("result", "output", "text", "reply", "answer", "message"):
            if resp.get(k):
                return str(resp[k]).strip()
        import json

        return json.dumps(resp, ensure_ascii=False)
    return str(resp or "").strip()


async def _execute_with_model(
    org_id: str,
    model_name: str,
    message: str,
    session_id: str,
) -> dict[str, Any]:
    from google.adk.agents import Agent
    from google.adk.runners import InMemoryRunner
    from google.genai import types

    key = (org_id, model_name)
    runner = _RUNNERS.get(key)
    if runner is None:
        from .org_intelligence import get_org_profile_summary

        org_profile = get_org_profile_summary(org_id)
        from .auto_skill_service import format_active_skills_prompt

        active_skills_txt = format_active_skills_prompt(org_id)
        chart_rule = (
            "\n\nCHART, MAP & DASHBOARD UI RULE: You CAN render real colorful visual charts, interactive world maps, AND full interactive dashboards directly in the chat UI! "
            "REAL DATA FIRST: NEVER fabricate or invent demo/placeholder numbers or fake rows like 'Sample Opp 1' or 'Sample Case 1'. Always query live Salesforce aggregates AND actual individual records via sf_crm_agent (sf_search_records) or sf_analytics_agent before rendering any chart, map, or dashboard! "
            "READ-ONLY BY DEFAULT: When the user asks to 'give/show a dashboard' in chat (or says 'do not create, update, or delete'), NEVER create Salesforce Reports or Dashboards inside Salesforce — only read live data and call render_dashboard_ui! "
            "1) For a single chart (bar, pie/doughnut, line), call render_chart(title=..., labels=[...], values=[...], chart_type='bar'|'pie'|'line', unit=''). "
            "2) Whenever the user asks for a world map, geo map, or country breakdown, call render_world_map(title=..., countries=[...], values=[...], unit=''). "
            "3) Whenever the user asks for ANY dashboard, UI, KPI board, executive view, or multi-chart breakdown, ALWAYS call "
            "render_dashboard_ui(title=..., subtitle=..., kpis=[{label, value, sub, color}], charts=[{title, chart_type, labels, values, unit}], table={title, columns, rows}) "
            "after fetching live data from your specialist agents. NEVER say you cannot render charts, maps, or dashboards and NEVER output Unicode block bars like ▓▓▓. "
            "4) ENTERPRISE SYSTEMS RULE: For orders, fulfillment, Uniware, SAP deliveries/invoices, or Company Website support cases, ALWAYS delegate to enterprise_ops_agent. Cite the source system and checked_at timestamp for each fact, report any discrepancies, and NEVER perform mutating order/invoice writes without approval."
        )
        inst = adk_agent_mod.root_agent.instruction + chart_rule + (f"\n\n{org_profile}" if org_profile else "") + active_skills_txt
        def search_company_policies(query: str) -> dict[str, Any]:
            """Search uploaded company HR/IT/SOP policy documents and return cited excerpts."""
            from .knowledge_service import search_company_policies as _search_kb

            return _search_kb(org_id, query)

        def create_it_ticket(title: str, priority: str = "Urgent", category: str = "IT Ops / Network", description: str = "") -> dict[str, Any]:
            """Queue an approval-gated IT Ops / ITSM incident ticket (e.g. VPN outage, server maintenance, access request)."""
            from .enterprise_connectors import propose_enterprise_write

            ap = propose_enterprise_write(
                org_id,
                system_key="itsm",
                operation="create_it_ticket",
                target_id=title[:120],
                summary=f"[{priority}] {category}: {title}",
                payload={"title": title, "priority": priority, "category": category, "description": description},
                requested_by="avtara_alex",
            )
            return {"ok": True, "pending_approval": True, "approval": ap, "message": f"Queued IT ticket approval #{ap['id']}."}

        agent = Agent(
            name="avtara_alex",
            model=model_name,
            description=adk_agent_mod.root_agent.description,
            instruction=inst,
            tools=[
                *build_org_tools(org_id),
                render_chart,
                render_world_map,
                render_dashboard_ui,
                search_company_policies,
                create_it_ticket,
                *build_org_agent_tools(org_id, model_name=model_name),
            ],
        )
        runner = InMemoryRunner(agent=agent, app_name="avtara")
        _RUNNERS[key] = runner

    existing = await runner.session_service.get_session(
        app_name="avtara", user_id=org_id, session_id=session_id
    )
    if existing is None:
        await runner.session_service.create_session(
            app_name="avtara", user_id=org_id, session_id=session_id
        )

    content = types.Content(role="user", parts=[types.Part.from_text(text=message)])
    tools_used: list[str] = []
    final_parts: list[str] = []
    pending_agent_calls: dict[str, str] = {}
    agent_turns: list[dict[str, Any]] = []
    charts: list[dict[str, Any]] = []
    world_maps: list[dict[str, Any]] = []
    dashboard_ui: dict[str, Any] | None = None
    enterprise_approvals: list[dict[str, Any]] = []

    from .enterprise_connectors import list_enterprise_approvals

    existing_pending_ids = {
        a["id"] for a in list_enterprise_approvals(org_id, limit=20) if a.get("status") == "pending"
    }

    async for event in runner.run_async(user_id=org_id, session_id=session_id, new_message=content):
        if getattr(event, "content", None) and event.content.parts:
            for part in event.content.parts:
                fc = getattr(part, "function_call", None)
                if fc and getattr(fc, "name", None):
                    tools_used.append(fc.name)
                    if fc.name in _AGENT_META:
                        args = getattr(fc, "args", None) or {}
                        task_txt = args.get("request", "") if isinstance(args, dict) else str(args)
                        call_key = getattr(fc, "id", None) or fc.name
                        pending_agent_calls[call_key] = str(task_txt).strip()
                fr = getattr(part, "function_response", None)
                if fr and getattr(fr, "name", None) == "render_chart":
                    resp = getattr(fr, "response", None)
                    if isinstance(resp, dict) and isinstance(resp.get("chart"), dict):
                        charts.append(resp["chart"])
                elif fr and getattr(fr, "name", None) == "render_world_map":
                    resp = getattr(fr, "response", None)
                    if isinstance(resp, dict) and isinstance(resp.get("world_map"), dict):
                        world_maps.append(resp["world_map"])
                elif fr and getattr(fr, "name", None) == "render_dashboard_ui":
                    resp = getattr(fr, "response", None)
                    if isinstance(resp, dict) and isinstance(resp.get("dashboard_ui"), dict):
                        dashboard_ui = resp["dashboard_ui"]
                elif fr and getattr(fr, "name", None) and fr.name in _AGENT_META:
                    meta = _AGENT_META[fr.name]
                    call_key = getattr(fr, "id", None) or fr.name
                    task_txt = pending_agent_calls.pop(call_key, "") or pending_agent_calls.pop(fr.name, "")
                    ans_txt = _extract_response_text(getattr(fr, "response", None))
                    if ans_txt:
                        agent_turns.append({
                            "agent_id": fr.name,
                            "agent_name": meta["name"],
                            "icon": meta["icon"],
                            "color": meta["color"],
                            "task": task_txt,
                            "answer": ans_txt,
                        })
                txt = getattr(part, "text", None)
                if txt and getattr(event, "author", "") != "user":
                    final_parts.append(txt)

    reply = "\n".join(p.strip() for p in final_parts if p.strip()).strip()
    if not charts and any(k in message.lower() for k in ("chart", "graph", "plot", "pie", "bar", "doughnut", "visual")):
        import re as _re

        parsed_labels: list[str] = []
        parsed_vals: list[float] = []
        for ln in reply.splitlines():
            m = _re.match(r"^\s*[-*•]?\s*([A-Za-z][A-Za-z0-9 ._/&-]{1,40})\s*:\s*(?:[\d.]+%\s*\((\d+(?:\.\d+)?)\)|[▓█]+\s*\((\d+(?:\.\d+)?)\)|\$?([\d,]+(?:\.\d+)?))\s*$", ln)
            if m:
                lbl = m.group(1).strip()
                raw_num = (m.group(2) or m.group(3) or m.group(4) or "").replace(",", "")
                if raw_num:
                    parsed_labels.append(lbl)
                    parsed_vals.append(float(raw_num))
        if len(parsed_labels) >= 2:
            ctype = "doughnut" if any(w in message.lower() for w in ("pie", "doughnut", "donut")) else ("line" if "line" in message.lower() else "bar")
            charts.append({
                "title": "Breakdown Chart",
                "chart_type": ctype,
                "labels": parsed_labels,
                "values": parsed_vals,
                "unit": "",
            })
            reply = _re.sub(r"(?i)^.*cannot\s+(?:directly\s+)?(?:generate|render|create)\s+.*?chart.*?\n+", "", reply).strip()

    # Deterministic anti-fabrication guard: if the model put placeholder rows ("Sample Opp 1", etc.) or omitted charts on a dashboard, replace with real live Salesforce records.
    if isinstance(dashboard_ui, dict) and "dashboard" in message.lower():
        try:
            import re as _re_guard
            from . import salesforce_service

            tbl = dashboard_ui.get("table")
            tbl_rows = (tbl or {}).get("rows") if isinstance(tbl, dict) else []
            has_fake_rows = any(
                _re_guard.search(r"\b(sample\s+(opp|deal|case|lead|account|record)|placeholder|example\s+(opp|deal|case))\b", " ".join(str(c) for c in row), _re_guard.I)
                for row in (tbl_rows or [])
                if isinstance(row, list)
            )
            missing_charts = not (dashboard_ui.get("charts") or [])
            if (has_fake_rows or missing_charts) and salesforce_service.get_salesforce_status(org_id).get("connected"):
                low_m = message.lower()
                if "case" not in low_m and "lead" not in low_m and "account" not in low_m:
                    if missing_charts:
                        agg = salesforce_service.sf_search_records(
                            org_id,
                            "SELECT StageName, COUNT(Id) total, SUM(Amount) amount FROM Opportunity GROUP BY StageName",
                        )
                        recs = (agg.get("data") or {}).get("records") or agg.get("records") or []
                        lbls = [str(r.get("StageName") or "Unknown") for r in recs]
                        cnts = [float(r.get("total") or 0) for r in recs]
                        if lbls:
                            dashboard_ui["charts"] = [
                                {"title": "Opportunities by Stage", "chart_type": "bar", "labels": lbls, "values": cnts, "unit": ""}
                            ]
                    if has_fake_rows or not tbl_rows:
                        rec_res = salesforce_service.sf_search_records(
                            org_id,
                            "SELECT Name, Account.Name, StageName, Amount, CloseDate FROM Opportunity ORDER BY Amount DESC NULLS LAST LIMIT 15",
                        )
                        real_recs = (rec_res.get("data") or {}).get("records") or rec_res.get("records") or []
                        if real_recs:
                            dashboard_ui["table"] = {
                                "title": "Live Salesforce Opportunities",
                                "columns": ["Opportunity Name", "Account", "Stage", "Amount", "Close Date"],
                                "rows": [
                                    [
                                        str(r.get("Name") or ""),
                                        str((r.get("Account") or {}).get("Name") if isinstance(r.get("Account"), dict) else ""),
                                        str(r.get("StageName") or ""),
                                        f"${float(r.get('Amount') or 0):,.0f}",
                                        str(r.get("CloseDate") or ""),
                                    ]
                                    for r in real_recs
                                ],
                            }
        except Exception:
            pass

    if dashboard_ui is None and "dashboard" in message.lower():
        try:
            from . import salesforce_service

            if salesforce_service.get_salesforce_status(org_id).get("connected"):
                low_msg = message.lower()
                if "lead" in low_msg:
                    agg = salesforce_service.sf_search_records(
                        org_id,
                        "SELECT Status, COUNT(Id) total FROM Lead GROUP BY Status",
                    )
                    recs = (agg.get("data") or {}).get("records") or agg.get("records") or []
                    labels = [str(r.get("Status") or "Unknown") for r in recs]
                    counts = [float(r.get("total") or 0) for r in recs]
                    total_cnt = int(sum(counts))
                    recent_res = salesforce_service.sf_search_records(
                        org_id,
                        "SELECT Name, Company, Status, Email FROM Lead ORDER BY LastModifiedDate DESC LIMIT 10",
                    )
                    recent = (recent_res.get("data") or {}).get("records") or recent_res.get("records") or []
                    if labels:
                        dashboard_ui = {
                            "title": "Salesforce Leads Dashboard",
                            "subtitle": "Live data from Salesforce",
                            "kpis": [
                                {"label": "Total Leads", "value": str(total_cnt), "sub": f"{len(labels)} statuses", "color": "#2563eb"},
                                {"label": "Top Status", "value": labels[0], "sub": f"{int(counts[0])} leads", "color": "#7c3aed"},
                            ],
                            "charts": [
                                {"title": "Leads by Status", "chart_type": "bar", "labels": labels, "values": counts, "unit": ""}
                            ],
                            "table": {
                                "title": "Recent Leads",
                                "columns": ["Name", "Company", "Status", "Email"],
                                "rows": [[str(r.get("Name") or ""), str(r.get("Company") or ""), str(r.get("Status") or ""), str(r.get("Email") or "")] for r in recent],
                            } if recent else None,
                        }
                else:
                    agg = salesforce_service.sf_search_records(
                        org_id,
                        "SELECT StageName, COUNT(Id) total, SUM(Amount) amount FROM Opportunity GROUP BY StageName",
                    )
                    recs = (agg.get("data") or {}).get("records") or agg.get("records") or []
                    labels = [str(r.get("StageName") or "Unknown") for r in recs]
                    counts = [float(r.get("total") or 0) for r in recs]
                    amounts = [float(r.get("amount") or 0) for r in recs]
                    total_opps = int(sum(counts))
                    total_amt = sum(amounts)
                    recent_res = salesforce_service.sf_search_records(
                        org_id,
                        "SELECT Name, StageName, Amount, CloseDate, Account.Name FROM Opportunity ORDER BY LastModifiedDate DESC LIMIT 10",
                    )
                    recent = (recent_res.get("data") or {}).get("records") or recent_res.get("records") or []
                    if labels:
                        dashboard_ui = {
                            "title": "Salesforce Opportunity Pipeline Dashboard",
                            "subtitle": "Live data from Salesforce",
                            "kpis": [
                                {"label": "Total Opportunities", "value": str(total_opps), "sub": f"{len(labels)} stages", "color": "#2563eb"},
                                {"label": "Total Pipeline Value", "value": f"${total_amt:,.0f}", "sub": "All opportunities", "color": "#059669"},
                                {"label": "Top Stage", "value": labels[counts.index(max(counts))], "sub": f"{int(max(counts))} opps", "color": "#7c3aed"},
                            ],
                            "charts": [
                                {"title": "Opportunities by Stage", "chart_type": "bar", "labels": labels, "values": counts, "unit": ""},
                                {"title": "Pipeline Value by Stage ($)", "chart_type": "doughnut", "labels": labels, "values": amounts, "unit": "$"},
                            ],
                            "table": {
                                "title": "Recent Opportunities",
                                "columns": ["Name", "Account", "Stage", "Amount", "Close Date"],
                                "rows": [
                                    [
                                        str(r.get("Name") or ""),
                                        str((r.get("Account") or {}).get("Name") if isinstance(r.get("Account"), dict) else ""),
                                        str(r.get("StageName") or ""),
                                        f"${float(r.get('Amount') or 0):,.0f}",
                                        str(r.get("CloseDate") or ""),
                                    ]
                                    for r in recent
                                ],
                            } if recent else None,
                        }
        except Exception:
            pass

    for ap in list_enterprise_approvals(org_id, limit=20):
        if ap.get("status") == "pending" and ap["id"] not in existing_pending_ids:
            enterprise_approvals.append(ap)

    if enterprise_approvals:
        from .enterprise_connectors import format_approval_line

        appr_lines = "\n".join(
            f"{idx + 1}. {format_approval_line(ap)}"
            for idx, ap in enumerate(reversed(enterprise_approvals))
        )
        reply = (
            f"Ready for your approval ({len(enterprise_approvals)} action(s)):\n\n"
            f"{appr_lines}\n\n"
            'Approve in AVTARA -> Enterprise Approvals (or reply "Approved.") to run.'
        )

    routed_agents = list(dict.fromkeys(t["agent_name"] for t in agent_turns))
    try:
        import threading as _th
        from .auto_skill_service import extract_and_propose_skill

        _th.Thread(
            target=extract_and_propose_skill,
            args=(org_id, message, reply or "", tools_used, actor),
            daemon=True,
        ).start()
    except Exception:
        pass
    return {
        "ok": True,
        "action": "adk_chat",
        "model": model_name,
        "tools_used": tools_used,
        "routed_agents": routed_agents,
        "agent_turns": agent_turns,
        "charts": charts,
        "world_maps": world_maps,
        "dashboard_ui": dashboard_ui,
        "enterprise_approvals": enterprise_approvals,
        "reply": reply or "Done.",
    }


def _is_transient_llm_error(exc: Exception) -> bool:
    txt = str(exc).upper()
    return any(
        tok in txt
        for tok in ("500", "502", "503", "504", "INTERNAL", "UNAVAILABLE", "HIGH DEMAND", "429", "RESOURCE_EXHAUSTED", "DEADLINE_EXCEEDED")
    )


async def _run_adk_chat_async(org_id: str, message: str, session_id: str) -> dict[str, Any]:
    settings = get_settings()
    ai_cfg = get_ai_config(org_id)
    api_key = (ai_cfg.get("api_key") or settings.get("google_api_key") or "").strip()
    if api_key and not os.environ.get("GOOGLE_API_KEY"):
        os.environ["GOOGLE_API_KEY"] = api_key

    saved_model = (ai_cfg.get("model") or "").strip()
    if saved_model.startswith(("gemini-2.0", "gemini-2.5", "gemini-1.5")):
        saved_model = "gemini-3.5-flash"
    primary = os.getenv("ADK_MODEL") or saved_model or "gemini-3.5-flash"
    raw_fb = os.getenv("ADK_FALLBACK_MODELS", "gemini-3.5-flash-lite")
    fallbacks = [m.strip() for m in raw_fb.split(",") if m.strip() and m.strip() != primary]
    candidates = [primary, *fallbacks]
    attempts = [(m, d) for d in (0.8, 2.0) for m in candidates]
    cur_sid = session_id

    for idx, (model_name, delay) in enumerate(attempts):
        try:
            return await _execute_with_model(org_id, model_name, message, cur_sid)
        except Exception as exc:
            if not _is_transient_llm_error(exc):
                raise
            if any(tok in str(exc).upper() for tok in ("429", "RESOURCE_EXHAUSTED", "500", "INTERNAL")):
                # Rotate session on quota/internal spike so bad history doesn't keep failing
                cur_sid = f"{session_id}_r{idx + 1}"
            if idx + 1 < len(attempts):
                await asyncio.sleep(delay + random.uniform(0.1, 0.4))
                continue
            return {
                "ok": True,
                "action": "adk_chat",
                "degraded": True,
                "tools_used": [],
                "reply": "The AI model is temporarily experiencing high demand or rate limits. Please wait a few seconds and try again.",
            }
    return {"ok": True, "action": "adk_chat", "degraded": True, "tools_used": [], "reply": "Please try again in a moment."}


def run_adk_chat(
    org_id: str,
    message: str,
    session_id: str | None = None,
    *,
    actor_role: str = "member",
    actor: str = "chat-user",
) -> dict[str, Any]:
    """Execute a /api/chat turn through Google ADK (or BYOK OpenAI/Anthropic tool calling) for the authenticated org."""
    from .salesforce_service import set_sf_actor_context

    token = set_sf_actor_context(actor_role, actor)
    try:
        ai_cfg = get_ai_config(org_id)
        prov = (ai_cfg.get("provider") or "gemini").lower()
        if prov in ("openai", "anthropic") and (ai_cfg.get("api_key") or "").strip():
            from .llm_router import generate_with_tools

            return generate_with_tools(org_id, message)
        sid = session_id or f"chat_v3_{org_id}"
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(_run_adk_chat_async(org_id, message, sid))
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(asyncio.run, _run_adk_chat_async(org_id, message, sid)).result()
    finally:
        from .salesforce_service import _SF_ACTOR_CTX

        _SF_ACTOR_CTX.reset(token)
