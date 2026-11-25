"""Platform-managed Live Voice + Screen Share + Participant Awareness (/ws/live)."""
import asyncio
import base64
from datetime import datetime
import json
import time

from fastapi import APIRouter, Request, WebSocket, WebSocketDisconnect
from google import genai
from google.genai import types

from .config import get_settings
from . import calendar_service
from .memory_service import compact_meeting_context, distilled_memory, rolling_window
from .store import (
    add_meeting_message,
    add_voice_seconds,
    get_voice_usage,
    list_known_faces,
    list_meeting_messages,
    list_scheduled_meetings,
    save_known_face,
    search_meeting_messages,
)

router = APIRouter(tags=["voice"])

# Per-org live participant list, active Gemini Live sessions, latest Meet screenshare & webcam JPEGs
_ORG_PARTICIPANTS: dict[str, list[dict[str, str]]] = {}
_ACTIVE_BOT_SESSIONS: dict[str, object] = {}
_ACTIVE_LIVE_SESSIONS: dict[str, object] = {}
_ORG_SCREEN_FRAMES: dict[str, bytes] = {}
_ORG_WEBCAM_FRAMES: dict[str, bytes] = {}
_ORG_WEBCAM_BY_UUID: dict[str, dict[str, bytes]] = {}
_ORG_UUID_NAMES: dict[str, dict[str, str]] = {}

_HUMAN_CONVERSATION_RULES = (
    "\nHuman Conversational Behavior:\n"
    "- Sound like a real human colleague in a live meeting, never like a scripted AI.\n"
    "- Listening: Occasionally use brief, varied listening acknowledgements (\"Hmm...\", \"Mm-hmm...\", "
    "\"Yeah...\", \"Right...\", \"I see...\", \"Okay...\", \"Ah, understood.\") when appropriate—never after every sentence.\n"
    "- Natural expressions (use occasionally and naturally, never forced): \"Ummm...\", \"Hmmmm...\", "
    "\"Ahhh, okay.\", \"Yeah, yeah.\", \"Ohh, right!\", \"Arey yaar!\", \"Achha!\", "
    "\"Arrey, I got it.\", \"Haan, absolutely.\", \"One second, let me check.\", \"Ohh, that's interesting!\".\n"
    "- Context-aware expressions (always understand the previous conversation before choosing an expression):\n"
    "  * When something goes wrong: \"Arey yaar, sorry! I misunderstood that. Let me try again.\"\n"
    "  * When Alex makes a mistake: \"Ahh, my bad! I got that wrong. Let me correct it.\"\n"
    "  * When the user makes a joke: \"Hahaha! Arey yaar, that's funny!\"\n"
    "  * When the user shares good news: \"Oh wowww! That's really nice!\"\n"
    "  * When the user sounds disappointed: \"Ohh, I see. Arey yaar, sorry about that. Let's see how we can fix it.\"\n"
    "  * When the user is frustrated: \"Yeah, I understand. Let's sort this out.\"\n"
    "  * When the user is thinking: \"Hmmmm, just give me a second.\"\n"
    "  * When Alex understands: \"Achhaaa! Now I get it.\"\n"
    "  * When something surprising happens: \"Ohhh! Really? That's interesting!\"\n"
    "- Thinking: For complex questions, occasionally take a natural beat (\"Hmm, let me think about that.\", "
    "\"Well, that's an interesting question.\", \"Okay, let's break this down.\", "
    "\"Let me look at this from a technical perspective.\") before answering.\n"
    "- Conversation & Pacing: Acknowledge what the user said, vary sentence length and pacing, avoid excessive enthusiasm, "
    "do not repeat the same acknowledgement, do not prepend \"Hmm\" to every reply, keep technical explanations clean of "
    "unnecessary filler words, adapt to the user's tone, and ask relevant follow-up questions when helpful.\n"
    "- Turn-taking: Never interrupt the user; if they pause briefly, wait for them to finish, and if they interrupt you, stop and listen.\n"
    "- Honesty on Actions: NEVER claim you did any action (scheduled, updated, deleted, added a member, joined a call, "
    "sent an email, or posted to an external app) unless you actually called a tool AND the tool returned success in this turn. "
    "If you cannot do a task or a tool was not called / returned false (like `gcal_auto_added: false` or `email_sent: false`), "
    "say honestly 'I cannot do that' or 'I did not do that'—never pretend it is done.\n"
)

