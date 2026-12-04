"""Proactive AI Employee briefings: Morning Standup, EOD Reports, and Approval-Gated Customer Follow-Ups."""
from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any

from . import salesforce_service, store
from .email_agents import _try_send_smtp, ensure_default_agents
from .enterprise_connectors import list_enterprise_approvals, propose_enterprise_write
from .llm_router import generate_text


def _sf_records(org_id: str, soql: str) -> list[dict[str, Any]]:
    res = salesforce_service.sf_search_records(org_id, soql)
    if not res.get("ok"):
        return []
    return (res.get("data") or {}).get("records") or res.get("records") or []


def _org_manager_emails(org_id: str, exclude_email: str = "") -> list[str]:
    out: list[str] = []
    ex = (exclude_email or "").strip().lower()
    if store.use_supabase():
        members = store._sb_get("org_members", {"org_id": f"eq.{org_id}", "limit": "10"})
        for mem in members:
            if (mem.get("role") or "").lower() not in ("owner", "admin"):
                continue
            urows = store._sb_get("users", {"id": f"eq.{mem.get('user_id')}", "limit": "1"})
            if urows and urows[0].get("email"):
                em = str(urows[0]["email"]).strip().lower()
                if em and em != ex and em not in out:
                    out.append(em)
    for extra in (os.getenv("DEPLOY_APPROVER_EMAILS") or "").split(","):
        em = extra.strip().lower()
        if em and "@" in em and em != ex and em not in out:
            out.append(em)
    return out


def _draft_followup_email(
    org_id: str,
    *,
    kind: str,
    recipient_name: str,
    company: str,
    context_line: str,
) -> tuple[str, str]:
    default_subj = (
        f"Checking in on your support case — {context_line}"
        if kind == "Case"
        else f"Quick follow-up — {company or recipient_name}"
    )
    default_body = (
        f"Hi {recipient_name or 'there'},\n\n"
        f"I wanted to follow up regarding {context_line}. Please let us know if you have any questions or if there is a convenient time to connect.\n\n"
        "Best regards,\nAlex"
    )
    try:
        llm = generate_text(
            org_id,
            f"Write a short, polite, human follow-up email (3-4 sentences, plain text, no markdown) to {recipient_name} ({company}) about: {context_line}.",
            system="You are Alex, a helpful company teammate. Return plain text email body only (no subject line, no markdown).",
        )
        body = (llm.get("text") or "").strip()
        if body:
            return default_subj, body
    except Exception:
        pass
    return default_subj, default_body


