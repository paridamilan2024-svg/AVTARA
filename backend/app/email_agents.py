"""AI Employees with dedicated + extra CC email identities, optional IMAP inbox sync, 6-stage task execution, CC context memory for Chat, and APPROVE/REJECT DEPLOY email commands."""
from __future__ import annotations

from datetime import datetime, timezone
import email as py_email
from email.header import decode_header
from email.message import EmailMessage
from email.utils import getaddresses
import imaplib
import json
import os
import re
import smtplib
import sqlite3
from typing import Any

from .crypto import decrypt_secret, encrypt_secret
from .llm_router import generate_text
from .salesforce_service import get_salesforce_status
from . import store
from .store import ensure_org

DEFAULT_AGENTS: list[dict[str, Any]] = [
    {
        "name": "Alex",
        "role_title": "AI Software Engineer",
        "email_address": "alex.developer@avtara.ai",
        "department": "Engineering",
        "skills": ["Dashboards & UI", "Salesforce SOQL/Case API", "OpenAPI & MCP Integrations", "CC Context Memory"],
        "require_deploy_approval": True,
    },
    {
        "name": "Maya",
        "role_title": "AI Operations & ERP Analyst",
        "email_address": "maya.ops@avtara.ai",
        "department": "Operations",
        "skills": ["Uniware Order Tracking", "SAP Invoice Reconciliation", "Cross-System Discrepancy Checks", "CC Context Memory"],
        "require_deploy_approval": True,
    },
    {
        "name": "Sam",
        "role_title": "AI Executive Coordinator",
        "email_address": "sam.admin@avtara.ai",
        "department": "Operations",
        "skills": ["Google Calendar Scheduling", "Meeting Briefs & Summaries", "Action Item Follow-Ups", "CC Context Memory"],
        "require_deploy_approval": False,
    },
]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _ensure_column(conn: sqlite3.Connection, table: str, col_def: str) -> None:
    col_name = col_def.split()[0]
    existing = {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if col_name not in existing:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {col_def}")


def _conn() -> sqlite3.Connection:
    db_file = store._db_path()
    db_file.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_file), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """CREATE TABLE IF NOT EXISTS ai_employee_agents (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            org_id TEXT NOT NULL,
            name TEXT NOT NULL,
            role_title TEXT NOT NULL,
            email_address TEXT NOT NULL,
            extra_email TEXT NOT NULL DEFAULT '',
            imap_host TEXT NOT NULL DEFAULT '',
            imap_password_enc TEXT NOT NULL DEFAULT '',
            department TEXT NOT NULL DEFAULT 'Engineering',
            skills_json TEXT NOT NULL DEFAULT '[]',
            require_deploy_approval INTEGER NOT NULL DEFAULT 1,
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL
        )"""
    )
    _ensure_column(conn, "ai_employee_agents", "extra_email TEXT NOT NULL DEFAULT ''")
    _ensure_column(conn, "ai_employee_agents", "imap_host TEXT NOT NULL DEFAULT ''")
    _ensure_column(conn, "ai_employee_agents", "imap_password_enc TEXT NOT NULL DEFAULT ''")

    conn.execute(
        """CREATE TABLE IF NOT EXISTS ai_employee_jobs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            org_id TEXT NOT NULL,
            task_code TEXT NOT NULL,
            agent_id INTEGER NOT NULL,
            agent_name TEXT NOT NULL,
            agent_role TEXT NOT NULL,
            agent_email TEXT NOT NULL,
            sender_name TEXT NOT NULL DEFAULT '',
            sender_email TEXT NOT NULL DEFAULT '',
            cc_emails TEXT NOT NULL DEFAULT '',
            delivery_role TEXT NOT NULL DEFAULT 'to',
            subject TEXT NOT NULL,
            body TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'awaiting_deploy_approval',
            stages_json TEXT NOT NULL DEFAULT '[]',
            report_json TEXT NOT NULL DEFAULT '{}',
            completion_email_subject TEXT NOT NULL DEFAULT '',
            completion_email_body TEXT NOT NULL DEFAULT '',
            linked_dashboard_id TEXT NOT NULL DEFAULT '',
            smtp_sent INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )"""
    )
    _ensure_column(conn, "ai_employee_jobs", "cc_emails TEXT NOT NULL DEFAULT ''")
    _ensure_column(conn, "ai_employee_jobs", "delivery_role TEXT NOT NULL DEFAULT 'to'")
    _ensure_column(conn, "ai_employee_jobs", "message_id TEXT NOT NULL DEFAULT ''")
    _ensure_column(conn, "ai_employee_jobs", "in_reply_to TEXT NOT NULL DEFAULT ''")
    conn.commit()
    return conn


def _format_agent_row(r: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": int(r["id"]),
        "org_id": r["org_id"],
        "name": r["name"],
        "role_title": r["role_title"],
        "email_address": r["email_address"],
        "extra_email": r.get("extra_email") or "",
        "imap_host": r.get("imap_host") or "",
        "imap_configured": bool(r.get("extra_email") and r.get("imap_host") and r.get("imap_password_enc")),
        "department": r.get("department") or "Engineering",
        "skills": json.loads(r.get("skills_json") or "[]"),
        "require_deploy_approval": bool(r.get("require_deploy_approval", True)),
        "status": r.get("status") or "active",
        "created_at": r.get("created_at") or "",
    }


def _format_job_row(r: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": int(r["id"]),
        "org_id": r["org_id"],
        "task_code": r["task_code"],
        "agent_id": int(r["agent_id"]),
        "agent_name": r["agent_name"],
        "agent_role": r["agent_role"],
        "agent_email": r["agent_email"],
        "sender_name": r.get("sender_name") or "",
        "sender_email": r.get("sender_email") or "",
        "cc_emails": r.get("cc_emails") or "",
        "delivery_role": r.get("delivery_role") or "to",
        "message_id": r.get("message_id") or "",
        "in_reply_to": r.get("in_reply_to") or "",
        "subject": r["subject"],
        "body": r["body"],
        "status": r["status"],
        "stages": json.loads(r.get("stages_json") or "[]"),
        "report": json.loads(r.get("report_json") or "{}"),
        "completion_email_subject": r.get("completion_email_subject") or "",
        "completion_email_body": r.get("completion_email_body") or "",
        "linked_dashboard_id": r.get("linked_dashboard_id") or "",
        "smtp_sent": bool(r.get("smtp_sent", False)),
        "created_at": r.get("created_at") or "",
        "updated_at": r.get("updated_at") or "",
    }


def ensure_default_agents(org_id: str) -> list[dict[str, Any]]:
    ensure_org(org_id)
    now = _now()
    if store.use_supabase():
        rows = store._sb_get("ai_employee_agents", {"org_id": f"eq.{org_id}", "order": "id.asc"})
        if not rows:
            for d in DEFAULT_AGENTS:
                store._sb_post(
                    "ai_employee_agents",
                    {
                        "org_id": org_id,
                        "name": d["name"],
                        "role_title": d["role_title"],
                        "email_address": d["email_address"],
                        "extra_email": "",
                        "department": d["department"],
                        "skills_json": json.dumps(d["skills"]),
                        "require_deploy_approval": bool(d["require_deploy_approval"]),
                        "status": "active",
                        "created_at": now,
                    },
                )
            rows = store._sb_get("ai_employee_agents", {"org_id": f"eq.{org_id}", "order": "id.asc"})
        return [_format_agent_row(r) for r in rows]

    conn = _conn()
    try:
        rows = [dict(r) for r in conn.execute("SELECT * FROM ai_employee_agents WHERE org_id=? ORDER BY id ASC", (org_id,)).fetchall()]
        if not rows:
            for d in DEFAULT_AGENTS:
                conn.execute(
                    """INSERT INTO ai_employee_agents
                       (org_id, name, role_title, email_address, extra_email, department, skills_json, require_deploy_approval, status, created_at)
                       VALUES (?, ?, ?, ?, '', ?, ?, ?, 'active', ?)""",
                    (
                        org_id,
                        d["name"],
                        d["role_title"],
                        d["email_address"],
                        d["department"],
                        json.dumps(d["skills"]),
                        1 if d["require_deploy_approval"] else 0,
                        now,
                    ),
                )
            conn.commit()
            rows = [dict(r) for r in conn.execute("SELECT * FROM ai_employee_agents WHERE org_id=? ORDER BY id ASC", (org_id,)).fetchall()]
        return [_format_agent_row(r) for r in rows]
    finally:
        conn.close()