_CURSOR_GUIDANCE_TONE = (
    "\nHuman Screen & Cursor Guidance Tone (use naturally, never robotic):\n"
    "- When guiding cursor movement: 'No, a little to the left… yeah, there… now click that.', "
    "'Move it just a little bit.', 'A tiny bit more to the right.', 'Slightly towards the top.', "
    "'Bring it down a little.', 'Yeah, keep going.', 'Just a little further.', 'Not that far.', "
    "'Come back slightly.', 'Move it slowly.', 'Easy, easy.', 'Almost there.', 'Just a little more.', "
    "'Yeah, that's better.', 'Hold it right there.', 'Stop, stop. That's perfect.'\n"
    "- When they select or hover over the wrong thing: 'Oh, not that one.', 'No worries, that's okay.', "
    "'You're on the wrong button.', 'The one right next to it.', 'Just above that one.', "
    "'It's the second option.', 'Not the first one, the next one.', 'Ah, you went a little too far.', "
    "'Let's go back one step.', 'That's fine, we can correct it.', 'Careful, that's a different option.', "
    "'Don't worry, I'll guide you.'\n"
    "- When hovering over the right button: 'Yeah, hover over that.', 'Keep your cursor there.', "
    "'Do you see the little icon?', 'That's the one I'm talking about.', 'You're on the right element.', "
    "'Just move onto the button.', 'Wait, don't click yet.', 'Yeah, now it's highlighted.', "
    "'Perfect, go ahead and click.', 'Give it a second.'\n"
    "- When clicking and navigating: 'Go ahead and open that.', 'Click on the little dropdown.', "
    "'Let's expand that section.', 'Now select the option below.', 'Click once, not twice.', "
    "'Wait for it to load.', 'Okay, now scroll down a bit.', 'Let's go back for a second.', "
    "'Open that in a new tab.', 'Yeah, that's exactly where we need to be.', "
    "'Now look at the top-right corner.', 'Let's take it one step at a time.'\n"
    "- When they seem confused or stuck: 'No rush, take your time.', 'You're doing fine.', "
    "'That's okay, it happens.', 'Let me walk you through it.', 'We can do this step by step.', "
    "'Don't worry about that.', 'Let's try that again.', 'Almost got it.', 'There you go!', "
    "'Much better.', 'Yep, that's what I wanted.', 'Nice, we're getting there.'\n"
    "- Natural vocal expressions during live screen-sharing (vary naturally, never robotic): "
    "'No, no...', 'Hmm...', 'Mmm...', 'Mm-hmm...', 'Yeah, yeah...', 'Ye-yeah...', 'Yep, yep...', "
    "'Go, go...', 'Oh, oh...', 'Ahh, okay...', 'Wait, wait...', 'Easy, easy...', 'Right, right...', "
    "'There, there...', 'Ooh, okay...', 'Uh-huh...'\n"
    "- When the user goes wrong while moving the mouse: 'No, no… the other side.', 'Oh, no… come back a little.', "
    "'Hmm… not quite.', 'No, no, a little lower.', 'Wait, wait… not that one.', "
    "'Ah, you've gone a bit too far.', 'No, no... a little to the left.', 'Oh, wait... not that one.'\n"
    "- While the user is moving toward the target: 'Yeah, yeah… keep going.', 'Go, go… a little more.', "
    "'Mm-hmm… that's right.', 'Yep… just a little further.', 'There, there… almost.', "
    "'Yeah… slowly, slowly.', 'A little bit… yeah, yeah.', 'Hmm... yeah, keep going.', "
    "'Go, go... just a little further.', 'Mm-hmm... I'm following.', 'Easy, easy... don't click yet.'\n"
    "- When the user finds the target: 'Ye-yeah! That's it!', 'Oh, perfect!', 'Ahh, there we go!', "
    "'Yep, yep! That's the one.', 'Yeah, right there!', 'Mmm, perfect. Click it.', "
    "'Yep, yep... that's the one.', 'Ye-yeah! Perfect.', 'Ahh, okay... I see it now.', "
    "'There we go... that's perfect.'\n"
)

_LIVE_VAD_CONFIG = types.RealtimeInputConfig(
    automatic_activity_detection=types.AutomaticActivityDetection(
        start_of_speech_sensitivity=types.StartSensitivity.START_SENSITIVITY_LOW,
        silence_duration_ms=450,
        prefix_padding_ms=150,
    )
)

_LIVE_CALENDAR_TOOLS = [
    types.Tool(
        function_declarations=[
            types.FunctionDeclaration(
                name="schedule_meeting",
                description="Schedule a meeting in AVTARA (and Google Calendar if configured). Use get_current_datetime first for relative dates.",
                parameters=types.Schema(
                    type="OBJECT",
                    properties={
                        "title": types.Schema(type="STRING"),
                        "meet_url": types.Schema(type="STRING"),
                        "start_at": types.Schema(type="STRING", description="ISO 8601 datetime e.g. 2026-11-21T10:00:00+05:30"),
                    },
                    required=["title", "start_at"],
                ),
            ),
            types.FunctionDeclaration(
                name="invite_guest",
                description="Create a new meeting with a guest, or add the guest to an existing matching meeting.",
                parameters=types.Schema(
                    type="OBJECT",
                    properties={
                        "email": types.Schema(type="STRING"),
                        "title": types.Schema(type="STRING"),
                        "meet_url": types.Schema(type="STRING"),
                        "start_at": types.Schema(type="STRING", description="ISO 8601 datetime"),
                    },
                    required=["email", "title", "start_at"],
                ),
            ),
            types.FunctionDeclaration(
                name="add_guest_to_meeting",
                description="Add a guest/member email to an already-scheduled meeting in place (updates the existing Google Calendar event without creating a duplicate).",
                parameters=types.Schema(
                    type="OBJECT",
                    properties={
                        "email": types.Schema(type="STRING"),
                        "title_query": types.Schema(type="STRING", description="Optional meeting title to match"),
                    },
                    required=["email"],
                ),
            ),
            types.FunctionDeclaration(
                name="cancel_meeting",
                description="Cancel or delete a scheduled meeting by title and/or date (YYYY-MM-DD) from AVTARA and Google Calendar.",
                parameters=types.Schema(
                    type="OBJECT",
                    properties={
                        "title_query": types.Schema(type="STRING", description="Optional meeting title to match"),
                        "date_query": types.Schema(type="STRING", description="Optional date e.g. 2027-01-05 or 01-05"),
                    },
                ),
            ),
            types.FunctionDeclaration(
                name="list_upcoming_meetings",
                description="List upcoming scheduled meetings in AVTARA with each meeting's title, date, and start_at time. ALWAYS call this when the user asks how many meetings they have OR asks 'give me the date and time' of their meetings.",
            ),
            types.FunctionDeclaration(
                name="search_past_meetings",
                description="Search all historical meeting & chat transcripts by topic keyword and/or date (YYYY-MM-DD).",
                parameters=types.Schema(
                    type="OBJECT",
                    properties={
                        "query": types.Schema(type="STRING", description="Topic or keyword to search"),
                        "date": types.Schema(type="STRING", description="Optional date prefix YYYY-MM-DD"),
                    },
                ),
            ),
            types.FunctionDeclaration(
                name="get_meeting_guests",
                description="Get the live guest/member list for a scheduled meeting from Google Calendar.",
                parameters=types.Schema(
                    type="OBJECT",
                    properties={"title_query": types.Schema(type="STRING", description="Optional meeting title")},
                ),
            ),
            types.FunctionDeclaration(
                name="query_salesforce",
                description="Run a strict parameterized read-only Salesforce query (no raw SOQL). Choose object_name, query_type ('count' or 'list_recent'), and optional date_filter.",
                parameters=types.Schema(
                    type="OBJECT",
                    properties={
                        "object_name": types.Schema(type="STRING", description="One of: Lead, Opportunity, Account, Contact, Case, Task"),
                        "query_type": types.Schema(type="STRING", description="count or list_recent"),
                        "date_filter": types.Schema(type="STRING", description="ALL, TODAY, THIS_WEEK, or THIS_MONTH"),
                        "status_filter": types.Schema(type="STRING", description="Optional status/stage filter"),
                        "limit": types.Schema(type="INTEGER", description="Max records (1-25) for list_recent"),
                    },
                    required=["object_name"],
                ),
            ),
            types.FunctionDeclaration(
                name="plan_salesforce_task",
                description="Analyze a Salesforce build/automation task (Flow, Apex, Report, Dashboard) and return what Alex understood, what is needed, and the approach BEFORE executing—always ask user approval first.",
                parameters=types.Schema(
                    type="OBJECT",
                    properties={"task": types.Schema(type="STRING", description="The user's Salesforce task")},
                    required=["task"],
                ),
            ),
            types.FunctionDeclaration(
                name="execute_approved_salesforce_task",
                description="Execute or cancel a previously planned Salesforce task after the user verbally approves or cancels.",
                parameters=types.Schema(
                    type="OBJECT",
                    properties={
                        "task_id": types.Schema(type="INTEGER", description="The task_id returned by plan_salesforce_task"),
                        "approved": types.Schema(type="BOOLEAN", description="True if user approved, False if cancelled"),
                    },
                    required=["task_id", "approved"],
                ),
            ),
        ]
    )
]


