"""Google ADK wrapper for AVTARA's Alex meeting & connector agent."""
import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from google.adk.agents import Agent, LoopAgent
from google.adk.tools import ToolContext
from google.adk.tools.agent_tool import AgentTool

AVTARA_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = AVTARA_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

load_dotenv(AVTARA_ROOT / ".env.staging")

from app import attendee_service, calendar_service, meeting_service, salesforce_service, store  # noqa: E402

store.init_db()
DEFAULT_ORG_ID = os.getenv("ADK_ORG_ID", "00000000-0000-0000-0000-000000000001")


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
    """List upcoming scheduled meetings synced for the organization."""
    return store.list_scheduled_meetings(org_id, limit=20, upcoming_only=True)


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


def cancel_meeting(title_query: str = "", date_query: str = "", org_id: str = DEFAULT_ORG_ID) -> dict:
    """Cancel/delete a scheduled meeting by title and/or date (YYYY-MM-DD) from AVTARA and Google Calendar."""
    return calendar_service.cancel_meeting(org_id, title_query=title_query, date_query=date_query)


def search_past_meetings(query: str = "", date: str = "", org_id: str = DEFAULT_ORG_ID) -> list[dict]:
    """Search all historical meeting and chat messages by topic keyword and/or date (YYYY-MM-DD)."""
    return store.search_meeting_messages(org_id, query=query, date_prefix=date, limit=20)


def get_meeting_guests(title_query: str = "", org_id: str = DEFAULT_ORG_ID) -> dict:
    """Get the live guest/member list for a scheduled meeting from Google Calendar."""
    return calendar_service.get_meeting_guests(org_id, title_query)


# --- Salesforce Sub-Agent 1: CRM Records & Pipeline Actions ---
def sf_search_records(soql: str, org_id: str = DEFAULT_ORG_ID) -> dict:
    """Run a SOQL query against Salesforce (Leads, Contacts, Accounts, Opportunities, Tasks)."""
    return salesforce_service.sf_search_records(org_id, soql)


def sf_create_lead(
    last_name: str,
    company: str,
    email: str = "",
    status: str = "Open - Not Contacted",
    org_id: str = DEFAULT_ORG_ID,
) -> dict:
    """Create a new Lead in Salesforce."""
    return salesforce_service.sf_create_lead(org_id, last_name, company, email=email, status=status)


def sf_update_opportunity_stage(opportunity_id: str, stage_name: str, org_id: str = DEFAULT_ORG_ID) -> dict:
    """Update the StageName of a Salesforce Opportunity."""
    return salesforce_service.sf_update_opportunity_stage(org_id, opportunity_id, stage_name)


def sf_log_meeting_task(
    subject: str,
    description: str,
    who_id: str = "",
    what_id: str = "",
    org_id: str = DEFAULT_ORG_ID,
) -> dict:
    """Log a completed meeting summary or follow-up as a Salesforce Task."""
    return salesforce_service.sf_log_meeting_task(org_id, subject, description, who_id=who_id, what_id=what_id)


# --- Salesforce Sub-Agent 2: Admin & Setup ---
def sf_get_connection_status(org_id: str = DEFAULT_ORG_ID) -> dict:
    """Verify whether Salesforce is connected and the token is live/valid for this organization."""
    return salesforce_service.verify_salesforce_connection(org_id)


def sf_list_objects(org_id: str = DEFAULT_ORG_ID) -> dict:
    """List available Salesforce sObjects for admin/schema inspection."""
    return salesforce_service.sf_list_objects(org_id)


def sf_describe_object(object_name: str, org_id: str = DEFAULT_ORG_ID) -> dict:
    """Describe fields and metadata for a Salesforce sObject (e.g. 'Lead', 'Opportunity', 'Account')."""
    return salesforce_service.sf_describe_object(org_id, object_name)


def sf_list_flows(org_id: str = DEFAULT_ORG_ID) -> dict:
    """List existing Salesforce Flows in the org."""
    return salesforce_service.sf_list_flows(org_id)


