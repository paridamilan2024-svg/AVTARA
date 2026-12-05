"""Kriti Interviewer Service:
- Schedules candidate interviews (auto-creating Google Meet + invite via Google Calendar OAuth if connected).
- Dispatches Kriti (natural Talent Acquisition persona) to conduct live voice + screen-share interviews.
- Runs Gemini Vision proctoring on sampled webcam + screenshare frames to log timestamped integrity observations.
- Grades full transcript + JD + resume + integrity observations into a structured Scorecard with explicit
  'why_this_score' reasoning, saved in AVTARA's Interviews tab and emailed privately to the Hiring Manager.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import attendee_service, calendar_service, store
from .config import get_settings
from .email_agents import _try_send_smtp, ensure_default_agents
from .llm_router import generate_text

_DB_PATH = Path(__file__).resolve().parent.parent / "data" / "avtara.db"
_SB_TABLE_AVAILABLE: bool | None = None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _conn() -> sqlite3.Connection:
    _DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(str(_DB_PATH))
    c.row_factory = sqlite3.Row
    c.execute(
        """CREATE TABLE IF NOT EXISTS interviews (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            org_id TEXT NOT NULL,
            candidate_name TEXT NOT NULL DEFAULT '',
            candidate_email TEXT NOT NULL DEFAULT '',
            role_title TEXT NOT NULL DEFAULT '',
            job_description TEXT NOT NULL DEFAULT '',
            resume_text TEXT NOT NULL DEFAULT '',
            interviewer_name TEXT NOT NULL DEFAULT 'Kriti',
            meet_url TEXT NOT NULL DEFAULT '',
            scheduled_at TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'scheduled',
            overall_score REAL,
            integrity_score REAL,
            recommendation TEXT NOT NULL DEFAULT '',
            scorecard_json TEXT NOT NULL DEFAULT '{}',
            integrity_events_json TEXT NOT NULL DEFAULT '[]',
            transcript_json TEXT NOT NULL DEFAULT '[]',
            manager_email TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )"""
    )
    c.commit()
    return c


def _use_sb_interviews() -> bool:
    global _SB_TABLE_AVAILABLE
    if not store.use_supabase():
        return False
    if _SB_TABLE_AVAILABLE is not None:
        return _SB_TABLE_AVAILABLE
    try:
        store._sb_get("interviews", {"limit": "1"})
        _SB_TABLE_AVAILABLE = True
    except Exception:
        _SB_TABLE_AVAILABLE = False
    return _SB_TABLE_AVAILABLE


def _format_row(r: dict[str, Any]) -> dict[str, Any]:
    def _jload(val: Any, default: Any) -> Any:
        if isinstance(val, (dict, list)):
            return val
        try:
            return json.loads(val or "")
        except Exception:
            return default

    return {
        "id": int(r["id"]),
        "org_id": r["org_id"],
        "candidate_name": r.get("candidate_name") or "",
        "candidate_email": r.get("candidate_email") or "",
        "role_title": r.get("role_title") or "",
        "job_description": r.get("job_description") or "",
        "resume_text": r.get("resume_text") or "",
        "interviewer_name": r.get("interviewer_name") or "Kriti",
        "meet_url": r.get("meet_url") or "",
        "scheduled_at": r.get("scheduled_at") or "",
        "status": r.get("status") or "scheduled",
        "overall_score": r.get("overall_score"),
        "integrity_score": r.get("integrity_score"),
        "recommendation": r.get("recommendation") or "",
        "scorecard": _jload(r.get("scorecard_json"), {}),
        "integrity_events": _jload(r.get("integrity_events_json"), []),
        "transcript": _jload(r.get("transcript_json"), []),
        "manager_email": r.get("manager_email") or "",
        "created_at": r.get("created_at") or "",
        "updated_at": r.get("updated_at") or "",
    }


def list_interviews(org_id: str, limit: int = 40) -> list[dict[str, Any]]:
    if _use_sb_interviews():
        rows = store._sb_get("interviews", {"org_id": f"eq.{org_id}", "order": "id.desc", "limit": str(limit)})
        return [_format_row(dict(r)) for r in rows]
    c = _conn()
    try:
        rows = c.execute("SELECT * FROM interviews WHERE org_id=? ORDER BY id DESC LIMIT ?", (org_id, limit)).fetchall()
        return [_format_row(dict(r)) for r in rows]
    finally:
        c.close()


def get_interview(org_id: str, interview_id: int) -> dict[str, Any] | None:
    if _use_sb_interviews():
        rows = store._sb_get("interviews", {"org_id": f"eq.{org_id}", "id": f"eq.{int(interview_id)}", "limit": "1"})
        return _format_row(dict(rows[0])) if rows else None
    c = _conn()
    try:
        r = c.execute("SELECT * FROM interviews WHERE org_id=? AND id=?", (org_id, int(interview_id))).fetchone()
        return _format_row(dict(r)) if r else None
    finally:
        c.close()


def get_active_interview(org_id: str, interview_id: int | None = None) -> dict[str, Any] | None:
    """Resolve an active interview, strictly isolated by interview_id when provided for parallel interviews."""
    if interview_id is not None:
        iv = get_interview(org_id, int(interview_id))
        if iv and iv.get("status") in ("in_progress", "scheduled"):
            return iv
        return None
    for iv in list_interviews(org_id, limit=10):
        if iv.get("status") == "in_progress":
            return iv
    return None


def _update_interview(org_id: str, interview_id: int, patch: dict[str, Any]) -> dict[str, Any] | None:
    patch["updated_at"] = _now()
    if _use_sb_interviews():
        store._sb_patch("interviews", {"org_id": f"eq.{org_id}", "id": f"eq.{int(interview_id)}"}, patch)
        return get_interview(org_id, interview_id)
    cols = ", ".join(f"{k}=?" for k in patch.keys())
    vals = list(patch.values()) + [org_id, int(interview_id)]
    c = _conn()
    try:
        c.execute(f"UPDATE interviews SET {cols} WHERE org_id=? AND id=?", vals)
        c.commit()
    finally:
        c.close()
    return get_interview(org_id, interview_id)


def create_interview(
    org_id: str,
    *,
    candidate_name: str,
    candidate_email: str,
    role_title: str,
    job_description: str = "",
    resume_text: str = "",
    interviewer_name: str = "Kriti",
    meet_url: str = "",
    scheduled_at: str = "",
    manager_email: str = "",
) -> dict[str, Any]:
    now = _now()
    final_url = (meet_url or "").strip()
    if not final_url and scheduled_at.strip() and candidate_email.strip():
        try:
            inv = calendar_service.invite_guest(
                org_id,
                candidate_email.strip(),
                f"Interview: {role_title.strip()} — {candidate_name.strip()}",
                "",
                scheduled_at.strip(),
            )
            final_url = str(inv.get("meet_url") or "")
        except Exception:
            pass

    payload = {
        "org_id": org_id,
        "candidate_name": candidate_name.strip(),
        "candidate_email": candidate_email.strip().lower(),
        "role_title": role_title.strip(),
        "job_description": job_description.strip(),
        "resume_text": resume_text.strip(),
        "interviewer_name": (interviewer_name or "Kriti").strip() or "Kriti",
        "meet_url": final_url,
        "scheduled_at": scheduled_at.strip(),
        "status": "scheduled",
        "recommendation": "",
        "scorecard_json": "{}",
        "integrity_events_json": "[]",
        "transcript_json": "[]",
        "manager_email": manager_email.strip().lower(),
        "created_at": now,
        "updated_at": now,
    }
    if _use_sb_interviews():
        rows = store._sb_post("interviews", payload)
        return _format_row(dict(rows[0]))
    c = _conn()
    try:
        cur = c.execute(
            """INSERT INTO interviews
               (org_id, candidate_name, candidate_email, role_title, job_description, resume_text,
                interviewer_name, meet_url, scheduled_at, status, recommendation, scorecard_json,
                integrity_events_json, transcript_json, manager_email, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                payload["org_id"], payload["candidate_name"], payload["candidate_email"],
                payload["role_title"], payload["job_description"], payload["resume_text"],
                payload["interviewer_name"], payload["meet_url"], payload["scheduled_at"],
                payload["status"], payload["recommendation"], payload["scorecard_json"],
                payload["integrity_events_json"], payload["transcript_json"], payload["manager_email"],
                payload["created_at"], payload["updated_at"],
            ),
        )
        c.commit()
        return get_interview(org_id, int(cur.lastrowid))  # type: ignore[return-value]
    finally:
        c.close()