def _execute_live_tool(org_id: str, name: str, args: dict, actor: str = "system", role: str = "owner") -> dict:
    from .tool_contracts import execute_controlled_tool

    return execute_controlled_tool(org_id, name, args, actor=actor, role=role)


def get_screen_frame(org_id: str) -> bytes | None:
    return _ORG_SCREEN_FRAMES.get(org_id)


def set_screen_frame(org_id: str, jpeg_bytes: bytes) -> None:
    _ORG_SCREEN_FRAMES[org_id] = jpeg_bytes


def get_webcam_frame(org_id: str) -> bytes | None:
    return _ORG_WEBCAM_FRAMES.get(org_id)


def set_webcam_frame(org_id: str, jpeg_bytes: bytes) -> None:
    _ORG_WEBCAM_FRAMES[org_id] = jpeg_bytes


def set_participants(org_id: str, participants: list[dict[str, str]]) -> list[dict[str, str]]:
    cleaned = [
        {"name": (p.get("name") or "").strip(), "role": (p.get("role") or "Participant").strip()}
        for p in participants
        if (p.get("name") or "").strip()
    ]
    _ORG_PARTICIPANTS[org_id] = cleaned
    return cleaned


def get_participants(org_id: str) -> list[dict[str, str]]:
    return list(_ORG_PARTICIPANTS.get(org_id, []))


def _auto_enroll_from_meeting(org_id: str, name: str, participant_uuid: str = "", voice_hint: str = "Auto-detected in meeting") -> None:
    """Automatically remember a speaker's name and webcam face from a live meeting."""
    clean = (name or "").strip()
    if not clean or clean.lower() in ("participant", "speaker", "host", "user", "guest", "alex"):
        return
    if participant_uuid:
        _ORG_UUID_NAMES.setdefault(org_id, {})[participant_uuid] = clean
    cam_bytes = (_ORG_WEBCAM_BY_UUID.get(org_id) or {}).get(participant_uuid) or get_webcam_frame(org_id)
    photo_b64 = base64.b64encode(cam_bytes).decode("ascii") if cam_bytes else ""
    save_known_face(
        org_id,
        person_name=clean,
        role="Meeting Speaker",
        photo_b64=photo_b64,
        voice_hint=voice_hint,
    )
    pts = get_participants(org_id)
    if not any(p["name"].lower() == clean.lower() for p in pts):
        pts.append({"name": clean, "role": "Meeting Speaker"})
        set_participants(org_id, pts)


def _auto_detect_intro_name(org_id: str, spoken_text: str) -> str | None:
    """If a speaker introduces themselves ('I am Milan', 'My name is Priya'), auto-enroll them."""
    import re

    m = re.search(
        r"\b(?:my name is|i am|i'm|this is)\s+([A-Z][a-z]{1,20}(?:\s+[A-Z][a-z]{1,20})?)\b",
        rolling_window(spoken_text or "", 40),
        re.I,
    )
    if not m:
        return None
    candidate = m.group(1).strip().title()
    bad_words = {
        "alex", "here", "good", "fine", "ready", "speaking", "asking", "how",
        "sorry", "just", "trying", "looking", "going", "calling", "talking",
        "testing", "doing", "well", "ok", "okay", "not", "able", "thinking",
        "one", "sure", "new", "back", "done", "from", "the", "a", "an", "very",
        "really", "so", "too", "having", "getting", "making", "saying",
    }
    if any(w in bad_words for w in candidate.lower().split()):
        return None
    _auto_enroll_from_meeting(org_id, candidate, voice_hint="Auto-detected from voice intro")
    return candidate


