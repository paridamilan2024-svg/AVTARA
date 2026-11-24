"""Self-hosted Attendee meeting bot client for AVTARA (Google Meet, Zoom, Teams)
with 2-way audio, speaker-attributed webhooks, and in-meeting screenshare capture.
"""
from __future__ import annotations

import json
import urllib.parse
import urllib.request
from typing import Any

from .config import get_settings

# Per-org active bot status
_ORG_BOTS: dict[str, dict[str, Any]] = {}


def _request(method: str, path: str, payload: dict | None = None) -> dict[str, Any]:
    s = get_settings()
    base = s["attendee_base_url"]
    key = s["attendee_api_key"]
    if not key:
        raise RuntimeError("ATTENDEE_API_KEY is not configured in .env")
    url = f"{base}{path}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        url,
        data=data,
        headers={
            "Authorization": f"Token {key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        method=method,
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        raw = resp.read().decode("utf-8")
        return json.loads(raw) if raw else {}


def _public_base() -> str:
    s = get_settings()
    if s["public_base_url"]:
        return s["public_base_url"]
    return "http://localhost:8000"


def join_meeting(
    org_id: str,
    meet_url: str,
    bot_name: str = "Alex (AVTARA)",
    voice: str = "Aoede",
    screenshare_resolution: str = "720p",
    webcam_resolution: str = "360p",
) -> dict[str, Any]:
    """Dispatch an Attendee bot to join a Meet/Zoom/Teams call with audio, speaker face webcam, and screenshare capture."""
    clean_url = (meet_url or "").strip()
    if not clean_url:
        raise RuntimeError("Meeting URL is required.")

    pub = _public_base()
    ws_base = pub.replace("https://", "wss://").replace("http://", "ws://")
    q_org = urllib.parse.quote(org_id)
    q_voice = urllib.parse.quote((voice or "Aoede").strip())

    payload = {
        "meeting_url": clean_url,
        "bot_name": (bot_name or "Alex (AVTARA)").strip(),
        "recording_settings": {"format": "none"},
        "voice_agent_settings": {"reserve_resources": True},
        "websocket_settings": {
            "audio": {
                "url": f"{ws_base}/ws/attendee?org_id={q_org}&voice={q_voice}",
                "sample_rate": 16000,
            },
            "per_participant_video": {
                "url": f"{ws_base}/ws/attendee-video?org_id={q_org}",
                "webcam_resolution": webcam_resolution,
                "screenshare_resolution": screenshare_resolution,
            },
        },
        "webhooks": [
            {
                "url": f"{pub}/api/attendee/webhook?org_id={q_org}",
                "triggers": ["transcript.update", "participant_events.join_leave"],
            }
        ],
    }
    data = _request("POST", "/api/v1/bots", payload)
    state = {
        "bot_id": data.get("id"),
        "meet_url": clean_url,
        "status": data.get("state", "joining"),
        "screenshare_capture": True,
    }
    _ORG_BOTS[org_id] = state
    return state


def leave_meeting(org_id: str) -> dict[str, Any]:
    cur = _ORG_BOTS.get(org_id) or {}
    bot_id = cur.get("bot_id")
    if bot_id:
        try:
            _request("POST", f"/api/v1/bots/{bot_id}/leave", {})
        except Exception:
            pass
    _ORG_BOTS[org_id] = {"bot_id": None, "meet_url": "", "status": "idle", "screenshare_capture": False}
    return _ORG_BOTS[org_id]


def get_bot_status(org_id: str) -> dict[str, Any]:
    return _ORG_BOTS.get(org_id) or {"bot_id": None, "meet_url": "", "status": "idle", "screenshare_capture": False}