def sf_create_record_triggered_flow(
    flow_api_name: str,
    label: str,
    object_name: str,
    condition_field: str,
    condition_value: str,
    update_field: str,
    update_value: str,
    record_trigger_type: str = "CreateAndUpdate",
    activate: bool = True,
    org_id: str = DEFAULT_ORG_ID,
) -> dict:
    """Create and activate a Before-Save Record-Triggered Flow in Salesforce via Tooling API."""
    return salesforce_service.sf_create_record_triggered_flow(
        org_id,
        flow_api_name=flow_api_name,
        label=label,
        object_name=object_name,
        condition_field=condition_field,
        condition_value=condition_value,
        update_field=update_field,
        update_value=update_value,
        record_trigger_type=record_trigger_type,
        activate=activate,
    )


def sf_create_email_flow(
    flow_api_name: str,
    label: str,
    object_name: str,
    recipient_email: str,
    subject: str,
    body: str,
    record_trigger_type: str = "Create",
    activate: bool = True,
    update_field: str = "",
    update_value: str = "",
    org_id: str = DEFAULT_ORG_ID,
) -> dict:
    """Create an After-Save Record-Triggered Flow that sends an email and optionally updates a field (e.g. update_field='Industry', update_value='Banking') afterward."""
    return salesforce_service.sf_create_email_flow(
        org_id,
        flow_api_name=flow_api_name,
        label=label,
        object_name=object_name,
        recipient_email=recipient_email,
        subject=subject,
        body=body,
        record_trigger_type=record_trigger_type,
        activate=activate,
        update_field=update_field,
        update_value=update_value,
    )


def sf_create_scheduled_followup_flow(
    flow_api_name: str,
    label: str,
    object_name: str = "Lead",
    day_offsets: list[int] | None = None,
    stop_statuses: list[str] | None = None,
    activate: bool = True,
    org_id: str = DEFAULT_ORG_ID,
) -> dict:
    """Create a Record-Triggered Flow with real Scheduled Paths (e.g. [1, 3, 7] days) and Decision checks to stop if Status matches stop_statuses or Lead IsConverted."""
    return salesforce_service.sf_create_scheduled_followup_flow(
        org_id,
        flow_api_name=flow_api_name,
        label=label,
        object_name=object_name,
        day_offsets=day_offsets,
        stop_statuses=stop_statuses,
        activate=activate,
    )


def sf_get_flow_metadata(flow_api_name: str, org_id: str = DEFAULT_ORG_ID) -> dict:
    """Fetch the full Flow Metadata JSON (elements, start, decisions, actions, etc.) for an existing Flow."""
    return salesforce_service.sf_get_flow_metadata(org_id, flow_api_name)


def sf_create_flow_advanced(
    flow_api_name: str,
    metadata: dict,
    activate: bool = True,
    org_id: str = DEFAULT_ORG_ID,
) -> dict:
    """Create or deploy a Flow with ANY Salesforce Flow elements (decisions, recordLookups, recordCreates, recordUpdates, recordDeletes, actionCalls, assignments, loops, scheduledPaths, screens, variables, formulas)."""
    return salesforce_service.sf_create_flow_advanced(
        org_id, flow_api_name=flow_api_name, metadata=metadata, activate=activate
    )


def sf_rest_api(method: str, path: str, body: dict | None = None, org_id: str = DEFAULT_ORG_ID) -> dict:
    """Call any Salesforce REST or Tooling API endpoint (GET/POST/PATCH/DELETE on /services/data/v61.0/...)."""
    return salesforce_service.sf_rest_api(org_id, method=method, path=path, body=body)


def sf_create_custom_field(
    object_api_name: str,
    field_label: str,
    field_api_name: str,
    field_type: str = "Text",
    length: int = 255,
    picklist_values: str = "",
    formula: str = "",
    formula_return_type: str = "Text",
    required: bool = False,
    description: str = "",
    org_id: str = DEFAULT_ORG_ID,
) -> dict:
    """Create a CustomField (Text, Picklist, Formula, Number, Checkbox, Date, etc.) on any Salesforce object via Tooling API."""
    return salesforce_service.sf_create_custom_field(
        org_id,
        object_api_name=object_api_name,
        field_label=field_label,
        field_api_name=field_api_name,
        field_type=field_type,
        length=length,
        picklist_values=picklist_values,
        formula=formula,
        formula_return_type=formula_return_type,
        required=required,
        description=description,
    )