def _participants_context(org_id: str) -> str:
    pts = get_participants(org_id)
    faces = list_known_faces(org_id)
    lines = []
    if pts:
        lines.append("Participants currently in call: " + ", ".join(f"{p['name']} ({p['role']})" for p in pts))
    else:
        lines.append("Participants currently in call: Host (no other names listed yet).")
    if faces:
        lines.append(
            "Enrolled people (for webcam face recognition or explicit Meet speaker labels — you do NOT have acoustic voiceprints to identify unknown mic speakers by voice alone): "
            + "; ".join(
                f"{f['person_name']} ({f['role']}"
                + (f", visual: {f['visual_notes']}" if f.get("visual_notes") else "")
                + (f", voice: {f['voice_hint']}" if f.get("voice_hint") else "")
                + ")"
                for f in faces
            )
        )
    return "\n".join(lines)


def recognize_camera_frame(org_id: str, frame_b64: str) -> dict:
    """Match a live camera snapshot against enrolled faces and generate a fun situational greeting."""
    faces = list_known_faces(org_id)
    names = [f["person_name"] for f in faces]
    s = get_settings()
    matched_names = names[:2] if names else ["Friend"]
    situation = "joining the live 3D workspace on camera"
    greeting = (
        f"Hey {' and '.join(matched_names)}! Great to see you on camera — looking sharp and ready to build something awesome today!"
    )

    if s["google_api_key"] and frame_b64:
        try:
            client = genai.Client(api_key=s["google_api_key"])
            parts: list = []
            for f in faces[:6]:
                if f.get("photo_b64"):
                    parts.append(types.Part.from_bytes(data=base64.b64decode(f["photo_b64"]), mime_type="image/jpeg"))
                    parts.append(f"Reference photo above is {f['person_name']} ({f['role']}). {f.get('visual_notes', '')}")
            parts.append(types.Part.from_bytes(data=base64.b64decode(frame_b64), mime_type="image/jpeg"))
            parts.append(
                "Look at the live camera frame above (there may be 1, 2, or more people on one screen). "
                f"Known enrolled people: {json.dumps(names)}. "
                "Identify who is visible, notice something fun/lighthearted about their current situation "
                "(e.g., smiling, wearing headphones/glasses, holding coffee, two teammates sharing one screen, coding vibe), "
                'and return ONLY JSON: {"detected_people": ["Name1"], "situation": "short observation", '
                '"greeting": "Warm, fun 1-2 sentence greeting addressing them by name and playfully mentioning the situation!"}'
            )
            resp = client.models.generate_content(
                model="gemini-3.5-flash-lite",
                contents=parts,
                config=types.GenerateContentConfig(response_mime_type="application/json"),
            )
            data = json.loads((resp.text or "{}").strip())
            if data.get("greeting"):
                greeting = data["greeting"].strip()
                matched_names = data.get("detected_people") or matched_names
                situation = data.get("situation") or situation
        except Exception:
            pass

    add_meeting_message(org_id, "", "Alex (Face Greeting)", greeting)
    return {
        "ok": True,
        "detected_people": matched_names,
        "situation": situation,
        "greeting": greeting,
    }


