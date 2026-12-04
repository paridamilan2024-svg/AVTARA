"""Self-learning Auto-Skill Builder for AVTARA:
- Captures user corrections/preferences ("always...", "never...", "from now on...") into org_learned_rules immediately.
- Synthesizes reusable multi-step declarative Skill Playbooks from successful multi-tool runs and queues them for 1-click manager approval.
- Injects active approved skills into AVTARA's system prompt across Chat, Email, and Live Calls.
"""
from __future__ import annotations

import json
import re
from typing import Any

from .enterprise_connectors import list_enterprise_approvals, propose_enterprise_write
from .llm_router import generate_text
from .org_intelligence import list_learned_lessons, record_learned_lesson

_CORRECTION_RE = re.compile(
    r"\b(always|never|from now on|remember that|whenever i ask|make sure you always|don't ever|do not ever|every time i)\b",
    re.I,
)


def list_org_skills(org_id: str, limit: int = 30) -> dict[str, Any]:
    """Return active declarative skills and learned rules for an organization."""
    rows = list_learned_lessons(org_id, limit=limit)
    skills: list[dict[str, Any]] = []
    rules: list[dict[str, Any]] = []
    for r in rows:
        cat = str(r.get("category") or "").lower()
        txt = str(r.get("rule_text") or "").strip()
        if cat == "auto_skill":
            try:
                parsed = json.loads(txt)
                if isinstance(parsed, dict):
                    skills.append({"id": r.get("id"), "created_at": r.get("created_at"), **parsed})
                    continue
            except Exception:
                pass
            skills.append({"id": r.get("id"), "name": "Learned Skill", "summary": txt, "created_at": r.get("created_at")})
        else:
            rules.append({"id": r.get("id"), "category": cat or "rule", "rule_text": txt, "created_at": r.get("created_at")})
    return {"ok": True, "skills": skills, "rules": rules}


def format_active_skills_prompt(org_id: str) -> str:
    """Format approved auto-built skills and learned rules for injection into AVTARA's prompt."""
    data = list_org_skills(org_id, limit=25)
    skills = data.get("skills") or []
    rules = data.get("rules") or []
    if not skills and not rules:
        return ""
    lines: list[str] = ["\n\nLEARNED ORG SKILLS & RULES (follow these automatically):"]
    for sk in skills[:10]:
        name = sk.get("name") or "Skill"
        trig = sk.get("trigger") or ""
        steps = sk.get("steps") or []
        steps_str = " -> ".join(str(s) for s in steps[:6]) if isinstance(steps, list) else str(steps)
        guard = sk.get("guardrails") or ""
        lines.append(f"- Skill [{name}] (when: {trig}): {steps_str}" + (f" | Guardrail: {guard}" if guard else ""))
    for rl in rules[:10]:
        lines.append(f"- Rule ({rl.get('category')}): {rl.get('rule_text')}")
    return "\n".join(lines)


def activate_skill(org_id: str, skill_spec: dict[str, Any]) -> dict[str, Any]:
    """Persist an approved declarative skill playbook into org_learned_rules and invalidate cached ADK runner."""
    clean = {
        "name": str(skill_spec.get("name") or "Custom Skill").strip()[:80],
        "trigger": str(skill_spec.get("trigger") or "").strip()[:180],
        "steps": [str(s).strip() for s in (skill_spec.get("steps") or []) if str(s).strip()][:8],
        "tools": [str(t).strip() for t in (skill_spec.get("tools") or []) if str(t).strip()][:8],
        "guardrails": str(skill_spec.get("guardrails") or "").strip()[:200],
    }
    saved = record_learned_lesson(org_id, "auto_skill", json.dumps(clean))
    try:
        from . import adk_runner

        for k in [key for key in list(adk_runner._RUNNERS.keys()) if key[0] == org_id]:
            adk_runner._RUNNERS.pop(k, None)
    except Exception:
        pass
    return {"ok": True, "skill": clean, "record": saved}


def extract_and_propose_skill(
    org_id: str,
    user_message: str,
    assistant_reply: str,
    tools_used: list[str],
    actor: str = "system",
) -> dict[str, Any]:
    """Post-turn reflection:
    1) If the user stated a standing rule/preference, record it in org_learned_rules immediately.
    2) If a complex multi-tool workflow succeeded (2+ distinct tools), synthesize a reusable Skill Playbook and queue it for manager approval."""
    msg = (user_message or "").strip()
    if not msg or len(msg) < 12:
        return {"ok": True, "action": "noop"}

    # 1. Capture explicit user preference/correction immediately
    if _CORRECTION_RE.search(msg):
        existing_rules = {str(r.get("rule_text") or "").lower() for r in list_learned_lessons(org_id, limit=30)}
        try:
            llm = generate_text(
                org_id,
                f"Extract the reusable standing preference or rule from this user message in ONE concise imperative sentence (max 25 words). If there is no standing rule, return NONE.\n\nMessage: {msg[:800]}",
                system="Return only the concise 1-sentence rule or NONE.",
            )
            rule = (llm.get("text") or "").strip().strip('"')
            if rule and rule.upper() != "NONE" and rule.lower() not in existing_rules:
                rec = record_learned_lesson(org_id, "learned_rule", rule[:240])
                try:
                    from . import adk_runner

                    for k in [key for key in list(adk_runner._RUNNERS.keys()) if key[0] == org_id]:
                        adk_runner._RUNNERS.pop(k, None)
                except Exception:
                    pass
                return {"ok": True, "action": "learned_rule", "rule": rule, "record": rec}
        except Exception:
            pass

    # 2. Propose a reusable declarative Skill Playbook after multi-tool execution
    unique_tools = list(dict.fromkeys(t for t in (tools_used or []) if t and t not in ("get_current_datetime",)))
    if len(unique_tools) < 2:
        return {"ok": True, "action": "noop"}

    existing_pending = {
        str(a.get("target_id") or "").lower()
        for a in list_enterprise_approvals(org_id, limit=30)
        if a.get("status") == "pending" and a.get("operation") == "activate_auto_skill"
    }
    existing_skill_names = {
        str(s.get("name") or "").lower() for s in (list_org_skills(org_id, limit=30).get("skills") or [])
    }

    try:
        prompt = (
            "Convert this successful multi-step AI Employee task into a concise reusable declarative Skill Playbook JSON.\n"
            'Return ONLY valid JSON: {"name": "ShortSkillName", "trigger": "when user asks...", "steps": ["step 1", "step 2"], "tools": ["tool1", "tool2"], "guardrails": "any safety rule"}\n\n'
            f"User request: {msg[:600]}\n"
            f"Tools used: {', '.join(unique_tools[:8])}\n"
            f"Outcome summary: {(assistant_reply or '')[:500]}"
        )
        llm = generate_text(org_id, prompt, system="Return strictly valid JSON.")
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", (llm.get("text") or "{}").strip())
        spec = json.loads(raw)
        name = str(spec.get("name") or "").strip()
        if not name or name.lower() in existing_pending or name.lower() in existing_skill_names:
            return {"ok": True, "action": "duplicate_skipped"}
        ap = propose_enterprise_write(
            org_id,
            system_key="skills",
            operation="activate_auto_skill",
            target_id=name,
            summary=f"Activate auto-built skill '{name}' (trigger: {spec.get('trigger', '')[:80]})",
            payload={"skill": spec},
            requested_by=f"Alex Auto-Skill ({actor})",
        )
        return {"ok": True, "action": "skill_proposed", "approval_id": ap["id"], "skill": spec}
    except Exception:
        return {"ok": False, "action": "error"}
