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
