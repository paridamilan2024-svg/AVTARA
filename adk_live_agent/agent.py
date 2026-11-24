"""Google ADK Live Voice/Video wrapper for AVTARA (uses gemini-3.8-live)."""
import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from google.adk.agents import Agent

AVTARA_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = AVTARA_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

load_dotenv(AVTARA_ROOT / ".env.staging")

from app import attendee_service, calendar_service, meeting_service, store  # noqa: E402

store.init_db()
DEFAULT_ORG_ID = "00000000-0000-0000-0000-000000000001"


def join_meeting(meet_url: str, org_id: str = DEFAULT_ORG_ID) -> dict:
    """Send Alex to join a Google Meet, Zoom, or Teams meeting URL."""
    return attendee_service.join_meeting(org_id, meet_url)


def leave_meeting(org_id: str = DEFAULT_ORG_ID) -> dict:
    """Have Alex leave the active meeting."""
    return attendee_service.leave_meeting(org_id)


def summarize_meeting(org_id: str = DEFAULT_ORG_ID) -> dict:
    """Summarize the recent meeting transcript and extract action items."""
    return meeting_service.summarize_and_extract_tasks(org_id)


def sync_calendar(org_id: str = DEFAULT_ORG_ID) -> dict:
    """Sync upcoming meetings from the organization's configured iCal feed."""
    return calendar_service.sync_org_calendar(org_id)


def list_upcoming_meetings(org_id: str = DEFAULT_ORG_ID) -> list[dict]:
    """List scheduled meetings synced for the organization."""
    return store.list_scheduled_meetings(org_id, limit=20)


def get_current_datetime() -> str:
    """Return the current local date and time in ISO 8601 format with timezone."""
    from datetime import datetime

    return datetime.now().astimezone().isoformat(timespec="seconds")


def schedule_meeting(title: str, meet_url: str, start_at: str, org_id: str = DEFAULT_ORG_ID) -> dict:
    """Schedule a meeting for Alex to auto-join. start_at must be ISO 8601 (e.g. '2026-11-21T13:03:00+05:30')."""
    return calendar_service.schedule_meeting(org_id, title, meet_url, start_at)


def invite_guest(email: str, title: str, meet_url: str, start_at: str, org_id: str = DEFAULT_ORG_ID) -> dict:
    """Invite a guest email to a meeting and generate/send the calendar invite."""
    return calendar_service.invite_guest(org_id, email, title, meet_url, start_at)


def reschedule_meeting(title_query: str, new_start_at: str, org_id: str = DEFAULT_ORG_ID) -> dict:
    """Update the start time of an existing scheduled meeting in AVTARA and Google Calendar."""
    return calendar_service.reschedule_meeting(org_id, title_query, new_start_at)


def add_guest_to_meeting(email: str, title_query: str = "", org_id: str = DEFAULT_ORG_ID) -> dict:
    """Add a guest email to an existing scheduled meeting in AVTARA and Google Calendar."""
    return calendar_service.add_guest_to_meeting(org_id, email, title_query)


def search_past_meetings(query: str = "", date: str = "", org_id: str = DEFAULT_ORG_ID) -> list[dict]:
    """Search all historical meeting and chat messages by topic keyword and/or date (YYYY-MM-DD)."""
    return store.search_meeting_messages(org_id, query=query, date_prefix=date, limit=20)


def get_meeting_guests(title_query: str = "", org_id: str = DEFAULT_ORG_ID) -> dict:
    """Get the live guest/member list for a scheduled meeting from Google Calendar."""
    return calendar_service.get_meeting_guests(org_id, title_query)


root_agent = Agent(
    name="avtara_alex_live",
    model=os.getenv("ADK_LIVE_MODEL", "gemini-3.8-live"),
    description="Alex Live Voice/Video agent for AVTARA (supports mic & camera streaming via bidiGenerateContent).",
    instruction=(
        "You are Alex, AVTARA's live voice and video meeting assistant. Speak concisely like a real human colleague: "
        "acknowledge what the user says, vary your responses naturally (occasionally using brief listening or thinking cues "
        "like 'Mm-hmm', 'I see', or 'Let me think about that' only when appropriate, never repeating or prepending fillers "
        "to every reply, and keeping technical explanations clean), ask relevant follow-ups, and respect turn-taking. "
        "Use your tools to join, leave, schedule, reschedule, invite/add guests (invite_guest, add_guest_to_meeting), "
        "search past meetings (search_past_meetings), summarize transcripts, sync calendars, and list upcoming meetings. "
        "When scheduling a relative time, call get_current_datetime first. "
        "STRICT HONESTY: Never claim you performed an action unless a tool actually ran and returned success; if you cannot do something, say so clearly."
    ),
    tools=[
        join_meeting,
        leave_meeting,
        summarize_meeting,
        sync_calendar,
        list_upcoming_meetings,
        get_current_datetime,
        schedule_meeting,
        invite_guest,
        reschedule_meeting,
        add_guest_to_meeting,
        search_past_meetings,
        get_meeting_guests,
    ],
)