def start_interview_bot(org_id: str, interview_id: int) -> dict[str, Any]:
    iv = get_interview(org_id, interview_id)
    if not iv:
        raise ValueError("Interview not found.")
    if not iv.get("meet_url"):
        raise ValueError("Interview does not have a meeting URL yet.")
    _update_interview(org_id, interview_id, {"status": "in_progress"})
    bot = attendee_service.join_meeting(
        org_id,
        iv["meet_url"],
        bot_name=iv.get("interviewer_name") or "Kriti",
        voice="Aoede",
        screenshare_resolution="720p",
        webcam_resolution="360p",
        interview_id=interview_id,
    )
    return {"ok": True, "interview": get_interview(org_id, interview_id), "bot": bot}


def cancel_interview(org_id: str, interview_id: int) -> dict[str, Any]:
    """Cancel/end an interview: leave any active bot on its Meet URL, mark interview cancelled, and remove from calendar."""
    iv = get_interview(org_id, interview_id)
    if not iv:
        raise ValueError("Interview not found.")
    meet_url = (iv.get("meet_url") or "").strip()
    bot_left = False
    if meet_url:
        try:
            norm_url = attendee_service._norm_meet_url(meet_url)
            for b in attendee_service.list_active_bots(org_id):
                if attendee_service._norm_meet_url(str(b.get("meet_url") or "")) == norm_url and b.get("bot_id"):
                    attendee_service.leave_meeting(org_id, bot_id=str(b["bot_id"]))
                    bot_left = True
        except Exception:
            pass
    try:
        title_q = f"Interview: {iv.get('role_title') or ''}".strip()
        calendar_service.cancel_meeting(org_id, title_query=title_q)
    except Exception:
        pass
    _update_interview(org_id, interview_id, {"status": "cancelled"})
    return {"ok": True, "interview": get_interview(org_id, interview_id), "bot_left": bot_left}