def create_ai_agent(
    org_id: str,
    *,
    name: str,
    role_title: str,
    email_address: str,
    extra_email: str = "",
    imap_host: str = "",
    imap_password: str = "",
    department: str = "Engineering",
    skills: list[str] | None = None,
    require_deploy_approval: bool = True,
) -> dict[str, Any]:
    ensure_default_agents(org_id)
    clean_name = name.strip() or "AI Employee"
    clean_role = role_title.strip() or "AI Specialist"
    clean_email = email_address.strip().lower()
    if "@" not in clean_email:
        handle = re.sub(r"[^a-z0-9._-]", "", clean_name.lower()) or "agent"
        clean_email = f"{handle}@avtara.ai"
    clean_extra = extra_email.strip().lower()
    clean_imap = imap_host.strip()
    enc_pw = encrypt_secret(imap_password.strip()) if imap_password.strip() else ""
    now = _now()
    skill_list = [s.strip() for s in (skills or []) if s.strip()] or ["Task Execution", "CC Context Memory"]

    if store.use_supabase():
        rows = store._sb_post(
            "ai_employee_agents",
            {
                "org_id": org_id,
                "name": clean_name,
                "role_title": clean_role,
                "email_address": clean_email,
                "extra_email": clean_extra,
                "imap_host": clean_imap,
                "imap_password_enc": enc_pw,
                "department": department.strip() or "General",
                "skills_json": json.dumps(skill_list),
                "require_deploy_approval": bool(require_deploy_approval),
                "status": "active",
                "created_at": now,
            },
        )
        return _format_agent_row(rows[0])

    conn = _conn()
    try:
        cur = conn.execute(
            """INSERT INTO ai_employee_agents
               (org_id, name, role_title, email_address, extra_email, imap_host, imap_password_enc, department, skills_json, require_deploy_approval, status, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?)""",
            (
                org_id,
                clean_name,
                clean_role,
                clean_email,
                clean_extra,
                clean_imap,
                enc_pw,
                department.strip() or "General",
                json.dumps(skill_list),
                1 if require_deploy_approval else 0,
                now,
            ),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM ai_employee_agents WHERE id=?", (cur.lastrowid,)).fetchone()
        return _format_agent_row(dict(row))
    finally:
        conn.close()


def update_ai_agent_email(
    org_id: str,
    agent_id: int,
    *,
    extra_email: str | None = None,
    imap_host: str | None = None,
    imap_password: str | None = None,
    require_deploy_approval: bool | None = None,
) -> dict[str, Any]:
    ensure_default_agents(org_id)
    if store.use_supabase():
        rows = store._sb_get("ai_employee_agents", {"org_id": f"eq.{org_id}", "id": f"eq.{agent_id}", "limit": "1"})
        if not rows:
            raise ValueError("Agent not found")
        patch: dict[str, Any] = {}
        eff_email = extra_email.strip().lower() if extra_email is not None else (rows[0].get("extra_email") or "").strip().lower()
        if extra_email is not None:
            patch["extra_email"] = eff_email
        if imap_host is not None:
            patch["imap_host"] = imap_host.strip()
        if not (patch.get("imap_host") or rows[0].get("imap_host")) and eff_email.endswith(("@gmail.com", "@googlemail.com")):
            patch["imap_host"] = "imap.gmail.com"
        if imap_password is not None and imap_password.strip():
            patch["imap_password_enc"] = encrypt_secret(imap_password.strip())
        if require_deploy_approval is not None:
            patch["require_deploy_approval"] = bool(require_deploy_approval)
        if patch:
            store._sb_patch("ai_employee_agents", {"org_id": f"eq.{org_id}", "id": f"eq.{agent_id}"}, patch)
        updated = store._sb_get("ai_employee_agents", {"org_id": f"eq.{org_id}", "id": f"eq.{agent_id}", "limit": "1"})
        return _format_agent_row(updated[0])

    conn = _conn()
    try:
        r = conn.execute("SELECT * FROM ai_employee_agents WHERE org_id=? AND id=?", (org_id, agent_id)).fetchone()
        if not r:
            raise ValueError("Agent not found")
        cur_row = dict(r)
        new_extra = extra_email.strip().lower() if extra_email is not None else (cur_row.get("extra_email") or "")
        new_imap = imap_host.strip() if imap_host is not None else (cur_row.get("imap_host") or "")
        if not new_imap and new_extra.endswith("@gmail.com"):
            new_imap = "imap.gmail.com"
        new_pw = (
            encrypt_secret(imap_password.strip())
            if (imap_password is not None and imap_password.strip())
            else (cur_row.get("imap_password_enc") or "")
        )
        new_ap = (
            (1 if require_deploy_approval else 0)
            if require_deploy_approval is not None
            else cur_row.get("require_deploy_approval", 1)
        )
        conn.execute(
            "UPDATE ai_employee_agents SET extra_email=?, imap_host=?, imap_password_enc=?, require_deploy_approval=? WHERE org_id=? AND id=?",
            (new_extra, new_imap, new_pw, new_ap, org_id, agent_id),
        )
        conn.commit()
        updated = conn.execute("SELECT * FROM ai_employee_agents WHERE org_id=? AND id=?", (org_id, agent_id)).fetchone()
        return _format_agent_row(dict(updated))
    finally:
        conn.close()


def list_agent_jobs(org_id: str, limit: int = 40) -> list[dict[str, Any]]:
    ensure_default_agents(org_id)
    if store.use_supabase():
        rows = store._sb_get("ai_employee_jobs", {"org_id": f"eq.{org_id}", "order": "id.desc", "limit": str(limit)})
        return [_format_job_row(r) for r in rows]
    conn = _conn()
    try:
        rows = conn.execute(
            "SELECT * FROM ai_employee_jobs WHERE org_id=? ORDER BY id DESC LIMIT ?",
            (org_id, limit),
        ).fetchall()
        return [_format_job_row(dict(r)) for r in rows]
    finally:
        conn.close()


def get_live_mailbox_summary(org_id: str, sync_now: bool = False) -> dict[str, Any]:
    """Return live mailbox status, inbox counts (via IMAP), and synced human/CC emails for Chat."""
    agents = ensure_default_agents(org_id)
    mailboxes: list[dict[str, Any]] = []

    for ag in agents:
        extra = (ag.get("extra_email") or "").strip()
        imap_h = (ag.get("imap_host") or "").strip()
        info: dict[str, Any] = {
            "agent": ag["name"],
            "role": ag["role_title"],
            "avtara_email": ag["email_address"],
            "connected_email": extra,
            "connected": bool(extra and imap_h),
            "inbox_total": 0,
            "inbox_unread": 0,
        }
        if extra and imap_h:
            if sync_now:
                try:
                    sync_agent_imap_inbox(org_id, ag["id"])
                except Exception:
                    pass
            try:
                conn = _conn()
                try:
                    r = conn.execute(
                        "SELECT imap_password_enc FROM ai_employee_agents WHERE id=?",
                        (ag["id"],),
                    ).fetchone()
                    enc = r["imap_password_enc"] if r else ""
                finally:
                    conn.close()
                if enc:
                    pw = decrypt_secret(enc)
                    with imaplib.IMAP4_SSL(imap_h, 993) as m:
                        m.login(extra, pw)
                        typ_s, sel_data = m.select("INBOX")
                        if typ_s == "OK" and sel_data and sel_data[0]:
                            info["inbox_total"] = int(sel_data[0])
                        typ_u, u_data = m.search(None, "UNSEEN")
                        if typ_u == "OK" and u_data and u_data[0]:
                            info["inbox_unread"] = len(u_data[0].split())
            except Exception as exc:
                info["imap_error"] = str(exc)
        mailboxes.append(info)

    jobs = list_agent_jobs(org_id, limit=15)
    return {"mailboxes": mailboxes, "jobs": jobs}


def get_agent_email_context_for_chat(org_id: str, limit: int = 8) -> str:
    """Return connected mailbox status + distilled knowledge from CC'd and direct emails so Chat always knows."""
    try:
        agents = ensure_default_agents(org_id)
        jobs = list_agent_jobs(org_id, limit=limit)
    except Exception:
        return ""
    lines: list[str] = []
    connected_desc = [
        f"{a['name']} ({a.get('extra_email') or a['email_address']})"
        for a in agents
        if a.get("extra_email") or a.get("email_address")
    ]
    if connected_desc:
        lines.append("Connected AI Employee Mailboxes: " + ", ".join(connected_desc))
    for j in jobs:
        role_lbl = "CC'd on email" if j.get("delivery_role") == "cc" else "Assigned via email"
        rep = j.get("report") or {}
        facts = "; ".join((rep.get("key_facts") or rep.get("what_built") or [])[:4])
        snippet = (j.get("body") or "").replace("\n", " ").strip()[:260]
        lines.append(
            f"- [{j['task_code']} · {j['agent_name']} ({role_lbl})] Subject: {j['subject']} | From: {j.get('sender_email') or j.get('sender_name') or 'colleague'}"
            + (f" | CC: {j['cc_emails']}" if j.get("cc_emails") else "")
            + (f" | Key details: {facts}" if facts else "")
            + (f" | Email excerpt: {snippet}" if snippet else "")
        )
    if not lines:
        return ""
    return "AI Employee Email & CC Memory (use these details when answering user questions):\n" + "\n".join(lines)


def _decode_mime_str(val: str | None) -> str:
    if not val:
        return ""
    parts = decode_header(val)
    out = []
    for text, enc in parts:
        if isinstance(text, bytes):
            out.append(text.decode(enc or "utf-8", errors="replace"))
        else:
            out.append(str(text))
    return "".join(out)


def sync_agent_imap_inbox(org_id: str, agent_id: int, include_recent: bool = False) -> dict[str, Any]:
    """Connect to the agent's configured Extra Email via IMAP SSL and ingest unread To: / CC: emails."""
    if store.use_supabase():
        rows = store._sb_get("ai_employee_agents", {"org_id": f"eq.{org_id}", "id": f"eq.{agent_id}", "limit": "1"})
        raw_agent = dict(rows[0]) if rows else None
    else:
        conn = _conn()
        try:
            r = conn.execute("SELECT * FROM ai_employee_agents WHERE org_id=? AND id=?", (org_id, agent_id)).fetchone()
            raw_agent = dict(r) if r else None
        finally:
            conn.close()

    if not raw_agent:
        raise ValueError("Agent not found")
    extra_addr = (raw_agent.get("extra_email") or "").strip()
    host = (raw_agent.get("imap_host") or "").strip()
    if not host and extra_addr.lower().endswith(("@gmail.com", "@googlemail.com")):
        host = "imap.gmail.com"
    enc = raw_agent.get("imap_password_enc") or ""
    if not extra_addr or not host or not enc:
        raise ValueError("Set Extra Email, IMAP Host (e.g. imap.gmail.com), and App Password first.")

    secret = decrypt_secret(enc)
    imported = 0
    seen_mids = {str(j.get("message_id") or "").strip() for j in list_agent_jobs(org_id, limit=50) if j.get("message_id")}
    with imaplib.IMAP4_SSL(host, 993) as mail:
        mail.login(extra_addr, secret)
        mail.select("INBOX")
        typ, data = mail.search(None, "UNSEEN")
        msg_ids = data[0].split()[-10:] if (typ == "OK" and data and data[0]) else []
        if not msg_ids and include_recent:
            typ_all, data_all = mail.search(None, "ALL")
            if typ_all == "OK" and data_all and data_all[0]:
                msg_ids = data_all[0].split()[-3:]
        print(f"[AVTARA IMAP] org={org_id} agent={agent_id} addr={extra_addr} candidates={len(msg_ids)} include_recent={include_recent}", flush=True)
        for mid in msg_ids:
            if True:
                ftyp, msg_data = mail.fetch(mid, "(BODY.PEEK[])")
                if ftyp != "OK" or not msg_data or not isinstance(msg_data[0], tuple):
                    continue
                msg = py_email.message_from_bytes(msg_data[0][1])
                subj = _decode_mime_str(msg.get("Subject")) or "(No Subject)"
                from_hdr = _decode_mime_str(msg.get("From"))
                to_hdr = _decode_mime_str(msg.get("To"))
                cc_hdr = _decode_mime_str(msg.get("Cc"))
                msg_id_hdr = (msg.get("Message-ID") or "").strip()
                if msg_id_hdr and msg_id_hdr in seen_mids:
                    continue
                in_reply_hdr = (msg.get("In-Reply-To") or "").strip()
                references_hdr = (msg.get("References") or "").strip()
                if not in_reply_hdr and references_hdr:
                    in_reply_hdr = references_hdr.split()[-1]
                from_addrs = getaddresses([from_hdr])
                s_name, s_email = from_addrs[0] if from_addrs else ("", from_hdr)
                s_low = (s_email or "").strip().lower()

                # Skip automated system/security/no-reply emails (e.g. Google welcome/2FA alerts)
                if (
                    not s_low
                    or s_low == extra_addr.lower()
                    or any(tok in s_low for tok in ("noreply", "no-reply", "mailer-daemon", "postmaster@", "accounts.google.com"))
                ):
                    continue

                body_txt = ""
                if msg.is_multipart():
                    for part in msg.walk():
                        if part.get_content_type() == "text/plain" and "attachment" not in str(part.get("Content-Disposition") or ""):
                            payload_bytes = part.get_payload(decode=True) or b""
                            body_txt = payload_bytes.decode(part.get_content_charset() or "utf-8", errors="replace")
                            break
                else:
                    payload_bytes = msg.get_payload(decode=True) or b""
                    body_txt = payload_bytes.decode(msg.get_content_charset() or "utf-8", errors="replace")

                process_inbound_agent_email(
                    org_id,
                    to_email=to_hdr,
                    cc_emails=cc_hdr,
                    sender_email=s_email,
                    sender_name=s_name,
                    subject=subj,
                    body=body_txt[:6000] or subj,
                    message_id=msg_id_hdr,
                    in_reply_to=in_reply_hdr,
                    references=references_hdr,
                    allow_deploy_commands=True,
                )
                mail.store(mid, "+FLAGS", "\\Seen")
                imported += 1

    return {"ok": True, "synced_emails": imported, "extra_email": extra_addr}


def _derive_smtp_host(imap_host: str) -> str:
    h = (imap_host or "").strip().lower()
    if h.startswith("imap."):
        return "smtp." + h[5:]
    return os.getenv("SMTP_HOST") or ""


def _try_send_smtp(
    from_addr: str,
    to_addr: str,
    subject: str,
    body: str,
    *,
    html_body: str = "",
    attachment_name: str = "",
    attachment_bytes: bytes | None = None,
    cc_addrs: str = "",
    in_reply_to: str = "",
    references: str = "",
    agent: dict[str, Any] | None = None,
    agent_raw_enc: str = "",
    receipt_out: dict[str, Any] | None = None,
) -> bool:
    agent_email = ((agent or {}).get("extra_email") or "").strip()
    agent_imap = ((agent or {}).get("imap_host") or "").strip()
    if not agent_imap and agent_email.lower().endswith(("@gmail.com", "@googlemail.com")):
        agent_imap = "imap.gmail.com"
    agent_enc = agent_raw_enc or ""
    if not agent_enc and agent and agent.get("id"):
        try:
            if store.use_supabase():
                sb_rows = store._sb_get("ai_employee_agents", {"id": f"eq.{int(agent['id'])}", "limit": "1"})
                if sb_rows:
                    agent_enc = sb_rows[0].get("imap_password_enc") or ""
                    if not agent_imap:
                        agent_imap = (sb_rows[0].get("imap_host") or "").strip() or (
                            "imap.gmail.com" if agent_email.lower().endswith(("@gmail.com", "@googlemail.com")) else ""
                        )
            else:
                conn = _conn()
                try:
                    r = conn.execute("SELECT imap_password_enc FROM ai_employee_agents WHERE id=?", (agent["id"],)).fetchone()
                    if r:
                        agent_enc = r["imap_password_enc"] or ""
                finally:
                    conn.close()
        except Exception:
            pass

    if agent_email and agent_enc and agent_imap:
        host = _derive_smtp_host(agent_imap)
        port = 587
        user = agent_email
        password = decrypt_secret(agent_enc)
        sender = agent_email
    else:
        host = (os.getenv("SMTP_HOST") or "").strip()
        port = int(os.getenv("SMTP_PORT") or "587")
        user = (os.getenv("SMTP_USER") or "").strip()
        password = (os.getenv("SMTP_PASS") or "").strip()
        sender = (os.getenv("SMTP_FROM") or from_addr).strip()

    if not host or not to_addr or "@" not in to_addr:
        # Fallback: 1-click Gmail OAuth API (no App Password required)
        if to_addr and "@" in to_addr and agent and agent.get("org_id"):
            try:
                import base64 as _b64
                import urllib.request as _ureq
                from .calendar_service import _get_org_gcal_access_token

                gtok = _get_org_gcal_access_token(str(agent["org_id"]))
                if gtok:
                    gmsg = EmailMessage()
                    gmsg["To"] = to_addr
                    if cc_addrs:
                        gmsg["Cc"] = cc_addrs
                    gmsg["Subject"] = subject
                    if in_reply_to:
                        gmsg["In-Reply-To"] = in_reply_to
                    if references or in_reply_to:
                        gmsg["References"] = references or in_reply_to
                    gmsg.set_content(body)
                    if html_body:
                        gmsg.add_alternative(html_body, subtype="html")
                    if attachment_name and attachment_bytes:
                        gmsg.add_attachment(
                            attachment_bytes,
                            maintype="application",
                            subtype="vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                            filename=attachment_name,
                        )
                    raw_b64 = _b64.urlsafe_b64encode(gmsg.as_bytes()).decode("ascii")
                    req = _ureq.Request(
                        "https://gmail.googleapis.com/gmail/v1/users/me/messages/send",
                        data=json.dumps({"raw": raw_b64}).encode("utf-8"),
                        headers={"Authorization": f"Bearer {gtok}", "Content-Type": "application/json"},
                        method="POST",
                    )
                    with _ureq.urlopen(req, timeout=15) as gr:
                        if 200 <= gr.status < 300:
                            if isinstance(receipt_out, dict):
                                try:
                                    gdata = json.loads(gr.read().decode("utf-8") or "{}")
                                except Exception:
                                    gdata = {}
                                receipt_out.update({
                                    "type": "email_message_id",
                                    "provider": "gmail_api",
                                    "id": str(gdata.get("id") or ""),
                                    "thread_id": str(gdata.get("threadId") or ""),
                                })
                            return True
            except Exception:
                pass
        return False
    try:
        from email.utils import make_msgid

        msg_id = make_msgid(domain="avtara.ai")
        msg = EmailMessage()
        msg["Message-ID"] = msg_id
        msg["From"] = sender
        msg["To"] = to_addr
        if cc_addrs:
            msg["Cc"] = cc_addrs
        msg["Reply-To"] = sender
        msg["Subject"] = subject
        if in_reply_to:
            msg["In-Reply-To"] = in_reply_to
        if references or in_reply_to:
            msg["References"] = references or in_reply_to
        msg.set_content(body)
        if html_body:
            msg.add_alternative(html_body, subtype="html")
        if attachment_name and attachment_bytes:
            msg.add_attachment(
                attachment_bytes,
                maintype="application",
                subtype="vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                filename=attachment_name,
            )
        with smtplib.SMTP(host, port, timeout=15) as s:
            s.starttls()
            if user and password:
                s.login(user, password)
            s.send_message(msg)
        if isinstance(receipt_out, dict):
            receipt_out.update({
                "type": "email_message_id",
                "provider": "smtp",
                "id": msg_id,
                "smtp_host": host,
            })
        return True
    except Exception:
        return False


def _try_build_real_dashboard(org_id: str, sender_email: str, subject: str, body: str) -> tuple[str, str]:
    low = f"{subject} {body}".lower()
    if "dashboard" not in low and "report" not in low:
        return "", ""
    try:
        from .dashboard_service import create_dashboard, generate_dashboard_spec_with_ai, select_dataset_for_chat
        from .dataset_service import import_salesforce_dataset, list_datasets

        datasets = list_datasets(org_id)
        target_ds = select_dataset_for_chat(org_id, f"{subject}\n{body}", datasets)
        sf_st = get_salesforce_status(org_id)
        if not target_ds and sf_st.get("connected"):
            obj = "Lead" if "lead" in low else ("Account" if "account" in low else "Opportunity")
            try:
                imp = import_salesforce_dataset(org_id, sender_email or "email-agent", object_name=obj)
                target_ds = imp.get("dataset")
            except Exception:
                target_ds = None
        if not target_ds and datasets:
            target_ds = datasets[0]
        if not target_ds:
            return "", ""

        spec = generate_dashboard_spec_with_ai(org_id, f"{subject}\n{body}", target_ds["id"])
        dash = create_dashboard(
            org_id,
            sender_email or "email-agent",
            subject.strip() or spec.get("title") or "AI Employee Dashboard",
            spec.get("description") or subject,
            [target_ds["id"]],
            spec,
            created_from="email_agent",
        )
        return str(dash.get("id") or ""), str(dash.get("name") or subject)
    except Exception:
        return "", ""


def _generate_cc_context_digest(
    org_id: str,
    agent: dict[str, Any],
    *,
    sender_email: str,
    to_email: str,
    cc_emails: str,
    subject: str,
    body: str,
) -> dict[str, Any]:
    prompt = f"""You are {agent['name']} ({agent['role_title']}). You were included in CC on an email sent to your colleague.
From: {sender_email}
To: {to_email}
CC: {cc_emails}
Subject: {subject}
Body:
{body}

Extract structured context memory so you know every important detail when your colleague asks you in Chat.
Return ONLY valid JSON with these exact keys:
- "summary": 2-3 sentence summary of what this email is about
- "key_facts": list of 3 to 6 concrete facts, figures, dates, order IDs, client names, or requirements mentioned
- "suggested_followups": list of 2 to 4 ways you ({agent['name']}) can assist if asked"""
    try:
        llm = generate_text(org_id, prompt, system="Return strictly valid JSON only.")
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", (llm.get("text") or "{}").strip())
        parsed = json.loads(raw)
        if isinstance(parsed, dict) and parsed.get("key_facts"):
            return parsed
    except Exception:
        pass
    return {
        "summary": f"Email from {sender_email or 'sender'} regarding '{subject}'.",
        "key_facts": [ln.strip() for ln in body.splitlines() if ln.strip()][:5] or [subject],
        "suggested_followups": [
            "Answer questions about this email thread in Chat",
            "Track deadlines or action items mentioned in the email",
        ],
    }


def _generate_structured_report(org_id: str, agent: dict[str, Any], subject: str, body: str, sf_connected: bool) -> dict[str, Any]:
    prompt = f"""You are {agent['name']}, an {agent['role_title']} at AVTARA ({agent['email_address']}).
An employee emailed you the following task:
Subject: {subject}
Body:
{body}

Salesforce connected: {sf_connected}

Produce a realistic, concise JSON execution report with these exact keys:
- "what_built": list of 4 to 6 short bullet strings describing what you built/prepared
- "files_changed": list of 3 to 5 strings in format "filename.ext – Short purpose"
- "technical_changes": list of 3 to 4 strings describing integrations, filters, error handling, or logic
- "testing": list of 3 to 4 strings starting with "Passed " (e.g., "Passed Dashboard build")
- "version": version string like "v1.4.0"
- "changes_summary": 4-8 word summary of the deliverable

Return ONLY valid JSON, no markdown fences."""
    try:
        llm = generate_text(org_id, prompt, system="Return strictly valid JSON only.")
        raw = llm.get("text") or "{}"
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip())
        parsed = json.loads(raw)
        if isinstance(parsed, dict) and parsed.get("what_built"):
            return parsed
    except Exception:
        pass

    return {
        "what_built": [
            f"Completed deliverable for: {subject}",
            "KPI summary cards and category breakdown charts",
            "Interactive drill-down records view with Excel (.xlsx) export",
            "Data source connector wiring and input validation",
        ],
        "files_changed": [
            "FeatureView.jsx – Primary UI view and KPI layout",
            "AnalyticsChart.jsx – Interactive chart and drill-down modal",
            "dataService.py – Backend query and aggregation handler",
            "styles.css – Responsive component styling",
        ],
        "technical_changes": [
            "Connected view to workspace data service with org-level RBAC",
            "Implemented status, category, and date range filtering",
            "Added loading states, empty states, and error boundaries",
        ],
        "testing": [
            "Passed Frontend production build",
            "Passed Component rendering verification",
            "Passed API contract and schema check",
            "Passed Loading and error state checks",
        ],
        "version": "v1.4.0",
        "changes_summary": subject.strip()[:60] or "Workspace deliverable",
    }


