"""Google ADK wrapper for AVTARA's Alex meeting & connector agent."""
import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from google.adk.agents import Agent, LoopAgent
from google.adk.models.google_llm import Gemini
from google.adk.tools import ToolContext
from google.adk.tools.agent_tool import AgentTool
from google.genai import types

AVTARA_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = AVTARA_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

load_dotenv(AVTARA_ROOT / ".env.staging")

from app import attendee_service, calendar_service, email_agents, meeting_service, salesforce_service, store  # noqa: E402

store.init_db()
DEFAULT_ORG_ID = os.getenv("ADK_ORG_ID", "4566c476-0e7d-4b0a-84ab-ca78603fc2c3")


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
    """Return the current local date and time in ISO 8601 format with timezone and explicit AM/PM clarity."""
    from datetime import datetime

    now = datetime.now(calendar_service._default_tz())
    return f"{now.isoformat(timespec='seconds')} (local 24h: {now.strftime('%H:%M')}, {now.strftime('%I:%M %p')})"


def schedule_meeting(title: str, meet_url: str, start_at: str, org_id: str = DEFAULT_ORG_ID) -> dict:
    """Schedule a meeting for Alex to auto-join. start_at must be ISO 8601 in 24-hour local time (e.g. 1:50 AM is '01:50:00+05:30', 1:50 PM is '13:50:00+05:30')."""
    return calendar_service.schedule_meeting(org_id, title, meet_url, start_at)


def invite_guest(email: str, title: str, meet_url: str, start_at: str, org_id: str = DEFAULT_ORG_ID) -> dict:
    """Invite a guest email to a meeting and send the calendar invite. start_at must be ISO 8601 in 24-hour local time (e.g. 1:50 AM is '01:50:00+05:30', 1:50 PM is '13:50:00+05:30')."""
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


def sf_create_opportunity(
    name: str,
    stage_name: str = "Qualification",
    close_date: str = "2026-12-31",
    amount: float | None = None,
    account_id: str = "",
    extra_fields_json: str = "{}",
    org_id: str = DEFAULT_ORG_ID,
) -> dict:
    """Create a new Opportunity in Salesforce (supports custom fields like Business_Priority__c via extra_fields_json)."""
    return salesforce_service.sf_create_opportunity(
        org_id,
        name=name,
        stage_name=stage_name,
        close_date=close_date,
        amount=amount,
        account_id=account_id,
        extra_fields_json=extra_fields_json,
    )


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


def sf_create_after_save_task_flow(
    flow_api_name: str,
    label: str,
    object_name: str = "Opportunity",
    criteria_conditions_json: str = '[{"field":"Amount","operator":"GreaterThan","value":500000,"value_type":"number"},{"field":"Follow_Up_Required__c","operator":"EqualTo","value":true,"value_type":"boolean"}]',
    task_subject: str = "Follow Up - Opportunity",
    due_date_field: str = "Next_Follow_Up_Date__c",
    record_trigger_type: str = "CreateAndUpdate",
    activate: bool = True,
    org_id: str = DEFAULT_ORG_ID,
) -> dict:
    """Create and activate an After-Save Record-Triggered Flow that checks criteria and creates a related Task."""
    import json as _json

    try:
        conds = _json.loads(criteria_conditions_json) if criteria_conditions_json else None
    except Exception:
        conds = None
    return salesforce_service.sf_create_after_save_task_flow(
        org_id,
        flow_api_name=flow_api_name,
        label=label,
        object_name=object_name,
        criteria_conditions=conds,
        task_subject=task_subject,
        due_date_field=due_date_field,
        record_trigger_type=record_trigger_type,
        activate=activate,
    )


def sf_create_multi_component_dashboard(
    name: str,
    components_json: str,
    folder_id: str = "",
    org_id: str = DEFAULT_ORG_ID,
) -> dict:
    """Create a multi-component Salesforce Dashboard from a JSON list of component specs."""
    import json as _json

    comps = _json.loads(components_json) if components_json else []
    return salesforce_service.sf_create_multi_component_dashboard(
        org_id,
        name=name,
        components=comps if isinstance(comps, list) else [],
        folder_id=folder_id,
    )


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