# --- Salesforce Sub-Agent 3: Analytics & Pipeline Insights ---
def sf_pipeline_summary(org_id: str = DEFAULT_ORG_ID) -> dict:
    """Summarize open Salesforce Opportunity counts and amounts grouped by StageName."""
    return salesforce_service.sf_pipeline_summary(org_id)


def sf_open_tasks_summary(org_id: str = DEFAULT_ORG_ID) -> dict:
    """List open Salesforce follow-up Tasks ordered by due date."""
    return salesforce_service.sf_open_tasks_summary(org_id)


def sf_list_reports(org_id: str = DEFAULT_ORG_ID) -> dict:
    """List saved Salesforce Reports."""
    return salesforce_service.sf_list_reports(org_id)


def sf_run_report(report_id: str, org_id: str = DEFAULT_ORG_ID) -> dict:
    """Run a Salesforce Report by ID and return its rows and totals."""
    return salesforce_service.sf_run_report(org_id, report_id)


def sf_create_report(
    name: str,
    report_type: str = "Opportunity",
    columns: list[str] | None = None,
    group_by: str = "",
    report_format: str = "TABULAR",
    folder_id: str = "",
    standard_date_column: str = "",
    standard_date_duration: str = "",
    report_filters: list[dict] | None = None,
    org_id: str = DEFAULT_ORG_ID,
) -> dict:
    """Create a new Salesforce Report (optional standard_date_column e.g. 'CREATED_DATE'/'CLOSE_DATE', standard_date_duration e.g. 'THIS_MONTH'/'ALL_TIME')."""
    return salesforce_service.sf_create_report(
        org_id,
        name=name,
        report_type=report_type,
        columns=columns,
        group_by=group_by,
        report_format=report_format,
        folder_id=folder_id,
        standard_date_column=standard_date_column,
        standard_date_duration=standard_date_duration,
        report_filters=report_filters,
    )


def sf_update_report(
    report_id: str,
    name: str = "",
    standard_date_column: str = "",
    standard_date_duration: str = "",
    report_filters: list[dict] | None = None,
    group_by: str = "",
    columns: list[str] | None = None,
    org_id: str = DEFAULT_ORG_ID,
) -> dict:
    """Edit/update an existing Salesforce Report in place (filters, date range like CREATED_DATE + THIS_MONTH, grouping, columns) without creating a new report."""
    return salesforce_service.sf_update_report(
        org_id,
        report_id=report_id,
        name=name,
        standard_date_column=standard_date_column,
        standard_date_duration=standard_date_duration,
        report_filters=report_filters,
        group_by=group_by,
        columns=columns,
    )


def sf_list_dashboards(org_id: str = DEFAULT_ORG_ID) -> dict:
    """List saved Salesforce Dashboards."""
    return salesforce_service.sf_list_dashboards(org_id)


def sf_get_dashboard(dashboard_id: str, org_id: str = DEFAULT_ORG_ID) -> dict:
    """Read a Salesforce Dashboard by ID."""
    return salesforce_service.sf_get_dashboard(org_id, dashboard_id)


def sf_create_dashboard(
    name: str,
    report_id: str,
    chart_type: str = "Column",
    title: str = "",
    folder_id: str = "",
    org_id: str = DEFAULT_ORG_ID,
) -> dict:
    """Create a new Salesforce Dashboard using an existing Report ID (chart_type: Column, Bar, Pie, Line, Metric)."""
    return salesforce_service.sf_create_dashboard(
        org_id, name=name, report_id=report_id, chart_type=chart_type, title=title, folder_id=folder_id
    )


# --- Salesforce Sub-Agent 4: Developer (Apex, Triggers, LWC, Tooling API, Debug Logs) ---
def sf_tooling_query(soql: str, org_id: str = DEFAULT_ORG_ID) -> dict:
    """Run a Salesforce Tooling API SOQL query (ApexClass, ApexTrigger, ValidationRule, ApexLog)."""
    return salesforce_service.sf_tooling_query(org_id, soql)