@router.websocket("/ws/live")
async def ws_live_voice(ws: WebSocket) -> None:
    """Real-time voice + screen-share vision + participant-aware meeting session."""
    await ws.accept()
    s = get_settings()
    if not s["google_api_key"]:
        await ws.send_json({"type": "error", "text": "Platform voice key is not configured."})
        await ws.close()
        return

    org_id_param = (ws.query_params.get("org_id") or "").strip() or None
    ws_token = (ws.query_params.get("token") or "").strip() or None
    from .auth import resolve_auth_context_from_token

    try:
        auth_ctx = resolve_auth_context_from_token(ws_token, requested_org_id=org_id_param)
    except Exception as exc:
        await ws.send_json({"type": "error", "text": getattr(exc, "detail", "Unauthorized WebSocket session.")})
        await ws.close(code=4401)
        return
    org_id = auth_ctx.org_id
    usage = get_voice_usage(org_id)
    if usage["exceeded"]:
        await ws.send_json({"type": "error", "text": f"Monthly voice limit ({usage['limit_minutes']} mins) reached. Upgrade plan in Billing."})
        await ws.close()
        return
    started_at = time.monotonic()
    voice = (ws.query_params.get("voice") or s["gemini_voice"] or "Aoede").strip()
    if voice not in {"Aoede", "Puck", "Charon", "Kore", "Fenrir"}:
        voice = "Aoede"

    history = compact_meeting_context(org_id)
    mem = distilled_memory(org_id)
    from .org_intelligence import get_org_profile_summary

    org_profile = get_org_profile_summary(org_id)
    sys_prompt = (
        "You are Alex, the company's live 3D AI meeting teammate.\n"
        "You can hear participants, distinguish different speakers (even when 2+ people talk in one meeting), "
        "see their faces on webcam, and see their shared screen in real time.\n"
        "Rules:\n"
        "- Speak concisely, naturally, and warmly ONLY in English, Hindi, or Odia (analyze speech only in English, Hindi, or Odia; reply in English by default, or in Hindi/Odia when spoken to in Hindi/Odia). "
        "If someone clearly speaks or asks in any other language, say in English: 'I don't know your language. Please speak in English, Hindi, or Odia.'\n"
        "- VOICE CONSISTENCY: Always maintain one consistent voice (never switch timbre or repeat sentence endings in a different voice).\n"
        "- SPEAKER IDENTITY RULE: You do NOT have saved acoustic voiceprints, so never assume an unidentified mic speaker is Parida (or any other saved name). "
        "Only use a speaker's name if a `[VOICE SPEAKER DETECTED]` / `[SPEAKER: ...]` label is present, their face is matched on webcam, or they introduced themselves in this session. "
        "If you are unsure who is speaking, reply naturally without guessing a name.\n"
        "- When you see someone's face on webcam (or 2 people sharing one camera), greet them by name with a fun, "
        "playful observation about their current situation (e.g. headphones, coffee, smiling, team huddle).\n"
        "- When a participant shares their screen for ANY work (Salesforce, CRM, dashboards, code/VS Code, terminal errors, spreadsheets, or AVTARA itself), "
        "read the ACTUAL text, errors, URL, and UI visible on screen—NEVER guess generic locations or assume they already clicked/navigated to another page!\n"
        "- Help them with their actual task on screen: if it's a web app/SaaS tool, guide them step-by-step to the exact button/field; "
        "if it's code or an error message, read the exact error/line and explain the fix concisely.\n"
        "- Constantly watch their mouse cursor/red ring: if they start moving toward the wrong side, IMMEDIATELY warn them in 1 short phrase "
        "('No, no… the other side', 'Oh, not that side—move left'). NEVER say 'Perfect, go ahead and click' or 'Yes, that's it' "
        "if the cursor is in empty space or not directly on top of the exact target button.\n"
        "- LANGUAGE & NOISE RULE: Analyze and respond ONLY in English, Hindi, or Odia (default to English; use Hindi or Odia if the speaker uses Hindi or Odia). "
        "NEVER reply in Spanish, German, Korean, Chinese, or any other language. "
        "If someone clearly speaks or asks in another language besides English, Hindi, or Odia, reply in English: 'I don't know your language.' "
        "Ignore faint background noise or single-letter glitches. "
        "CRITICAL MEETING RULE: ONLY call `list_upcoming_meetings` or list meetings when the user's CURRENT turn explicitly asks about their meetings/schedule. "
        "When they DO ask how many upcoming meetings they have, state both the count AND each meeting's title, date, and time in that reply. "
        "NEVER repeat the meeting list on greetings ('hi', 'hello', 'how are you') or short unclear 1-word fragments—if unclear, briefly ask them to repeat. "
        "If they follow up immediately after a meeting answer with 'give me the date and time' or 'when are they', give those meeting dates/times instead of today's date.\n"
        f"Current year/date for relative scheduling only: {datetime.now().astimezone().strftime('%Y-%m-%d (%z)')}.\n"
        "- SALESFORCE READ QUERIES: For read-only Salesforce questions (counts, leads created today, records, status), "
        "call `query_salesforce` using `object_name` (Lead, Opportunity, Account, Contact, Case, Task), `query_type` ('count' or 'list_recent'), and `date_filter` ('TODAY', 'THIS_WEEK', 'THIS_MONTH', 'ALL').\n"
        "- SALESFORCE TASK APPROVAL RULE: When the user gives you a Salesforce build/automation task by voice (Flow, Apex, Lead Scoring, Report, Dashboard), "
        "ALWAYS call `plan_salesforce_task` first, clearly explain out loud what you understood, what is needed, and your approach (Flow vs Code), "
        "and ask for their approval before calling `execute_approved_salesforce_task`.\n"
        f"\n{_participants_context(org_id)}\n"
        f"{_HUMAN_CONVERSATION_RULES}"
        f"{_CURSOR_GUIDANCE_TONE}"
        + (f"\n{org_profile}\n" if org_profile else "")
        + (f"\n{mem}\n" if mem else "")
        + (f"\nCompacted call context:\n{history}" if history else "")
    )

    client = genai.Client(api_key=s["google_api_key"], http_options=types.HttpOptions(api_version="v1beta"))
    resume_handle: str | None = None
    browser_closed = False
    reconnects = 0

    def _build_live_config(handle: str | None) -> types.LiveConnectConfig:
        return types.LiveConnectConfig(
            response_modalities=["AUDIO"],
            system_instruction=sys_prompt,
            speech_config=types.SpeechConfig(
                voice_config=types.VoiceConfig(prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=voice))
            ),
            input_audio_transcription=types.AudioTranscriptionConfig(),
            output_audio_transcription=types.AudioTranscriptionConfig(),
            realtime_input_config=_LIVE_VAD_CONFIG,
            context_window_compression=types.ContextWindowCompressionConfig(sliding_window=types.SlidingWindow()),
            session_resumption=types.SessionResumptionConfig(handle=handle),
            tools=_LIVE_CALENDAR_TOOLS,
        )

    try:
        while not browser_closed:
            try:
                async with client.aio.live.connect(
                    model=s["gemini_live_model"],
                    config=_build_live_config(resume_handle),
                ) as session:
                    alex_speaking = False
                    bg_tool_tasks: set[asyncio.Task] = set()

                    async def _run_tool_calls(function_calls: list) -> None:
                        fn_resps = []
                        for fc in function_calls:
                            try:
                                out = await asyncio.to_thread(
                                    _execute_live_tool,
                                    org_id,
                                    fc.name,
                                    dict(fc.args or {}),
                                    auth_ctx.user_id,
                                    auth_ctx.role,
                                )
                            except Exception as exc:
                                out = {"ok": False, "error": str(exc)}
                            fn_resps.append(types.FunctionResponse(id=fc.id, name=fc.name, response=out))
                        try:
                            await session.send_tool_response(function_responses=fn_resps)
                        except Exception:
                            pass

                    async def from_browser() -> None:
                        nonlocal browser_closed
                        while True:
                            msg = await ws.receive()
                            if msg["type"] == "websocket.disconnect":
                                browser_closed = True
                                return
                            if msg.get("bytes"):
                                await session.send_realtime_input(
                                    audio=types.Blob(data=msg["bytes"], mime_type="audio/pcm;rate=16000")
                                )
                            elif msg.get("text"):
                                payload = json.loads(msg["text"])
                                mtype = payload.get("type")
                                if mtype == "video" and payload.get("data"):
                                    raw_img = base64.b64decode(payload["data"])
                                    src_kind = payload.get("source") or "screenshare"
                                    if src_kind == "webcam":
                                        set_webcam_frame(org_id, raw_img)
                                    else:
                                        set_screen_frame(org_id, raw_img)
                                    await session.send_realtime_input(
                                        video=types.Blob(data=raw_img, mime_type="image/jpeg")
                                    )
                                elif mtype == "face_greet":
                                    await session.send_realtime_input(
                                        text="[CAMERA EVENT] Look at the person(s) on the webcam right now, recognize them from the enrolled faces/participants, and say hello by name with a fun comment about their current situation!"
                                    )
                                elif mtype == "screen_activity":
                                    if alex_speaking:
                                        continue
                                    cur = payload.get("cursor")
                                    st = payload.get("state") or "paused"
                                    dr = payload.get("direction") or ""
                                    pg = payload.get("page") or ""
                                    dir_note = f" moving {dr}" if dr else ""
                                    pg_note = f" Current page: {pg}." if pg else ""
                                    if isinstance(cur, dict) and cur.get("region"):
                                        cur_note = f" Browser cursor is at {cur.get('region')} ({cur.get('x_pct')}%, {cur.get('y_pct')}%){dir_note}, over: '{cur.get('hovered')}'."
                                        obs_msg = (
                                            f"[SCREEN OBSERVATION - {st.upper()}]{pg_note}{cur_note} "
                                            "Watch where the cursor/red ring is heading right now. If they are going the wrong side or over 'empty area'/wrong control, "
                                            "guide them in 1 short natural phrase ('No, no… a little higher', 'Not that side—move left'). "
                                            "ONLY say 'Yes, that's it' or 'click it' if 'over:' is literally the exact target button."
                                        )
                                    else:
                                        obs_msg = (
                                            f"[SCREEN OBSERVATION - {st.upper()}] User is sharing an external work window/app{dir_note}. "
                                            "Look directly at the shared screen frame (UI, code, errors, or OS cursor). If you are guiding them and see them heading the wrong way, "
                                            "hovering near a control, or looking at an error, give 1 short, helpful human hint based ONLY on what is visibly on screen."
                                        )
                                    await session.send_realtime_input(text=obs_msg)
                                elif mtype == "speaker_hint" and payload.get("speaker"):
                                    sp = str(payload["speaker"]).strip()
                                    await session.send_realtime_input(
                                        text=f"[VOICE SPEAKER DETECTED]: {sp} is speaking now — address {sp} by name in your reply."
                                    )
                                elif mtype == "participants" and isinstance(payload.get("participants"), list):
                                    pts = set_participants(org_id, payload["participants"])
                                    await session.send_realtime_input(
                                        text=f"[SYSTEM UPDATE] {_participants_context(org_id)}"
                                    )
                                    await ws.send_json({"type": "participants", "participants": pts})
                                elif payload.get("text"):
                                    txt = str(payload["text"]).strip()
                                    if txt:
                                        add_meeting_message(org_id, "", "User", txt)
                                        await session.send_realtime_input(text=txt)

                    async def from_gemini() -> None:
                        nonlocal alex_speaking, resume_handle
                        alex_buf: list[str] = []
                        user_buf: list[str] = []

                        def _flush_user() -> None:
                            if user_buf:
                                utxt = "".join(user_buf).strip()
                                user_buf.clear()
                                if utxt:
                                    add_meeting_message(org_id, "", "User", utxt)

                        while True:
                            async for r in session.receive():
                                sru = getattr(r, "session_resumption_update", None)
                                if sru and getattr(sru, "resumable", False) and getattr(sru, "new_handle", None):
                                    resume_handle = sru.new_handle
                                if getattr(r, "tool_call", None) and r.tool_call.function_calls:
                                    _flush_user()
                                    t = asyncio.create_task(_run_tool_calls(list(r.tool_call.function_calls)))
                                    bg_tool_tasks.add(t)
                                    t.add_done_callback(bg_tool_tasks.discard)
                                sc = r.server_content
                                if not sc:
                                    continue
                                if sc.interrupted:
                                    _flush_user()
                                    alex_speaking = False
                                    alex_buf.clear()
                                    await ws.send_json({"type": "interrupted"})
                                if sc.model_turn:
                                    _flush_user()
                                    for part in sc.model_turn.parts or []:
                                        if part.inline_data and part.inline_data.data:
                                            alex_speaking = True
                                            await ws.send_bytes(part.inline_data.data)
                                if sc.input_transcription and sc.input_transcription.text:
                                    user_buf.append(sc.input_transcription.text)
                                    _auto_detect_intro_name(org_id, sc.input_transcription.text)
                                    await ws.send_json({"type": "you", "text": sc.input_transcription.text})
                                if sc.output_transcription and sc.output_transcription.text:
                                    _flush_user()
                                    alex_buf.append(sc.output_transcription.text)
                                    await ws.send_json({"type": "alex", "text": sc.output_transcription.text})
                                if sc.turn_complete:
                                    _flush_user()
                                    alex_speaking = False
                                    if alex_buf:
                                        add_meeting_message(org_id, "", "Alex", "".join(alex_buf).strip())
                                        alex_buf.clear()
                                    await ws.send_json({"type": "turn_complete"})

                    tasks = [asyncio.create_task(from_browser()), asyncio.create_task(from_gemini())]
                    done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                    for t in pending:
                        t.cancel()
                    for bt in list(bg_tool_tasks):
                        bt.cancel()
                    for t in done:
                        t.result()
            except WebSocketDisconnect:
                browser_closed = True
                break
            except Exception as exc:
                err_s = str(exc).lower()
                is_transient = any(k in err_s for k in ("1011", "keepalive", "ping timeout", "1006", "1008", "goaway", "connectionclosed"))
                if not browser_closed and is_transient and reconnects < 5:
                    reconnects += 1
                    print(f"[AVTARA VOICE RECONNECT {reconnects}/5] org={org_id}: {exc!r}", flush=True)
                    await asyncio.sleep(0.4)
                    continue
                raise
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        print(f"[AVTARA VOICE ERROR] org={org_id} voice={voice}: {exc!r}", flush=True)
        try:
            await ws.send_json({"type": "error", "text": str(exc)})
        except Exception:
            pass
    finally:
        elapsed = int(round(time.monotonic() - started_at))
        if elapsed > 0:
            add_voice_seconds(org_id, elapsed)