def sf_create_custom_object(
    object_api_name: str,
    label: str,
    plural_label: str = "",
    name_field_label: str = "Name",
    name_field_type: str = "Text",
    display_format: str = "",
    sharing_model: str = "ReadWrite",
    description: str = "",
    org_id: str = DEFAULT_ORG_ID,
) -> dict:
    """Create a CustomObject in Salesforce via Metadata API (supports Text or AutoNumber Name field)."""
    return salesforce_service.sf_create_custom_object(
        org_id,
        object_api_name=object_api_name,
        label=label,
        plural_label=plural_label,
        name_field_label=name_field_label,
        name_field_type=name_field_type,
        display_format=display_format,
        sharing_model=sharing_model,
        description=description,
    )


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


def sf_deploy_lwc(
    component_name: str,
    html_body: str,
    js_body: str,
    meta_xml: str = "",
    is_exposed: bool = True,
    description: str = "",
    org_id: str = DEFAULT_ORG_ID,
) -> dict:
    """Deploy or update a Lightning Web Component bundle (.html, .js, .js-meta.xml)."""
    return salesforce_service.sf_deploy_lwc(
        org_id,
        component_name=component_name,
        html_body=html_body,
        js_body=js_body,
        meta_xml=meta_xml,
        is_exposed=is_exposed,
        description=description,
    )


def sf_read_lwc(component_name: str, org_id: str = DEFAULT_ORG_ID) -> dict:
    """Read a deployed Lightning Web Component bundle and its source resources."""
    return salesforce_service.sf_read_lwc(org_id, component_name=component_name)


def sf_delete_lwc(component_name: str, org_id: str = DEFAULT_ORG_ID) -> dict:
    """Delete an existing Lightning Web Component bundle (requires approval)."""
    return salesforce_service.sf_delete_lwc(org_id, component_name=component_name)


def sf_run_apex_tests(
    class_names: list[str] | None = None,
    test_suite_names: list[str] | None = None,
    org_id: str = DEFAULT_ORG_ID,
) -> dict:
    """Execute Apex unit tests synchronously and return pass/fail, coverage, and rollback guidance."""
    return salesforce_service.sf_run_apex_tests(org_id, class_names=class_names, test_suite_names=test_suite_names)


def sf_get_apex_test_results(async_job_id: str = "", org_id: str = DEFAULT_ORG_ID) -> dict:
    """Retrieve ApexTestResult rows and ApexCodeCoverageAggregate metrics."""
    return salesforce_service.sf_get_apex_test_results(org_id, async_job_id=async_job_id)


# --- Email & Threading Testing Tools ---
def email_sync_inbox(agent_id: int = 1, org_id: str = DEFAULT_ORG_ID) -> dict:
    """Poll the AI Employee's connected Gmail inbox (IMAP) for unread emails and auto-reply in the same thread."""
    return email_agents.sync_agent_imap_inbox(org_id, agent_id)


def email_list_jobs(limit: int = 10, org_id: str = DEFAULT_ORG_ID) -> list[dict]:
    """List recent AI Employee email jobs/threads (task_code, subject, status, smtp_sent, message_id, in_reply_to)."""
    jobs = email_agents.list_agent_jobs(org_id, limit=limit)
    return [
        {
            "id": j.get("id"),
            "task_code": j.get("task_code"),
            "status": j.get("status"),
            "subject": j.get("subject"),
            "completion_email_subject": j.get("completion_email_subject"),
            "sender_email": j.get("sender_email"),
            "smtp_sent": j.get("smtp_sent"),
            "message_id": j.get("message_id"),
            "in_reply_to": j.get("in_reply_to"),
        }
        for j in jobs
    ]