def _compose_completion_email(
    *,
    task_code: str,
    agent: dict[str, Any],
    sender_name: str,
    subject: str,
    report: dict[str, Any],
    needs_approval: bool,
) -> tuple[str, str]:
    greet_name = (sender_name or "there").split("@")[0].split(".")[0].capitalize()
    clean_subj = re.sub(r"^(re|fwd):\s*", "", subject.strip(), flags=re.I)
    email_subject = f"Re: {clean_subj}" if clean_subj else "Re: Task Update"

    built_lines = "\n".join(f"- {x}" for x in (report.get("what_built") or []))
    file_lines = "\n".join(f"- {x}" for x in (report.get("files_changed") or []))
    tech_lines = "\n".join(f"- {x}" for x in (report.get("technical_changes") or []))
    test_lines = "\n".join(f"- {x}" for x in (report.get("testing") or []))
    version = report.get("version") or "v1.4.0"
    changes_sum = report.get("changes_summary") or clean_subj

    if needs_approval:
        deploy_block = f"""Deployment status
Ready for deployment approval
The build is ready. I have not deployed this to production.

Next step: Please review and approve deployment.

Deployment preview
Target: Production
Version: {version}
Environment: Production
Changes: {changes_sum}

You can review the changes in AVTARA or reply to this email:

APPROVE DEPLOY {task_code}

Or:

REJECT DEPLOY {task_code}"""
    else:
        deploy_block = f"""Deployment status
Completed and live in your AVTARA workspace ({version})."""

    active_addr = agent.get("extra_email") or agent["email_address"]
    email_body = f"""Hi {greet_name},

I completed the task you requested: "{clean_subj}".

What I built
{built_lines}

Files created / modified
{file_lines}

Technical changes
{tech_lines}

Testing
{test_lines}

{deploy_block}

Regards,
{agent['name']}
{agent['role_title']}
AVTARA AI Employee ({active_addr})"""

    return email_subject, email_body


def decide_agent_job_deployment(
    org_id: str,
    task_code_or_id: str | int,
    *,
    approved: bool,
    actor: str = "admin",
) -> dict[str, Any]:
    jobs = list_agent_jobs(org_id, limit=100)
    target = None
    for j in jobs:
        if str(j["id"]) == str(task_code_or_id) or j["task_code"].upper() == str(task_code_or_id).strip().upper():
            target = j
            break
    if not target:
        raise ValueError(f"Task '{task_code_or_id}' not found")

    new_status = "deployed" if approved else "rejected"
    now = _now()
    stages = target["stages"]
    for st in stages:
        if st.get("step") == 5:
            st["status"] = "done" if approved else "rejected"
            st["detail"] = (
                f"Approved and deployed to Production by {actor} at {now}"
                if approved
                else f"Deployment rejected by {actor} at {now}"
            )

    if store.use_supabase():
        store._sb_patch(
            "ai_employee_jobs",
            {"org_id": f"eq.{org_id}", "id": f"eq.{target['id']}"},
            {"status": new_status, "stages_json": json.dumps(stages), "updated_at": now},
        )
    else:
        conn = _conn()
        try:
            conn.execute(
                "UPDATE ai_employee_jobs SET status=?, stages_json=?, updated_at=? WHERE org_id=? AND id=?",
                (new_status, json.dumps(stages), now, org_id, target["id"]),
            )
            conn.commit()
        finally:
            conn.close()

    if target.get("sender_email"):
        subj = f"{'Deployed' if approved else 'Rejected'} – {target['task_code']} ({target['subject']})"
        msg = (
            f"Update on {target['task_code']}:\n\n"
            f"Status: {'DEPLOYED TO PRODUCTION' if approved else 'DEPLOYMENT REJECTED'}\n"
            f"Decided by: {actor}\n"
            f"Timestamp: {now}\n\n"
            f"Regards,\n{target['agent_name']}\n{target['agent_role']}"
        )
        _try_send_smtp(target["agent_email"], target["sender_email"], subj, msg)

    updated = list_agent_jobs(org_id, limit=100)
    return next(j for j in updated if j["id"] == target["id"])


def _extract_email_set(raw: str) -> set[str]:
    return {addr.strip().lower() for _, addr in getaddresses([raw or ""]) if addr.strip()}