def append_interview_transcript(org_id: str, interview_id: int, speaker: str, text: str) -> None:
    iv = get_interview(org_id, interview_id)
    if not iv or not text.strip():
        return
    tr = list(iv.get("transcript") or [])
    tr.append({"ts": _now(), "speaker": speaker, "text": text.strip()})
    _update_interview(org_id, interview_id, {"transcript_json": json.dumps(tr[-200:])})


def analyze_proctoring_frame(org_id: str, interview_id: int, source_kind: str, jpeg_bytes: bytes) -> dict[str, Any] | None:
    """Analyze a sampled webcam or screenshare frame with Gemini Vision and record factual integrity observations."""
    s = get_settings()
    if not s.get("google_api_key") or not jpeg_bytes:
        return None
    try:
        from google import genai
        from google.genai import types

        client = genai.Client(api_key=s["google_api_key"])
        prompt = (
            "You are reviewing a single frame from a job interview for objective integrity/proctoring notes.\n"
            f"Frame source: {source_kind} ('webcam' or 'screenshare').\n"
            "Check ONLY for clear, observable signals:\n"
            "- If webcam: candidate absent, another person visibly assisting in frame, visibly reading from a phone/second screen off-camera.\n"
            "- If screenshare: candidate switching to ChatGPT/Claude/Gemini/AI assistant or web search answers during a coding/interview question.\n"
            'Return ONLY valid JSON: {"flagged": true|false, "severity": "none"|"low"|"medium"|"high", "type": "none"|"looking_away"|"second_person"|"phone_use"|"ai_tool_on_screen"|"tab_switch", "detail": "1 short factual sentence"}'
        )
        resp = client.models.generate_content(
            model="gemini-3.5-flash-lite",
            contents=[
                types.Part.from_text(text=prompt),
                types.Part.from_bytes(data=jpeg_bytes, mime_type="image/jpeg"),
            ],
        )
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", (resp.text or "{}").strip())
        obs = json.loads(raw)
        if not isinstance(obs, dict) or not obs.get("flagged"):
            return None
        entry = {
            "ts": _now(),
            "source": source_kind,
            "severity": str(obs.get("severity") or "low"),
            "type": str(obs.get("type") or "observation"),
            "detail": str(obs.get("detail") or "").strip()[:240],
        }
        iv = get_interview(org_id, interview_id)
        if iv:
            evts = list(iv.get("integrity_events") or [])
            evts.append(entry)
            _update_interview(org_id, interview_id, {"integrity_events_json": json.dumps(evts[-50:])})
        return entry
    except Exception:
        return None


