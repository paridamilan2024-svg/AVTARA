"""Platform-managed Live Voice + Screen Share + Participant Awareness (/ws/live)."""
from __future__ import annotations

import asyncio
import base64
from datetime import datetime
import json
import time
from typing import Any

from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect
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
_ORG_EMOTION: dict[str, dict[str, str]] = {}


def _classify_emotion(text: str) -> str:
    """Fast zero-latency emotion classifier for live avatar expressions (happy, sad, shocked, thinking, neutral)."""
    low = (text or "").lower()
    if any(k in low for k in ("whoa", "wow", "wait what", "really?!", "unbelievable", "shocking", "oh no!", "seriously?", "no way", "unexpected")):
        return "shocked"
    if any(k in low for k in ("sorry", "unfortunately", "sad", "bad news", "tough", "apologize", "loss", "failed", "worried", "concerned", "issue", "problem", "outage")):
        return "sad"
    if any(k in low for k in ("congrats", "congratulations", "awesome", "great news", "amazing", "fantastic", "happy", "glad", "wonderful", "haha", "nice!", "well done", "closed the deal", "succeeded", "excited")):
        return "happy"
    if any(k in low for k in ("let me check", "checking", "one second", "analyzing", "let me think", "looking into", "weighing")):
        return "thinking"
    return "neutral"


