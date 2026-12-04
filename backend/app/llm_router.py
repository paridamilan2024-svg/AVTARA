"""Bring-Your-Own-AI Router for Tasks, Summaries, and Salesforce AI Chat.

Companies connect their own OpenAI (ChatGPT), Anthropic (Claude), or Gemini API key.
Voice/Talking is NOT routed here — it always uses the platform's Gemini Live key.
"""
from __future__ import annotations

from typing import Any

from .config import get_settings
from .store import get_ai_config


def generate_text(org_id: str, prompt: str, system: str = "", json_mode: bool = False) -> dict[str, Any]:
    """Run a text/reasoning completion using the company's configured AI provider."""
    cfg = get_ai_config(org_id)
    provider = (cfg.get("provider") or "gemini").lower()
    model = (cfg.get("model") or "").strip()
    api_key = (cfg.get("api_key") or "").strip()
    base_url = (cfg.get("base_url") or "").strip()

    if provider == "openai":
        if not api_key:
            raise RuntimeError("OpenAI API key is not configured for this company.")
        from openai import OpenAI

        client = OpenAI(api_key=api_key, base_url=base_url or None)
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        kwargs: dict[str, Any] = {"model": model or "gpt-4o-mini", "messages": messages}
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        resp = client.chat.completions.create(**kwargs)
        return {
            "provider": "openai",
            "model": kwargs["model"],
            "text": (resp.choices[0].message.content or "").strip(),
        }

    if provider == "anthropic":
        if not api_key:
            raise RuntimeError("Anthropic (Claude) API key is not configured for this company.")
        import anthropic

        client = anthropic.Anthropic(api_key=api_key)
        chosen_model = model or "claude-sonnet-4-20250514"
        resp = client.messages.create(
            model=chosen_model,
            max_tokens=1024,
            system=system or "You are a helpful enterprise AI assistant.",
            messages=[{"role": "user", "content": prompt}],
        )
        text = "".join(getattr(b, "text", "") for b in resp.content)
        return {"provider": "anthropic", "model": chosen_model, "text": text.strip()}

    # Default: Gemini (uses company's key if provided, otherwise platform fallback key)
    from google import genai
    from google.genai import types

    key = api_key or get_settings()["google_api_key"]
    if not key:
        raise RuntimeError("No Gemini API key configured.")
    client = genai.Client(api_key=key)
    chosen_model = model or "gemini-3.5-flash-lite"
    full_prompt = f"{system}\n\n{prompt}" if system else prompt
    cfg_obj = types.GenerateContentConfig(response_mime_type="application/json") if json_mode else None
    resp = client.models.generate_content(model=chosen_model, contents=full_prompt, config=cfg_obj)
    return {"provider": "gemini", "model": chosen_model, "text": (resp.text or "").strip()}


def generate_text_with_image(org_id: str, prompt: str, image_bytes: bytes, system: str = "") -> dict[str, Any]:
    """Run a multimodal completion using the latest shared screen or webcam JPEG."""
    from google import genai
    from google.genai import types

    cfg = get_ai_config(org_id)
    key = (cfg.get("api_key") or "").strip() if (cfg.get("provider") or "").lower() == "gemini" else ""
    key = key or get_settings()["google_api_key"]
    if not key:
        raise RuntimeError("No Gemini API key configured for vision.")
    client = genai.Client(api_key=key)
    chosen_model = (cfg.get("model") or "").strip() if (cfg.get("provider") or "").lower() == "gemini" else ""
    chosen_model = chosen_model or "gemini-3.5-flash-lite"
    full_prompt = f"{system}\n\n{prompt}" if system else prompt
    resp = client.models.generate_content(
        model=chosen_model,
        contents=[full_prompt, types.Part.from_bytes(data=image_bytes, mime_type="image/jpeg")],
    )
    return {"provider": "gemini", "model": chosen_model, "text": (resp.text or "").strip()}