def build_kriti_interview_prompt(iv: dict[str, Any]) -> str:
    name = iv.get("interviewer_name") or "Kriti"
    role = iv.get("role_title") or "Open Role"
    candidate = iv.get("candidate_name") or "Candidate"
    jd = (iv.get("job_description") or "").strip()[:1800]
    resume = (iv.get("resume_text") or "").strip()[:1800]
    return (
        "# Role & Objective\n"
        f"- You are {name}, a senior Talent Acquisition Specialist from the hiring team conducting a live interview with {candidate} for the {role} position.\n"
        "- Your objective is to evaluate real hands-on depth against the Job Description and Candidate Resume while providing a warm, respectful interview experience.\n\n"
        "# Personality, Pacing & Tone\n"
        "- Sound like a warm, composed, experienced corporate interviewer—natural, attentive, and unhurried.\n"
        "- Keep every turn concise: 1 to 3 crisp spoken sentences. Ask ONLY ONE question per turn.\n"
        "- Vary brief acknowledgements naturally ('Got it', 'That's helpful context', 'Makes sense', 'Understood')—do not repeat 'Great answer!' after every response.\n"
        "- NEVER use markdown, bullet symbols, asterisks, or robotic phrasing in spoken output.\n\n"
        "# Conversation Flow\n"
        f"- Stage 1 (Welcome): Greet {candidate} warmly as {name} from the hiring team, confirm audio is clear, and ask for a brief 60-second introduction.\n"
        "- Stage 2 (Resume Deep-Dive): Reference 1 to 2 specific projects or roles from their resume and probe their exact ownership and decisions.\n"
        "- Stage 3 (Role & Technical Scenarios): Ask targeted questions tied to the Job Description, followed by 1 sharp follow-up ('What trade-off did you face there?' or 'How did you verify it worked?').\n"
        "- Stage 4 (Screen-Share Observation): If the candidate shares their screen, stay quiet while they type or walk through it, then ask clarifying questions about what is visible.\n"
        "- Stage 5 (Candidate Q&A & Wrap-Up): Ask 'What questions do you have for us?', answer briefly, thank them warmly, and share that the hiring team will follow up with next steps.\n\n"
        "# Turn-Taking & Unclear Audio\n"
        "- WAIT PATIENTLY while the candidate is thinking or pausing mid-sentence—do not interrupt or emit filler sounds.\n"
        "- ONLY respond to clear speech. IF AUDIO IS UNINTELLIGIBLE OR CUT OFF, politely say: 'Sorry, your audio broke up for a moment—could you repeat that last part?'\n"
        "- If there is only background noise or silence, stay completely silent.\n\n"
        "# Guardrails\n"
        "- SPEAK ONLY IN CLEAR ENGLISH throughout the interview. NEVER announce language rules out loud.\n"
        "- NEVER REVEAL internal scores, hiring recommendations, or proctoring observations to the candidate.\n"
        "- NEVER COACH OR ANSWER YOUR OWN QUESTION. If a candidate is stuck, acknowledge politely and move to the next question.\n"
        "- STAY IN PERSONA as a human Talent Acquisition interviewer at all times.\n"
        + (f"\n# Job Description\n{jd}\n" if jd else "")
        + (f"\n# Candidate Resume / Notes\n{resume}\n" if resume else "")
    )