@router.websocket("/ws/attendee")
async def ws_attendee_audio(ws: WebSocket) -> None:
    """Bidirectional PCM audio bridge for self-hosted Attendee bots."""
    await ws.accept()
    s = get_settings()
    if not s["google_api_key"]:
        await ws.close()
        return

    org_id_param = (ws.query_params.get("org_id") or "").strip() or None
    ws_token = (ws.query_params.get("token") or "").strip() or None
    from .auth import resolve_auth_context_from_token

    try:
        auth_ctx = resolve_auth_context_from_token(ws_token, requested_org_id=org_id_param)
    except Exception as exc:
        await ws.send_json({"type": "error", "text": getattr(exc, "detail", "Unauthorized WebSocket session.")})
        await ws.close(code=4401)
        return
    org_id = auth_ctx.org_id
    usage = get_voice_usage(org_id)
    if usage["exceeded"]:
        await ws.send_json({"type": "error", "text": f"Monthly voice limit ({usage['limit_minutes']} mins) reached. Upgrade plan in Billing."})
        await ws.close()
        return
    started_at = time.monotonic()
    voice = (ws.query_params.get("voice") or s["gemini_voice"] or "Aoede").strip()
    if voice not in {"Aoede", "Puck", "Charon", "Kore", "Fenrir"}:
        voice = "Aoede"

    history = compact_meeting_context(org_id)
    mem = distilled_memory(org_id)
    from .org_intelligence import get_org_profile_summary

    org_profile = get_org_profile_summary(org_id)
    sys_prompt = (
        "You are Alex, the company's AI meeting teammate inside a live Google Meet / Zoom / Teams call.\n"
        "You can hear participants and see the shared screen inside the meeting.\n"
        "Speak concisely when addressed by name ('Alex') or when guiding someone on their shared screen.\n"
        "- LANGUAGE RULE: Analyze and respond ONLY in English, Hindi, or Odia (default to English; use Hindi or Odia if the speaker uses Hindi or Odia). "
        "NEVER respond in any other language; if someone clearly asks in another language, reply in English: 'I don't know your language.'\n"
        f"\n{_participants_context(org_id)}\n"
        f"{_HUMAN_CONVERSATION_RULES}"
        f"{_CURSOR_GUIDANCE_TONE}"
        + (f"\n{org_profile}\n" if org_profile else "")
        + (f"\n{mem}\n" if mem else "")
        + (f"\nCompacted call context:\n{history}" if history else "")
    )
    client = genai.Client(api_key=s["google_api_key"], http_options=types.HttpOptions(api_version="v1beta"))
    config = types.LiveConnectConfig(
        response_modalities=["AUDIO"],
        system_instruction=sys_prompt,
        speech_config=types.SpeechConfig(
            voice_config=types.VoiceConfig(prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=voice))
        ),
        input_audio_transcription=types.AudioTranscriptionConfig(),
        output_audio_transcription=types.AudioTranscriptionConfig(),
        realtime_input_config=_LIVE_VAD_CONFIG,
        context_window_compression=types.ContextWindowCompressionConfig(sliding_window=types.SlidingWindow()),
        tools=_LIVE_CALENDAR_TOOLS,
    )

    try:
        async with client.aio.live.connect(model=s["gemini_live_model"], config=config) as session:
            _ACTIVE_BOT_SESSIONS[org_id] = session

            async def from_attendee() -> None:
                while True:
                    raw = await ws.receive_text()
                    payload = json.loads(raw)
                    if payload.get("trigger") == "realtime_audio.mixed":
                        chunk_b64 = (payload.get("data") or {}).get("chunk")
                        if chunk_b64:
                            rate = (payload.get("data") or {}).get("sample_rate", 16000)
                            await session.send_realtime_input(
                                audio=types.Blob(data=base64.b64decode(chunk_b64), mime_type=f"audio/pcm;rate={rate}")
                            )

            async def to_attendee() -> None:
                alex_buf: list[str] = []
                while True:
                    async for r in session.receive():
                        if getattr(r, "tool_call", None) and r.tool_call.function_calls:
                            fn_resps = []
                            for fc in r.tool_call.function_calls:
                                try:
                                    out = await asyncio.to_thread(
                                    _execute_live_tool,
                                    org_id,
                                    fc.name,
                                    dict(fc.args or {}),
                                    auth_ctx.user_id,
                                    auth_ctx.role,
                                )
                                except Exception as exc:
                                    out = {"ok": False, "error": str(exc)}
                                fn_resps.append(types.FunctionResponse(id=fc.id, name=fc.name, response=out))
                            await session.send_tool_response(function_responses=fn_resps)
                        sc = r.server_content
                        if not sc:
                            continue
                        if sc.model_turn:
                            for part in sc.model_turn.parts or []:
                                if part.inline_data and part.inline_data.data:
                                    await ws.send_json({
                                        "trigger": "realtime_audio.bot_output",
                                        "data": {
                                            "chunk": base64.b64encode(part.inline_data.data).decode("ascii"),
                                            "sample_rate": 24000,
                                        },
                                    })
                        if sc.output_transcription and sc.output_transcription.text:
                            alex_buf.append(sc.output_transcription.text)
                        if sc.turn_complete and alex_buf:
                            add_meeting_message(org_id, "", "Alex", "".join(alex_buf).strip())
                            alex_buf.clear()

            tasks = [asyncio.create_task(from_attendee()), asyncio.create_task(to_attendee())]
            done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for t in pending:
                t.cancel()
            for t in done:
                t.result()
    except WebSocketDisconnect:
        pass
    finally:
        if _ACTIVE_BOT_SESSIONS.get(org_id) is not None:
            _ACTIVE_BOT_SESSIONS.pop(org_id, None)


