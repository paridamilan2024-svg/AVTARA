"""Interactive Slack / Teams / Webhook Approval Dispatcher with Signed 1-Click Action Links."""
from __future__ import annotations

import json
import time
import urllib.request
from typing import Any

from .auth import _sign_claims, verify_session_token
from .config import get_settings
from .store import list_connectors


def create_webhook_action_token(
    org_id: str,
    task_id: int,
    plan_hash: str,
    approved: bool,
    actor: str = "slack-admin",
    ttl_seconds: int = 86400,
) -> str:
    now = int(time.time())
    return _sign_claims(
        {
            "purpose": "slack_task_action",
            "org_id": org_id,
            "task_id": int(task_id),
            "plan_hash": plan_hash,
            "approved": bool(approved),
            "sub": actor,
            "iat": now,
            "exp": now + ttl_seconds,
        }
    )


def verify_webhook_action_token(token: str, task_id: int) -> dict[str, Any]:
    claims = verify_session_token(token or "")
    if not claims or claims.get("purpose") != "slack_task_action":
        raise ValueError("Invalid or expired approval link.")
    if int(claims.get("task_id") or 0) != int(task_id):
        raise ValueError("Approval link does not match this task.")
    return claims


def build_slack_approval_payload(
    org_id: str,
    task_id: int,
    task_title: str,
    plan: dict[str, Any],
    proof_of_work: dict[str, Any],
    plan_hash: str,
    base_url: str = "",
) -> dict[str, Any]:
    root = (base_url or get_settings().get("public_base_url") or "http://localhost:8000").rstrip("/")
    tok_ok = create_webhook_action_token(org_id, task_id, plan_hash, True)
    tok_no = create_webhook_action_token(org_id, task_id, plan_hash, False)
    approve_url = f"{root}/api/tasks/{task_id}/webhook-act?token={tok_ok}"
    reject_url = f"{root}/api/tasks/{task_id}/webhook-act?token={tok_no}"

    checks_txt = " | ".join(proof_of_work.get("dry_run_checks") or [])
    video_rel = str(proof_of_work.get("video_url") or "")
    video_full = f"{root}{video_rel}" if video_rel.startswith("/") else video_rel
    summary_txt = (
        f"*AVTARA Approval Required:* {task_title}\n"
        f"• Method: {plan.get('recommended_method', 'Flow')} | Guardrails: {proof_of_work.get('guardrail_status', 'passed')}\n"
        f"• Proof: {checks_txt}\n"
        f"• Plan Hash: `{plan_hash[:12]}`"
        + (f"\n• Video Proof: {video_full}" if video_full else "")
    )
    elements: list[dict[str, Any]] = [
        {
            "type": "button",
            "text": {"type": "plain_text", "text": "✅ Approve & Execute"},
            "style": "primary",
            "url": approve_url,
        },
        {
            "type": "button",
            "text": {"type": "plain_text", "text": "❌ Reject"},
            "style": "danger",
            "url": reject_url,
        },
    ]
    if video_full:
        elements.append(
            {
                "type": "button",
                "text": {"type": "plain_text", "text": "▶ Watch Video Proof"},
                "url": video_full,
            }
        )
    return {
        "event": "task.pending_approval",
        "org_id": org_id,
        "task_id": task_id,
        "plan_hash": plan_hash,
        "approve_url": approve_url,
        "reject_url": reject_url,
        "video_url": video_full,
        "text": f"{summary_txt}\nApprove: {approve_url}\nReject: {reject_url}",
        "blocks": [
            {"type": "section", "text": {"type": "mrkdwn", "text": summary_txt}},
            {"type": "actions", "elements": elements},
        ],
    }


def dispatch_approval_webhooks(
    org_id: str,
    task_id: int,
    task_title: str,
    plan: dict[str, Any],
    proof_of_work: dict[str, Any],
    plan_hash: str,
    base_url: str = "",
) -> int:
    connectors = [c for c in list_connectors(org_id) if c.get("enabled", True) and c.get("url")]
    if not connectors:
        return 0
    payload = build_slack_approval_payload(org_id, task_id, task_title, plan, proof_of_work, plan_hash, base_url=base_url)
    body = json.dumps(payload).encode("utf-8")
    sent = 0
    from .config import validate_public_url

    for conn in connectors:
        try:
            safe_url = validate_public_url(conn["url"])
            req = urllib.request.Request(safe_url, data=body, headers={"Content-Type": "application/json"}, method="POST")
            urllib.request.urlopen(req, timeout=4)
            sent += 1
        except Exception:
            pass
    return sent