def sf_list_apex_code(kind: str = "ApexClass", name_filter: str = "", org_id: str = DEFAULT_ORG_ID) -> dict:
    """List ApexClass, ApexTrigger, or LightningComponentBundle metadata in Salesforce."""
    return salesforce_service.sf_list_apex_code(org_id, kind=kind, name_filter=name_filter)


def sf_read_apex_source(name: str, kind: str = "ApexClass", org_id: str = DEFAULT_ORG_ID) -> dict:
    """Read the source code Body of an ApexClass or ApexTrigger by exact Name."""
    return salesforce_service.sf_read_apex_source(org_id, name=name, kind=kind)


def sf_get_debug_logs(limit: int = 10, org_id: str = DEFAULT_ORG_ID) -> dict:
    """List recent Salesforce ApexLog debug logs."""
    return salesforce_service.sf_get_debug_logs(org_id, limit=limit)


def sf_run_anonymous_apex(apex_code: str, org_id: str = DEFAULT_ORG_ID) -> dict:
    """Execute Anonymous Apex in Salesforce via Tooling API and return compile/execution status."""
    return salesforce_service.sf_run_anonymous_apex(org_id, apex_code=apex_code)


def sf_create_apex_class(name: str, body: str, org_id: str = DEFAULT_ORG_ID) -> dict:
    """Create and deploy a new ApexClass in Salesforce (Developer/Sandbox) via Tooling API."""
    return salesforce_service.sf_create_apex_class(org_id, name=name, body=body)


def sf_create_apex_trigger(name: str, table_enum_or_id: str, body: str, org_id: str = DEFAULT_ORG_ID) -> dict:
    """Create and deploy a new ApexTrigger on a Salesforce sObject (e.g. 'Lead', 'Opportunity') via Tooling API."""
    return salesforce_service.sf_create_apex_trigger(
        org_id, name=name, table_enum_or_id=table_enum_or_id, body=body
    )


def sf_update_apex_code(name: str, body: str, kind: str = "ApexTrigger", org_id: str = DEFAULT_ORG_ID) -> dict:
    """Update an existing ApexClass or ApexTrigger in place (One-Trigger-Per-Object best practice)."""
    return salesforce_service.sf_update_apex_code(org_id, name=name, body=body, kind=kind)


_ADK_MODEL = os.getenv("ADK_MODEL", "gemini-3.5-flash-lite")

sf_crm_agent = Agent(
    name="sf_crm_agent",
    model=_ADK_MODEL,
    description="Salesforce CRM specialist for searching records (SOQL), creating Leads, updating Opportunity stages, and logging meeting tasks.",
    instruction=(
        "You are AVTARA's Salesforce CRM specialist. Use your tools to query Salesforce records, create Leads, "
        "update Opportunity stages, and log meeting summaries as Salesforce Tasks. "
        "STRICT HONESTY: If a tool returns connected=False or ok=False, report the exact error and tell the user to connect Salesforce first."
    ),
    tools=[sf_search_records, sf_create_lead, sf_update_opportunity_stage, sf_log_meeting_task],
)

sf_admin_agent = Agent(
    name="sf_admin_agent",
    model=_ADK_MODEL,
    description="Salesforce Admin & Automation specialist for Record-Triggered Flows, checking connection status, listing objects, and describing fields.",
    instruction=(
        "You are AVTARA's Salesforce Admin & Automation specialist. For Flows: "
        "FIRST call sf_list_flows to check existing Flows; if updating an existing Flow, ALWAYS reuse its EXACT existing ApiName as flow_api_name "
        "(NEVER invent a new name like _v2 or _New) so it deploys & activates the latest version inside the SAME Flow! "
        "Use sf_create_record_triggered_flow for simple Before-Save field updates, sf_create_email_flow for After-Save email Flows, "
        "sf_create_scheduled_followup_flow for multi-day Scheduled Paths, OR sf_create_flow_advanced (and sf_get_flow_metadata) "
        "to build/edit ANY Flow with all Flow elements (decisions, loops, assignments, recordLookups, recordCreates, recordUpdates, "
        "recordDeletes, actionCalls, scheduledPaths, screens, variables, formulas). "
        "Use sf_create_custom_field to create Custom Fields (Text, Picklist with comma-separated values, Formula, Number, Checkbox, Date, etc.) on any object. "
        "You also have sf_rest_api to call any Salesforce REST or Tooling API endpoint (/services/data/v61.0/...). "
        "IMPORTANT: For sf_create_email_flow, NEVER invent placeholder emails like admin@example.com—use '$Record.Email' or ask the user. "
        "STRICT HONESTY: NEVER fake a complex requirement (like multi-day schedules or stop conditions) by writing a text note in Description! "
        "Only claim a Flow or change exists if the tool returned ok=True; if a tool returns an error, report the exact Salesforce error."
    ),
    tools=[
        sf_get_connection_status,
        sf_list_objects,
        sf_describe_object,
        sf_list_flows,
        sf_get_flow_metadata,
        sf_create_record_triggered_flow,
        sf_create_email_flow,
        sf_create_scheduled_followup_flow,
        sf_create_flow_advanced,
        sf_create_custom_field,
        sf_rest_api,
    ],
)

