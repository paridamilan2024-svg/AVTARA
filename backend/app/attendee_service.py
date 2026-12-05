"""Self-hosted Attendee meeting bot client for AVTARA (Google Meet, Zoom, Teams)
with 2-way audio, speaker-attributed webhooks, and in-meeting screenshare capture.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Any

from .config import get_settings

# Per-org active bots (supports multiple concurrent meetings per company)
# Per-org active bots (supports multiple concurrent meetings per company, backed by durable store)
_ORG_BOTS: dict[str, dict[str, Any]] = {}
_ORG_BOTS_MAP: dict[str, dict[str, dict[str, Any]]] = {}
_JOIN_LOCK = threading.Lock()
_RECENT_JOINS: dict[str, float] = {}


def _save_durable_bot(org_id: str, state: dict[str, Any]) -> None:
    try:
        from . import store

        if not store.use_supabase() or not state.get("bot_id"):
            return
        store._sb_post(
            "org_learned_rules",
            {
                "org_id": org_id,
                "category": "active_bot_session",
                "rule_text": json.dumps(state),
                "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            },
        )
    except Exception:
        pass


def _delete_durable_bot(org_id: str, bot_id: str) -> None:
    try:
        from . import store

        if not store.use_supabase() or not bot_id:
            return
        rows = store._sb_get("org_learned_rules", {"org_id": f"eq.{org_id}", "category": "eq.active_bot_session", "limit": "20"})
        for r in rows:
            if bot_id in str(r.get("rule_text") or ""):
                store._sb_delete("org_learned_rules", {"id": f"eq.{r['id']}"})
    except Exception:
        pass


def _load_durable_bots(org_id: str) -> list[dict[str, Any]]:
    try:
        from . import store

        if not store.use_supabase():
            return []
        rows = store._sb_get("org_learned_rules", {"org_id": f"eq.{org_id}", "category": "eq.active_bot_session", "order": "id.desc", "limit": "10"})
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        for r in rows:
            try:
                st = json.loads(r.get("rule_text") or "{}")
                bid = str(st.get("bot_id") or "")
                if bid and bid not in seen:
                    seen.add(bid)
                    out.append(st)
            except Exception:
                continue
        return out
    except Exception:
        return []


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


_ACTIVE_BOT_STATES = {"ready", "joining", "joined_not_recording", "joined_recording", "waiting_room"}


def _norm_meet_url(url: str) -> str:
    return (url or "").strip().rstrip("/").lower()


def join_meeting(
    org_id: str,
    meet_url: str,
    bot_name: str = "Alex (AVTARA)",
    voice: str = "Aoede",
    screenshare_resolution: str = "720p",
    webcam_resolution: str = "360p",
    interview_id: int | None = None,
) -> dict[str, Any]:
    """Dispatch an Attendee bot to join a Meet/Zoom/Teams call (strictly 1 active bot per meeting URL)."""
    clean_url = (meet_url or "").strip()
    if not clean_url:
        raise RuntimeError("Meeting URL is required.")

    target_norm = _norm_meet_url(clean_url)
    lock_key = f"{org_id}:{target_norm}"
    with _JOIN_LOCK:
        now_ts = time.monotonic()
        last_ts = _RECENT_JOINS.get(lock_key, 0.0)
        cur = _ORG_BOTS.get(org_id) or {}
        if (now_ts - last_ts) < 12.0 and _norm_meet_url(cur.get("meet_url", "")) == target_norm and cur.get("bot_id"):
            return {**cur, "deduplicated": True}

        # Check Attendee for a live bot on this exact meeting URL, and enforce max concurrent bots per org.
        max_bots = max(1, int(os.getenv("MAX_CONCURRENT_BOTS_PER_ORG", "4")))
        active_other_count = 0
        try:
            existing_list = (_request("GET", "/api/v1/bots") or {}).get("results") or []
            now_utc = datetime.now(timezone.utc)
            for b in existing_list:
                b_state = str(b.get("state") or "").lower()
                if b_state not in _ACTIVE_BOT_STATES:
                    continue
                b_url = _norm_meet_url(str(b.get("meeting_url") or ""))
                if b_url != target_norm:
                    if b.get("id") in (_ORG_BOTS_MAP.get(org_id) or {}):
                        active_other_count += 1
                    continue
                if b_state in ("joining", "ready"):
                    ev_ts = str(b.get("created_at") or "")
                    evs = b.get("events") or []
                    if evs and isinstance(evs[-1], dict) and evs[-1].get("created_at"):
                        ev_ts = str(evs[-1].get("created_at") or ev_ts)
                    stale = True
                    if ev_ts:
                        try:
                            age = (now_utc - datetime.fromisoformat(ev_ts.replace("Z", "+00:00"))).total_seconds()
                            stale = age > 45
                        except Exception:
                            stale = True
                    if stale and b.get("id"):
                        try:
                            _request("POST", f"/api/v1/bots/{b['id']}/leave", {})
                        except Exception:
                            pass
                        continue
                state = {
                    "bot_id": b.get("id"),
                    "meet_url": clean_url,
                    "status": b_state,
                    "screenshare_capture": True,
                    "deduplicated": True,
                }
                _ORG_BOTS[org_id] = state
                if b.get("id"):
                    _ORG_BOTS_MAP.setdefault(org_id, {})[str(b["id"])] = state
                _RECENT_JOINS[lock_key] = now_ts
                return state
        except Exception:
            pass

        if active_other_count >= max_bots:
            raise RuntimeError(
                f"Maximum {max_bots} concurrent meetings reached for this workspace. Please end one active call before joining another."
            )

        pub = _public_base()
        ws_base = pub.replace("https://", "wss://").replace("http://", "ws://")
        q_org = urllib.parse.quote(org_id)
        q_voice = urllib.parse.quote((voice or "Aoede").strip())
        session_id = hashlib.sha256(f"{org_id}:{target_norm}:{time.time()}".encode("utf-8")).hexdigest()[:12]
        q_sid = urllib.parse.quote(session_id)
        # Signed per-org token so only this bot session can feed this org's websockets/webhook
        from .auth import create_bot_token

        q_tok = urllib.parse.quote(create_bot_token(org_id))
        iv_qs = f"&interview_id={int(interview_id)}" if interview_id is not None else ""

        payload = {
            "meeting_url": clean_url,
            "bot_name": (bot_name or "Alex (AVTARA)").strip(),
            "recording_settings": {"format": "none"},
            "voice_agent_settings": {"reserve_resources": True},
            "websocket_settings": {
                "audio": {
                    "url": f"{ws_base}/ws/attendee?org_id={q_org}&session_id={q_sid}&voice={q_voice}&token={q_tok}{iv_qs}",
                    "sample_rate": 16000,
                },
                "per_participant_video": {
                    "url": f"{ws_base}/ws/attendee-video?org_id={q_org}&session_id={q_sid}&token={q_tok}{iv_qs}",
                    "webcam_resolution": webcam_resolution,
                    "screenshare_resolution": screenshare_resolution,
                },
            },
            "webhooks": [
                {
                    "url": f"{pub}/api/attendee/webhook?org_id={q_org}&session_id={q_sid}&token={q_tok}{iv_qs}",
                    "triggers": ["transcript.update", "participant_events.join_leave"],
                }
            ],
        }
        data = _request("POST", "/api/v1/bots", payload)
        state = {
            "bot_id": data.get("id"),
            "session_id": session_id,
            "interview_id": int(interview_id) if interview_id is not None else None,
            "meet_url": clean_url,
            "status": data.get("state", "joining"),
            "screenshare_capture": True,
        }
        _ORG_BOTS[org_id] = state
        if data.get("id"):
            _ORG_BOTS_MAP.setdefault(org_id, {})[str(data["id"])] = state
            _save_durable_bot(org_id, state)
        _RECENT_JOINS[lock_key] = time.monotonic()
        return state


def leave_meeting(org_id: str, bot_id: str | None = None) -> dict[str, Any]:
    org_map = _ORG_BOTS_MAP.get(org_id) or {}
    target_id = (bot_id or "").strip() or (_ORG_BOTS.get(org_id) or {}).get("bot_id")
    if target_id:
        try:
            _request("POST", f"/api/v1/bots/{target_id}/leave", {})
        except Exception:
            pass
        org_map.pop(str(target_id), None)
        _delete_durable_bot(org_id, str(target_id))
    if org_map:
        latest = list(org_map.values())[-1]
        _ORG_BOTS[org_id] = latest
    else:
        _ORG_BOTS[org_id] = {"bot_id": None, "meet_url": "", "status": "idle", "screenshare_capture": False}
    return _ORG_BOTS[org_id]


def get_bot_status(org_id: str) -> dict[str, Any]:
    return _ORG_BOTS.get(org_id) or {"bot_id": None, "meet_url": "", "status": "idle", "screenshare_capture": False}
    cur = _ORG_BOTS.get(org_id)
    if cur and cur.get("bot_id"):
        return cur
    durable = _load_durable_bots(org_id)
    if durable:
        _ORG_BOTS[org_id] = durable[0]
        return durable[0]
    return cur or {"bot_id": None, "meet_url": "", "status": "idle", "screenshare_capture": False}


def get_active_bots(org_id: str) -> list[dict[str, Any]]:
    return list((_ORG_BOTS_MAP.get(org_id) or {}).values())
    in_mem = list((_ORG_BOTS_MAP.get(org_id) or {}).values())
    if in_mem:
        return in_mem
    return _load_durable_bots(org_id)