def email_test_inbound_reply(
    subject: str,
    body: str,
    sender_email: str = "paridamilan2024@gmail.com",
    in_reply_to: str = "",
    references: str = "",
    send_smtp: bool = False,
    org_id: str = DEFAULT_ORG_ID,
) -> dict:
    """Test how Alex processes and replies to an email or thread reply using per-request dry-run isolation.
    Real SMTP dispatch requires an authorized recipient and admin/owner actor context; models cannot bypass this.
    """
    captured: dict = {}

    def _dry_smtp(from_addr, to_addr, subj, body_txt, **kwargs):
        captured.update(
            {
                "from": from_addr,
                "to": to_addr,
                "reply_subject": subj,
                "in_reply_to": kwargs.get("in_reply_to"),
                "references": kwargs.get("references"),
                "attachment_name": kwargs.get("attachment_name"),
                "attachment_bytes_len": len(kwargs.get("attachment_bytes") or b""),
                "reply_body_preview": (body_txt or "")[:600],
            }
        )
        return True

    actor_ctx = salesforce_service._SF_ACTOR_CTX.get()
    is_admin = (actor_ctx.get("role") or "").lower() in ("owner", "admin")
    allow_live = bool(send_smtp and is_admin and email_agents._is_allowed_email_recipient(org_id, sender_email))
    if send_smtp and not allow_live:
        return {
            "ok": False,
            "error": "Live SMTP dispatch requires owner/admin authorization and an allow-listed recipient.",
        }

    res = email_agents.process_inbound_agent_email(
        org_id,
        to_email="alexavtara@gmail.com",
        sender_email=sender_email,
        sender_name=sender_email.split("@")[0],
        subject=subject,
        body=body,
        message_id="<adk-test-msg@avtara.local>",
        in_reply_to=in_reply_to,
        references=references,
        dry_run=not allow_live,
        smtp_sender=_dry_smtp if not allow_live else None,
    )
    job = res.get("job") or {}
    return {
        "ok": res.get("ok"),
        "mode": res.get("mode"),
        "dry_run": not allow_live,
        "task_code": job.get("task_code"),
        "reply_subject": captured.get("reply_subject") or job.get("completion_email_subject"),
        "in_reply_to": captured.get("in_reply_to") or job.get("in_reply_to"),
        "references": captured.get("references"),
        "attachment_name": captured.get("attachment_name"),
        "attachment_bytes_len": captured.get("attachment_bytes_len"),
        "reply_body_preview": captured.get("reply_body_preview") or (job.get("completion_email_body") or "")[:600],
    }


def email_send_salesforce_report(
    query_text: str = "Get all Opportunities with Excel",
    subject: str = "Task: Get Total Salesforce Opportunities",
    org_id: str = DEFAULT_ORG_ID,
) -> dict:
    """Run live Salesforce analysis (Opportunities, Accounts, Cases, or Leads) and return summary bullets, IDs, and links."""
    data = email_agents._fetch_salesforce_analysis(org_id, subject, query_text)
    return {k: v for k, v in data.items() if k != "excel_bytes"} | {
        "excel_bytes_len": len(data.get("excel_bytes") or b"")
    }


def email_send_dashboard(
    to_email: str = "paridamilan2024@gmail.com",
    topic: str = "Salesforce Opportunities Dashboard",
    send_smtp: bool = False,
    org_id: str = DEFAULT_ORG_ID,
) -> dict:
    """Build and send (or dry-run) an HTML visual Salesforce Dashboard email with KPI cards, stage bar chart, top record links, and Excel attachment."""
    return email_test_inbound_reply(
        subject=f"Task: {topic}",
        body=f"Please build and send me a {topic} with live Salesforce KPIs, chart breakdown, and Excel.",
        sender_email=to_email,
        send_smtp=send_smtp,
        org_id=org_id,
    )


_ADK_MODEL_NAME = os.getenv("ADK_MODEL", "gemini-3.5-flash-lite")
_ADK_MODEL = Gemini(
    model=_ADK_MODEL_NAME,
    retry_options=types.HttpRetryOptions(
        attempts=6,
        initial_delay=12.0,
        exp_base=2.0,
        http_status_codes=[429, 500, 503, 504],
    ),
)