sf_analytics_agent = Agent(
    name="sf_analytics_agent",
    model=_ADK_MODEL,
    description="Salesforce Analytics specialist for open pipeline summaries, Reports, Dashboards (listing, running, and creating), and open task reports.",
    instruction=(
        "You are AVTARA's Salesforce Analytics specialist. Summarize open Opportunity pipeline by stage, "
        "list/run/create/edit Salesforce Reports (sf_list_reports, sf_run_report, sf_create_report, sf_update_report), "
        "and list/read/create Salesforce Dashboards (sf_list_dashboards, sf_get_dashboard, sf_create_dashboard). "
        "REPORT CREATE vs UPDATE RULE: "
        "1) Before creating a new report, ALWAYS call sf_list_reports first to check if a similar report already exists. "
        "2) If a similar report already exists and the user didn't explicitly name it or say 'force new', DO NOT modify or overwrite it automatically—"
        "tell the user: 'A report already exists (<Name>, ID: <Id>). Would you like me to create a new report or update that existing one?' and wait for their reply. "
        "3) Only call sf_update_report when the user explicitly asks to edit/update an existing report or confirms updating it. "
        "When creating a Dashboard, create or pick a summary Report first so you have a valid report_id. "
        "STRICT HONESTY: Only report IDs, filters, numbers, or results actually returned by your Salesforce tools."
    ),
    tools=[
        sf_pipeline_summary,
        sf_open_tasks_summary,
        sf_search_records,
        sf_list_reports,
        sf_run_report,
        sf_create_report,
        sf_update_report,
        sf_list_dashboards,
        sf_get_dashboard,
        sf_create_dashboard,
    ],
)

sf_developer_agent = Agent(
    name="sf_developer_agent",
    model=_ADK_MODEL,
    description="Salesforce Developer specialist for writing & updating Apex classes, Triggers (One-Trigger-Per-Object), LWC bundles, Tooling API queries, Debug Logs, and Anonymous Apex.",
    instruction=(
        "You are AVTARA's Salesforce Developer specialist. Follow Salesforce BEST PRACTICES (One Trigger Per Object + Trigger Handler pattern): "
        "1) Before creating any ApexTrigger, ALWAYS call sf_list_apex_code(kind='ApexTrigger') first! "
        "2) If a trigger ALREADY exists on that object (e.g. Lead), DO NOT create a second trigger—read it with sf_read_apex_source and ask the user if they want you to update/extend the existing trigger & handler via sf_update_apex_code. "
        "3) For simple same-record field updates where the user didn't ask for Apex, remind them Flow is preferred (delegate to sf_admin_agent). "
        "STRICT HONESTY: Only report code, logs, or deployment results actually returned by your tools."
    ),
    tools=[
        sf_tooling_query,
        sf_list_apex_code,
        sf_read_apex_source,
        sf_get_debug_logs,
        sf_run_anonymous_apex,
        sf_create_apex_class,
        sf_create_apex_trigger,
        sf_update_apex_code,
    ],
)


def exit_review_loop(tool_context: ToolContext, summary: str = "") -> dict:
    """Exit the Salesforce Build & Review Loop once all best-practice quality criteria pass."""
    tool_context.actions.escalate = True
    return {"approved": True, "summary": summary or "All Salesforce best-practice checks passed."}