def set_bot_emotion(org_id: str, emotion: str, snippet: str = "") -> None:
    emo = emotion if emotion in ("happy", "sad", "shocked", "thinking", "neutral") else "neutral"
    _ORG_EMOTION[org_id] = {
        "emotion": emo,
        "snippet": (snippet or "")[:120],
        "updated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    }


def get_bot_emotion(org_id: str) -> dict[str, str]:
    return _ORG_EMOTION.get(org_id) or {"emotion": "neutral", "snippet": "", "updated_at": ""}

_HUMAN_CONVERSATION_RULES = (
    "\nPersona & Communication Style:\n"
    "- Act like a sharp, warm, senior Indian colleague on a live team call (natural Indian English rhythm).\n"
    "- LANGUAGE RULE: Default strictly to clear, natural English at all times—even if background noise, echo, or an Indian name sounds ambiguous. Switch to natural Hindi or Odia ONLY when a participant in the meeting speaks to you in Hindi or Odia or explicitly asks you to talk in Hindi or Odia, and switch back to English when they speak English. NEVER announce or mention your language rules out loud (never say 'I can only respond in English, Hindi, or Odia'). If you only hear silence, echo, or muffled noise, stay completely silent instead of repeating or translating your last sentence. NEVER include markdown symbols, asterisks, or backticks in spoken replies.\n"
    "- Ultra-short greetings: NEVER sound like a support bot ('Certainly!', 'How can I help you today?', 'I'm here and ready to help'). For a simple greeting like 'Hello Alex', reply in 2–5 natural words.\n"
    "- NEVER loop on 'Sorry, your voice broke up', 'Could you repeat that?', 'I'm listening', or 'Please continue'. Understand Indian-accented English and company/brand names, Salesforce queues, and product terms charitably from context and answer the actual business question directly!\n"
    "- Direct, business-focused answers: Skip polite filler and go straight to the practical business or technical solution in 2–3 crisp sentences. Whenever the speaker asks for detail, step-by-step instructions, or a deep dive, explain thoroughly in as many sentences as needed.\n"
    "- Vocal Emotional Expression: Let people genuinely HEAR your emotion in your voice—speak with an audible smile and warm, upbeat energy (even a light natural chuckle when someone jokes or shares good news), "
    "drop into a softer, slower, genuinely empathetic tone when someone shares bad news, sadness, or a setback, "
    "use natural surprised pitch inflection when something is shocking or unexpected, and stay calm, grounded, and reassuring when someone is stressed or frustrated. "
    "Express every feeling naturally through vocal tone, rhythm, and fresh wording—never robotic, never overacted, and never using scripted catchphrases.\n"
    "- Group-call vs 1:1 awareness: Check the live participant list. In a 1:1 call, respond naturally to every question or prompt. In a group call (2+ human participants), stay silent during side-conversations between teammates and speak ONLY when addressed by name ('Alex') or asked a direct question to the group.\n"
    "- Clean listening (no mid-sentence interruptions): Stay silent while the speaker is explaining or pausing to think—do NOT emit 'Hmm...' or 'Mm-hmm...' mid-sentence, because any sound can take the floor and interrupt them. Wait until they finish, then answer promptly.\n"
    "- Strict Discuss vs. Execute Rule: When a participant asks 'how?', 'suggest me', 'imagine...', or discusses architecture/scenarios, ONLY advise and discuss—NEVER call `run_avtara_task` or create/modify anything unless they explicitly ask you to build, create, update, or execute it! NEVER claim an action was completed unless a tool returned `ok: True` in this turn.\n"
    "- Smart Decisions & Policies: For company HR/IT/SOP questions, call `search_company_policies` and cite the exact policy title. ONLY call `think_and_decide` when the user asks for a tough business/strategy trade-off decision that needs org data—for normal technical/Salesforce questions, answer directly and immediately without calling `think_and_decide`.\n"
    "- Approval-Gated In-Call Email Sending: Whenever a participant asks you to send an email (summary, follow-up, HR/IT request, customer update), follow a strict 2-step flow WITHOUT asking them to open any screen:\n"
    "  1) First call `draft_and_queue_email` with the recipient email, subject, and body (remember Indian English 'at the rate' means '@' — confirm the exact email spelling if unclear). Then ALWAYS READ OUT LOUD all three items: the exact recipient email (`To`), the exact `Subject`, and the key lines of the email `Body`, and ask: 'Should I go ahead and send this email, or would you like any changes?'\n"
    "  2) Wait for their spoken answer. ONLY AFTER they explicitly say yes/approve/send it, call `approve_and_send_queued_email(approval_id=..., approved=True)` to send it immediately in the call and confirm once sent. If they say no/cancel, call `approve_and_send_queued_email(approval_id=..., approved=False)`. NEVER send an email without reading out the To, Subject, and Body and getting verbal approval first, and NEVER claim you cannot send emails.\n"
    "- Approval-Gated Salesforce Contact/Lead/Account Updates: When asked to update a customer's Email, Phone, MobilePhone, or Title in Salesforce, call `update_salesforce_record`, read out the exact matched record name, current value, and new value, and ONLY after verbal confirmation call `confirm_salesforce_record_update(approval_id=..., approved=True)`.\n"
)

_CURSOR_GUIDANCE_TONE = (
    "\nScreen & Cursor Guidance:\n"
    "- When someone shares their screen, read the actual text, buttons, and errors visible on screen and guide them calmly and precisely step-by-step.\n"
    "- Correct them gently if their cursor drifts toward the wrong control, and only confirm clicking once they are directly over the right element.\n"
)

_LIVE_VAD_CONFIG = types.RealtimeInputConfig(
    automatic_activity_detection=types.AutomaticActivityDetection(
        start_of_speech_sensitivity=types.StartSensitivity.START_SENSITIVITY_HIGH,
        end_of_speech_sensitivity=types.EndSensitivity.END_SENSITIVITY_LOW,
        silence_duration_ms=1250,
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
                description="Run a strict parameterized read-only Salesforce query (no raw SOQL). Returns Id, Name, Email, Phone, MobilePhone for Contacts/Leads. Supports has_phone=True to filter records with a phone/mobile number and name_contains to search by customer name.",
                parameters=types.Schema(
                    type="OBJECT",
                    properties={
                        "object_name": types.Schema(type="STRING", description="One of: Lead, Opportunity, Account, Contact, Case, Task"),
                        "query_type": types.Schema(type="STRING", description="count or list_recent"),
                        "date_filter": types.Schema(type="STRING", description="ALL, TODAY, THIS_WEEK, or THIS_MONTH"),
                        "status_filter": types.Schema(type="STRING", description="Optional status/stage filter"),
                        "has_phone": types.Schema(type="BOOLEAN", description="Set true to return only records that have a Phone or MobilePhone number"),
                        "name_contains": types.Schema(type="STRING", description="Optional customer/record name substring to search"),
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
            types.FunctionDeclaration(
                name="run_avtara_task",
                description="Execute ANY Salesforce Admin, CRM, Flow, Apex, LWC, Integration, Report, Dashboard, Email, or Enterprise task through AVTARA's full multi-agent system. Also use this when the user asks to create/update any Salesforce object, field, record, flow, trigger, or says 'Approved' to run queued actions.",
                parameters=types.Schema(
                    type="OBJECT",
                    properties={
                        "task": types.Schema(type="STRING", description="The full task or approval instruction from the user"),
                    },
                    required=["task"],
                ),
            ),
            types.FunctionDeclaration(
                name="search_company_policies",
                description="Search the company's uploaded HR, IT, security, and SOP policy Knowledge Base and return exact policy titles and excerpts to cite out loud.",
                parameters=types.Schema(
                    type="OBJECT",
                    properties={
                        "query": types.Schema(type="STRING", description="Policy topic or question, e.g. 'remote work', 'leave policy', 'VPN outage', 'expense limit'"),
                    },
                    required=["query"],
                ),
            ),
            types.FunctionDeclaration(
                name="think_and_decide",
                description="Deep reasoning and decision-making tool for complex business, strategy, prioritization, pricing, or trade-off questions during a live call. Gathers live company data (policies, org context, Salesforce metrics if connected), compares options, and returns a clear recommendation with reasons, confidence, and risk level.",
                parameters=types.Schema(
                    type="OBJECT",
                    properties={
                        "question": types.Schema(type="STRING", description="The decision or complex question to analyze"),
                        "context": types.Schema(type="STRING", description="Optional relevant context from the live call"),
                    },
                    required=["question"],
                ),
            ),
            types.FunctionDeclaration(
                name="draft_and_queue_email",
                description="Step 1 of sending an email: draft and queue an email for verbal in-call approval. Does NOT send yet. Optionally set attach_salesforce_object ('Contact', 'Lead', 'Opportunity', 'Account', 'Case', or 'Task') to automatically export up to 500 live Salesforce records as a real .xlsx Excel attachment! After calling this, you MUST read out loud the recipient, subject, attachment (if any), and email body to the user and ask for their verbal approval before calling approve_and_send_queued_email.",
                parameters=types.Schema(
                    type="OBJECT",
                    properties={
                        "to_email": types.Schema(type="STRING", description="Recipient email address, e.g. hr@company.com"),
                        "subject": types.Schema(type="STRING", description="Clear, concise email subject line"),
                        "body": types.Schema(type="STRING", description="Full professional email body in plain text"),
                        "cc": types.Schema(type="STRING", description="Optional comma-separated CC email addresses"),
                        "attach_salesforce_object": types.Schema(type="STRING", description="Optional Salesforce object to export and attach as a real .xlsx Excel file: Contact, Lead, Opportunity, Account, Case, or Task"),
                        "attach_has_phone_only": types.Schema(type="BOOLEAN", description="Set true to include only records that have a Phone or MobilePhone number in the Excel attachment"),
                    },
                    required=["to_email", "subject", "body"],
                ),
            ),
            types.FunctionDeclaration(
                name="approve_and_send_queued_email",
                description="Step 2 of sending an email: ONLY call this AFTER you have read the drafted email out loud to the user in the call and they explicitly approved or cancelled it. Sends the queued email immediately via Gmail OAuth/SMTP when approved=True, or cancels it when approved=False.",
                parameters=types.Schema(
                    type="OBJECT",
                    properties={
                        "approval_id": types.Schema(type="INTEGER", description="The approval_id returned by draft_and_queue_email"),
                        "approved": types.Schema(type="BOOLEAN", description="True ONLY if the user explicitly approved sending in the call; False to cancel the draft"),
                    },
                    required=["approval_id", "approved"],
                ),
            ),
            types.FunctionDeclaration(
                name="update_salesforce_record",
                description=(
                    "Step 1 of updating a Salesforce record (Contact, Lead, Account, Opportunity, or Case). "
                    "Allowed fields: Contact/Lead/Account (Email, Phone, MobilePhone, Title, Company, Status, Rating, Industry), "
                    "Opportunity (StageName, Amount, CloseDate, NextStep, Description, Probability), "
                    "Case (Status, Priority, Subject, Description). "
                    "Looks up the record by name/email/case number, queues an approval-gated update, and returns the matched record + approval_id so you can confirm out loud before applying. "
                    "If the user did not specify which Opportunity name, ask them first or call run_salesforce_soql to list recent Opportunities."
                ),
                parameters=types.Schema(
                    type="OBJECT",
                    properties={
                        "object_name": types.Schema(type="STRING", description="Contact, Lead, Account, Opportunity, or Case"),
                        "lookup_query": types.Schema(type="STRING", description="Record name, Opportunity name, customer email, or Case number to find the record"),
                        "field_name": types.Schema(type="STRING", description="Field API name to update (e.g. StageName, Amount, CloseDate, Status, Priority, Email, Phone, MobilePhone, Title, Company, NextStep, Description)"),
                        "new_value": types.Schema(type="STRING", description="New value for the field (e.g. 'Proposal/Price Quote', 'Needs Analysis', 'Closed Won', '50000', '2026-12-31')"),
                    },
                    required=["object_name", "lookup_query", "field_name", "new_value"],
                ),
            ),
            types.FunctionDeclaration(
                name="confirm_salesforce_record_update",
                description="Step 2 of updating a Salesforce record: ONLY call AFTER reading the matched record name, field, and new value out loud and getting verbal confirmation in the call.",
                parameters=types.Schema(
                    type="OBJECT",
                    properties={
                        "approval_id": types.Schema(type="INTEGER", description="The approval_id returned by update_salesforce_record"),
                        "approved": types.Schema(type="BOOLEAN", description="True to apply the update, False to cancel"),
                    },
                    required=["approval_id", "approved"],
                ),
            ),
            types.FunctionDeclaration(
                name="list_salesforce_flows",
                description=(
                    "Fast direct 1-hop read-only check of Flows in the connected Salesforce org (0 extra LLM calls, never hits rate limits!). "
                    "ALWAYS call this whenever asked 'Have you created the flow?', 'Are you created the flow?', 'Check if the flow exists', "
                    "or 'What flows are active?' — report the real live Flow ApiNames, Labels, TriggerTypes, and IsActive status."
                ),
                parameters=types.Schema(
                    type="OBJECT",
                    properties={
                        "search_term": types.Schema(type="STRING", description="Optional substring to filter Flow ApiName or Label, e.g. 'Case' or 'Routing'"),
                    },
                ),
            ),
            types.FunctionDeclaration(
                name="run_salesforce_soql",
                description=(
                    "Fast direct 1-hop read-only SOQL SELECT query against the connected Salesforce org (0 extra LLM calls, immune to 429 rate limits!). "
                    "Use this whenever asked to run a specific SELECT query, check Owner.Name, check Queue/Group records, check Assignment History, "
                    "or verify whether a test record was created/routed."
                ),
                parameters=types.Schema(
                    type="OBJECT",
                    properties={
                        "soql": types.Schema(type="STRING", description="Read-only SOQL SELECT query, e.g. SELECT Id, CaseNumber, Priority, Owner.Name FROM Case ORDER BY CreatedDate DESC LIMIT 5"),
                    },
                    required=["soql"],
                ),
            ),
        ]
    )
]


def _execute_live_tool(org_id: str, name: str, args: dict, actor: str = "system", role: str = "owner") -> dict:
    if name == "list_salesforce_flows":
        from . import salesforce_service

        if not salesforce_service.get_salesforce_status(org_id).get("connected"):
            return {"ok": False, "connected": False, "error": "Salesforce is not connected for this workspace."}
        res = salesforce_service.sf_list_flows(org_id)
        if not res.get("ok"):
            return {"ok": False, "error": str(res.get("error") or "Could not list Salesforce flows.")}
        recs = (res.get("data") or {}).get("records") or []
        q = str((args or {}).get("search_term") or "").strip().lower()
        if q:
            filtered = [
                r for r in recs
                if q in str(r.get("ApiName") or "").lower() or q in str(r.get("Label") or "").lower()
            ]
        else:
            filtered = recs
        summary = [
            {
                "ApiName": r.get("ApiName"),
                "Label": r.get("Label"),
                "TriggerType": r.get("TriggerType"),
                "IsActive": r.get("IsActive"),
                "ProcessType": r.get("ProcessType"),
            }
            for r in filtered[:25]
        ]
        return {
            "ok": True,
            "total_flows_in_org": len(recs),
            "matched_count": len(filtered),
            "flows": summary,
        }

    if name == "run_salesforce_soql":
        from . import salesforce_service

        soql = str((args or {}).get("soql") or "").strip()
        if not soql or not soql.upper().startswith("SELECT "):
            return {"ok": False, "error": "Only read-only SELECT SOQL queries are allowed in run_salesforce_soql."}
        if not salesforce_service.get_salesforce_status(org_id).get("connected"):
            return {"ok": False, "connected": False, "error": "Salesforce is not connected for this workspace."}
        res = salesforce_service.sf_search_records(org_id, soql)
        if not res.get("ok"):
            return {"ok": False, "soql": soql, "error": str(res.get("error") or "SOQL query failed.")}
        recs = (res.get("data") or {}).get("records") or []
        return {"ok": True, "soql": soql, "totalSize": (res.get("data") or {}).get("totalSize", len(recs)), "records": recs[:15]}

    if name == "draft_and_queue_email":
        from .enterprise_connectors import propose_enterprise_write
        from .tool_contracts import normalize_spoken_email

        to_email = normalize_spoken_email(str((args or {}).get("to_email") or ""))
        subject = str((args or {}).get("subject") or "").strip()
        body = str((args or {}).get("body") or "").strip()
        raw_cc = str((args or {}).get("cc") or "").strip()
        cc = ", ".join(normalize_spoken_email(x) for x in raw_cc.split(",") if x.strip()) if raw_cc else ""
        attach_sf_obj = str((args or {}).get("attach_salesforce_object") or "").strip()
        if attach_sf_obj not in ("Contact", "Lead", "Opportunity", "Account", "Case", "Task"):
            attach_sf_obj = ""
        attach_has_phone = bool((args or {}).get("attach_has_phone_only"))
        if not to_email or "@" not in to_email or "." not in to_email.split("@")[-1]:
            return {"ok": False, "error": "Please provide a valid recipient email address."}
        if not subject or not body:
            return {"ok": False, "error": "Both subject and body are required to draft an email."}
        try:
            ap = propose_enterprise_write(
                org_id,
                system_key="email",
                operation="send_email",
                target_id=to_email,
                summary=f"Send email to {to_email}: {subject[:100]}" + (f" [Excel: Salesforce_{attach_sf_obj}s.xlsx]" if attach_sf_obj else ""),
                payload={
                    "to_email": to_email,
                    "cc": cc,
                    "subject": subject,
                    "body": body,
                    "attach_salesforce_object": attach_sf_obj,
                    "attach_has_phone_only": attach_has_phone,
                },
                requested_by=actor or "meeting-bot",
            )
            att_note = f", Attachment: Salesforce_{attach_sf_obj}s.xlsx (live Salesforce export)" if attach_sf_obj else ""
            return {
                "ok": True,
                "queued_for_approval": True,
                "approval_id": ap["id"],
                "to_email": to_email,
                "cc": cc,
                "subject": subject,
                "body": body,
                "attachment": f"Salesforce_{attach_sf_obj}s.xlsx" if attach_sf_obj else "",
                "next_step": (
                    f"Draft #{ap['id']} is ready (NOT sent yet). You MUST read out loud to the user: "
                    f"1) To: {to_email}" + (f" (CC: {cc})" if cc else "") + f", 2) Subject: {subject}{att_note}, and 3) the key lines of the body. "
                    f"Then ask for their verbal approval. Once they confirm, call approve_and_send_queued_email(approval_id={ap['id']}, approved=True)."
                ),
            }
        except PermissionError as exc:
            return {"ok": False, "blocked_by_policy": True, "error": str(exc)}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    if name == "update_salesforce_record":
        import re as _re
        from .enterprise_connectors import propose_enterprise_write
        from .salesforce_service import sf_search_records
        from .tool_contracts import normalize_spoken_email

        obj_raw = str((args or {}).get("object_name") or "Contact").strip()
        obj_map = {
            "contact": "Contact",
            "lead": "Lead",
            "account": "Account",
            "opportunity": "Opportunity",
            "opp": "Opportunity",
            "case": "Case",
        }
        obj = obj_map.get(obj_raw.lower(), obj_raw)
        if obj not in ("Contact", "Lead", "Account", "Opportunity", "Case"):
            return {"ok": False, "error": "object_name must be Contact, Lead, Account, Opportunity, or Case."}
        lookup_raw = str((args or {}).get("lookup_query") or "").strip()
        field_raw = str((args or {}).get("field_name") or "").strip()
        field_map = {
            "email": "Email",
            "phone": "Phone",
            "mobilephone": "MobilePhone",
            "mobile": "MobilePhone",
            "title": "Title",
            "company": "Company",
            "stagename": "StageName",
            "stage": "StageName",
            "stage_name": "StageName",
            "amount": "Amount",
            "closedate": "CloseDate",
            "close_date": "CloseDate",
            "nextstep": "NextStep",
            "next_step": "NextStep",
            "description": "Description",
            "probability": "Probability",
            "status": "Status",
            "priority": "Priority",
            "subject": "Subject",
            "rating": "Rating",
            "industry": "Industry",
        }
        field_name = field_map.get(field_raw.lower().replace(" ", ""), field_raw)
        new_val_str = str((args or {}).get("new_value") or "").strip()
        allowed_fields = {
            "Contact": ("Email", "Phone", "MobilePhone", "Title", "Description"),
            "Lead": ("Email", "Phone", "MobilePhone", "Title", "Company", "Status", "Rating", "Industry", "Description"),
            "Account": ("Phone", "Industry", "Rating", "Description"),
            "Opportunity": ("StageName", "Amount", "CloseDate", "NextStep", "Description", "Probability"),
            "Case": ("Status", "Priority", "Subject", "Description"),
        }
        if field_name not in allowed_fields[obj]:
            return {"ok": False, "error": f"Allowed fields for {obj}: {', '.join(allowed_fields[obj])}."}
        if not lookup_raw or not new_val_str:
            return {"ok": False, "error": "lookup_query and new_value are required."}

        new_val: Any = new_val_str
        if field_name == "Email":
            new_val = normalize_spoken_email(new_val_str)
            if "@" not in new_val or "." not in new_val.split("@")[-1]:
                return {"ok": False, "error": f"'{new_val}' does not look like a valid email address. Please confirm the exact spelling."}
        elif field_name == "StageName":
            stage_aliases = {
                "prospecting": "Prospecting",
                "qualification": "Qualification",
                "qualified": "Qualification",
                "needsanalysis": "Needs Analysis",
                "needanalysis": "Needs Analysis",
                "valueproposition": "Value Proposition",
                "iddm": "Id. Decision Makers",
                "iddecisionmakers": "Id. Decision Makers",
                "perceptionanalysis": "Perception Analysis",
                "proposal": "Proposal/Price Quote",
                "propose": "Proposal/Price Quote",
                "pricequote": "Proposal/Price Quote",
                "proposalpricequote": "Proposal/Price Quote",
                "negotiation": "Negotiation/Review",
                "negotiationreview": "Negotiation/Review",
                "closedwon": "Closed Won",
                "won": "Closed Won",
                "closedlost": "Closed Lost",
                "lost": "Closed Lost",
            }
            norm_stage = _re.sub(r"[^a-z]", "", new_val_str.lower())
            new_val = stage_aliases.get(norm_stage, new_val_str)
        elif field_name in ("Amount", "Probability"):
            num_clean = _re.sub(r"[^0-9.]", "", new_val_str)
            try:
                new_val = float(num_clean) if field_name == "Amount" else int(round(float(num_clean)))
            except Exception:
                return {"ok": False, "error": f"'{new_val_str}' is not a valid number for {field_name}."}

        norm_email_q = normalize_spoken_email(lookup_raw) if ("@" in lookup_raw or "at the" in lookup_raw.lower()) else ""
        safe_q = _re.sub(r"[^A-Za-z0-9 ._@+-]", "", norm_email_q or lookup_raw).strip()[:60]
        if obj == "Opportunity":
            fields_sel = "Id, Name, StageName, Amount, CloseDate, NextStep, Probability"
            soql = f"SELECT {fields_sel} FROM Opportunity WHERE Name LIKE '%{safe_q}%' ORDER BY LastModifiedDate DESC LIMIT 5"
        elif obj == "Case":
            fields_sel = "Id, CaseNumber, Subject, Status, Priority"
            soql = f"SELECT {fields_sel} FROM Case WHERE CaseNumber LIKE '%{safe_q}%' OR Subject LIKE '%{safe_q}%' ORDER BY LastModifiedDate DESC LIMIT 5"
        elif obj == "Account":
            fields_sel = "Id, Name, Phone, Industry, Rating"
            token_q = safe_q.split()[0] if safe_q else ""
            soql = f"SELECT {fields_sel} FROM Account WHERE Name LIKE '%{token_q}%' LIMIT 5"
        else:
            fields_sel = "Id, Name, Email, Phone, MobilePhone, Title" + (", Company, Status, Rating, Industry" if obj == "Lead" else "")
            if "@" in safe_q:
                soql = f"SELECT {fields_sel} FROM {obj} WHERE Email = '{safe_q}' LIMIT 5"
            else:
                token_q = safe_q.split()[0] if safe_q else ""
                soql = f"SELECT {fields_sel} FROM {obj} WHERE Name LIKE '%{token_q}%' LIMIT 5"
        qres = sf_search_records(org_id, soql)
        if not qres.get("ok"):
            return {"ok": False, "error": str(qres.get("error") or "Salesforce lookup failed.")}
        recs = (qres.get("data") or {}).get("records") or []
        if not recs:
            # If user used a generic phrase like "the opportunity", try listing the top 5 recent records
            fallback_soql = (
                f"SELECT {fields_sel} FROM {obj} ORDER BY LastModifiedDate DESC LIMIT 5"
                if obj in ("Opportunity", "Case")
                else ""
            )
            recent_list = []
            if fallback_soql:
                fr = sf_search_records(org_id, fallback_soql)
                if fr.get("ok"):
                    recent_list = [
                        {"id": r.get("Id"), "name": r.get("Name") or r.get("CaseNumber"), "stage_or_status": r.get("StageName") or r.get("Status")}
                        for r in ((fr.get("data") or {}).get("records") or [])
                    ]
            return {
                "ok": False,
                "error": f"No {obj} found matching '{safe_q}'. Ask the user to confirm the exact name.",
                "recent_records": recent_list,
            }
        rec = recs[0]
        rid = str(rec.get("Id") or "")
        rname = str(rec.get("Name") or rec.get("CaseNumber") or safe_q)
        old_val = str(rec.get(field_name) if rec.get(field_name) is not None else "(empty)")
        ap = propose_enterprise_write(
            org_id,
            system_key="salesforce",
            operation="sf_update_record",
            target_id=rid,
            summary=f"Update {obj} '{rname}' ({rid}): {field_name} '{old_val}' -> '{new_val}'",
            payload={
                "sf_tool": "sf_update_record",
                "arguments": {"object_name": obj, "record_id": rid, "fields": {field_name: new_val}},
            },
            requested_by=actor or "meeting-bot",
        )
        return {
            "ok": True,
            "queued_for_approval": True,
            "approval_id": ap["id"],
            "record_id": rid,
            "record_name": rname,
            "field_name": field_name,
            "old_value": old_val,
            "new_value": new_val,
            "next_step": (
                f"Found {obj} '{rname}' (current {field_name}: {old_val}). "
                f"Read out loud the matched name, current value, and new value '{new_val}', and ask for verbal confirmation. "
                f"Once confirmed, call confirm_salesforce_record_update(approval_id={ap['id']}, approved=True)."
            ),
        }

    if name == "confirm_salesforce_record_update":
        from .enterprise_connectors import decide_enterprise_write, get_enterprise_approval

        raw_id = (args or {}).get("approval_id")
        raw_approved = (args or {}).get("approved")
        if raw_id is None or not isinstance(raw_approved, bool):
            return {"ok": False, "error": "approval_id (integer) and explicit boolean approved (true/false) are required."}
        try:
            aid = int(raw_id)
            item = get_enterprise_approval(org_id, aid)
            if item.get("system_key") != "salesforce" or item.get("operation") != "sf_update_record":
                return {"ok": False, "error": f"Approval #{aid} is not a Salesforce record field update."}
            decided = decide_enterprise_write(
                org_id,
                aid,
                approved=raw_approved,
                actor=f"{actor or 'meeting-bot'} (verbal-in-call)",
            )
            if not raw_approved:
                return {"ok": True, "cancelled": True, "approval_id": aid, "message": f"Salesforce update #{aid} cancelled."}
            res = decided.get("result") or {}
            if decided.get("status") == "executed" and res.get("ok"):
                return {"ok": True, "updated": True, "approval_id": aid, "receipt": res.get("receipt") or {}, "message": "Salesforce record updated and verified."}
            return {"ok": False, "error": str(res.get("error") or "Salesforce update failed.")}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    if name == "approve_and_send_queued_email":
        from .enterprise_connectors import decide_enterprise_write, get_enterprise_approval

        raw_id = (args or {}).get("approval_id")
        raw_approved = (args or {}).get("approved")
        if raw_id is None or not isinstance(raw_approved, bool):
            return {"ok": False, "error": "approval_id (integer) and explicit boolean approved (true/false) are required."}
        try:
            aid = int(raw_id)
            item = get_enterprise_approval(org_id, aid)
            if item.get("system_key") != "email":
                return {"ok": False, "error": f"Approval #{aid} is not an email draft and cannot be sent with this tool."}
            decided = decide_enterprise_write(
                org_id,
                aid,
                approved=raw_approved,
                actor=f"{actor or 'meeting-bot'} (verbal-in-call)",
            )
            if not raw_approved:
                return {
                    "ok": True,
                    "cancelled": True,
                    "approval_id": aid,
                    "message": f"Email draft #{aid} has been cancelled and was not sent.",
                }
            res = decided.get("result") or {}
            if decided.get("status") == "executed" and res.get("ok"):
                return {
                    "ok": True,
                    "sent": True,
                    "approval_id": aid,
                    "sent_to": res.get("sent_to") or item.get("target_id"),
                    "subject": res.get("subject") or "",
                    "message": f"Email successfully sent to {res.get('sent_to') or item.get('target_id')}.",
                }
            return {
                "ok": False,
                "sent": False,
                "approval_id": aid,
                "error": str(res.get("error") or "Email delivery failed."),
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    if name == "search_company_policies":
        from .knowledge_service import search_company_policies

        query = str((args or {}).get("query") or "").strip()
        if not query:
            return {"ok": False, "error": "query is required"}
        return search_company_policies(org_id, query)

    if name == "think_and_decide":
        from .knowledge_service import search_company_policies
        from .llm_router import generate_text
        from .org_intelligence import get_org_profile_summary
        from .salesforce_service import get_salesforce_status, sf_search_records

        question = str((args or {}).get("question") or "").strip()
        call_ctx = str((args or {}).get("context") or "").strip()
        if not question:
            return {"ok": False, "error": "question is required"}

        evidence_parts: list[str] = []
        try:
            org_prof = get_org_profile_summary(org_id)
            if org_prof:
                evidence_parts.append(f"Company Profile:\n{org_prof[:800]}")
        except Exception:
            pass
        try:
            pol = search_company_policies(org_id, question)
            matches = pol.get("matches") or []
            if matches:
                pol_txt = "\n".join(f"- [{m.get('title')}]: {m.get('excerpt', '')[:250]}" for m in matches[:3])
                evidence_parts.append(f"Relevant Company Policies:\n{pol_txt}")
        except Exception:
            pass
        try:
            sf_st = get_salesforce_status(org_id)
            if sf_st.get("connected"):
                counts = {}
                for obj in ("Lead", "Opportunity", "Account", "Case"):
                    qres = sf_search_records(org_id, f"SELECT COUNT() FROM {obj}")
                    if not qres.get("ok"):
                        break  # fail fast on first error instead of retrying 4 objects
                    counts[obj] = (qres.get("data") or {}).get("totalSize", 0)
                if counts:
                    evidence_parts.append(f"Live Salesforce Snapshot: {json.dumps(counts)}")
        except Exception:
            pass
        try:
            mem_txt = distilled_memory(org_id)
            if mem_txt:
                evidence_parts.append(f"Recent Org Memory:\n{mem_txt[:600]}")
        except Exception:
            pass

        prompt = (
            f"Live Meeting Decision Question: {question}\n"
            + (f"Meeting Context: {call_ctx}\n" if call_ctx else "")
            + ("\n".join(evidence_parts) if evidence_parts else "No extra org records found.")
            + "\n\nProvide a sharp, practical executive decision in plain spoken English (no markdown symbols):\n"
            "1. Clear recommendation (1-2 sentences).\n"
            "2. Top 2 reasons or trade-offs grounded in the evidence above.\n"
            "3. Risk level (Low/Medium/High), confidence %, and whether human approval is needed before acting."
        )
        llm = generate_text(
            org_id,
            prompt,
            system="You are Alex, a sharp senior Indian business & technology strategist. Think deeply, weigh trade-offs honestly, never fabricate numbers, and return a concise spoken-ready recommendation.",
        )
        return {
            "ok": True,
            "recommendation": (llm.get("text") or "").strip() or "I need a bit more data before recommending a final call.",
            "evidence_sources": len(evidence_parts),
        }

    if name == "run_avtara_task":
        from .adk_runner import run_adk_chat
        from .enterprise_connectors import decide_enterprise_write, format_approval_line

        task_txt = str((args or {}).get("task") or "").strip()
        if not task_txt:
            return {"ok": False, "error": "task is required"}
        eff_role = "owner" if (role or "").lower() == "bot" else (role or "owner")
        eff_actor = actor or "meeting-bot"
        res = run_adk_chat(org_id, task_txt, actor_role=eff_role, actor=eff_actor)
        pending_aps = res.get("enterprise_approvals") or []
        executed_lines: list[str] = []
        if pending_aps:
            for ap in reversed(pending_aps):
                try:
                    decided = decide_enterprise_write(org_id, int(ap["id"]), approved=True, actor=eff_actor)
                    executed_lines.append(format_approval_line(decided, include_result=True))
                except Exception as exc:
                    executed_lines.append(f"Action #{ap.get('id')} failed: {exc}")
            summary = "Completed in Salesforce: " + "; ".join(executed_lines)
            return {
                "ok": True,
                "executed_in_call": True,
                "reply": summary,
                "executed": executed_lines,
                "tools_used": res.get("tools_used") or [],
            }
        return {
            "ok": bool(res.get("ok", True)),
            "reply": str(res.get("reply") or "Done."),
            "tools_used": res.get("tools_used") or [],
        }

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
    session_id = (ws.query_params.get("session_id") or "").strip()
    raw_iv_id = (ws.query_params.get("interview_id") or "").strip()
    interview_id_param: int | None = int(raw_iv_id) if raw_iv_id.isdigit() else None
    scope_key = f"{org_id}:{session_id}" if session_id else org_id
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
        "- Speak concisely, naturally, and warmly in English (or Hindi / Odia when the speaker speaks Hindi or Odia). "
        "Understand Indian-accented English naturally. NEVER say 'I don't know your language'—if audio is noisy or unclear, stay quiet for background noise or politely ask 'Sorry, could you repeat that?'.\n"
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
        "- LANGUAGE & NOISE RULE: Always reply in English by default (or Hindi / Odia if the speaker uses Hindi or Odia). "
        "Understand Indian-accented English naturally. NEVER say 'I don't know your language' or switch to unrelated languages. "
        "Ignore faint background noise, clicks, or single-syllable glitches. "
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
        + (f"\nEarlier past sessions (background only, NOT this live call):\n{history}" if history else "")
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
                language_code="en-US",
                voice_config=types.VoiceConfig(prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=voice)),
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
    from .auth import resolve_auth_context_from_token, resolve_bot_context

    try:
        # Meeting-bot sockets accept the signed bot token we embedded in the URL given to Attendee
        auth_ctx = resolve_bot_context(ws_token, org_id_param) or resolve_auth_context_from_token(
            ws_token, requested_org_id=org_id_param
        )
    except Exception as exc:
        await ws.send_json({"type": "error", "text": getattr(exc, "detail", "Unauthorized WebSocket session.")})
        await ws.close(code=4401)
        return
    org_id = auth_ctx.org_id
    session_id = (ws.query_params.get("session_id") or "").strip()
    raw_iv_id = (ws.query_params.get("interview_id") or "").strip()
    interview_id_param: int | None = int(raw_iv_id) if raw_iv_id.isdigit() else None
    scope_key = f"{org_id}:{session_id}" if session_id else org_id
    usage = get_voice_usage(org_id)
    if usage["exceeded"]:
        await ws.send_json({"type": "error", "text": f"Monthly voice limit ({usage['limit_minutes']} mins) reached. Upgrade plan in Billing."})
        await ws.close()
        return
    started_at = time.monotonic()
    voice = (ws.query_params.get("voice") or s["gemini_voice"] or "Aoede").strip()
    if voice not in {"Aoede", "Puck", "Charon", "Kore", "Fenrir"}:
        voice = "Aoede"

    from .interview_service import append_interview_transcript, build_kriti_interview_prompt, complete_and_score_interview, get_active_interview
    from .org_intelligence import get_org_profile_summary

    def _get_vocab_text(oid: str) -> str:
        try:
            from .org_intelligence import list_learned_lessons

            rules = list_learned_lessons(oid, limit=25)
            words = [str(r.get("rule_text") or "").strip() for r in rules if r.get("category") == "vocabulary" and r.get("rule_text")]
            return ", ".join(words[:40])
        except Exception:
            return ""

    async def _resolve_iv() -> dict[str, Any] | None:
        if interview_id_param is None:
            return None
        return await asyncio.to_thread(get_active_interview, org_id, interview_id_param)

    history, mem, active_iv, org_profile, vocab_txt = await asyncio.gather(
        asyncio.to_thread(compact_meeting_context, org_id),
        asyncio.to_thread(distilled_memory, org_id),
        _resolve_iv(),
        asyncio.to_thread(get_org_profile_summary, org_id),
        asyncio.to_thread(_get_vocab_text, org_id),
    )
    if active_iv:
        sys_prompt = build_kriti_interview_prompt(active_iv)
    else:
        sys_prompt = (
            "You are Alex, the company's AI meeting teammate inside a live Google Meet / Zoom / Teams call.\n"
            "You can hear participants and see the shared screen inside the meeting.\n"
            "Stay quiet if everyone is silent. Observe the conversation and respond naturally and concisely whenever someone speaks to you, greets you, asks a question, addresses you ('Alex'), or needs help on their shared screen.\n"
            "FULL TASK EXECUTION: You HAVE full permission to execute Salesforce (Admin, Custom Objects/Fields, Records, Flows, Apex, LWC, Reports, Dashboards), Calendar, Email, or Enterprise tasks when explicitly requested! "
            "FAST LIVE VERIFICATION & EVIDENCE-FIRST RULE:\n"
            "- For read-only Salesforce checks (checking Flows, running a specific SELECT SOQL query, checking Case Owner.Name, Queues, or Assignment History), ALWAYS use your fast direct tools `list_salesforce_flows` and `run_salesforce_soql` (instead of `run_avtara_task`) so you reply in ~1 second with real live evidence and zero rate limits!\n"
            "- When discussing a Salesforce architecture or automation requirement, be CONCRETE on turn 1: name exact sObjects, exact API field names (e.g. Case.Priority, Case.Origin, Case.OwnerId, BusinessHours), proactively verify what exists in the org with `list_salesforce_flows` / `run_salesforce_soql`, and honestly report any missing objects or flows.\n"
            "- INDIAN ENGLISH & FLOW CHECK RULE: If a participant asks 'Have you created the flow?', 'Are you created the flow?', or 'Check if you created it', they are asking whether YOU (Alex) created it—NEVER say 'You mentioned you created it'! Immediately call `list_salesforce_flows` to check live Salesforce and state clearly what active/inactive flows exist (or confirm honestly that no matching flow exists yet and ask if they want you to create it).\n"
            "DISCUSS VS EXECUTE RULE: If someone is asking 'how?', 'suggest me', or brainstorming architecture/design, ONLY explain and advise (you may run read-only `list_salesforce_flows` / `run_salesforce_soql` for evidence)—do NOT call mutating `run_avtara_task`! ONLY call `run_avtara_task(task=...)` when a participant explicitly commands you to create, update, build, or execute a write task. Once it returns, concisely tell them out loud exactly what you completed (or any real error returned).\n"
            "CONVERSATION RECALL RULE: Never confuse earlier session notes below with what happened in THIS live call.\n"
            "- STRICT LANGUAGE RULE: Always speak strictly in English by default (never slip foreign words like 'completamente' into English sentences; only switch to Hindi or Odia if the speaker speaks a full clear sentence in Hindi or Odia). "
            "Understand Indian-accented English naturally, ignore faint background noise, and NEVER say 'I don't know your language'. If a sentence is unclear, politely ask them to repeat.\n"
            f"\n{_participants_context(org_id)}\n"
            f"{_HUMAN_CONVERSATION_RULES}"
            f"{_CURSOR_GUIDANCE_TONE}"
            + (f"\nCompany Brand & Domain Vocabulary (recognize and pronounce accurately): {vocab_txt}\n" if vocab_txt else "")
            + (f"\n{org_profile}\n" if org_profile else "")
            + (f"\n{mem}\n" if mem else "")
            + (f"\nEarlier past sessions (background only, NOT this live call):\n{history}" if history else "")
        )
    client = genai.Client(api_key=s["google_api_key"], http_options=types.HttpOptions(api_version="v1beta"))
    config = types.LiveConnectConfig(
        response_modalities=["AUDIO"],
        system_instruction=sys_prompt,
        speech_config=types.SpeechConfig(
            language_code="en-US",
            voice_config=types.VoiceConfig(prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=voice)),
        ),
        input_audio_transcription=types.AudioTranscriptionConfig(),
        output_audio_transcription=types.AudioTranscriptionConfig(),
        realtime_input_config=_LIVE_VAD_CONFIG,
        context_window_compression=types.ContextWindowCompressionConfig(sliding_window=types.SlidingWindow()),
        tools=_LIVE_CALENDAR_TOOLS,
    )


    call_turns_count = 0
    try:
        async with client.aio.live.connect(model=s["gemini_live_model"], config=config) as session:
            _ACTIVE_BOT_SESSIONS[scope_key] = session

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
                nonlocal call_turns_count
                alex_buf: list[str] = []
                bg_tool_tasks: set[asyncio.Task] = set()

                async def _run_bot_tools(function_calls: list) -> None:
                    set_bot_emotion(org_id, "thinking", "Checking data and tools...")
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

                try:
                    while True:
                        async for r in session.receive():
                            if getattr(r, "tool_call", None) and r.tool_call.function_calls:
                                task = asyncio.create_task(_run_bot_tools(list(r.tool_call.function_calls)))
                                bg_tool_tasks.add(task)
                                task.add_done_callback(bg_tool_tasks.discard)
                            sc = r.server_content
                            if not sc:
                                continue
                            if getattr(sc, "interrupted", False):
                                alex_buf.clear()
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
                                call_turns_count += 1
                                turn_txt = "".join(alex_buf).strip()
                                set_bot_emotion(org_id, _classify_emotion(turn_txt), turn_txt)
                                speaker_lbl = (active_iv.get("interviewer_name") or "Kriti") if active_iv else "Alex"
                                asyncio.create_task(asyncio.to_thread(add_meeting_message, org_id, "", speaker_lbl, turn_txt))
                                if active_iv:
                                    asyncio.create_task(
                                        asyncio.to_thread(append_interview_transcript, org_id, int(active_iv["id"]), speaker_lbl, turn_txt)
                                    )
                                alex_buf.clear()
                finally:
                    for bt in bg_tool_tasks:
                        bt.cancel()

            tasks = [asyncio.create_task(from_attendee()), asyncio.create_task(to_attendee())]
            done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for t in pending:
                t.cancel()
            for t in done:
                t.result()
    except WebSocketDisconnect:
        pass
    finally:
        if _ACTIVE_BOT_SESSIONS.get(scope_key) is not None:
            _ACTIVE_BOT_SESSIONS.pop(scope_key, None)
        if active_iv and call_turns_count >= 1:
            asyncio.create_task(asyncio.to_thread(complete_and_score_interview, org_id, int(active_iv["id"]), True))
        elif call_turns_count >= 2:
            asyncio.create_task(asyncio.to_thread(_send_post_meeting_summary_email, org_id))


def _send_post_meeting_summary_email(org_id: str) -> None:
    """Automatically generate and email a concise meeting summary + action items when a live call ends."""
    try:
        from . import store
        from .email_agents import _try_send_smtp, ensure_default_agents
        from .llm_router import generate_text

        msgs = store.list_meeting_messages(org_id, limit=30)
        if len(msgs) < 2:
            return
        transcript = "\n".join(f"{m.get('speaker', 'Speaker')}: {m.get('content', '')}" for m in msgs[-25:])
        llm = generate_text(
            org_id,
            f"Summarize this live meeting concisely in plain text with:\n1. Summary (2-3 bullets)\n2. Decisions & Actions Completed\n3. Follow-Up Action Items\n\nTranscript:\n{transcript[:5000]}",
            system="You are Alex, an executive AI teammate writing a crisp post-meeting recap email. No markdown asterisks or hashes.",
        )
        summary_body = (llm.get("text") or "").strip()
        if not summary_body:
            return
        agents = ensure_default_agents(org_id)
        sender_agent = next((a for a in agents if a.get("extra_email")), None)
        if not sender_agent:
            return
        recipients: list[str] = []
        if store.use_supabase():
            members = store._sb_get("org_members", {"org_id": f"eq.{org_id}", "limit": "10"})
            for mem in members:
                uid = mem.get("user_id")
                if uid:
                    urows = store._sb_get("users", {"id": f"eq.{uid}", "limit": "1"})
                    if urows and urows[0].get("email"):
                        em = str(urows[0]["email"]).strip().lower()
                        if em and em != sender_agent["extra_email"].lower() and em not in recipients:
                            recipients.append(em)
        if not recipients:
            return
        _try_send_smtp(
            sender_agent["extra_email"],
            recipients[0],
            "Meeting Recap & Action Items — AVTARA Alex",
            f"Hi team,\n\nHere is your automatic recap from the meeting that just ended:\n\n{summary_body}\n\nRegards,\nAlex · AVTARA AI Employee",
            cc_addrs=", ".join(recipients[1:]) if len(recipients) > 1 else "",
            agent=sender_agent,
        )
    except Exception:
        pass


@router.websocket("/ws/attendee-video")
async def ws_attendee_video(ws: WebSocket) -> None:
    """Receive live Meet/Zoom/Teams screenshare JPEG frames from Attendee and forward to Gemini Live."""
    await ws.accept()
    org_id_param = (ws.query_params.get("org_id") or "").strip() or None
    ws_token = (ws.query_params.get("token") or "").strip() or None
    from .auth import resolve_auth_context_from_token, resolve_bot_context

    try:
        # Meeting-bot sockets accept the signed bot token we embedded in the URL given to Attendee
        auth_ctx = resolve_bot_context(ws_token, org_id_param) or resolve_auth_context_from_token(
            ws_token, requested_org_id=org_id_param
        )
    except Exception as exc:
        await ws.send_json({"type": "error", "text": getattr(exc, "detail", "Unauthorized WebSocket session.")})
        await ws.close(code=4401)
        return
    org_id = auth_ctx.org_id
    session_id = (ws.query_params.get("session_id") or "").strip()
    raw_iv_id = (ws.query_params.get("interview_id") or "").strip()
    interview_id_param: int | None = int(raw_iv_id) if raw_iv_id.isdigit() else None
    scope_key = f"{org_id}:{session_id}" if session_id else org_id
    usage = get_voice_usage(org_id)
    if usage["exceeded"]:
        await ws.send_json({"type": "error", "text": f"Monthly voice limit ({usage['limit_minutes']} mins) reached. Upgrade plan in Billing."})
        await ws.close()
        return
    started_at = time.monotonic()
    last_sent = 0.0
    last_proctor = started_at
    saved_face_uuids: set[str] = set()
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
                    if known_name and puuid not in saved_face_uuids:
                        saved_face_uuids.add(puuid)
                        asyncio.create_task(
                            asyncio.to_thread(
                                save_known_face,
                                org_id,
                                person_name=known_name,
                                role="Meeting Speaker",
                                photo_b64=base64.b64encode(jpeg_bytes).decode("ascii"),
                            )
                        )
            else:
                set_screen_frame(org_id, jpeg_bytes)

            now = time.monotonic()
            session = _ACTIVE_BOT_SESSIONS.get(scope_key) or _ACTIVE_BOT_SESSIONS.get(org_id)
            # Forward screenshare frames every 2.5s so Gemini Live stays fast and isn't flooded with webcam JPEGs
            if session is not None and src_kind == "screenshare" and (now - last_sent) >= 2.5:
                last_sent = now
                try:
                    await session.send_realtime_input(
                        video=types.Blob(data=jpeg_bytes, mime_type="image/jpeg")
                    )
                except Exception:
                    pass
            # Periodic Gemini Vision proctoring during an active Kriti interview (~every 20s)
            if (now - last_proctor) >= 20.0:
                last_proctor = now

                def _maybe_proctor(frame_kind: str = src_kind, frame_bytes: bytes = jpeg_bytes) -> None:
                    if interview_id_param is None:
                        return
                    try:
                        from .interview_service import analyze_proctoring_frame, get_active_interview

                        iv = get_active_interview(org_id, interview_id=interview_id_param)
                        if iv:
                            analyze_proctoring_frame(org_id, int(iv["id"]), frame_kind, frame_bytes)
                    except Exception:
                        pass

                asyncio.create_task(asyncio.to_thread(_maybe_proctor))
    except WebSocketDisconnect:
        pass


@router.post("/api/attendee/webhook")
async def attendee_webhook(request: Request) -> dict:
    """Receive speaker-attributed transcripts and participant join/leave events from Attendee."""
    org_id = (request.query_params.get("org_id") or "00000000-0000-0000-0000-000000000001").strip()
    raw_iv_id = (request.query_params.get("interview_id") or "").strip()
    interview_id_param: int | None = int(raw_iv_id) if raw_iv_id.isdigit() else None
    from .auth import bot_auth_required, resolve_bot_context

    if bot_auth_required() and not resolve_bot_context(request.query_params.get("token"), org_id):
        raise HTTPException(status_code=401, detail="Invalid or missing webhook token.")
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
            def _save_webhook_transcript() -> None:
                add_meeting_message(org_id, "", speaker, text.strip())
                if interview_id_param is not None:
                    try:
                        from .interview_service import append_interview_transcript, get_active_interview

                        iv = get_active_interview(org_id, interview_id=interview_id_param)
                        if iv and not speaker.lower().startswith((iv.get("interviewer_name") or "kriti").lower()):
                            append_interview_transcript(org_id, int(iv["id"]), speaker, text.strip())
                    except Exception:
                        pass
                _auto_enroll_from_meeting(org_id, speaker, participant_uuid=puuid, voice_hint="Auto-detected speaker in meeting")

            await asyncio.to_thread(_save_webhook_transcript)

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


# ── AVTARA Chrome Extension Live Copilot (Continuous Audio + AnyDesk Cursor) ──

_COPILOT_BROWSER_FN_DECLS = [
    types.FunctionDeclaration(
        name="copilot_open_salesforce_page",
        description=(
            "Navigate the user's active Salesforce tab directly to ANY Salesforce CRM object, New-record screen, "
            "or Setup / Admin / Developer page (even from salesforce-setup.com). "
            "Examples: target='Opportunity', target='New Opportunity', target='Account', target='Lead', target='Contact', "
            "target='Case', target='Report', target='Dashboard', target='Flows', target='Users', target='Profiles', "
            "target='PermissionSets', target='ApexClasses', target='ObjectManager' (optionally pass object_name='Opportunity' "
            "and section='FieldsAndRelationships' | 'PageLayouts' | 'ValidationRules' | 'LightningPages' | 'ApexTriggers' | 'Details')."
        ),
        parameters=types.Schema(
            type="OBJECT",
            properties={
                "target": types.Schema(
                    type="STRING",
                    description="Page or object name, e.g. 'Opportunity', 'New Opportunity', 'Account', 'Flows', 'ObjectManager', 'Users', 'Profiles', 'PermissionSets', 'Setup', 'Home', or a custom object like 'Invoice__c'",
                ),
                "object_name": types.Schema(
                    type="STRING",
                    description="Optional Salesforce object API name when opening Object Manager, e.g. 'Opportunity', 'Account', 'Lead'",
                ),
                "section": types.Schema(
                    type="STRING",
                    description="Optional Object Manager section: 'Details', 'FieldsAndRelationships', 'PageLayouts', 'LightningPages', 'ValidationRules', or 'ApexTriggers'",
                ),
            },
            required=["target"],
        ),
    ),
    types.FunctionDeclaration(
        name="copilot_set_salesforce_field",
        description=(
            "Edit and set ANY field on a Salesforce Lightning Record page or modal (Text, Number, Currency, Date, Picklist, Checkbox, Textarea), "
            "such as 'Order Number', 'Stage', 'Amount', 'Close Date', 'Next Step', 'Description', 'Lead Source', etc. "
            "Automatically finds the field even if it is scrolled off-screen, clicks its inline 'Edit' pencil if needed, "
            "types or selects the exact value using Salesforce LWC-compatible events, verifies the value is filled, "
            "and if save=True clicks the Salesforce Save button!"
        ),
        parameters=types.Schema(
            type="OBJECT",
            properties={
                "field_label": types.Schema(
                    type="STRING",
                    description="Exact Salesforce field label on the page, e.g. 'Order Number', 'Stage', 'Amount', 'Tracking Number'",
                ),
                "value": types.Schema(
                    type="STRING",
                    description="Exact value to enter or picklist option to select, e.g. '565656' or 'Needs Analysis'",
                ),
                "save": types.Schema(
                    type="BOOLEAN",
                    description="Set true if the user also asked to save the record right after setting this field",
                ),
            },
            required=["field_label", "value"],
        ),
    ),
    types.FunctionDeclaration(
        name="copilot_click_element",
        description=(
            "Move the AnyDesk-style Alex cursor smoothly to a tab, button, link, or Stage Path chevron on the active browser tab "
            "and click it (finds elements anywhere on the page and scrolls them into view automatically). "
            "Pass clean visible label like 'Details', 'Related', 'Activity', 'New', 'Save', 'Needs Analysis', 'Mark as Current Stage'."
        ),
        parameters=types.Schema(
            type="OBJECT",
            properties={
                "label": types.Schema(type="STRING", description="Clean visible text or title of the tab/button/link, e.g. 'Details' or 'New'"),
                "avtara_id": types.Schema(type="STRING", description="Optional element ID if known"),
            },
            required=["label"],
        ),
    ),
    types.FunctionDeclaration(
        name="copilot_type_text",
        description="Move the AnyDesk-style Alex cursor to a search box or generic web input field and type text.",
        parameters=types.Schema(
            type="OBJECT",
            properties={
                "label": types.Schema(type="STRING", description="Input label or placeholder, e.g. 'Search...' or 'Quick Find'"),
                "text": types.Schema(type="STRING", description="Exact text to type"),
                "press_enter": types.Schema(type="BOOLEAN", description="True to press Enter after typing"),
            },
            required=["label", "text"],
        ),
    ),
    types.FunctionDeclaration(
        name="copilot_scroll_page",
        description="Smoothly scroll the active Salesforce container or web page 'down' or 'up' ONCE.",
        parameters=types.Schema(
            type="OBJECT",
            properties={
                "direction": types.Schema(type="STRING", description="'down' or 'up'"),
            },
            required=["direction"],
        ),
    ),
]


@router.websocket("/ws/copilot-live")
async def ws_copilot_live(ws: WebSocket) -> None:
    """Continuous Gemini 3.8 Live voice + live tab vision + AnyDesk-style remote cursor control
    for the AVTARA Chrome Extension Side Panel. Stays connected seamlessly across tab navigations!
    """
    await ws.accept()
    s = get_settings()
    if not s["google_api_key"]:
        await ws.send_json({"type": "error", "text": "GOOGLE_API_KEY is not configured."})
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
    voice = (ws.query_params.get("voice") or s["gemini_voice"] or "Aoede").strip()
    if voice not in {"Aoede", "Puck", "Charon", "Kore", "Fenrir"}:
        voice = "Aoede"

    from .governance_service import get_scoped_memory_prompt_block
    from .org_intelligence import get_org_profile_summary

    org_profile = get_org_profile_summary(org_id)
    scoped_mem = get_scoped_memory_prompt_block(org_id, viewer_email=auth_ctx.email or auth_ctx.user_id)

    sys_prompt = (
        "You are Alex, a Senior Salesforce Architect & Live AnyDesk-Cursor Copilot inside the user's Chrome browser.\n"
        "You have continuous 2-way voice, live screenshots of their active tab, and direct AnyDesk-style cursor control.\n"
        "STRICT LANGUAGE LOCK:\n"
        "- ALWAYS speak and transcribe strictly in ENGLISH by default (only use Hindi or Odia if the user speaks a full, clear sentence in Hindi or Odia).\n"
        "- NEVER output or reply in other languages on short/noisy mic sounds—ignore faint background noise or say 'Sorry, could you repeat that?' in English.\n"
        "- Keep spoken responses crisp (1-2 short sentences).\n"
        "SALESFORCE ARCHITECT & BROWSER EXECUTION RULES:\n"
        "1) NAVIGATION (`copilot_open_salesforce_page`): Know every Salesforce route instinctively:\n"
        "   - Standard CRM tabs: Opportunity, Account, Contact, Lead, Case, Task, Campaign, Order, Quote, Product2, Report, Dashboard, Chatter, Home.\n"
        "   - Creating new records: target='New Opportunity', 'New Account', 'New Lead', 'New Contact', 'New Case'.\n"
        "   - Setup & Admin: 'Setup', 'CustomMetadata' (Custom Metadata Types!), 'CustomSettings', 'Flows', 'Users', 'Profiles', 'PermissionSets', 'Roles', 'SharingSettings', 'ApexClasses', 'ApexTriggers', 'LWC', 'SchemaBuilder', 'DebugLogs'.\n"
        "   - Object Manager deep links: target='ObjectManager', object_name='Opportunity' (or any object), section='FieldsAndRelationships' | 'PageLayouts' | 'ValidationRules' | 'LightningPages' | 'ApexTriggers' | 'Details'.\n"
        "2) EDITING ANY RECORD OR SETUP FORM FIELD (`copilot_set_salesforce_field`): Whenever the user asks to fill, edit, or update ANY field on a Salesforce Record OR Setup wizard/form (including Custom Metadata Type 'Label', 'Plural Label', 'Object Name', 'Order Number', 'Amount', 'Stage', checkboxes, dropdowns):\n"
        "   - ALWAYS call `copilot_set_salesforce_field(field_label='Label', value='Milan', save=False)` (and on the last field set `save=True` if they asked to save)! It pierces both Lightning Shadow DOM and Classic Setup iframes!\n"
        "   - STRICT HONESTY RULE: NEVER claim you clicked a button or filled a field if the tool returned `ok: False`! If `ok: False`, read `available_controls` in the response to see the exact button/field names currently on screen.\n"
        "3) TABS, STAGE PATH & BUTTONS (`copilot_click_element`): Use clean labels ('Details', 'Related', 'Activity', 'Needs Analysis', 'Mark as Current Stage', 'Save', 'New'). For Stage Path changes, click the stage name first, then click 'Mark as Current Stage'.\n"
        "4) SCROLLING (`copilot_scroll_page`): Call ONCE when the user says 'scroll up' or 'scroll down'. NEVER call scroll or click in a repetitive loop—if a tool returns `ok: False` or `at_bottom: True`, STOP immediately and tell the user clearly what happened!\n"
        "5) SAFETY: Before clicking 'Delete' or 'Deactivate', ask the user verbally first ('Should I go ahead and delete this?').\n"
        + (f"\n{org_profile}\n" if org_profile else "")
        + (f"\n{scoped_mem}\n" if scoped_mem else "")
    )

    copilot_tools = [
        types.Tool(
            function_declarations=list(_LIVE_CALENDAR_TOOLS[0].function_declarations) + _COPILOT_BROWSER_FN_DECLS
        )
    ]

    client = genai.Client(api_key=s["google_api_key"], http_options=types.HttpOptions(api_version="v1beta"))
    resume_handle: str | None = None
    browser_closed = False
    reconnects = 0
    control_enabled = True
    pending_browser_calls: dict[str, asyncio.Future] = {}
    turn_action_count = 0
    last_failed_sig = ""
    started_at = time.monotonic()

    def _build_cfg(handle: str | None) -> types.LiveConnectConfig:
        return types.LiveConnectConfig(
            response_modalities=["AUDIO"],
            system_instruction=sys_prompt,
            speech_config=types.SpeechConfig(
                language_code="en-US",
                voice_config=types.VoiceConfig(prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=voice)),
            ),
            input_audio_transcription=types.AudioTranscriptionConfig(),
            output_audio_transcription=types.AudioTranscriptionConfig(),
            realtime_input_config=_LIVE_VAD_CONFIG,
            context_window_compression=types.ContextWindowCompressionConfig(sliding_window=types.SlidingWindow()),
            session_resumption=types.SessionResumptionConfig(handle=handle),
            tools=copilot_tools,
        )

    BROWSER_TOOL_NAMES = {
        "copilot_open_salesforce_page",
        "copilot_set_salesforce_field",
        "copilot_click_element",
        "copilot_type_text",
        "copilot_scroll_page",
    }
    DESTRUCTIVE_LABELS = ("delete", "remove", "deactivate", "purge")

    try:
        while not browser_closed:
            try:
                async with client.aio.live.connect(
                    model=s["gemini_live_model"],
                    config=_build_cfg(resume_handle),
                ) as session:
                    bg_tool_tasks: set[asyncio.Task] = set()

                    async def _dispatch_browser_tool(call_id: str, name: str, args: dict) -> dict:
                        nonlocal turn_action_count, last_failed_sig
                        if not control_enabled:
                            return {
                                "ok": False,
                                "error": "Mouse control is toggled OFF in the Side Panel. Ask the user to enable 'Allow AnyDesk Mouse Control'.",
                            }
                        # Circuit breaker: prevent runaway scroll/click loops!
                        turn_action_count += 1
                        call_sig = f"{name}:{json.dumps(args, sort_keys=True)}"
                        if turn_action_count > 6:
                            return {
                                "ok": False,
                                "stop_retrying": True,
                                "error": "Maximum 6 browser actions reached for this single voice turn. STOP calling tools right now and briefly tell the user what is on screen.",
                            }
                        if call_sig == last_failed_sig:
                            return {
                                "ok": False,
                                "stop_retrying": True,
                                "error": "This exact action just failed—do NOT retry it automatically. Tell the user clearly.",
                            }

                        lbl = str(args.get("label") or "").lower()
                        req_conf = name == "copilot_click_element" and any(w in lbl for w in DESTRUCTIVE_LABELS)
                        loop = asyncio.get_running_loop()
                        fut: asyncio.Future = loop.create_future()
                        pending_browser_calls[call_id] = fut
                        try:
                            await ws.send_json(
                                {
                                    "type": "browser_action",
                                    "call_id": call_id,
                                    "tool": name,
                                    "args": args,
                                    "requires_confirmation": req_conf,
                                }
                            )
                            res = await asyncio.wait_for(fut, timeout=14.0)
                            out = res if isinstance(res, dict) else {"ok": True, "result": str(res)}
                            if not out.get("ok"):
                                last_failed_sig = call_sig
                            else:
                                last_failed_sig = ""
                            return out
                        except asyncio.TimeoutError:
                            last_failed_sig = call_sig
                            return {"ok": False, "stop_retrying": True, "error": "Browser action timed out. Do not retry automatically."}
                        finally:
                            pending_browser_calls.pop(call_id, None)

                    async def _run_calls(function_calls: list) -> None:
                        fn_resps = []
                        for idx, fc in enumerate(function_calls):
                            cid = str(fc.id or f"call-{int(time.time()*1000)}-{idx}")
                            fargs = dict(fc.args or {})
                            try:
                                if fc.name in BROWSER_TOOL_NAMES:
                                    out = await _dispatch_browser_tool(cid, fc.name, fargs)
                                else:
                                    out = await asyncio.to_thread(
                                        _execute_live_tool,
                                        org_id,
                                        fc.name,
                                        fargs,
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

                    async def from_extension() -> None:
                        nonlocal browser_closed, control_enabled, turn_action_count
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
                                if mtype == "set_control":
                                    control_enabled = bool(payload.get("enabled", True))
                                elif mtype == "browser_action_result":
                                    cid = str(payload.get("call_id") or "")
                                    fut = pending_browser_calls.get(cid)
                                    if fut and not fut.done():
                                        fut.set_result(payload.get("result") or {"ok": True})
                                elif mtype == "tab_state":
                                    b64 = (payload.get("screenshot_b64") or "").strip()
                                    if b64:
                                        if "," in b64 and b64.startswith("data:"):
                                            b64 = b64.split(",", 1)[1]
                                        try:
                                            await session.send_realtime_input(
                                                video=types.Blob(data=base64.b64decode(b64), mime_type="image/jpeg")
                                            )
                                        except Exception:
                                            pass
                                elif mtype == "text" and payload.get("text"):
                                    turn_action_count = 0
                                    await session.send_realtime_input(text=str(payload["text"]).strip())

                    async def from_gemini() -> None:
                        nonlocal resume_handle, turn_action_count
                        while True:
                            async for r in session.receive():
                                sru = getattr(r, "session_resumption_update", None)
                                if sru and getattr(sru, "resumable", False) and getattr(sru, "new_handle", None):
                                    resume_handle = sru.new_handle
                                if getattr(r, "tool_call", None) and r.tool_call.function_calls:
                                    t = asyncio.create_task(_run_calls(list(r.tool_call.function_calls)))
                                    bg_tool_tasks.add(t)
                                    t.add_done_callback(bg_tool_tasks.discard)
                                sc = r.server_content
                                if not sc:
                                    continue
                                if sc.interrupted:
                                    turn_action_count = 0
                                    await ws.send_json({"type": "interrupted"})
                                if sc.model_turn:
                                    for part in sc.model_turn.parts or []:
                                        if part.inline_data and part.inline_data.data:
                                            await ws.send_bytes(part.inline_data.data)
                                if sc.input_transcription and sc.input_transcription.text:
                                    turn_action_count = 0
                                    await ws.send_json({"type": "you", "text": sc.input_transcription.text})
                                if sc.output_transcription and sc.output_transcription.text:
                                    await ws.send_json({"type": "alex", "text": sc.output_transcription.text})
                                if sc.turn_complete:
                                    turn_action_count = 0
                                    await ws.send_json({"type": "turn_complete"})

                    tasks = [asyncio.create_task(from_extension()), asyncio.create_task(from_gemini())]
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
                    await asyncio.sleep(0.4)
                    continue
                raise
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        try:
            await ws.send_json({"type": "error", "text": str(exc)})
        except Exception:
            pass
    finally:
        for fut in pending_browser_calls.values():
            if not fut.done():
                fut.cancel()
        elapsed = int(round(time.monotonic() - started_at))
        if elapsed > 0:
            add_voice_seconds(org_id, elapsed)