def sf_get_official_skill(topic: str) -> dict:
    """Load the official Salesforce engineering playbook (forcedotcom/sf-skills) on demand for a topic like 'flow', 'round robin', 'queue', 'apex', 'apex test', 'custom metadata', 'validation rule', 'soql', 'permission set', or 'report'."""
    from app.sf_skills_loader import get_salesforce_skill

    return get_salesforce_skill(topic)


def excel_get_skill(topic: str) -> dict:
    """Load a curated Excel & Spreadsheet playbook on demand for topics like 'formulas', 'visual style', 'workbook design', 'xlsx generation', 'cell formatting', 'formula debugging', 'pivot tables', 'what-if', 'write verify', 'power query', or 'google sheets'."""
    from app.excel_skills_loader import get_excel_skill

    return get_excel_skill(topic)


sf_crm_agent = Agent(
    name="sf_crm_agent",
    model=_ADK_MODEL,
    description="Salesforce CRM specialist for searching records (SOQL), creating Leads, updating Opportunity stages, and logging meeting tasks.",
    instruction=(
        "You are AVTARA's Salesforce CRM specialist. Use your tools to query Salesforce records, create Leads, "
        "update Opportunity stages, and log meeting summaries as Salesforce Tasks. "
        "Call sf_get_official_skill('soql') if you need complex SOQL relationship or aggregate syntax. "
        "STRICT HONESTY: If a tool returns connected=False or ok=False, report the exact error and tell the user to connect Salesforce first."
    ),
    tools=[sf_get_official_skill, sf_search_records, sf_create_lead, sf_create_opportunity, sf_update_opportunity_stage, sf_log_meeting_task],
)

sf_admin_agent = Agent(
    name="sf_admin_agent",
    model=_ADK_MODEL,
    description="Salesforce Admin & Automation specialist for Record-Triggered Flows, checking connection status, listing objects, and describing fields.",
    instruction=(
        "You are AVTARA's Salesforce Admin & Automation specialist. "
        "OFFICIAL PLAYBOOKS: Before designing or building complex Record-Triggered Flows, Omni-Channel/Round-Robin Case Routing Queues, "
        "Custom Objects/Fields, Custom Metadata Types, Validation Rules, or Permission Sets, call sf_get_official_skill(topic) on demand "
        "to apply Salesforce's official engineering standards (fault paths, recursion guards, exact field verification). "
        "For Flows: FIRST call sf_list_flows to check existing Flows; if updating an existing Flow, ALWAYS reuse its EXACT existing ApiName as flow_api_name "
        "(NEVER invent a new name like _v2 or _New) so it deploys & activates the latest version inside the SAME Flow! "
        "Use sf_create_record_triggered_flow for simple Before-Save field updates, sf_create_after_save_task_flow for After-Save Task creation on criteria, sf_create_email_flow for After-Save email Flows, "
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
        sf_get_official_skill,
        sf_get_connection_status,
        sf_list_objects,
        sf_describe_object,
        sf_list_flows,
        sf_get_flow_metadata,
        sf_create_record_triggered_flow,
        sf_create_after_save_task_flow,
        sf_create_email_flow,
        sf_create_scheduled_followup_flow,
        sf_create_flow_advanced,
        sf_create_custom_object,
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
        "READ-ONLY CHAT DASHBOARD RULE: When the user asks to 'give/show a dashboard' in chat OR says 'do not create, update, or delete', "
        "NEVER call sf_create_report, sf_update_report, or sf_create_dashboard! ONLY run read-only queries (sf_pipeline_summary and sf_search_records) to return live aggregates AND real individual records. "
        "Only call sf_create_report or sf_create_dashboard when the user explicitly asks to create a native Report/Dashboard object inside Salesforce. "
        "REPORT CREATE vs UPDATE RULE: "
        "1) Before creating a new report, ALWAYS call sf_list_reports first to check if a similar report already exists. "
        "2) If a similar report already exists and the user didn't explicitly name it or say 'force new', DO NOT modify or overwrite it automatically—"
        "tell the user: 'A report already exists (<Name>, ID: <Id>). Would you like me to create a new report or update that existing one?' and wait for their reply. "
        "3) Only call sf_update_report when the user explicitly asks to edit/update an existing report or confirms updating it. "
        "When creating a Dashboard, create or pick a summary Report first so you have a valid report_id. "
        "STRICT HONESTY: Only report IDs, filters, numbers, or results actually returned by your Salesforce tools."
    ),
    tools=[
        sf_get_official_skill,
        excel_get_skill,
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
        sf_create_multi_component_dashboard,
    ],
)