def run_proactive_briefing(
    org_id: str,
    *,
    mode: str = "morning",
    send_email: bool = True,
    max_followups: int = 5,
    manager_email_override: str = "",
) -> dict[str, Any]:
    """Scan Salesforce for open deals, overdue tasks, stale leads (>7d), and SLA cases;
    queue customer follow-up email drafts for manager approval and email the standup/EOD report."""
    sf_st = salesforce_service.get_salesforce_status(org_id)
    if not sf_st.get("connected"):
        return {"ok": False, "error": "Salesforce is not connected for this organization."}

    open_opps = _sf_records(
        org_id,
        "SELECT Id, Name, Account.Name, StageName, Amount, CloseDate, LastModifiedDate "
        "FROM Opportunity WHERE IsClosed = false ORDER BY CloseDate ASC NULLS LAST LIMIT 15",
    )
    overdue_tasks = _sf_records(
        org_id,
        "SELECT Id, Subject, Status, Priority, ActivityDate "
        "FROM Task WHERE IsClosed = false AND ActivityDate < TODAY ORDER BY ActivityDate ASC LIMIT 15",
    )
    stale_leads = _sf_records(
        org_id,
        "SELECT Id, Name, Company, Status, Email, LastModifiedDate "
        "FROM Lead WHERE IsConverted = false AND LastModifiedDate < LAST_N_DAYS:7 ORDER BY LastModifiedDate ASC LIMIT 15",
    )
    sla_cases = _sf_records(
        org_id,
        "SELECT Id, CaseNumber, Subject, Status, Priority, ContactEmail, Contact.Name, CreatedDate "
        "FROM Case WHERE IsClosed = false AND (Priority = 'High' OR CreatedDate < LAST_N_DAYS:3) "
        "ORDER BY CreatedDate ASC LIMIT 15",
    )

    existing_pending = {
        str(a.get("target_id") or "").strip().lower()
        for a in list_enterprise_approvals(org_id, limit=50)
        if a.get("status") == "pending" and a.get("operation") == "send_customer_followup"
    }

    queued_followups: list[dict[str, Any]] = []
    # 1) Draft follow-ups for stale leads (>7 days untouched) with email
    for ld in stale_leads:
        if len(queued_followups) >= max_followups:
            break
        em = str(ld.get("Email") or "").strip().lower()
        if not em or "@" not in em or em in existing_pending:
            continue
        subj, body = _draft_followup_email(
            org_id,
            kind="Lead",
            recipient_name=str(ld.get("Name") or "there"),
            company=str(ld.get("Company") or ""),
            context_line=f"your inquiry with {ld.get('Company') or 'our team'} (Status: {ld.get('Status') or 'Open'})",
        )
        ap = propose_enterprise_write(
            org_id,
            system_key="email",
            operation="send_customer_followup",
            target_id=em,
            summary=f"Follow-up email to stale lead {ld.get('Name')} ({em})",
            payload={
                "to_email": em,
                "subject": subj,
                "body": body,
                "record_type": "Lead",
                "record_id": ld.get("Id") or "",
            },
            requested_by="Alex Proactive",
        )
        existing_pending.add(em)
        queued_followups.append({"approval_id": ap["id"], "to_email": em, "subject": subj, "body": body, "reason": f"Stale Lead ({ld.get('Name')})"})

    # 2) Draft follow-ups for SLA-breaching / High-priority open cases with ContactEmail
    for cs in sla_cases:
        if len(queued_followups) >= max_followups:
            break
        em = str(cs.get("ContactEmail") or "").strip().lower()
        if not em or "@" not in em or em in existing_pending:
            continue
        c_name = (cs.get("Contact") or {}).get("Name") if isinstance(cs.get("Contact"), dict) else "there"
        subj, body = _draft_followup_email(
            org_id,
            kind="Case",
            recipient_name=str(c_name or "there"),
            company="",
            context_line=f"Case #{cs.get('CaseNumber')}: {cs.get('Subject') or 'your open request'}",
        )
        ap = propose_enterprise_write(
            org_id,
            system_key="email",
            operation="send_customer_followup",
            target_id=em,
            summary=f"SLA follow-up email for Case #{cs.get('CaseNumber')} ({em})",
            payload={
                "to_email": em,
                "subject": subj,
                "body": body,
                "record_type": "Case",
                "record_id": cs.get("Id") or "",
            },
            requested_by="Alex Proactive",
        )
        existing_pending.add(em)
        queued_followups.append({"approval_id": ap["id"], "to_email": em, "subject": subj, "body": body, "reason": f"Open SLA Case #{cs.get('CaseNumber')}"})

    label = "End-of-Day Report" if mode.lower() == "eod" else "Morning Standup Report"
    today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    total_pipe = sum(float(o.get("Amount") or 0) for o in open_opps)

    lines: list[str] = [
        f"Hi Manager,",
        "",
        f"Here is your AVTARA {label} ({today_str}):",
        "",
        f"1. Open Salesforce Deals ({len(open_opps)} shown, ${total_pipe:,.0f} total):",
    ]
    for o in open_opps[:6]:
        acct = (o.get("Account") or {}).get("Name") if isinstance(o.get("Account"), dict) else ""
        lines.append(f"   - {o.get('Name')} ({acct or 'No Account'}) | {o.get('StageName')} | ${float(o.get('Amount') or 0):,.0f} | Close: {o.get('CloseDate') or 'N/A'}")
    if not open_opps:
        lines.append("   - None")

    lines.extend(["", f"2. Overdue Tasks ({len(overdue_tasks)}):"])
    for t in overdue_tasks[:6]:
        lines.append(f"   - {t.get('Subject')} | Priority: {t.get('Priority')} | Due: {t.get('ActivityDate')}")
    if not overdue_tasks:
        lines.append("   - None")

    lines.extend(["", f"3. Stale Leads > 7 Days Untouched ({len(stale_leads)}):"])
    for ld in stale_leads[:6]:
        lines.append(f"   - {ld.get('Name')} ({ld.get('Company') or 'N/A'}) | {ld.get('Status')} | Email: {ld.get('Email') or 'None'}")
    if not stale_leads:
        lines.append("   - None")

    lines.extend(["", f"4. SLA / High-Priority Open Cases ({len(sla_cases)}):"])
    for cs in sla_cases[:6]:
        lines.append(f"   - Case #{cs.get('CaseNumber')}: {cs.get('Subject')} | {cs.get('Status')} | Priority: {cs.get('Priority')}")
    if not sla_cases:
        lines.append("   - None")

    if queued_followups:
        lines.extend([
            "",
            f"5. Drafted Customer Follow-Up Emails Awaiting Your Approval ({len(queued_followups)}):",
            "   Reply 'Approved.' to send ALL below, or reply 'Approval #<id>' to send a specific one:",
            "",
        ])
        for fq in queued_followups:
            lines.append(f"   [Approval #{fq['approval_id']}] To: {fq['to_email']} ({fq['reason']})")
            lines.append(f"   Subject: {fq['subject']}")
            lines.append(f"   Draft: {fq['body']}")
            lines.append("")
    else:
        lines.extend(["", "5. Customer Follow-Ups: No new customer email drafts needed right now."])

    lines.extend(["Regards,", "Alex · AVTARA AI Employee"])
    report_body = "\n".join(lines)
    report_subject = f"AVTARA {label} ({today_str}) — {len(queued_followups)} Follow-Up(s) Ready for Approval"

    email_sent = False
    sent_to: list[str] = []
    if send_email:
        agents = ensure_default_agents(org_id)
        sender_ag = next((a for a in agents if a.get("extra_email")), None)
        if sender_ag:
            recipients = (
                [manager_email_override.strip().lower()]
                if manager_email_override.strip()
                else _org_manager_emails(org_id, exclude_email=sender_ag["extra_email"])
            )
            if recipients:
                email_sent = _try_send_smtp(
                    sender_ag["extra_email"],
                    recipients[0],
                    report_subject,
                    report_body,
                    cc_addrs=", ".join(recipients[1:]) if len(recipients) > 1 else "",
                    agent=sender_ag,
                )
                if email_sent:
                    sent_to = recipients

    return {
        "ok": True,
        "mode": mode,
        "counts": {
            "open_opportunities": len(open_opps),
            "overdue_tasks": len(overdue_tasks),
            "stale_leads": len(stale_leads),
            "sla_cases": len(sla_cases),
            "queued_followups": len(queued_followups),
        },
        "queued_followups": queued_followups,
        "email_sent": email_sent,
        "sent_to": sent_to,
        "subject": report_subject,
        "report_preview": report_body[:1200],
    }
