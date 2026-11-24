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


def build_org_agent_tools(org_id: str, model_name: str | None = None) -> list[Any]:
    """Wrap org-bound specialist agents and the Loop & Critic workflow as AgentTools (Agent-as-Tool pattern)."""
    from google.adk.agents import Agent
    from google.adk.tools.agent_tool import AgentTool

    chosen = model_name or os.getenv("ADK_MODEL", "gemini-3.5-flash-lite")
    specialists = build_org_sub_agents(org_id, model_name=chosen)
    review_loop = build_org_review_loop(org_id, model_name=chosen)
    critic = Agent(
        name="sf_critic_agent",
        model=chosen,
        description=adk_agent_mod.sf_critic_agent.description,
        instruction=adk_agent_mod.sf_critic_agent.instruction,
        tools=[adk_agent_mod.exit_review_loop],
    )
    return [AgentTool(agent=ag) for ag in (*specialists, review_loop, critic)]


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
        inst = adk_agent_mod.root_agent.instruction + (f"\n\n{org_profile}" if org_profile else "")
        agent = Agent(
            name="avtara_alex",
            model=model_name,
            description=adk_agent_mod.root_agent.description,
            instruction=inst,
            tools=[*build_org_tools(org_id), *build_org_agent_tools(org_id, model_name=model_name)],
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

    async for event in runner.run_async(user_id=org_id, session_id=session_id, new_message=content):
        if getattr(event, "content", None) and event.content.parts:
            for part in event.content.parts:
                fc = getattr(part, "function_call", None)
                if fc and getattr(fc, "name", None):
                    tools_used.append(fc.name)
                txt = getattr(part, "text", None)
                if txt and getattr(event, "author", "") != "user":
                    final_parts.append(txt)

    reply = "\n".join(p.strip() for p in final_parts if p.strip()).strip()
    return {
        "ok": True,
        "action": "adk_chat",
        "model": model_name,
        "tools_used": tools_used,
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

    primary = os.getenv("ADK_MODEL") or (ai_cfg.get("model") or "").strip() or "gemini-3.5-flash-lite"
    raw_fb = os.getenv("ADK_FALLBACK_MODELS", "gemini-3.8-flash")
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


def run_adk_chat(org_id: str, message: str, session_id: str | None = None) -> dict[str, Any]:
    """Execute a /api/chat turn through Google ADK InMemoryRunner for the authenticated org."""
    sid = session_id or f"chat_{org_id}"
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(_run_adk_chat_async(org_id, message, sid))
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, _run_adk_chat_async(org_id, message, sid)).result()