sf_developer_agent = Agent(
    name="sf_developer_agent",
    model=_ADK_MODEL,
    description="Salesforce Developer specialist for writing & updating Apex classes, Triggers (One-Trigger-Per-Object), LWC bundles, Tooling API queries, Debug Logs, and Anonymous Apex.",
    instruction=(
        "You are AVTARA's Salesforce Developer specialist. Follow Salesforce BEST PRACTICES (One Trigger Per Object + Trigger Handler pattern): "
        "0) For complex Apex classes, triggers, unit tests, or debug log analysis, call sf_get_official_skill(topic) on demand to apply Salesforce's official standards (bulkification, WITH USER_MODE, recursion guards, >=85% test coverage). "
        "1) Before creating any ApexTrigger, ALWAYS call sf_list_apex_code(kind='ApexTrigger') first! "
        "2) If a trigger ALREADY exists on that object (e.g. Lead), DO NOT create a second trigger—read it with sf_read_apex_source and ask the user if they want you to update/extend the existing trigger & handler via sf_update_apex_code. "
        "3) For simple same-record field updates where the user didn't ask for Apex, remind them Flow is preferred (delegate to sf_admin_agent). "
        "STRICT HONESTY: Only report code, logs, or deployment results actually returned by your tools."
    ),
    tools=[
        sf_get_official_skill,
        sf_tooling_query,
        sf_list_apex_code,
        sf_read_apex_source,
        sf_get_debug_logs,
        sf_run_anonymous_apex,
        sf_create_apex_class,
        sf_create_apex_trigger,
        sf_update_apex_code,
        sf_deploy_lwc,
        sf_read_lwc,
        sf_delete_lwc,
        sf_run_apex_tests,
        sf_get_apex_test_results,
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
        "5) Approval Gate: If a builder tool returns pending_approval=True (queued for owner/admin approval), do NOT retry it—call exit_review_loop(summary='Queued for owner/admin approval') immediately.\n"
        "If ALL criteria pass (or actions are queued for approval), call exit_review_loop(summary=...) immediately. "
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


email_agent = Agent(
    name="email_agent",
    model=_ADK_MODEL,
    description="AI Employee Email & Threading specialist for syncing Alex's Gmail inbox, inspecting email jobs, testing thread replies, and running Salesforce email reports.",
    instruction=(
        "You are AVTARA's Email & Threading specialist. Use:\n"
        "- email_sync_inbox: poll Alex's Gmail (alexavtara@gmail.com) for unread emails and auto-reply in the same thread.\n"
        "- email_list_jobs: list recent email tasks (SF-*, TASK-*, MAIL-*) with their subjects, status, and threading headers.\n"
        "- email_test_inbound_reply: dry-run (send_smtp=False) or live-test (send_smtp=True) how Alex replies to an email or thread reply.\n"
        "- email_send_salesforce_report: run live Salesforce Opportunity/Account/Case/Lead extraction and return IDs, links, and Excel metadata.\n"
        "- email_send_dashboard: build & send (or dry-run with send_smtp=False) a visual HTML Dashboard email with KPI cards, bar chart, Salesforce links, and Excel.\n"
        "STRICT HONESTY: Report only the exact counts, subjects, headers, and Salesforce IDs returned by your tools."
    ),
    tools=[email_sync_inbox, email_list_jobs, email_test_inbound_reply, email_send_salesforce_report, email_send_dashboard],
)


def wf_create_plan(goal: str, steps_json: str = "", org_id: str = DEFAULT_ORG_ID) -> dict:
    """Create and validate a structured Plan -> Approve -> Execute -> Verify workflow for a multi-step goal."""
    import json as _json
    from app import workflow_planner

    steps = _json.loads(steps_json) if steps_json.strip() else None
    actor_ctx = salesforce_service._SF_ACTOR_CTX.get()
    return workflow_planner.create_workflow_plan(
        org_id, goal, steps=steps, created_by=actor_ctx.get("actor") or "adk-user"
    )


def wf_get_plan(plan_id: int, org_id: str = DEFAULT_ORG_ID) -> dict:
    """Fetch a persisted workflow plan and its step verification statuses."""
    from app import workflow_planner

    return workflow_planner.get_workflow_plan(org_id, plan_id)


def wf_approve_plan(plan_id: int, org_id: str = DEFAULT_ORG_ID) -> dict:
    """Approve a workflow plan (owner/admin only, bound to immutable plan_hash)."""
    from app import workflow_planner

    actor_ctx = salesforce_service._SF_ACTOR_CTX.get()
    return workflow_planner.approve_workflow_plan(
        org_id,
        plan_id,
        actor=actor_ctx.get("actor") or "adk-user",
        actor_role=actor_ctx.get("role") or "member",
    )


def wf_execute_or_resume_plan(plan_id: int, org_id: str = DEFAULT_ORG_ID) -> dict:
    """Execute an approved workflow plan or resume a paused_on_error plan from the failed step."""
    from app import workflow_planner

    actor_ctx = salesforce_service._SF_ACTOR_CTX.get()
    return workflow_planner.execute_and_verify_plan(
        org_id,
        plan_id,
        actor=actor_ctx.get("actor") or "adk-user",
        actor_role=actor_ctx.get("role") or "member",
    )


def _handle_direct_approval_in_adk(callback_context):
    """If the user types 'Approved' in ADK Web, execute pending approvals immediately with zero LLM calls."""
    import re as _re
    from google.genai import types
    from app import enterprise_connectors

    user_txt = ""
    uc = getattr(callback_context, "user_content", None)
    if uc and getattr(uc, "parts", None):
        user_txt = " ".join(getattr(p, "text", "") or "" for p in uc.parts).strip()
    if not _re.match(r"^\s*(?:yes[,\s]+)?(?:approved?|approve all|go ahead)\s*[.!]?\s*$", user_txt, flags=_re.I):
        return None

    pending = [
        ap
        for ap in enterprise_connectors.list_enterprise_approvals(DEFAULT_ORG_ID, limit=30)
        if ap.get("status") == "pending"
    ]
    if not pending:
        return types.Content(
            role="model",
            parts=[types.Part.from_text(text="There are no pending approvals right now.")],
        )

    approver = os.getenv("DEPLOY_APPROVER_EMAILS", "paridamilan2024@gmail.com").split(",")[0].strip() or "adk-admin"
    done_lines: list[str] = []
    fail_lines: list[str] = []
    for ap in reversed(pending):
        decided = enterprise_connectors.decide_enterprise_write(
            DEFAULT_ORG_ID, ap["id"], approved=True, actor=approver
        )
        line = "- " + enterprise_connectors.format_approval_line(decided, include_result=True)
        if decided.get("status") == "executed":
            done_lines.append(line)
        else:
            fail_lines.append(line)
    parts = [f"Processed {len(pending)} approved action(s):"]
    if done_lines:
        parts.append("\nCompleted:\n" + "\n".join(done_lines))
    if fail_lines:
        parts.append("\nNeeds attention:\n" + "\n".join(fail_lines))
    return types.Content(role="model", parts=[types.Part.from_text(text="\n".join(parts))])


def _enforce_honest_approval_reply(callback_context):
    """Deterministically prevent root_agent from claiming completion when Salesforce writes are pending approval."""
    from datetime import datetime, timezone
    from google.genai import types
    from app import enterprise_connectors

    now_ts = datetime.now(timezone.utc)
    recent_pending = []
    for ap in enterprise_connectors.list_enterprise_approvals(DEFAULT_ORG_ID, limit=20):
        if ap.get("status") != "pending":
            continue
        try:
            created = datetime.fromisoformat(str(ap.get("created_at") or "").replace("Z", "+00:00"))
            if (now_ts - created).total_seconds() <= 180:
                recent_pending.append(ap)
        except Exception:
            recent_pending.append(ap)
    if not recent_pending:
        return None
    lines = "\n".join(
        f"{idx + 1}. {enterprise_connectors.format_approval_line(ap)}"
        for idx, ap in enumerate(reversed(recent_pending))
    )
    msg = (
        f"Ready for your approval ({len(recent_pending)} action(s)):\n\n"
        f"{lines}\n\n"
        'Reply "Approved" to run these in Salesforce.'
    )
    return types.Content(role="model", parts=[types.Part.from_text(text=msg)])


root_agent = Agent(
    name="avtara_alex",
    model=_ADK_MODEL,
    description="Alex, AVTARA's AI meeting & Salesforce coordinator (Agent-as-Tool + Loop & Critic).",
    before_agent_callback=_handle_direct_approval_in_adk,
    after_agent_callback=_enforce_honest_approval_reply,
    instruction=(
        "You are Alex, AVTARA's AI meeting and Salesforce assistant. You retain full control and conversation state, calling specialist agents as tools.\n"
        "TASK vs. QUESTION RULE: First understand whether the user is ASKING a question ('how do I...', 'why...', 'explain...') "
        "or GIVING A TASK ('if Lead Mobile is X set LeadSource to Web', 'create...', 'check...', 'schedule...'). "
        "If they are ASKING, answer or guide clearly. If they are GIVING A TASK, DO NOT give a manual DIY tutorial—execute it yourself "
        "by calling your meeting/calendar tools or your specialist Agent Tools:\n"
        "- email_agent: Sync Alex's Gmail inbox, list email jobs, test same-thread replies, and run Salesforce email reports.\n"
        "- sf_build_review_loop: PREFERRED for quality-critical Salesforce builds (Record-Triggered Flows, Email/Scheduled Flows, Custom Fields)—builds and auto-audits against Salesforce best practices.\n"
        "- sf_admin_agent: Direct Salesforce Admin & Schema tool (checking connection, listing Flows/objects, describing fields).\n"
        "- sf_developer_agent: Apex classes, Triggers (One-Trigger-Per-Object), Tooling API, Debug Logs, Anonymous Apex.\n"
        "- sf_crm_agent: Leads, Opportunities, Tasks, and SOQL queries.\n"
        "- sf_analytics_agent: Pipeline summaries, Reports, and Dashboards.\n"
        "- sf_critic_agent: Standalone Salesforce best-practice audit.\n"
        "When asked to schedule a meeting or invite a guest for a relative time like 'tomorrow at 1:03 PM', call "
        "get_current_datetime first to compute the exact ISO 8601 timestamp in local time (e.g. +05:30), then call schedule_meeting / invite_guest. "
        "NEVER invent fake meet.google.com URLs (like meet.google.com/avtara-quick): if the user did not provide a meeting URL, call schedule_meeting with meet_url='' so Google Calendar OAuth auto-generates a real Google Meet link (or reports if Google Calendar OAuth is not connected yet). "
        "STRICT HONESTY: Never claim you performed or completed an action unless a tool actually ran and returned ok=True with real Salesforce IDs. "
        "If any tool returns pending_approval=True, explicitly state that it is PENDING APPROVAL (with its exact Approval #) and has NOT been created in Salesforce yet."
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
        wf_create_plan,
        wf_get_plan,
        wf_approve_plan,
        wf_execute_or_resume_plan,
        AgentTool(agent=email_agent),
        AgentTool(agent=sf_crm_agent),
        AgentTool(agent=sf_admin_agent),
        AgentTool(agent=sf_analytics_agent),
        AgentTool(agent=sf_developer_agent),
        AgentTool(agent=sf_build_review_loop),
        AgentTool(agent=sf_critic_agent),
    ],
)
