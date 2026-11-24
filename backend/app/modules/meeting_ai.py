"""Meeting AI Module — Voice, Camera/Screen, Calendar Auto-Join, and Past-Meeting Search."""
from . import AvtaraModule, register_module

register_module(
    AvtaraModule(
        id="meeting_ai",
        name="Meeting AI",
        icon="💬",
        href="/meetings",
        description="Live voice teammate, webcam/screen awareness, calendar auto-join, and full meeting search.",
        status="active",
        tools=[
            "join_meeting",
            "leave_meeting",
            "schedule_meeting",
            "invite_guest",
            "reschedule_meeting",
            "add_guest_to_meeting",
            "search_past_meetings",
            "summarize_meeting",
        ],
    )
)