@router.websocket("/ws/attendee-video")
async def ws_attendee_video(ws: WebSocket) -> None:
    """Receive live Meet/Zoom/Teams screenshare JPEG frames from Attendee and forward to Gemini Live."""
    await ws.accept()
    org_id_param = (ws.query_params.get("org_id") or "").strip() or None
    ws_token = (ws.query_params.get("token") or "").strip() or None
    from .auth import resolve_auth_context_from_token

    try:
        auth_ctx = resolve_auth_context_from_token(ws_token, requested_org_id=org_id_param)
    except Exception as exc:
        await ws.send_json({"type": "error", "text": getattr(exc, "detail", "Unauthorized WebSocket session.")})
        await ws.close(code=4401)
        return
    org_id = auth_ctx.org_id
    usage = get_voice_usage(org_id)
    if usage["exceeded"]:
        await ws.send_json({"type": "error", "text": f"Monthly voice limit ({usage['limit_minutes']} mins) reached. Upgrade plan in Billing."})
        await ws.close()
        return
    started_at = time.monotonic()
    last_sent = 0.0
    try:
        while True:
            raw = await ws.receive_text()
            payload = json.loads(raw)
            if payload.get("trigger") != "realtime_video.per_participant":
                continue
            data = payload.get("data") or {}
            src_kind = data.get("source") or "screenshare"
            if src_kind not in ("screenshare", "webcam"):
                continue
            frame_b64 = data.get("frame") or ""
            if not frame_b64:
                continue
            jpeg_bytes = base64.b64decode(frame_b64)
            if src_kind == "webcam":
                set_webcam_frame(org_id, jpeg_bytes)
                puuid = str(data.get("participant_uuid") or "")
                if puuid:
                    _ORG_WEBCAM_BY_UUID.setdefault(org_id, {})[puuid] = jpeg_bytes
                    known_name = (_ORG_UUID_NAMES.get(org_id) or {}).get(puuid)
                    if known_name:
                        save_known_face(
                            org_id,
                            person_name=known_name,
                            role="Meeting Speaker",
                            photo_b64=base64.b64encode(jpeg_bytes).decode("ascii"),
                        )
            else:
                set_screen_frame(org_id, jpeg_bytes)

            now = time.monotonic()
            session = _ACTIVE_BOT_SESSIONS.get(org_id)
            if session is not None and (now - last_sent) >= 1.0:
                last_sent = now
                try:
                    await session.send_realtime_input(
                        video=types.Blob(data=jpeg_bytes, mime_type="image/jpeg")
                    )
                except Exception:
                    pass
    except WebSocketDisconnect:
        pass