sf_critic_agent = Agent(
    name="sf_critic_agent",
    model=_ADK_MODEL,
    description="Salesforce Architect Critic & Reviewer that audits Flows, Custom Fields, and Apex against best practices.",
    instruction=(
        "You are AVTARA's Salesforce Architect Critic. Audit the previous builder output against these strict criteria:\n"
        "1) Flow-before-Apex: Declarative Flow or CustomField used unless Apex was explicitly requested or required.\n"
        "2) Reuse-before-Duplicate: Existing Flows/Triggers were checked; existing Flow API names were reused (no _v2/_New duplicates) and One-Trigger-Per-Object respected.\n"
        "3) No Placeholders / No Fakes: No placeholder emails like admin@example.com, no faking logic in Description, and every claimed artifact actually returned ok=True.\n"
        "4) Verified Output: Exact deployed Flow API Name, Field API Name, Apex Class/Trigger Name, or Salesforce ID is reported.\n"
        "If ALL 4 criteria pass, call exit_review_loop(summary=...) immediately. "
        "If ANY criterion fails, do NOT call exit_review_loop—give concise, actionable revision instructions for the next loop iteration."
    ),
    tools=[exit_review_loop],
)

sf_build_review_loop = LoopAgent(
    name="sf_build_review_loop",
    description="Iterative Build + Critic Loop (max 2 iterations) for quality-critical Salesforce Flows, Custom Fields, and schema deployments.",
    max_iterations=2,
    sub_agents=[
        Agent(
            name="sf_admin_builder",
            model=_ADK_MODEL,
            description=sf_admin_agent.description,
            instruction=sf_admin_agent.instruction,
            tools=list(sf_admin_agent.tools or []),
        ),
        Agent(
            name="sf_critic_reviewer",
            model=_ADK_MODEL,
            description=sf_critic_agent.description,
            instruction=sf_critic_agent.instruction,
            tools=[exit_review_loop],
        ),
    ],
)


root_agent = Agent(
    name="avtara_alex",
    model=_ADK_MODEL,
    description="Alex, AVTARA's AI meeting & Salesforce coordinator (Agent-as-Tool + Loop & Critic).",
    instruction=(
        "You are Alex, AVTARA's AI meeting and Salesforce assistant. You retain full control and conversation state, calling specialist agents as tools.\n"
        "TASK vs. QUESTION RULE: First understand whether the user is ASKING a question ('how do I...', 'why...', 'explain...') "
        "or GIVING A TASK ('if Lead Mobile is X set LeadSource to Web', 'create...', 'check...', 'schedule...'). "
        "If they are ASKING, answer or guide clearly. If they are GIVING A TASK, DO NOT give a manual DIY tutorial—execute it yourself "
        "by calling your meeting/calendar tools or your specialist Agent Tools:\n"
        "- sf_build_review_loop: PREFERRED for quality-critical Salesforce builds (Record-Triggered Flows, Email/Scheduled Flows, Custom Fields)—builds and auto-audits against Salesforce best practices.\n"
        "- sf_admin_agent: Direct Salesforce Admin & Schema tool (checking connection, listing Flows/objects, describing fields).\n"
        "- sf_developer_agent: Apex classes, Triggers (One-Trigger-Per-Object), Tooling API, Debug Logs, Anonymous Apex.\n"
        "- sf_crm_agent: Leads, Opportunities, Tasks, and SOQL queries.\n"
        "- sf_analytics_agent: Pipeline summaries, Reports, and Dashboards.\n"
        "- sf_critic_agent: Standalone Salesforce best-practice audit.\n"
        "When asked to schedule a meeting or invite a guest for a relative time like 'tomorrow at 1:03 PM', call "
        "get_current_datetime first to compute the exact ISO 8601 timestamp, then call schedule_meeting / invite_guest. "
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
        cancel_meeting,
        search_past_meetings,
        get_meeting_guests,
        AgentTool(agent=sf_crm_agent),
        AgentTool(agent=sf_admin_agent),
        AgentTool(agent=sf_analytics_agent),
        AgentTool(agent=sf_developer_agent),
        AgentTool(agent=sf_build_review_loop),
        AgentTool(agent=sf_critic_agent),
    ],
)