def generate_with_tools(
    org_id: str,
    message: str,
    system: str = "",
    actor_role: str = "member",
    actor: str = "user",
) -> dict[str, Any]:
    """Provider-neutral tool calling across OpenAI, Anthropic, and Gemini using the Unified Tool Registry."""
    import json
    from .mcp_registry import dispatch_provider_tool, get_provider_neutral_tools

    cfg = get_ai_config(org_id)
    provider = (cfg.get("provider") or "gemini").lower()
    model = (cfg.get("model") or "").strip()
    api_key = (cfg.get("api_key") or "").strip()
    base_url = (cfg.get("base_url") or "").strip()
    tools = get_provider_neutral_tools(org_id)
    sys_prompt = system or (
        "You are Alex, AVTARA's enterprise AI coordinator. Use your tools to query Salesforce, Uniware, SAP, "
        "Company Website, and MCP/OpenAPI plugins. Always cite source systems and timestamps, and propose approvals for writes."
    )
    tools_used: list[str] = []
    approvals: list[dict[str, Any]] = []

    def _run_tool(tname: str, targs: dict[str, Any]) -> str:
        tools_used.append(tname)
        try:
            res = dispatch_provider_tool(org_id, tname, targs, actor_role=actor_role, actor=actor)
            if isinstance(res, dict) and res.get("status") == "approval_required" and isinstance(res.get("approval"), dict):
                approvals.append(res["approval"])
            elif isinstance(res, dict) and tname == "propose_enterprise_write" and res.get("id"):
                approvals.append(res)
            return json.dumps(res, ensure_ascii=False)
        except Exception as exc:
            return json.dumps({"ok": False, "error": str(exc)})

    if provider == "openai":
        if not api_key:
            raise RuntimeError("OpenAI API key is not configured.")
        from openai import OpenAI

        client = OpenAI(api_key=api_key, base_url=base_url or None)
        chosen_model = model or "gpt-4o-mini"
        oai_tools = [{"type": "function", "function": t} for t in tools]
        msgs: list[dict[str, Any]] = [{"role": "system", "content": sys_prompt}, {"role": "user", "content": message}]
        for _ in range(4):
            resp = client.chat.completions.create(model=chosen_model, messages=msgs, tools=oai_tools)
            msg = resp.choices[0].message
            if not msg.tool_calls:
                return {
                    "ok": True,
                    "action": "provider_tool_chat",
                    "provider": "openai",
                    "model": chosen_model,
                    "tools_used": tools_used,
                    "enterprise_approvals": approvals,
                    "reply": (msg.content or "").strip() or "Done.",
                }
            msgs.append({"role": "assistant", "content": msg.content or "", "tool_calls": [tc.model_dump() for tc in msg.tool_calls]})
            for tc in msg.tool_calls:
                targs = json.loads(tc.function.arguments or "{}")
                msgs.append({"role": "tool", "tool_call_id": tc.id, "content": _run_tool(tc.function.name, targs)})
        return {"ok": True, "action": "provider_tool_chat", "provider": "openai", "model": chosen_model, "tools_used": tools_used, "enterprise_approvals": approvals, "reply": "Completed tool calls."}

    if provider == "anthropic":
        if not api_key:
            raise RuntimeError("Anthropic API key is not configured.")
        import anthropic

        client = anthropic.Anthropic(api_key=api_key)
        chosen_model = model or "claude-sonnet-4-20250514"
        ant_tools = [{"name": t["name"], "description": t["description"], "input_schema": t["parameters"]} for t in tools]
        msgs_ant: list[dict[str, Any]] = [{"role": "user", "content": message}]
        for _ in range(4):
            resp = client.messages.create(model=chosen_model, max_tokens=1024, system=sys_prompt, tools=ant_tools, messages=msgs_ant)
            uses = [b for b in resp.content if getattr(b, "type", "") == "tool_use"]
            if not uses:
                txt = "".join(getattr(b, "text", "") for b in resp.content if getattr(b, "type", "") == "text").strip()
                return {
                    "ok": True,
                    "action": "provider_tool_chat",
                    "provider": "anthropic",
                    "model": chosen_model,
                    "tools_used": tools_used,
                    "enterprise_approvals": approvals,
                    "reply": txt or "Done.",
                }
            msgs_ant.append({"role": "assistant", "content": [b.model_dump() for b in resp.content]})
            tool_results = []
            for u in uses:
                tool_results.append({"type": "tool_result", "tool_use_id": u.id, "content": _run_tool(u.name, dict(u.input or {}))})
            msgs_ant.append({"role": "user", "content": tool_results})
        return {"ok": True, "action": "provider_tool_chat", "provider": "anthropic", "model": chosen_model, "tools_used": tools_used, "enterprise_approvals": approvals, "reply": "Completed tool calls."}

    # Gemini fallback via ADK runner
    from .adk_runner import run_adk_chat

    return run_adk_chat(org_id, message)