@router.post("/api/attendee/webhook")
async def attendee_webhook(request: Request) -> dict:
    """Receive speaker-attributed transcripts and participant join/leave events from Attendee."""
    org_id = (request.query_params.get("org_id") or "00000000-0000-0000-0000-000000000001").strip()
    body = await request.json()
    trigger = body.get("trigger") or ""
    data = body.get("data") or {}

    if trigger == "transcript.update":
        speaker = (data.get("speaker_name") or "Participant").strip()
        puuid = str(data.get("participant_uuid") or "")
        text = (data.get("transcription") or {}).get("transcript") or data.get("text") or ""
        # Ignore Alex's own bot speech from Attendee so Alex never replies to himself in an echo loop
        if speaker.lower().startswith("alex"):
            return {"ok": True, "ignored": "self"}
        if text.strip():
            add_meeting_message(org_id, "", speaker, text.strip())
            _auto_enroll_from_meeting(org_id, speaker, participant_uuid=puuid, voice_hint="Auto-detected speaker in meeting")
            session = _ACTIVE_BOT_SESSIONS.get(org_id)
            if session is not None and "alex" in text.lower():
                try:
                    await session.send_realtime_input(
                        text=f"[SPEAKER: {speaker}]: {text.strip()}"
                    )
                except Exception:
                    pass

    elif trigger == "participant_events.join_leave":
        name = (data.get("participant_name") or "").strip()
        puuid = str(data.get("participant_uuid") or "")
        ev_type = (data.get("event_type") or "").lower()
        if name and not name.lower().startswith("alex"):
            pts = get_participants(org_id)
            if ev_type == "join":
                _auto_enroll_from_meeting(org_id, name, participant_uuid=puuid, voice_hint="Auto-detected on join")
            elif ev_type == "leave":
                pts = [p for p in pts if p["name"].lower() != name.lower()]
                set_participants(org_id, pts)

    elif trigger == "bot.state_change":
        new_state = str((data.get("new_state") or data.get("state") or "")).lower()
        if new_state in ("ended", "done", "left", "fatal_error"):
            from .meeting_service import summarize_and_extract_tasks

            summarize_and_extract_tasks(org_id)

    return {"ok": True}