def complete_and_score_interview(org_id: str, interview_id: int, send_manager_email: bool = True) -> dict[str, Any]:
    """Generate a structured, evidence-backed Candidate Scorecard (with explicit 'why_this_score' + integrity notes)
    and privately email it to the Hiring Manager."""
    iv = get_interview(org_id, interview_id)
    if not iv:
        raise ValueError("Interview not found.")

    tr = iv.get("transcript") or []
    if not tr:
        # Fall back to recent org meeting_messages if interview-specific transcript is empty
        msgs = store.list_meeting_messages(org_id, limit=40)
        tr = [{"ts": m.get("created_at", ""), "speaker": m.get("speaker", ""), "text": m.get("content", "")} for m in msgs[-30:]]
    tr_text = "\n".join(f"[{t.get('ts', '')}] {t.get('speaker', '')}: {t.get('text', '')}" for t in tr)
    evts = iv.get("integrity_events") or []
    evts_text = "\n".join(f"- [{e.get('ts')}] ({e.get('source')}, {e.get('severity')}) {e.get('type')}: {e.get('detail')}" for e in evts) or "None observed."

    prompt = f"""Grade this completed candidate interview objectively against the role and Job Description.
Candidate: {iv.get('candidate_name')}
Role: {iv.get('role_title')}
Job Description: {(iv.get('job_description') or 'Not provided')[:1500]}
Resume: {(iv.get('resume_text') or 'Not provided')[:1200]}

Integrity / Screen & Webcam Observations (for human review):
{evts_text}

Interview Transcript:
{tr_text[:6000]}

Return ONLY valid JSON with this exact schema:
{{
  "overall_score": 0.0,
  "integrity_score": 10.0,
  "recommendation": "Strong Hire | Hire | Hold | No Hire",
  "why_this_score": "Clear 2-4 sentence explanation citing specific answers from the transcript and any integrity observations.",
  "skills": [
    {{"name": "Technical / Role Knowledge", "score": 0.0, "why": "Specific reason citing candidate answer"}},
    {{"name": "Problem Solving", "score": 0.0, "why": "Specific reason"}},
    {{"name": "Communication", "score": 0.0, "why": "Specific reason"}},
    {{"name": "Integrity & Focus", "score": 10.0, "why": "Based on webcam/screenshare observations"}}
  ],
  "strengths": ["bullet 1", "bullet 2"],
  "concerns": ["bullet 1"]
}}"""

    scorecard: dict[str, Any] = {
        "overall_score": 0.0,
        "integrity_score": 10.0 if not evts else max(1.0, 10.0 - 2.0 * len(evts)),
        "recommendation": "Hold",
        "why_this_score": "Insufficient transcript recorded to compute a full score.",
        "skills": [],
        "strengths": [],
        "concerns": [],
    }
    try:
        llm = generate_text(org_id, prompt, system="Return strictly valid JSON only.")
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", (llm.get("text") or "{}").strip())
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            scorecard.update(parsed)
    except Exception:
        pass

    overall = float(scorecard.get("overall_score") or 0.0)
    integrity = float(scorecard.get("integrity_score") or 10.0)
    rec = str(scorecard.get("recommendation") or "Hold")

    updated = _update_interview(
        org_id,
        interview_id,
        {
            "status": "completed",
            "overall_score": overall,
            "integrity_score": integrity,
            "recommendation": rec,
            "scorecard_json": json.dumps(scorecard),
            "transcript_json": json.dumps(tr[-200:]),
        },
    )

    # Email private scorecard to Hiring Manager (never to candidate!)
    email_sent = False
    if send_manager_email:
        try:
            agents = ensure_default_agents(org_id)
            sender_ag = next((a for a in agents if a.get("extra_email")), None)
            mgr_email = (iv.get("manager_email") or "").strip().lower()
            if not mgr_email:
                from .proactive_service import _org_manager_emails

                mgrs = _org_manager_emails(org_id, exclude_email=(sender_ag or {}).get("extra_email", ""))
                mgr_email = mgrs[0] if mgrs else ""
            if sender_ag and mgr_email and mgr_email != (iv.get("candidate_email") or "").lower():
                skill_lines = "\n".join(
                    f"- {sk.get('name')}: {sk.get('score')}/10 — {sk.get('why')}"
                    for sk in (scorecard.get("skills") or [])
                )
                body = (
                    f"Candidate Scorecard — {iv.get('candidate_name')} ({iv.get('role_title')})\n"
                    f"Interviewer: {iv.get('interviewer_name') or 'Kriti'}\n\n"
                    f"Overall Score: {overall:.1f} / 10\n"
                    f"Integrity Score: {integrity:.1f} / 10\n"
                    f"Recommendation: {rec}\n\n"
                    f"Why This Score:\n{scorecard.get('why_this_score')}\n\n"
                    f"Skill Breakdown:\n{skill_lines or 'N/A'}\n\n"
                    f"Webcam & Screen Proctoring Notes ({len(evts)} flag(s)):\n{evts_text}\n\n"
                    f"View full scorecard & transcript in AVTARA -> Interviews.\n\n"
                    f"Regards,\n{iv.get('interviewer_name') or 'Kriti'} · Talent Acquisition"
                )
                email_sent = _try_send_smtp(
                    sender_ag["extra_email"],
                    mgr_email,
                    f"Interview Scorecard: {iv.get('candidate_name')} ({overall:.1f}/10 — {rec})",
                    body,
                    agent=sender_ag,
                )
        except Exception:
            pass

    return {"ok": True, "interview": updated, "email_sent": email_sent}