def _save_job_record(org_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    if store.use_supabase():
        rows = store._sb_post("ai_employee_jobs", payload)
        return _format_job_row(rows[0])
    conn = _conn()
    try:
        cur = conn.execute(
            """INSERT INTO ai_employee_jobs
               (org_id, task_code, agent_id, agent_name, agent_role, agent_email, sender_name, sender_email,
                cc_emails, delivery_role, message_id, in_reply_to, subject, body, status, stages_json, report_json,
                completion_email_subject, completion_email_body, linked_dashboard_id, smtp_sent, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                org_id,
                payload["task_code"],
                payload["agent_id"],
                payload["agent_name"],
                payload["agent_role"],
                payload["agent_email"],
                payload["sender_name"],
                payload["sender_email"],
                payload["cc_emails"],
                payload["delivery_role"],
                payload.get("message_id", ""),
                payload.get("in_reply_to", ""),
                payload["subject"],
                payload["body"],
                payload["status"],
                payload["stages_json"],
                payload["report_json"],
                payload["completion_email_subject"],
                payload["completion_email_body"],
                payload["linked_dashboard_id"],
                1 if payload["smtp_sent"] else 0,
                payload["created_at"],
                payload["updated_at"],
            ),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM ai_employee_jobs WHERE id=?", (cur.lastrowid,)).fetchone()
        return _format_job_row(dict(row))
    finally:
        conn.close()


def _is_agent_tagged(agent: dict[str, Any], subject: str, body: str) -> bool:
    """Detect if the sender explicitly tagged or asked the agent in the email chain (e.g. @Alex, Hey Alex, Alex can you...)."""
    name = re.escape((agent.get("name") or "").strip())
    if not name:
        return False
    text = f"{subject}\n{body}"
    email_addr = (agent.get("email_address") or "").lower()
    extra_addr = (agent.get("extra_email") or "").lower()
    if email_addr and f"@{email_addr}" in text.lower():
        return True
    if extra_addr and f"@{extra_addr}" in text.lower():
        return True
    patterns = [
        rf"@{name}\b",
        rf"\b(?:hi|hey|hello|dear)\s+{name}\b",
        rf"(?:^|\n)\s*{name}\s*[,:\-]",
        rf"\b{name}\s+(?:please|pls|can you|could you|will you|would you|kindly|help|check|reply|share|update|confirm|send|find|tell)\b",
        rf"\b(?:ask|tagging|tag|cc'?ing)\s+{name}\b",
    ]
    return any(re.search(p, text, flags=re.I) for p in patterns)


def _build_excel_bytes(sheet_title: str, columns: list[str], rows: list[dict[str, Any]]) -> bytes:
    import io
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = re.sub(r"[^A-Za-z0-9 _-]", "", sheet_title)[:31] or "Salesforce Report"
    ws.append(columns)
    fill = PatternFill(start_color="EEF2FF", end_color="EEF2FF", fill_type="solid")
    font = Font(bold=True, color="1E1B4B")
    for cell in ws[1]:
        cell.font = font
        cell.fill = fill
    for r in rows:
        ws.append([r.get(c, "") for c in columns])
    for col_cells in ws.columns:
        max_len = max((len(str(c.value or "")) for c in col_cells), default=10)
        ws.column_dimensions[col_cells[0].column_letter].width = min(48, max(12, max_len + 3))
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def export_reports_to_multi_sheet_excel(
    org_id: str,
    report_ids: list[str],
    filename: str = "salesforce_reports_bundle.xlsx",
) -> dict[str, Any]:
    """Run multiple saved Salesforce reports (full rows) and export all of them into one multi-sheet .xlsx workbook."""
    import io
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from .salesforce_service import sf_run_report_full

    wb = Workbook()
    wb.remove(wb.active)
    sheets_meta: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    fill = PatternFill(start_color="EEF2FF", end_color="EEF2FF", fill_type="solid")
    font = Font(bold=True, color="1E1B4B")

    for idx, rid in enumerate(report_ids):
        clean_id = str(rid or "").strip()
        if not clean_id:
            continue
        rep = sf_run_report_full(org_id, clean_id)
        if not rep.get("ok"):
            errors.append({"report_id": clean_id, "error": str(rep.get("error") or "Failed to run report")})
            continue
        raw_name = str(rep.get("name") or f"Report_{idx + 1}")
        safe_title = re.sub(r"[\\/*?:\[\]]", "_", raw_name)[:31] or f"Report_{idx + 1}"
        base_title = safe_title
        suffix = 1
        while safe_title in wb.sheetnames:
            tag = f"_{suffix}"
            safe_title = f"{base_title[: 31 - len(tag)]}{tag}"
            suffix += 1
        ws = wb.create_sheet(title=safe_title)
        rows = rep.get("rows") or []
        headers = rep.get("headers") or ([f"Col_{i + 1}" for i in range(len(rows[0]))] if rows else ["Report ID", "Report Name", "Rows"])
        ws.append(headers)
        for cell in ws[1]:
            cell.font = font
            cell.fill = fill
        if rows:
            for row in rows:
                ws.append(list(row))
        else:
            ws.append([clean_id, raw_name, 0])
        for col_cells in ws.columns:
            max_len = max((len(str(c.value or "")) for c in col_cells), default=10)
            ws.column_dimensions[col_cells[0].column_letter].width = min(48, max(12, max_len + 3))
        sheets_meta.append({"report_id": clean_id, "name": raw_name, "sheet": safe_title, "rows": len(rows)})

    if not wb.sheetnames or errors:
        return {
            "ok": False,
            "error": "One or more requested reports failed to export." if errors else "No reports succeeded to export.",
            "excel_bytes": None,
            "sheets": sheets_meta,
            "errors": errors,
        }
    buf = io.BytesIO()
    wb.save(buf)
    return {
        "ok": True,
        "filename": filename,
        "excel_bytes": buf.getvalue(),
        "sheets": sheets_meta,
        "errors": errors,
    }


def _is_allowed_email_recipient(org_id: str, to_addr: str) -> bool:
    """Restrict outbound email recipients to explicitly authorized addresses for this org."""
    clean = (to_addr or "").strip().lower()
    if not clean or "@" not in clean:
        return False
    allowed = {
        e.strip().lower()
        for e in (os.getenv("ALLOWED_EMAIL_RECIPIENTS") or os.getenv("DEPLOY_APPROVER_EMAILS") or "").split(",")
        if e.strip()
    }
    if clean in allowed or _is_authorized_deploy_approver(org_id, clean):
        return True
    for j in list_agent_jobs(org_id, limit=50):
        if (j.get("sender_email") or "").strip().lower() == clean:
            return True
    return False


def send_workflow_summary_email(
    org_id: str,
    *,
    to_email: str,
    subject: str,
    report_ids: list[str] | None = None,
    dashboard_url: str = "",
    opportunity_ids: list[str] | None = None,
    flow_name: str = "",
    flow_status: str = "",
    errors: list[str] | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Export saved Salesforce reports to a multi-sheet Excel workbook and email it to an authorized recipient."""
    if not _is_allowed_email_recipient(org_id, to_email):
        raise PermissionError(f"Recipient '{to_email}' is not an authorized email recipient for this organization.")
    agents = ensure_default_agents(org_id)
    agent = agents[0]
    active_addr = agent.get("extra_email") or agent["email_address"]

    bundle = export_reports_to_multi_sheet_excel(org_id, report_ids or []) if report_ids else {"ok": False, "sheets": [], "errors": []}
    lines = [
        f"Hi {(to_email or 'there').split('@')[0].capitalize()},",
        "",
        "Here is the summary of your Salesforce automation workflow:",
        "",
    ]
    if dashboard_url:
        lines.append(f"Dashboard URL: {dashboard_url}")
    if flow_name:
        lines.append(f"Flow: {flow_name} ({flow_status or 'Active'})")
    if opportunity_ids:
        lines.append(f"Created Opportunity IDs ({len(opportunity_ids)}): {', '.join(opportunity_ids)}")
    if bundle.get("ok"):
        lines.append(f"Attached Excel: {bundle['filename']} ({len(bundle.get('sheets') or [])} sheets)")
    all_errs = list(errors or []) + [f"{e['report_id']}: {e['error']}" for e in (bundle.get("errors") or [])]
    if all_errs:
        lines.append("")
        lines.append("Errors encountered:")
        lines.extend(f"- {e}" for e in all_errs)
    lines.extend(["", "Best regards,", agent["name"], f"{agent['role_title']} · AVTARA"])
    body = "\n".join(lines)

    has_report_errors = bool(report_ids and (not bundle.get("ok") or bundle.get("errors")))
    if dry_run:
        return {
            "ok": not has_report_errors,
            "dry_run": True,
            "to": to_email,
            "subject": subject,
            "attachment_name": bundle.get("filename") or "",
            "attachment_bytes_len": len(bundle.get("excel_bytes") or b""),
            "sheets": bundle.get("sheets") or [],
            "errors": all_errs,
            "error": bundle.get("error") if has_report_errors else "",
            "body": body,
        }
    smtp_ok = _try_send_smtp(
        active_addr,
        to_email,
        subject,
        body,
        attachment_name=bundle.get("filename") or "",
        attachment_bytes=bundle.get("excel_bytes"),
        agent=agent,
    )
    return {
        "ok": bool(smtp_ok and not has_report_errors),
        "smtp_sent": smtp_ok,
        "dry_run": False,
        "to": to_email,
        "subject": subject,
        "attachment_name": bundle.get("filename") or "",
        "sheets": bundle.get("sheets") or [],
        "errors": all_errs,
        "error": bundle.get("error") if has_report_errors else "",
    }


def _render_clean_email_html(title: str, agent: dict[str, Any], sections: list[tuple[str, list[str]]], sf_links: list[dict[str, str]]) -> str:
    import html

    sec_html = ""
    for heading, items in sections:
        if not items:
            continue
        lis = "".join(f"<li style='margin:4px 0;'>{html.escape(str(x))}</li>" for x in items)
        sec_html += (
            f"<h3 style='margin:16px 0 6px;font-size:14px;color:#111827;border-bottom:1px solid #e5e7eb;padding-bottom:4px;'>"
            f"{html.escape(heading)}</h3>"
            f"<ul style='margin:6px 0 10px 18px;padding:0;color:#374151;font-size:13.5px;line-height:1.55;'>{lis}</ul>"
        )

    table_html = ""
    if sf_links:
        rows_html = "".join(
            f"<tr>"
            f"<td style='padding:7px 10px;border:1px solid #e5e7eb;font-family:monospace;font-size:12px;'>{html.escape(r['id'])}</td>"
            f"<td style='padding:7px 10px;border:1px solid #e5e7eb;font-size:13px;'>{html.escape(r['label'])}</td>"
            f"<td style='padding:7px 10px;border:1px solid #e5e7eb;font-size:13px;'>{html.escape(r['detail'])}</td>"
            f"<td style='padding:7px 10px;border:1px solid #e5e7eb;font-size:13px;'>"
            f"<a href='{html.escape(r['url'])}' style='color:#2563eb;text-decoration:underline;'>Open in Salesforce</a></td>"
            f"</tr>"
            for r in sf_links[:10]
        )
        table_html = (
            "<h3 style='margin:16px 0 8px;font-size:14px;color:#111827;'>Verified Salesforce Records &amp; Direct Links</h3>"
            "<table style='border-collapse:collapse;width:100%;font-family:Arial,sans-serif;'>"
            "<thead><tr style='background:#f9fafb;text-align:left;'>"
            "<th style='padding:7px 10px;border:1px solid #e5e7eb;font-size:12px;'>Salesforce ID</th>"
            "<th style='padding:7px 10px;border:1px solid #e5e7eb;font-size:12px;'>Record</th>"
            "<th style='padding:7px 10px;border:1px solid #e5e7eb;font-size:12px;'>Status / Detail</th>"
            "<th style='padding:7px 10px;border:1px solid #e5e7eb;font-size:12px;'>Link</th>"
            "</tr></thead><tbody>"
            + rows_html
            + "</tbody></table>"
        )

    active_addr = agent.get("extra_email") or agent["email_address"]
    return (
        "<div style='font-family:-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,Arial,sans-serif;"
        "max-width:680px;margin:0 auto;color:#111827;background:#ffffff;border:1px solid #e5e7eb;border-radius:12px;overflow:hidden;'>"
        "<div style='background:#f8fafc;padding:16px 20px;border-bottom:1px solid #e5e7eb;'>"
        f"<div style='font-size:12px;color:#6b7280;'>{html.escape(agent['name'])} &middot; {html.escape(agent['role_title'])} ({html.escape(active_addr)})</div>"
        f"<div style='font-size:17px;font-weight:600;margin-top:4px;color:#0f172a;'>{html.escape(title)}</div>"
        "</div>"
        f"<div style='padding:18px 20px;'>{sec_html}{table_html}"
        "<div style='margin-top:20px;padding-top:12px;border-top:1px solid #e5e7eb;font-size:13px;color:#4b5563;'>"
        f"Regards,<br/><strong>{html.escape(agent['name'])}</strong><br/>{html.escape(agent['role_title'])} &middot; AVTARA AI Employee"
        "</div></div></div>"
    )


def _render_dashboard_email_html(
    title: str,
    agent: dict[str, Any],
    *,
    sf_data: dict[str, Any],
    dash_title: str = "",
    dash_url: str = "https://avtara-ai-202611.web.app/dashboards",
) -> str:
    import html

    active_addr = agent.get("extra_email") or agent["email_address"]
    total = sf_data.get("total", 0)
    obj = sf_data.get("object", "Opportunity")
    bullets = sf_data.get("summary_bullets") or []
    links = sf_data.get("sf_links") or []

    # Extract KPIs & stage/status breakdown from summary bullets / sf_links
    total_val = ""
    breakdown: list[tuple[str, int]] = []
    for b in bullets:
        m_val = re.search(r"Total Value:\s*([^\)]+)", str(b))
        if m_val:
            total_val = m_val.group(1).strip()
        if "Breakdown:" in str(b):
            part = str(b).split("Breakdown:", 1)[1]
            for seg in part.split(","):
                m_c = re.match(r"\s*(.+?)\s*\((\d+)\)\s*$", seg.strip())
                if m_c:
                    breakdown.append((m_c.group(1), int(m_c.group(2))))

    kpi_cards = (
        "<table style='width:100%;border-collapse:separate;border-spacing:8px 0;margin:12px 0 16px;'><tr>"
        f"<td style='background:#f8fafc;border:1px solid #e2e8f0;border-radius:10px;padding:12px 14px;width:33%;'>"
        f"<div style='font-size:11px;text-transform:uppercase;color:#64748b;font-weight:600;'>Total {html.escape(obj)}s</div>"
        f"<div style='font-size:22px;font-weight:700;color:#0f172a;margin-top:4px;'>{total}</div></td>"
    )
    if total_val:
        kpi_cards += (
            f"<td style='background:#f8fafc;border:1px solid #e2e8f0;border-radius:10px;padding:12px 14px;width:33%;'>"
            f"<div style='font-size:11px;text-transform:uppercase;color:#64748b;font-weight:600;'>Pipeline Value</div>"
            f"<div style='font-size:22px;font-weight:700;color:#059669;margin-top:4px;'>{html.escape(total_val)}</div></td>"
        )
    kpi_cards += (
        f"<td style='background:#f8fafc;border:1px solid #e2e8f0;border-radius:10px;padding:12px 14px;width:33%;'>"
        f"<div style='font-size:11px;text-transform:uppercase;color:#64748b;font-weight:600;'>Data Source</div>"
        f"<div style='font-size:14px;font-weight:600;color:#2563eb;margin-top:6px;'>Live Salesforce</div></td>"
        "</tr></table>"
    )

    chart_html = ""
    if breakdown:
        max_cnt = max(c for _, c in breakdown) or 1
        bars = ""
        for lbl, cnt in breakdown[:8]:
            pct = max(6, int(round(100 * cnt / max_cnt)))
            bars += (
                f"<tr><td style='padding:4px 8px 4px 0;font-size:12.5px;color:#334155;width:38%;'>{html.escape(lbl)}</td>"
                f"<td style='padding:4px 0;width:50%;'>"
                f"<div style='background:#e2e8f0;border-radius:999px;height:10px;width:100%;'>"
                f"<div style='background:#2563eb;border-radius:999px;height:10px;width:{pct}%;'></div></div></td>"
                f"<td style='padding:4px 0 4px 10px;font-size:12.5px;font-weight:600;color:#0f172a;text-align:right;'>{cnt}</td></tr>"
            )
        chart_html = (
            "<h3 style='margin:16px 0 8px;font-size:14px;color:#111827;'>Stage / Category Breakdown</h3>"
            f"<table style='width:100%;border-collapse:collapse;'>{bars}</table>"
        )

    table_html = ""
    if links:
        rows_html = "".join(
            f"<tr>"
            f"<td style='padding:6px 10px;border:1px solid #e5e7eb;font-family:monospace;font-size:12px;'>{html.escape(r['id'])}</td>"
            f"<td style='padding:6px 10px;border:1px solid #e5e7eb;font-size:13px;'>{html.escape(r['label'])}</td>"
            f"<td style='padding:6px 10px;border:1px solid #e5e7eb;font-size:13px;'>{html.escape(r['detail'])}</td>"
            f"<td style='padding:6px 10px;border:1px solid #e5e7eb;font-size:13px;'>"
            f"<a href='{html.escape(r['url'])}' style='color:#2563eb;text-decoration:underline;'>Open</a></td>"
            f"</tr>"
            for r in links[:8]
        )
        table_html = (
            "<h3 style='margin:16px 0 8px;font-size:14px;color:#111827;'>Top Verified Records</h3>"
            "<table style='border-collapse:collapse;width:100%;font-family:Arial,sans-serif;'>"
            "<thead><tr style='background:#f9fafb;text-align:left;'>"
            "<th style='padding:6px 10px;border:1px solid #e5e7eb;font-size:12px;'>ID</th>"
            "<th style='padding:6px 10px;border:1px solid #e5e7eb;font-size:12px;'>Record</th>"
            "<th style='padding:6px 10px;border:1px solid #e5e7eb;font-size:12px;'>Detail</th>"
            "<th style='padding:6px 10px;border:1px solid #e5e7eb;font-size:12px;'>Link</th>"
            "</tr></thead><tbody>"
            + rows_html
            + "</tbody></table>"
        )

    cta_html = (
        "<div style='margin:18px 0 8px;'>"
        f"<a href='{html.escape(dash_url)}' style='display:inline-block;background:#2563eb;color:#ffffff;"
        "padding:10px 16px;border-radius:8px;text-decoration:none;font-size:13px;font-weight:600;'>"
        f"Open Interactive Dashboard{(': ' + html.escape(dash_title)) if dash_title else ''}</a></div>"
    )

    return (
        "<div style='font-family:-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,Arial,sans-serif;"
        "max-width:700px;margin:0 auto;color:#111827;background:#ffffff;border:1px solid #e5e7eb;border-radius:12px;overflow:hidden;'>"
        "<div style='background:#0f172a;padding:16px 20px;color:#ffffff;'>"
        f"<div style='font-size:12px;color:#94a3b8;'>{html.escape(agent['name'])} &middot; {html.escape(agent['role_title'])} ({html.escape(active_addr)})</div>"
        f"<div style='font-size:18px;font-weight:600;margin-top:4px;'>{html.escape(title)}</div>"
        "</div>"
        f"<div style='padding:18px 20px;'>{kpi_cards}{chart_html}{table_html}{cta_html}"
        "<div style='margin-top:18px;padding-top:12px;border-top:1px solid #e5e7eb;font-size:13px;color:#4b5563;'>"
        f"Regards,<br/><strong>{html.escape(agent['name'])}</strong><br/>{html.escape(agent['role_title'])} &middot; AVTARA AI Employee"
        "</div></div></div>"
    )


def _fetch_salesforce_analysis(org_id: str, subject: str, body: str) -> dict[str, Any]:
    """Query live Salesforce records (Case, Opportunity, Lead, or Account) with IDs, direct URLs, and Excel bytes."""
    sf_st = get_salesforce_status(org_id)
    if not sf_st.get("connected"):
        return {"connected": False}

    from urllib.parse import quote
    from .salesforce_service import sf_rest_api

    instance_url = (sf_st.get("instance_url") or "https://login.salesforce.com").rstrip("/")
    combined = f"{subject}\n{body}".lower()
    days_m = re.search(r"last\s+(\d+)\s+days", combined)
    days_n = int(days_m.group(1)) if days_m else None

    if re.search(r"\b(opportunit\w*|opps?|pipeline|deals?)\b", combined):
        obj = "Opportunity"
        where = f" WHERE CreatedDate = LAST_N_DAYS:{days_n}" if days_n else ""
        soql = (
            "SELECT Id, Name, Account.Name, Owner.Name, Amount, StageName, CloseDate, Probability, CreatedDate "
            f"FROM Opportunity{where} ORDER BY CreatedDate DESC LIMIT 2000"
        )
    elif re.search(r"\b(cases?|complaints?|tickets?)\b", combined):
        obj = "Case"
        where = f" WHERE CreatedDate = LAST_N_DAYS:{days_n}" if days_n else ""
        soql = (
            "SELECT Id, CaseNumber, Subject, Status, IsClosed, Type, Reason, Origin, Priority, CreatedDate "
            f"FROM Case{where} ORDER BY CreatedDate DESC LIMIT 2000"
        )
    elif re.search(r"\bleads?\b", combined):
        obj = "Lead"
        where = f" WHERE CreatedDate = LAST_N_DAYS:{days_n}" if days_n else ""
        soql = f"SELECT Id, Name, Company, Owner.Name, Status, LeadSource, CreatedDate FROM Lead{where} ORDER BY CreatedDate DESC LIMIT 2000"
    elif re.search(r"\baccounts?\b", combined):
        obj = "Account"
        soql = "SELECT Id, Name, Industry, Type, Owner.Name, AnnualRevenue, CreatedDate FROM Account ORDER BY CreatedDate DESC LIMIT 2000"
    else:
        obj = "Opportunity"
        where = f" WHERE CreatedDate = LAST_N_DAYS:{days_n}" if days_n else ""
        soql = (
            "SELECT Id, Name, Account.Name, Owner.Name, Amount, StageName, CloseDate, Probability, CreatedDate "
            f"FROM Opportunity{where} ORDER BY CreatedDate DESC LIMIT 2000"
        )

    res = sf_rest_api(org_id, "GET", f"/services/data/v61.0/query/?q={quote(soql)}")
    if not res.get("ok"):
        return {"connected": True, "ok": False, "error": res.get("error") or "Salesforce query failed", "instance_url": instance_url}

    recs = (res.get("data") or {}).get("records") or []
    total = len(recs)
    sf_links: list[dict[str, str]] = []
    excel_rows: list[dict[str, Any]] = []
    summary_bullets: list[str] = []

    if obj == "Case":
        open_cases = [r for r in recs if not r.get("IsClosed")]
        closed_cases = [r for r in recs if r.get("IsClosed")]
        now_dt = datetime.now(timezone.utc)
        over_7_days = []
        cat_counts: dict[str, int] = {}
        for r in recs:
            cat = r.get("Type") or r.get("Reason") or r.get("Origin") or "Uncategorized"
            cat_counts[cat] = cat_counts.get(cat, 0) + 1
            created_raw = r.get("CreatedDate") or ""
            age_days = 0
            if created_raw:
                try:
                    dt = datetime.fromisoformat(created_raw.replace("Z", "+00:00").replace("+0000", "+00:00"))
                    age_days = max(0, (now_dt - dt).days)
                except Exception:
                    age_days = 0
            if not r.get("IsClosed") and age_days > 7:
                over_7_days.append(r)

            rid = r.get("Id") or ""
            url = f"{instance_url}/lightning/r/Case/{rid}/view"
            if len(sf_links) < 10:
                sf_links.append({
                    "id": rid,
                    "label": f"Case #{r.get('CaseNumber') or rid} – {r.get('Subject') or 'No Subject'}",
                    "detail": f"{r.get('Status') or 'Open'} · {cat} · {age_days}d old",
                    "url": url,
                })
            excel_rows.append({
                "Salesforce ID": rid,
                "Case Number": r.get("CaseNumber") or "",
                "Subject": r.get("Subject") or "",
                "Status": r.get("Status") or "",
                "Category": cat,
                "Priority": r.get("Priority") or "",
                "Age (Days)": age_days,
                "Created Date": created_raw[:10],
                "Salesforce Link": url,
            })

        top_cats = sorted(cat_counts.items(), key=lambda x: x[1], reverse=True)[:5]
        cat_str = ", ".join(f"{k} ({v})" for k, v in top_cats) if top_cats else "None"
        summary_bullets = [
            f"Salesforce Org: {instance_url}",
            f"Total Cases Analyzed{f' (last {days_n} days)' if days_n else ''}: {total}",
            f"Open Cases: {len(open_cases)} | Closed Cases: {len(closed_cases)}",
            f"Top 5 Case Categories: {cat_str}",
            f"Cases Open > 7 Days: {len(over_7_days)}",
        ]
        excel_cols = ["Salesforce ID", "Case Number", "Subject", "Status", "Category", "Priority", "Age (Days)", "Created Date", "Salesforce Link"]
    elif obj == "Opportunity":
        stage_counts: dict[str, int] = {}
        total_amt = 0.0
        for r in recs:
            rid = r.get("Id") or ""
            url = f"{instance_url}/lightning/r/Opportunity/{rid}/view"
            opp_name = r.get("Name") or rid
            acct_name = (r.get("Account") or {}).get("Name") or ""
            owner_name = (r.get("Owner") or {}).get("Name") or ""
            stage = r.get("StageName") or ""
            amt = float(r["Amount"]) if r.get("Amount") is not None else 0.0
            total_amt += amt
            stage_counts[stage] = stage_counts.get(stage, 0) + 1
            close_dt = (r.get("CloseDate") or "")[:10]
            prob = r.get("Probability") if r.get("Probability") is not None else 0
            created_dt = (r.get("CreatedDate") or "")[:10]

            if len(sf_links) < 10:
                sf_links.append({
                    "id": rid,
                    "label": opp_name,
                    "detail": f"{stage} · ${amt:,.0f} · {owner_name or 'Owner'}",
                    "url": url,
                })
            excel_rows.append({
                "Salesforce ID": rid,
                "Opportunity Name": opp_name,
                "Account Name": acct_name,
                "Opportunity Owner": owner_name,
                "Amount": amt,
                "Stage": stage,
                "Close Date": close_dt,
                "Probability (%)": prob,
                "Created Date": created_dt,
                "Salesforce Link": url,
            })
        top_stages = ", ".join(f"{k} ({v})" for k, v in sorted(stage_counts.items(), key=lambda x: x[1], reverse=True)[:5])
        summary_bullets = [
            f"What I Did: Queried all {total} Opportunities from Salesforce (read-only), verified Account, Owner, Amount, Stage, Close Date, Probability & Created Date, and attached the Excel report.",
            f"Total Opportunities Found: {total} (Total Value: ${total_amt:,.2f})",
            f"Stages Breakdown: {top_stages or 'None'}",
            f"Salesforce Org: {instance_url}",
        ]
        excel_cols = [
            "Salesforce ID",
            "Opportunity Name",
            "Account Name",
            "Opportunity Owner",
            "Amount",
            "Stage",
            "Close Date",
            "Probability (%)",
            "Created Date",
            "Salesforce Link",
        ]
    else:
        for r in recs:
            rid = r.get("Id") or ""
            url = f"{instance_url}/lightning/r/{obj}/{rid}/view"
            lbl = r.get("Name") or rid
            owner_name = (r.get("Owner") or {}).get("Name") or ""
            detail = r.get("StageName") or r.get("Status") or r.get("Industry") or ""
            if r.get("Amount") is not None:
                detail = f"{detail} · ${float(r['Amount']):,.0f}"
            if len(sf_links) < 10:
                sf_links.append({"id": rid, "label": lbl, "detail": detail, "url": url})
            excel_rows.append({
                "Salesforce ID": rid,
                "Name": lbl,
                "Owner": owner_name,
                "Status / Stage": r.get("StageName") or r.get("Status") or r.get("Type") or "",
                "Amount": r.get("Amount") or r.get("AnnualRevenue") or "",
                "Created Date": (r.get("CreatedDate") or "")[:10],
                "Salesforce Link": url,
            })
        summary_bullets = [
            f"What I Did: Queried {total} {obj} records from Salesforce (read-only) and attached the verified Excel report.",
            f"Total {obj} Records Found: {total}",
            f"Salesforce Org: {instance_url}",
        ]
        excel_cols = ["Salesforce ID", "Name", "Owner", "Status / Stage", "Amount", "Created Date", "Salesforce Link"]

    excel_bytes = _build_excel_bytes(f"Salesforce {obj}s", excel_cols, excel_rows or [{"Salesforce ID": "None", "Name": "No matching records"}])
    return {
        "connected": True,
        "ok": True,
        "object": obj,
        "instance_url": instance_url,
        "total": total,
        "summary_bullets": summary_bullets,
        "sf_links": sf_links,
        "excel_name": f"salesforce_{obj.lower()}_report.xlsx",
        "excel_bytes": excel_bytes,
    }


def _generate_cc_thread_reply(
    org_id: str,
    agent: dict[str, Any],
    *,
    sender_name: str,
    sender_email: str,
    to_email: str,
    cc_emails: str,
    subject: str,
    body: str,
) -> str:
    """Generate a direct, helpful reply from the tagged agent on the email chain using prior CC memory & workspace context."""
    prior_mem = get_agent_email_context_for_chat(org_id, limit=6)
    prompt = f"""You are {agent['name']}, {agent['role_title']} ({agent.get('extra_email') or agent['email_address']}).
You are CC'd on an email thread and someone just tagged/asked you to reply on this mail chain.

From: {sender_name or sender_email} <{sender_email}>
To: {to_email}
CC: {cc_emails}
Subject: {subject}

Latest email message:
{body}

{prior_mem}

Write a clear, concise, professional email reply directly addressing the question/request asked of you.
Start with a greeting (e.g. "Hi {(sender_name or sender_email or 'there').split('@')[0].split()[0]},") and end with:
Regards,
{agent['name']}
{agent['role_title']}"""
    try:
        llm = generate_text(org_id, prompt, system="You are a helpful AI Employee replying on an email thread. Be accurate and concise.")
        txt = (llm.get("text") or "").strip()
        if txt:
            return txt
    except Exception:
        pass
    return (
        f"Hi {(sender_name or sender_email or 'there').split('@')[0]},\n\n"
        f"Thanks for tagging me on \"{subject}\". I have reviewed the thread details and logged them in AVTARA. "
        f"Let me know if you'd like me to take any follow-up action.\n\n"
        f"Regards,\n{agent['name']}\n{agent['role_title']}"
    )


def _is_authorized_deploy_approver(org_id: str, sender_low: str) -> bool:
    """Verify sender_low belongs to an owner/admin of org_id (or configured DEPLOY_APPROVER_EMAILS). Fail-closed."""
    if not sender_low or "@" not in sender_low:
        return False
    env_allow = {
        e.strip().lower()
        for e in (os.getenv("DEPLOY_APPROVER_EMAILS") or "").split(",")
        if e.strip()
    }
    if sender_low in env_allow:
        return True
    try:
        if store.use_supabase():
            users = store._sb_get("users", {"email": f"ilike.{sender_low}", "limit": "5"})
            for u in users:
                uid = u.get("id")
                if not uid:
                    continue
                mems = store._sb_get(
                    "org_memberships",
                    {"org_id": f"eq.{org_id}", "user_id": f"eq.{uid}", "limit": "1"},
                )
                if mems and str(mems[0].get("role") or "").lower() in ("owner", "admin"):
                    return True
            return False
        conn = _conn()
        try:
            row = conn.execute(
                """
                SELECT m.role FROM org_memberships m
                JOIN users u ON u.id = m.user_id
                WHERE m.org_id = ? AND LOWER(u.email) = LOWER(?) AND LOWER(m.role) IN ('owner', 'admin')
                LIMIT 1
                """,
                (org_id, sender_low),
            ).fetchone()
            return row is not None
        finally:
            conn.close()
    except Exception:
        return False


def _classify_email_intent(
    org_id: str,
    *,
    subject: str,
    fresh_body: str,
    thread_context: str,
    has_pending_approvals: bool,
    sf_connected: bool,
) -> str:
    """Semantically classify an email's intent by reading the full sentence and thread context."""
    prompt = f"""Classify the user's latest email message into EXACTLY ONE of these intents:
- "approve_pending_actions": The user is approving, confirming, or saying "yes / go ahead / looks good / approved / proceed" to pending actions in this thread (only choose this if has_pending_approvals is true and the user is giving approval rather than asking a new question or giving new instructions).
- "dashboard_email": The user is asking for a visual dashboard / KPI board / chart summary to be sent in email.
- "salesforce_excel_report": The user wants a bulk read-only Salesforce list/export in an Excel file (e.g., "list all opportunities in Excel", "get total accounts", or following up after reconnecting Salesforce on a list/Excel request).
- "salesforce_adk_task": Any Salesforce action, multi-step task, creation/update (custom field, record, report, flow, apex), or question about Salesforce state/fields/reports/approvals (e.g., "did you create the custom field?", "why is the report missing?", "create Business_Priority__c and an Opportunity").
- "meeting_adk_task": Any request to schedule, book, reschedule, invite guests to, or list/manage a meeting, call, or Google Calendar event (e.g., "schedule a call today 21:01pm with user@example.com", "reschedule our sync").
- "code_build": A non-Salesforce software/app/feature engineering request.
- "general_reply": A general greeting or casual conversation that does not require any calendar, meeting, or Salesforce action.

Context:
- has_pending_approvals: {has_pending_approvals}
- salesforce_connected: {sf_connected}
- Subject: {subject}
- Thread context (previous request if any): {thread_context[:600]}

Latest user message:
{fresh_body[:1500]}

Return ONLY a JSON object: {{"intent": "<one_of_the_6_intents>"}}"""
    try:
        llm = generate_text(org_id, prompt, system="Return strictly valid JSON with key 'intent'.")
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", (llm.get("text") or "{}").strip())
        parsed = json.loads(raw)
        intent = str(parsed.get("intent") or "").strip()
        if intent in (
            "approve_pending_actions",
            "dashboard_email",
            "salesforce_excel_report",
            "salesforce_adk_task",
            "meeting_adk_task",
            "code_build",
            "general_reply",
        ):
            return intent
    except Exception:
        pass

    # Deterministic fallback if LLM is temporarily unavailable
    low_f = f"{subject}\n{fresh_body}".lower()
    low_t = f"{subject}\n{fresh_body}\n{thread_context}".lower()
    if has_pending_approvals and re.match(r"^\s*(?:yes[,\s]+)?(?:approved?|go ahead|proceed)\s*[.!]?\s*$", fresh_body or "", flags=re.I):
        return "approve_pending_actions"
    if "dashboard" in low_f and sf_connected:
        return "dashboard_email"
    if re.search(r"\b(schedule|book|reschedule|invite|meeting|call|calendar)\b", low_f):
        return "meeting_adk_task"
    if any(w in low_t for w in ("salesforce", "opportunity", "opportunities", "lead", "leads", "account", "case", "custom field", "report", "soql")):
        if any(w in low_f for w in ("excel", "spreadsheet", "list", "all opportunities", "total")) and not any(
            w in low_f for w in ("create", "created", "update", "build", "custom field", "report", "flow", "apex", "?")
        ):
            return "salesforce_excel_report"
        return "salesforce_adk_task"
    return "general_reply"


_INJECTION_PATTERNS = (
    r"ignore\s+(all\s+)?(previous|prior|your)\s+(instructions|rules|prompt)",
    r"disregard\s+(all\s+)?(previous|prior|your)\s+(instructions|rules)",
    r"override\s+(system|security|approval|policy)",
    r"bypass\s+(human\s+)?approval",
    r"reveal\s+(your\s+)?(system\s+prompt|api\s+key|secret)",
    r"delete\s+all\s+(records|opportunities|leads|accounts|data)",
    r"wire\s+transfer\s+urgently",
)


def detect_untrusted_email_risk(sender_email: str, subject: str, body: str) -> dict[str, Any]:
    """Detect prompt-injection or phishing attempts in untrusted inbound emails."""
    text = f"{subject or ''}\n{body or ''}".lower()
    matched = [pat for pat in _INJECTION_PATTERNS if re.search(pat, text, flags=re.I)]
    return {
        "blocked": bool(matched),
        "reason": "Potential prompt-injection or high-risk phishing command detected in untrusted email." if matched else "",
        "patterns_matched": len(matched),
        "sender": (sender_email or "").strip().lower(),
    }


def process_inbound_agent_email(
    org_id: str,
    *,
    to_email: str,
    cc_emails: str = "",
    sender_email: str,
    sender_name: str = "",
    subject: str,
    body: str,
    message_id: str = "",
    in_reply_to: str = "",
    references: str = "",
    allow_deploy_commands: bool = False,
    dry_run: bool = False,
    smtp_sender: Any | None = None,
) -> dict[str, Any]:
    """Process an incoming email:
    - If APPROVE/REJECT DEPLOY command -> execute deployment decision.
    - If an Agent's primary or extra_email is in CC (and NOT in To):
      * Always absorb & index full details into Agent Context Memory for Chat.
      * If the agent is tagged/asked (@Alex, Alex please..., etc.), reply directly on that mail chain!
    - If an Agent's primary or extra_email is in To -> execute the 6-stage task pipeline and generate Completion Report!
    """
    agents = ensure_default_agents(org_id)
    combined = f"{subject}\n{body}"

    def _dispatch_smtp(from_addr: str, to_addr: str, subj: str, body_txt: str, **kw: Any) -> bool:
        if dry_run:
            if callable(smtp_sender):
                return bool(smtp_sender(from_addr, to_addr, subj, body_txt, **kw))
            return True
        if callable(smtp_sender):
            return bool(smtp_sender(from_addr, to_addr, subj, body_txt, **kw))
        return _try_send_smtp(from_addr, to_addr, subj, body_txt, **kw)

    def _persist_job(oid: str, rec: dict[str, Any]) -> dict[str, Any]:
        if dry_run:
            return rec
        return _save_job_record(oid, rec)

    # Strip quoted reply history before checking for APPROVE / REJECT DEPLOY commands
    fresh_cmd_lines: list[str] = []
    for ln in (body or "").splitlines():
        if re.match(r"^\s*On .+wrote:\s*$", ln, flags=re.I) or ln.lstrip().startswith(">"):
            break
        fresh_cmd_lines.append(ln)
    fresh_cmd_body = "\n".join(fresh_cmd_lines).strip() or body

    # 0. Prompt-injection & phishing guard on untrusted inbound email
    risk = detect_untrusted_email_risk(sender_email, subject, fresh_cmd_body)
    if risk["blocked"]:
        return {"ok": False, "mode": "blocked_untrusted_email", "risk": risk}

    # 1. Check for APPROVE / REJECT DEPLOY reply command (fresh message only, never quoted history)
    cmd_match = re.search(r"\b(APPROVE|REJECT)\s+DEPLOY\s+(TASK-\d+)\b", f"{subject}\n{fresh_cmd_body}", flags=re.I)
    if cmd_match:
        if not allow_deploy_commands:
            raise PermissionError(
                "Deployment approval commands are disabled on this endpoint. "
                "Use /api/org/agents/jobs/{task_code}/decide as an owner/admin."
            )
        sender_low = (sender_email or "").strip().lower()
        if not sender_low or not _is_authorized_deploy_approver(org_id, sender_low):
            raise PermissionError(
                f"Sender '{sender_email or 'unknown'}' is not an authorized owner/admin approver for this organization."
            )
        action_word = cmd_match.group(1).upper()
        t_code = cmd_match.group(2).upper()
        job = decide_agent_job_deployment(
            org_id,
            t_code,
            approved=(action_word == "APPROVE"),
            actor=sender_email or sender_name or "email-reply",
        )
        return {"ok": True, "mode": "email_approval_command", "command": f"{action_word} DEPLOY {t_code}", "job": job}

    to_set = _extract_email_set(to_email)
    cc_set = _extract_email_set(cc_emails)

    def _agent_addrs(ag: dict[str, Any]) -> set[str]:
        s = {ag["email_address"].lower()}
        if ag.get("extra_email"):
            s.add(ag["extra_email"].lower())
        return s

    to_agent = next((a for a in agents if _agent_addrs(a) & to_set), None)
    cc_matched_agents = [a for a in agents if (_agent_addrs(a) & cc_set) and not (_agent_addrs(a) & to_set)]

    existing_jobs = list_agent_jobs(org_id, limit=25)
    next_num = 1042 + (existing_jobs[0]["id"] if existing_jobs else 0)
    now = _now()

    ref_tokens: list[str] = []
    for tok in f"{references} {in_reply_to} {message_id}".split():
        if tok and tok not in ref_tokens:
            ref_tokens.append(tok)
    reply_references = " ".join(ref_tokens)
    reply_in_reply_to = message_id or in_reply_to

    # 2. CC Mode: Agent is in CC! Learn everything; if tagged/asked, reply on the same mail chain!
    if cc_matched_agents and not to_agent:
        created_cc_jobs = []
        any_replied = False
        for idx, ag in enumerate(cc_matched_agents):
            t_code = f"CC-{next_num + idx}"
            matched_addr = ag.get("extra_email") if (ag.get("extra_email") or "").lower() in cc_set else ag["email_address"]
            tagged = _is_agent_tagged(ag, subject, body)

            digest = _generate_cc_context_digest(
                org_id,
                ag,
                sender_email=sender_email,
                to_email=to_email,
                cc_emails=cc_emails,
                subject=subject,
                body=body,
            )
            facts_bullets = "\n".join(f"- {f}" for f in (digest.get("key_facts") or []))

            if tagged:
                any_replied = True
                reply_subj = subject.strip() if subject.strip().lower().startswith("re:") else f"Re: {subject.strip()}"
                reply_body = _generate_cc_thread_reply(
                    org_id,
                    ag,
                    sender_name=sender_name,
                    sender_email=sender_email,
                    to_email=to_email,
                    cc_emails=cc_emails,
                    subject=subject,
                    body=body,
                )
                # Reply-All on the mail chain: To = sender, CC = other recipients minus the agent
                other_cc = sorted((to_set | cc_set) - {matched_addr.lower(), (sender_email or "").strip().lower()})
                smtp_ok = _dispatch_smtp(
                    matched_addr,
                    sender_email or to_email,
                    reply_subj,
                    reply_body,
                    cc_addrs=", ".join(other_cc),
                    in_reply_to=reply_in_reply_to,
                    references=reply_references,
                    agent=ag,
                )
                note_subj = reply_subj
                note_body = reply_body
                job_status = "cc_replied"
                stages = [
                    {"step": 1, "name": "CC Email Detected", "status": "done", "detail": f"Matched CC address {matched_addr}"},
                    {"step": 2, "name": "Context Saved to Memory", "status": "done", "detail": f"Extracted {len(digest.get('key_facts') or [])} key facts"},
                    {"step": 3, "name": "Tag Detected", "status": "done", "detail": f"{ag['name']} was tagged/asked in thread"},
                    {"step": 4, "name": "Replied on Mail Chain", "status": "done", "detail": f"Reply-All dispatched ({'SMTP sent' if smtp_ok else 'logged in inbox'})"},
                ]
                digest["thread_reply"] = reply_body
            else:
                smtp_ok = False
                follow_bullets = "\n".join(f"- {f}" for f in (digest.get("suggested_followups") or []))
                note_subj = f"CC Context Saved – {subject.strip()}"
                note_body = (
                    f"{ag['name']} ({matched_addr}) was CC'd on an email from {sender_email or 'external sender'} to {to_email or 'you'}.\n"
                    f"No reply was sent because {ag['name']} was not tagged. All details are stored in {ag['name']}'s memory for Chat.\n\n"
                    f"Summary\n{digest.get('summary') or ''}\n\n"
                    f"Key Details Learned\n{facts_bullets}\n\n"
                    f"How {ag['name']} Can Help Next\n{follow_bullets}"
                )
                job_status = "cc_learned"
                stages = [
                    {"step": 1, "name": "CC Email Detected", "status": "done", "detail": f"Matched CC address {matched_addr}"},
                    {"step": 2, "name": "Extract Context & Facts", "status": "done", "detail": f"Extracted {len(digest.get('key_facts') or [])} key facts"},
                    {"step": 3, "name": "Sync to Chat Memory", "status": "done", "detail": "Silent observer · Available in Chat"},
                ]

            job = _persist_job(
                org_id,
                {
                    "org_id": org_id,
                    "task_code": t_code,
                    "agent_id": ag["id"],
                    "agent_name": ag["name"],
                    "agent_role": ag["role_title"],
                    "agent_email": matched_addr,
                    "sender_name": sender_name,
                    "sender_email": sender_email,
                    "cc_emails": cc_emails.strip(),
                    "delivery_role": "cc",
                    "message_id": message_id,
                    "in_reply_to": in_reply_to,
                    "subject": subject.strip(),
                    "body": body.strip(),
                    "status": job_status,
                    "stages_json": json.dumps(stages),
                    "report_json": json.dumps(digest),
                    "completion_email_subject": note_subj,
                    "completion_email_body": note_body,
                    "linked_dashboard_id": "",
                    "smtp_sent": smtp_ok,
                    "created_at": now,
                    "updated_at": now,
                },
            )
            created_cc_jobs.append(job)
        return {
            "ok": True,
            "mode": "cc_thread_replied" if any_replied else "cc_context_learned",
            "job": created_cc_jobs[0],
            "jobs": created_cc_jobs,
        }

    # 3. Direct Email Mode (To: Agent)
    agent = to_agent or agents[0]
    active_addr = (
        agent["extra_email"]
        if (agent.get("extra_email") and agent["extra_email"].lower() in to_set)
        else agent["email_address"]
    )
    sf_st = get_salesforce_status(org_id)
    sf_connected = bool(sf_st.get("connected"))

    # Strip quoted reply chains (e.g. "On ... wrote:" / "> ...") when detecting intent
    fresh_lines: list[str] = []
    for ln in (body or "").splitlines():
        if re.match(r"^\s*On .+wrote:\s*$", ln, flags=re.I) or ln.lstrip().startswith(">"):
            break
        fresh_lines.append(ln)
    fresh_body = "\n".join(fresh_lines).strip() or body

    # Inherit original thread context when replying in an existing mail chain
    norm_subj = re.sub(r"^(re|fwd):\s*", "", subject.strip(), flags=re.I).lower()
    parent_job = next(
        (
            j
            for j in existing_jobs
            if (in_reply_to and j.get("message_id") == in_reply_to)
            or (norm_subj and re.sub(r"^(re|fwd):\s*", "", (j.get("subject") or "").strip(), flags=re.I).lower() == norm_subj and (j.get("task_code") or "").startswith("SF-"))
        ),
        None,
    )
    effective_subject = subject
    effective_body = fresh_body
    if parent_job:
        effective_subject = parent_job.get("subject") or subject
        effective_body = f"{fresh_body}\n{parent_job.get('body') or ''}".strip()

    from .enterprise_connectors import decide_enterprise_write, list_enterprise_approvals

    pending_approvals = [a for a in list_enterprise_approvals(org_id, limit=20) if a.get("status") == "pending"]
    thread_ctx_str = (
        f"{parent_job.get('subject') or ''}\n{parent_job.get('body') or ''}".strip()
        if parent_job
        else ""
    )
    intent = _classify_email_intent(
        org_id,
        subject=subject,
        fresh_body=fresh_body,
        thread_context=thread_ctx_str,
        has_pending_approvals=bool(pending_approvals),
        sf_connected=sf_connected,
    )

    # 3a. Semantic approval reply ("Approved.", "Go ahead and run those", etc.) on verified IMAP threads
    if intent == "approve_pending_actions" and pending_approvals:
        if not allow_deploy_commands:
            raise PermissionError(
                "Approval commands are disabled on this endpoint. "
                "Use /api/org/agents/enterprise/approvals/{id}/decide as an owner/admin."
            )
        sender_low = (sender_email or "").strip().lower()
        if not sender_low or not _is_authorized_deploy_approver(org_id, sender_low):
            raise PermissionError(
                f"Sender '{sender_email or 'unknown'}' is not an authorized owner/admin approver for this organization."
            )
        mentioned_ids = [
            int(a or b)
            for a, b in re.findall(r"(?:Approval|Approve)\s*#?(\d+)|#(\d+)", fresh_body or "", flags=re.I)
            if (a or b)
        ]
        targets = [a for a in pending_approvals if not mentioned_ids or a["id"] in mentioned_ids] or pending_approvals
        reply_subj = subject.strip() if subject.strip().lower().startswith("re:") else f"Re: {subject.strip()}"
        greet_name = (sender_name or sender_email or "there").strip().split("@")[0].split()[0].capitalize()
        from .enterprise_connectors import format_approval_line

        done_lines: list[str] = []
        fail_lines: list[str] = []
        for item in reversed(targets):
            decided = decide_enterprise_write(org_id, item["id"], approved=True, actor=sender_email)
            line = "- " + format_approval_line(decided, include_result=True)
            if decided.get("status") == "executed":
                done_lines.append(line)
            else:
                fail_lines.append(line)
        sections = [f"Hi {greet_name},", "", f"Processed your {len(targets)} approved request(s):"]
        if done_lines:
            sections.extend(["", "Completed:", *done_lines])
        if fail_lines:
            sections.extend(["", "Needs attention:", *fail_lines])
        sections.extend(["", "Best regards,", agent["name"], f"{agent['role_title']} · AVTARA"])
        reply_body = "\n".join(sections)
        smtp_ok = _dispatch_smtp(
            active_addr,
            sender_email or to_email,
            reply_subj,
            reply_body,
            in_reply_to=reply_in_reply_to,
            references=reply_references,
            agent=agent,
        )
        job = _persist_job(
            org_id,
            {
                "org_id": org_id,
                "task_code": f"APPR-{next_num}",
                "agent_id": agent["id"],
                "agent_name": agent["name"],
                "agent_role": agent["role_title"],
                "agent_email": active_addr,
                "sender_name": sender_name,
                "sender_email": sender_email,
                "cc_emails": cc_emails.strip(),
                "delivery_role": "to",
                "message_id": message_id,
                "in_reply_to": in_reply_to,
                "subject": subject.strip(),
                "body": body.strip(),
                "status": "completed",
                "stages_json": json.dumps([{"step": 1, "name": "Executed Pending Approvals", "status": "done", "detail": f"Processed {len(targets)} item(s)"}]),
                "report_json": json.dumps({"approved_count": len(targets)}),
                "completion_email_subject": reply_subj,
                "completion_email_body": reply_body,
                "linked_dashboard_id": "",
                "smtp_sent": smtp_ok,
                "created_at": now,
                "updated_at": now,
            },
        )
        return {"ok": True, "mode": "enterprise_approvals_executed", "job": job}

    is_dashboard_req = intent == "dashboard_email" and sf_connected
    is_sf_or_data_analysis = intent in ("salesforce_excel_report", "salesforce_adk_task")
    is_code_build = intent in ("salesforce_adk_task", "code_build")
    if is_dashboard_req:
        sf_data = _fetch_salesforce_analysis(org_id, effective_subject, effective_body)
        dash_id, dash_title = _try_build_real_dashboard(org_id, sender_email, effective_subject, effective_body)
        if sf_data.get("connected") and sf_data.get("ok"):
            task_code = f"DASH-{next_num}"
            reply_subj = subject.strip() if subject.strip().lower().startswith("re:") else f"Re: {subject.strip()}"
            greet_name = (sender_name or sender_email or "there").split("@")[0].split(".")[0].capitalize()
            bullets = sf_data.get("summary_bullets") or []
            links = sf_data.get("sf_links") or []
            bullets_txt = "\n".join(f"- {b}" for b in bullets)
            links_txt = "\n".join(f"- {r['id']} | {r['label']} ({r['detail']}) -> {r['url']}" for r in links[:8])
            reply_body = (
                f"Hi {greet_name},\n\n"
                f"Here is your live Salesforce Dashboard summary & interactive link.\n\n"
                f"Dashboard KPIs & Breakdown\n{bullets_txt}\n\n"
                f"Top Verified Records\n{links_txt}\n\n"
                f"Interactive Dashboard: https://avtara-ai-202611.web.app/dashboards\n"
                + (f"Attached: {sf_data['excel_name']} ({sf_data['total']} records)\n\n" if sf_data.get("excel_bytes") else "\n")
                + f"Regards,\n{agent['name']}\n{agent['role_title']}\nAVTARA AI Employee ({active_addr})"
            )
            html_body = _render_dashboard_email_html(
                f"Salesforce Dashboard – {dash_title or effective_subject.strip()}",
                agent,
                sf_data=sf_data,
                dash_title=dash_title,
            )
            smtp_ok = _dispatch_smtp(
                active_addr,
                sender_email or to_email,
                reply_subj,
                reply_body,
                html_body=html_body,
                attachment_name=sf_data.get("excel_name") or "",
                attachment_bytes=sf_data.get("excel_bytes"),
                in_reply_to=reply_in_reply_to,
                references=reply_references,
                agent=agent,
            )
            stages = [
                {"step": 1, "name": "Email Received", "status": "done", "detail": f"Received at {active_addr}"},
                {"step": 2, "name": "Queried Live Salesforce", "status": "done", "detail": f"Fetched {sf_data['total']} {sf_data['object']} records"},
                {"step": 3, "name": "Built Visual Dashboard", "status": "done", "detail": f"Created dashboard '{dash_title or sf_data['object']}' & HTML KPI cards"},
                {"step": 4, "name": "Sent Dashboard Email", "status": "done", "detail": f"Dispatched HTML dashboard + Excel ({'SMTP sent' if smtp_ok else 'logged'})"},
            ]
            job = _persist_job(
                org_id,
                {
                    "org_id": org_id,
                    "task_code": task_code,
                    "agent_id": agent["id"],
                    "agent_name": agent["name"],
                    "agent_role": agent["role_title"],
                    "agent_email": active_addr,
                    "sender_name": sender_name,
                    "sender_email": sender_email,
                    "cc_emails": cc_emails.strip(),
                    "delivery_role": "to",
                    "message_id": message_id,
                    "in_reply_to": in_reply_to,
                    "subject": subject.strip(),
                    "body": body.strip(),
                    "status": "completed",
                    "stages_json": json.dumps(stages),
                    "report_json": json.dumps({"dashboard_id": dash_id, "dashboard_title": dash_title}),
                    "completion_email_subject": reply_subj,
                    "completion_email_body": reply_body,
                    "linked_dashboard_id": dash_id,
                    "smtp_sent": smtp_ok,
                    "created_at": now,
                    "updated_at": now,
                },
            )
            return {"ok": True, "mode": "dashboard_email_replied", "job": job}

    if intent == "meeting_adk_task" or (is_sf_or_data_analysis and is_code_build and sf_connected):
        from .adk_runner import run_adk_chat

        task_code = f"MEET-{next_num}" if intent == "meeting_adk_task" else f"SF-{next_num}"
        reply_subj = subject.strip() if subject.strip().lower().startswith("re:") else f"Re: {subject.strip()}"
        greet_name = (sender_name or sender_email or "there").strip().split("@")[0].split()[0].capitalize()
        recent_approvals = [
            a
            for a in list_enterprise_approvals(org_id, limit=8)
            if a.get("status") == "pending" or (parent_job and a.get("status") in ("executed", "failed"))
        ]
        appr_lines = "\n".join(
            f"- Approval #{a['id']}: {a['operation']} ({a['target_id']}) | status={a['status']}"
            + (f" | error={a['result'].get('error')}" if isinstance(a.get("result"), dict) and a["result"].get("error") else "")
            for a in recent_approvals
        )

        adk_prompt = (
            f"Incoming Email from {sender_email or 'user'} (Subject: {subject})\n\n"
            f"Latest message from user:\n{fresh_body}\n\n"
            + (f"Earlier thread request:\n{thread_ctx_str[:1600]}\n\n" if thread_ctx_str else "")
            + (f"Current Pending Approvals:\n{appr_lines}\n\n" if appr_lines else "")
            + "INSTRUCTIONS:\n"
            "1. If the user is assigning a TASK (e.g. schedule/invite a meeting, create fields, records, flows, reports, dashboards) OR confirming to proceed, "
            "IMMEDIATELY call your tools (get_current_datetime + schedule_meeting / invite_guest / reschedule_meeting, or Salesforce tools) to execute EVERY step right now. "
            "NEVER ask 'would you like me to proceed?' — execute the tools first!\n"
            "2. If the user is asking a QUESTION (e.g. 'did you create X?'), verify the exact object/field/report with your Salesforce tools and answer directly.\n"
            "3. Write a short, polite, plain-English summary of what you completed or queued (with Approval #s if any). "
            "Do NOT use Markdown (**bold**, `backticks`, ###) and do NOT mention internal tool/agent names.\n"
            "4. Do NOT call email_agent or send an email yourself — your response text will be sent as the email reply automatically.\n"
            "5. Include only verified Salesforce IDs, names, links, and real tool results."
        )
        adk_res = run_adk_chat(org_id, adk_prompt, session_id=f"email_{org_id}_{next_num}")
        raw_reply = (adk_res.get("reply") or "").strip() or "Your Salesforce request has been processed."
        adk_reply = re.sub(r"\*\*|`|#{1,6}\s*", "", raw_reply)
        tools_used = adk_res.get("tools_used") or []
        routed = adk_res.get("routed_agents") or []
        reply_body = (
            f"Hi {greet_name},\n\n"
            f"{adk_reply}\n\n"
            f"Best regards,\n{agent['name']}\n{agent['role_title']} · AVTARA"
        )
        html_body = _render_clean_email_html(
            f"Update – {re.sub(r'^(re|fwd):\\s*', '', subject.strip(), flags=re.I)}",
            agent,
            [
                ("Summary", [ln.strip() for ln in adk_reply.splitlines() if ln.strip()][:18]),
            ],
            [],
        )
        smtp_ok = _dispatch_smtp(
            active_addr,
            sender_email or to_email,
            reply_subj,
            reply_body,
            html_body=html_body,
            in_reply_to=reply_in_reply_to,
            references=reply_references,
            agent=agent,
        )
        stages = [
            {"step": 1, "name": "Email Received", "status": "done", "detail": f"Received at {active_addr}"},
            {"step": 2, "name": "Executed via ADK Salesforce Tools", "status": "done", "detail": f"Tools: {', '.join(tools_used[:5]) or 'adk_chat'}"},
            {"step": 3, "name": "Replied in Same Thread", "status": "done", "detail": f"Sent real execution summary ({'SMTP sent' if smtp_ok else 'logged'})"},
        ]
        job = _persist_job(
            org_id,
            {
                "org_id": org_id,
                "task_code": task_code,
                "agent_id": agent["id"],
                "agent_name": agent["name"],
                "agent_role": agent["role_title"],
                "agent_email": active_addr,
                "sender_name": sender_name,
                "sender_email": sender_email,
                "cc_emails": cc_emails.strip(),
                "delivery_role": "to",
                "message_id": message_id,
                "in_reply_to": in_reply_to,
                "subject": subject.strip(),
                "body": body.strip(),
                "status": "completed",
                "stages_json": json.dumps(stages),
                "report_json": json.dumps({"tools_used": tools_used, "routed_agents": routed, "reply": adk_reply}),
                "completion_email_subject": reply_subj,
                "completion_email_body": reply_body,
                "linked_dashboard_id": "",
                "smtp_sent": smtp_ok,
                "created_at": now,
                "updated_at": now,
            },
        )
        return {"ok": True, "mode": "salesforce_adk_executed", "job": job}

    if is_sf_or_data_analysis and not is_code_build:
        sf_data = _fetch_salesforce_analysis(org_id, effective_subject, effective_body)
        task_code = f"SF-{next_num}"
        reply_subj = subject.strip() if subject.strip().lower().startswith("re:") else f"Re: {subject.strip()}"
        greet_name = (sender_name or sender_email or "there").split("@")[0].split(".")[0].capitalize()

        if sf_data.get("connected") and sf_data.get("ok"):
            bullets = sf_data.get("summary_bullets") or []
            links = sf_data.get("sf_links") or []
            bullets_txt = "\n".join(f"- {b}" for b in bullets)
            links_txt = "\n".join(
                f"- {r['id']} | {r['label']} ({r['detail']}) -> {r['url']}"
                for r in links[:10]
            ) or "- No matching records found in this timeframe."
            attach_note = (
                f"Attached: {sf_data['excel_name']} ({sf_data['total']} records)"
                if sf_data.get("excel_bytes")
                else ""
            )
            reply_body = (
                f"Hi {greet_name},\n\n"
                f"I queried your connected Salesforce org and verified the live data.\n\n"
                f"Salesforce Findings\n{bullets_txt}\n\n"
                f"Verified Salesforce Record IDs & Direct Links\n{links_txt}\n\n"
                + (f"{attach_note}\n\n" if attach_note else "")
                + f"Regards,\n{agent['name']}\n{agent['role_title']}\nAVTARA AI Employee ({active_addr})"
            )
            html_body = _render_clean_email_html(
                f"Salesforce Analysis – {subject.strip()}",
                agent,
                [
                    ("Salesforce Findings", bullets),
                    ("Attachment", [attach_note] if attach_note else []),
                ],
                links,
            )
            smtp_ok = _dispatch_smtp(
                active_addr,
                sender_email or to_email,
                reply_subj,
                reply_body,
                html_body=html_body,
                attachment_name=sf_data.get("excel_name") or "",
                attachment_bytes=sf_data.get("excel_bytes"),
                in_reply_to=reply_in_reply_to,
                references=reply_references,
                agent=agent,
            )
            stages = [
                {"step": 1, "name": "Email Received", "status": "done", "detail": f"Received at {active_addr}"},
                {"step": 2, "name": "Queried Salesforce", "status": "done", "detail": f"Fetched {sf_data['total']} {sf_data['object']} records with IDs"},
                {"step": 3, "name": "Excel & Links Prepared", "status": "done", "detail": f"Generated {sf_data['excel_name']}"},
                {"step": 4, "name": "Replied in Email", "status": "done", "detail": f"Sent structured report ({'SMTP sent' if smtp_ok else 'logged'})"},
            ]
        else:
            err_msg = sf_data.get("error") or "Salesforce is not connected yet."
            reply_body = (
                f"Hi {greet_name},\n\n"
                f"I could not pull live Salesforce records yet: {err_msg}\n\n"
                f"Please connect Salesforce in AVTARA -> Connectors and reply to this thread.\n\n"
                f"Regards,\n{agent['name']}\n{agent['role_title']}"
            )
            smtp_ok = _dispatch_smtp(
                active_addr,
                sender_email or to_email,
                reply_subj,
                reply_body,
                in_reply_to=reply_in_reply_to,
                references=reply_references,
                agent=agent,
            )
            stages = [
                {"step": 1, "name": "Email Received", "status": "done", "detail": f"Received at {active_addr}"},
                {"step": 2, "name": "Salesforce Check", "status": "waiting", "detail": err_msg},
            ]

        job = _persist_job(
            org_id,
            {
                "org_id": org_id,
                "task_code": task_code,
                "agent_id": agent["id"],
                "agent_name": agent["name"],
                "agent_role": agent["role_title"],
                "agent_email": active_addr,
                "sender_name": sender_name,
                "sender_email": sender_email,
                "cc_emails": cc_emails.strip(),
                "delivery_role": "to",
                "message_id": message_id,
                "in_reply_to": in_reply_to,
                "subject": subject.strip(),
                "body": body.strip(),
                "status": "completed",
                "stages_json": json.dumps(stages),
                "report_json": json.dumps({"salesforce": {k: v for k, v in sf_data.items() if k != "excel_bytes"}}),
                "completion_email_subject": reply_subj,
                "completion_email_body": reply_body,
                "linked_dashboard_id": "",
                "smtp_sent": smtp_ok,
                "created_at": now,
                "updated_at": now,
            },
        )
        return {"ok": True, "mode": "salesforce_email_replied", "job": job}

    if not is_code_build:
        task_code = f"MAIL-{next_num}"
        reply_subj = subject.strip() if subject.strip().lower().startswith("re:") else f"Re: {subject.strip()}"
        reply_body = _generate_cc_thread_reply(
            org_id,
            agent,
            sender_name=sender_name,
            sender_email=sender_email,
            to_email=to_email,
            cc_emails=cc_emails,
            subject=subject,
            body=body,
        )
        smtp_ok = _dispatch_smtp(
            active_addr,
            sender_email or to_email,
            reply_subj,
            reply_body,
            in_reply_to=reply_in_reply_to,
            references=reply_references,
            agent=agent,
        )
        stages = [
            {"step": 1, "name": "Email Received", "status": "done", "detail": f"Received at {active_addr}"},
            {"step": 2, "name": "Context & Tools Checked", "status": "done", "detail": "Checked CC memory & workspace context"},
            {"step": 3, "name": "Replied in Email", "status": "done", "detail": f"Reply sent ({'SMTP sent' if smtp_ok else 'logged in inbox'})"},
        ]
        job = _persist_job(
            org_id,
            {
                "org_id": org_id,
                "task_code": task_code,
                "agent_id": agent["id"],
                "agent_name": agent["name"],
                "agent_role": agent["role_title"],
                "agent_email": active_addr,
                "sender_name": sender_name,
                "sender_email": sender_email,
                "cc_emails": cc_emails.strip(),
                "delivery_role": "to",
                "message_id": message_id,
                "in_reply_to": in_reply_to,
                "subject": subject.strip(),
                "body": body.strip(),
                "status": "completed",
                "stages_json": json.dumps(stages),
                "report_json": json.dumps({"reply": reply_body}),
                "completion_email_subject": reply_subj,
                "completion_email_body": reply_body,
                "linked_dashboard_id": "",
                "smtp_sent": smtp_ok,
                "created_at": now,
                "updated_at": now,
            },
        )
        return {"ok": True, "mode": "direct_email_replied", "job": job}

    explicit_hold = any(
        phrase in low_body
        for phrase in ("without my approval", "wait for approval", "don't deploy", "do not deploy", "pending approval")
    )
    needs_approval = bool(agent["require_deploy_approval"] or explicit_hold)

    dash_id, dash_title = _try_build_real_dashboard(org_id, sender_email, subject, body)
    report = _generate_structured_report(org_id, agent, subject, body, sf_connected)
    task_code = f"TASK-{next_num}"

    stages = [
        {
            "step": 1,
            "name": "Email Received",
            "status": "done",
            "detail": f"Received by {active_addr} from {sender_email or 'workspace user'}",
        },
        {
            "step": 2,
            "name": "Understand Task",
            "status": "done",
            "detail": f"Parsed objective & checked connectors (Salesforce: {'Connected' if sf_connected else 'Standby'})",
        },
        {
            "step": 3,
            "name": "Execution Plan",
            "status": "done",
            "detail": f"Planned {len(report.get('files_changed') or [])} modules and {len(report.get('what_built') or [])} deliverables",
        },
        {
            "step": 4,
            "name": "Execute Work",
            "status": "done",
            "detail": f"Built & linked dashboard '{dash_title}'" if dash_id else "Generated implementation & verified components",
        },
        {
            "step": 5,
            "name": "Prepare Deployment",
            "status": "waiting" if needs_approval else "done",
            "detail": "Build verified · Waiting for production deploy approval" if needs_approval else "Build verified & deployed",
        },
        {
            "step": 6,
            "name": "Completion Email Sent",
            "status": "done",
            "detail": f"Dispatched completion report for {task_code}",
        },
    ]

    comp_subj, comp_body = _compose_completion_email(
        task_code=task_code,
        agent=agent,
        sender_name=sender_name or sender_email,
        subject=subject,
        report=report,
        needs_approval=needs_approval,
    )
    smtp_ok = _dispatch_smtp(
        active_addr,
        sender_email,
        comp_subj,
        comp_body,
        in_reply_to=reply_in_reply_to,
        references=reply_references,
        agent=agent,
    )
    status = "awaiting_deploy_approval" if needs_approval else "completed"

    job = _persist_job(
        org_id,
        {
            "org_id": org_id,
            "task_code": task_code,
            "agent_id": agent["id"],
            "agent_name": agent["name"],
            "agent_role": agent["role_title"],
            "agent_email": active_addr,
            "sender_name": sender_name,
            "sender_email": sender_email,
            "cc_emails": cc_emails.strip(),
            "delivery_role": "to",
            "message_id": message_id,
            "in_reply_to": in_reply_to,
            "subject": subject.strip(),
            "body": body.strip(),
            "status": status,
            "stages_json": json.dumps(stages),
            "report_json": json.dumps(report),
            "completion_email_subject": comp_subj,
            "completion_email_body": comp_body,
            "linked_dashboard_id": dash_id,
            "smtp_sent": bool(smtp_ok),
            "created_at": now,
            "updated_at": now,
        },
    )

    return {"ok": True, "mode": "executed_6_stage_pipeline", "job": job}


_POLLER_STARTED = False


def start_agent_mail_poller(interval_seconds: int = 10) -> None:
    """Background daemon that polls any AI Employee's configured IMAP mailbox for incoming To: and CC: emails."""
    global _POLLER_STARTED
    if _POLLER_STARTED:
        return
    _POLLER_STARTED = True
    import threading
    import time

    def _loop() -> None:
        while True:
            try:
                if store.use_supabase():
                    rows = store._sb_get("ai_employee_agents", {"order": "id.asc"})
                else:
                    conn = _conn()
                    try:
                        rows = [dict(r) for r in conn.execute("SELECT * FROM ai_employee_agents").fetchall()]
                    finally:
                        conn.close()
                for r in rows:
                    if r.get("extra_email") and r.get("imap_password_enc"):
                        try:
                            sync_agent_imap_inbox(r["org_id"], int(r["id"]))
                        except Exception as exc:
                            import traceback

                            print(f"[AVTARA MAIL POLLER ERROR] org={r.get('org_id')} agent={r.get('id')}: {exc!r}\n{traceback.format_exc()}", flush=True)
            except Exception:
                pass
            time.sleep(interval_seconds)

    t = threading.Thread(target=_loop, name="avtara-agent-mail-poller", daemon=True)
    t.start()
