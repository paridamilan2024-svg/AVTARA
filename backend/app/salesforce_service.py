"""Per-org encrypted Salesforce REST client and tools for AVTARA & Google ADK sub-agents."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import sqlite3
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote, urlencode

import httpx

from .crypto import decrypt_secret, encrypt_secret
from . import store
from .store import ensure_org

_SF_API_VERSION = "v61.0"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _sf_conn() -> sqlite3.Connection:
    if store.use_supabase():
        raise RuntimeError("SQLite salesforce_connections accessed while Supabase is enabled")
    db_file = store._db_path()
    db_file.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_file), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """CREATE TABLE IF NOT EXISTS salesforce_connections (
            org_id TEXT PRIMARY KEY,
            instance_url TEXT NOT NULL,
            token_enc TEXT NOT NULL,
            refresh_enc TEXT NOT NULL DEFAULT '',
            client_id TEXT NOT NULL DEFAULT '',
            client_secret_enc TEXT NOT NULL DEFAULT '',
            login_url TEXT NOT NULL DEFAULT 'https://login.salesforce.com',
            updated_at TEXT NOT NULL
        )"""
    )
    for col, ddl in (
        ("refresh_enc", "TEXT NOT NULL DEFAULT ''"),
        ("client_id", "TEXT NOT NULL DEFAULT ''"),
        ("client_secret_enc", "TEXT NOT NULL DEFAULT ''"),
        ("login_url", "TEXT NOT NULL DEFAULT 'https://login.salesforce.com'"),
    ):
        try:
            conn.execute(f"ALTER TABLE salesforce_connections ADD COLUMN {col} {ddl}")
        except sqlite3.OperationalError:
            pass
    conn.commit()
    return conn


def _sf_get_row(org_id: str) -> dict[str, Any] | None:
    if store.use_supabase():
        rows = store._sb_get("salesforce_connections", {"org_id": f"eq.{org_id}", "limit": "1"})
        return rows[0] if rows else None
    with _sf_conn() as c:
        row = c.execute("SELECT * FROM salesforce_connections WHERE org_id = ?", (org_id,)).fetchone()
        return dict(row) if row else None


def connect_salesforce(
    org_id: str,
    instance_url: str,
    access_token: str,
    refresh_token: str = "",
) -> dict[str, Any]:
    """Save per-org Salesforce Instance URL and encrypted OAuth Access/Refresh Tokens."""
    ensure_org(org_id)
    clean_url = instance_url.strip().rstrip("/")
    if not clean_url.startswith("https://"):
        raise ValueError("instance_url must start with https://")
    enc = encrypt_secret(access_token.strip())
    ref_enc = encrypt_secret(refresh_token.strip()) if refresh_token.strip() else ""
    if store.use_supabase():
        existing = _sf_get_row(org_id) or {}
        store._sb_upsert(
            "salesforce_connections",
            {
                "org_id": org_id,
                "instance_url": clean_url,
                "token_enc": enc,
                "refresh_enc": ref_enc or existing.get("refresh_enc", ""),
                "client_id": existing.get("client_id", ""),
                "client_secret_enc": existing.get("client_secret_enc", ""),
                "login_url": existing.get("login_url") or "https://login.salesforce.com",
                "updated_at": _now(),
            },
            on_conflict="org_id",
        )
        return get_salesforce_status(org_id)
    with _sf_conn() as c:
        c.execute(
            """INSERT INTO salesforce_connections (org_id, instance_url, token_enc, refresh_enc, updated_at)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(org_id) DO UPDATE SET
                 instance_url=excluded.instance_url,
                 token_enc=excluded.token_enc,
                 refresh_enc=CASE WHEN excluded.refresh_enc != '' THEN excluded.refresh_enc ELSE salesforce_connections.refresh_enc END,
                 updated_at=excluded.updated_at""",
            (org_id, clean_url, enc, ref_enc, _now()),
        )
    return get_salesforce_status(org_id)


def save_salesforce_oauth_app(
    org_id: str,
    client_id: str,
    client_secret: str,
    login_url: str = "https://login.salesforce.com",
) -> dict[str, Any]:
    """Save per-org Salesforce Connected App OAuth credentials (encrypted)."""
    ensure_org(org_id)
    clean_login = (login_url or "https://login.salesforce.com").strip().rstrip("/")
    if not clean_login.startswith("https://"):
        raise ValueError("login_url must start with https://")
    sec_enc = encrypt_secret(client_secret.strip()) if client_secret.strip() else ""
    if store.use_supabase():
        existing = _sf_get_row(org_id) or {}
        store._sb_upsert(
            "salesforce_connections",
            {
                "org_id": org_id,
                "instance_url": existing.get("instance_url", ""),
                "token_enc": existing.get("token_enc", ""),
                "refresh_enc": existing.get("refresh_enc", ""),
                "client_id": client_id.strip(),
                "client_secret_enc": sec_enc or existing.get("client_secret_enc", ""),
                "login_url": clean_login,
                "updated_at": _now(),
            },
            on_conflict="org_id",
        )
        return get_salesforce_status(org_id)
    with _sf_conn() as c:
        c.execute(
            """INSERT INTO salesforce_connections (org_id, instance_url, token_enc, client_id, client_secret_enc, login_url, updated_at)
               VALUES (?, '', '', ?, ?, ?, ?)
               ON CONFLICT(org_id) DO UPDATE SET
                 client_id=excluded.client_id,
                 client_secret_enc=CASE WHEN excluded.client_secret_enc != '' THEN excluded.client_secret_enc ELSE salesforce_connections.client_secret_enc END,
                 login_url=excluded.login_url,
                 updated_at=excluded.updated_at""",
            (org_id, client_id.strip(), sec_enc, clean_login, _now()),
        )
    return get_salesforce_status(org_id)


def _get_oauth_app(org_id: str) -> tuple[str, str, str]:
    row = _sf_get_row(org_id)
    cid = (row.get("client_id") if row else "") or os.getenv("SALESFORCE_CLIENT_ID", "").strip()
    csec = (
        decrypt_secret(row["client_secret_enc"]) if row and row.get("client_secret_enc") else ""
    ) or os.getenv("SALESFORCE_CLIENT_SECRET", "").strip()
    lurl = ((row.get("login_url") if row else "") or os.getenv("SALESFORCE_LOGIN_URL", "https://login.salesforce.com")).strip().rstrip("/")
    return cid, csec, lurl


def build_sf_oauth_url(org_id: str, redirect_uri: str, state: str = "", code_challenge: str = "") -> str:
    """Build the Salesforce OAuth 2.0 authorization URL (with PKCE S256) for 1-click sign-in."""
    cid, _, lurl = _get_oauth_app(org_id)
    if not cid:
        raise RuntimeError("Salesforce Connected App Client ID is not configured yet.")
    params: dict[str, str] = {
        "response_type": "code",
        "client_id": cid,
        "redirect_uri": redirect_uri,
        "scope": "api refresh_token offline_access",
        "state": state or org_id,
    }
    if code_challenge:
        params["code_challenge"] = code_challenge
        params["code_challenge_method"] = "S256"
    return f"{lurl}/services/oauth2/authorize?{urlencode(params)}"


def exchange_sf_oauth_code(org_id: str, code: str, redirect_uri: str, code_verifier: str = "") -> dict[str, Any]:
    """Exchange Salesforce OAuth authorization code for encrypted access + refresh tokens."""
    cid, csec, lurl = _get_oauth_app(org_id)
    if not cid or not csec:
        raise RuntimeError("Salesforce Connected App Client ID & Secret are required.")
    form_data = {
        "grant_type": "authorization_code",
        "code": code,
        "client_id": cid,
        "client_secret": csec,
        "redirect_uri": redirect_uri,
    }
    if code_verifier:
        form_data["code_verifier"] = code_verifier
    resp = httpx.post(
        f"{lurl}/services/oauth2/token",
        data=form_data,
        timeout=15.0,
    )
    data = resp.json() if resp.content else {}
    if resp.status_code >= 400 or not data.get("access_token") or not data.get("instance_url"):
        raise RuntimeError(data.get("error_description") or data.get("error") or resp.text[:300])
    return connect_salesforce(
        org_id,
        data["instance_url"],
        data["access_token"],
        refresh_token=data.get("refresh_token", ""),
    )


def _refresh_sf_access_token(org_id: str) -> str:
    row = _sf_get_row(org_id)
    if not row:
        return ""
    cid, csec, lurl = _get_oauth_app(org_id)
    if not cid or not csec:
        return ""
    inst_url = (row.get("instance_url") or "").strip().rstrip("/")
    token_bases: list[str] = []
    for base in (inst_url, lurl):
        if base and base.startswith("https://") and base not in token_bases:
            token_bases.append(base)

    # 1. Try OAuth refresh_token grant (persisting rotated refresh_token if returned)
    refresh_tok = decrypt_secret(row["refresh_enc"]) if row.get("refresh_enc") else ""
    if refresh_tok:
        for base in token_bases:
            try:
                resp = httpx.post(
                    f"{base}/services/oauth2/token",
                    data={
                        "grant_type": "refresh_token",
                        "refresh_token": refresh_tok,
                        "client_id": cid,
                        "client_secret": csec,
                    },
                    timeout=15.0,
                )
                data = resp.json() if resp.content else {}
                new_tok = data.get("access_token") or ""
                if resp.status_code < 400 and new_tok:
                    next_ref = data.get("refresh_token") or refresh_tok
                    connect_salesforce(org_id, data.get("instance_url") or inst_url, new_tok, next_ref)
                    return new_tok
            except Exception:
                continue

    # 2. Automatic fallback: Salesforce Client Credentials grant on My Domain (never expires when Run As user is enabled)
    if inst_url:
        try:
            resp = httpx.post(
                f"{inst_url}/services/oauth2/token",
                data={
                    "grant_type": "client_credentials",
                    "client_id": cid,
                    "client_secret": csec,
                },
                timeout=15.0,
            )
            data = resp.json() if resp.content else {}
            new_tok = data.get("access_token") or ""
            if resp.status_code < 400 and new_tok:
                connect_salesforce(org_id, data.get("instance_url") or inst_url, new_tok, refresh_tok)
                return new_tok
        except Exception:
            pass
    return ""


def keep_all_salesforce_tokens_alive(min_age_minutes: int = 30) -> int:
    """Proactively refresh connected Salesforce tokens before inactivity expiry so connections stay alive permanently."""
    refreshed_count = 0
    rows = store._sb_get("salesforce_connections", {"limit": "50"}) if store.use_supabase() else []
    now_dt = datetime.now(timezone.utc)
    for row in rows:
        oid = row.get("org_id")
        if not oid or not (row.get("refresh_enc") or row.get("client_id")):
            continue
        upd = str(row.get("updated_at") or "").strip()
        if upd:
            try:
                upd_dt = datetime.fromisoformat(upd.replace("Z", "+00:00"))
                if upd_dt.tzinfo is None:
                    upd_dt = upd_dt.replace(tzinfo=timezone.utc)
                if (now_dt - upd_dt).total_seconds() < min_age_minutes * 60:
                    continue
            except Exception:
                pass
        if _refresh_sf_access_token(oid):
            refreshed_count += 1
    return refreshed_count


def disconnect_salesforce(org_id: str) -> dict[str, Any]:
    """Explicitly disconnect Salesforce ONLY when requested manually by the user (keeps Connected App client_id/secret)."""
    existing = _sf_get_row(org_id)
    if not existing:
        return get_salesforce_status(org_id)
    if store.use_supabase():
        store._sb_upsert(
            "salesforce_connections",
            {
                "org_id": org_id,
                "instance_url": "",
                "token_enc": "",
                "refresh_enc": "",
                "client_id": existing.get("client_id", ""),
                "client_secret_enc": existing.get("client_secret_enc", ""),
                "login_url": existing.get("login_url") or "https://login.salesforce.com",
                "updated_at": _now(),
            },
            on_conflict="org_id",
        )
    else:
        with _sf_conn() as c:
            c.execute(
                "UPDATE salesforce_connections SET instance_url='', token_enc='', refresh_enc='', updated_at=? WHERE org_id=?",
                (_now(), org_id),
            )
    return get_salesforce_status(org_id)


def get_salesforce_status(org_id: str) -> dict[str, Any]:
    """Return whether Salesforce is connected for this org (without exposing tokens)."""
    cid, csec, lurl = _get_oauth_app(org_id)
    oauth_ready = bool(cid and csec)
    row = _sf_get_row(org_id)
    if not row or not row.get("token_enc"):
        return {
            "ok": True,
            "connected": False,
            "oauth_ready": oauth_ready,
            "login_url": lurl,
            "instance_url": "",
            "setup_hint": "Connect Salesforce using 1-click OAuth in /connectors (with your Connected App Client ID & Secret).",
        }
    return {
        "ok": True,
        "connected": True,
        "oauth_ready": oauth_ready,
        "has_refresh_token": bool(row["refresh_enc"]),
        "login_url": lurl,
        "instance_url": row["instance_url"],
        "updated_at": row["updated_at"],
    }


def verify_salesforce_connection(org_id: str) -> dict[str, Any]:
    """Verify whether the saved Salesforce token is actually valid against Salesforce REST API."""
    st = get_salesforce_status(org_id)
    if not st.get("connected"):
        return {**st, "verified": False}
    ping = _sf_request(org_id, "GET", f"/services/data/{_SF_API_VERSION}/")
    if not ping.get("ok"):
        return {
            "ok": False,
            "connected": False,
            "verified": False,
            "expired": True,
            "instance_url": st.get("instance_url", ""),
            "error": (
                f"Saved Salesforce token failed live check ({ping.get('error') or ping.get('status')}). "
                "Automatic token refresh was attempted; click Connect with Salesforce OAuth in /connectors once to re-authorize."
            ),
        }
    return {
        "ok": True,
        "connected": True,
        "verified": True,
        "instance_url": st.get("instance_url", ""),
    }


def _load_creds(org_id: str) -> tuple[str, str] | None:
    row = _sf_get_row(org_id)
    if not row or not row.get("token_enc"):
        return None
    token = decrypt_secret(row["token_enc"])
    if not token:
        return None
    return row["instance_url"], token


def _sf_request(org_id: str, method: str, path: str, json_body: dict[str, Any] | None = None) -> dict[str, Any]:
    creds = _load_creds(org_id)
    if not creds:
        return {
            "ok": False,
            "connected": False,
            "error": "Salesforce is not connected for this org yet. Connect Instance URL and Access Token via /api/org/salesforce first.",
        }
    base_url, token = creds
    url = f"{base_url}{path}"
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    try:
        resp = httpx.request(method, url, headers=headers, json=json_body, timeout=15.0)
        if resp.status_code == 401:
            refreshed = _refresh_sf_access_token(org_id)
            if refreshed:
                headers["Authorization"] = f"Bearer {refreshed}"
                resp = httpx.request(method, url, headers=headers, json=json_body, timeout=15.0)
        if resp.status_code >= 400:
            return {"ok": False, "connected": True, "status": resp.status_code, "error": resp.text[:400]}
        data = resp.json() if resp.content else {}
        return {"ok": True, "connected": True, "data": data}
    except Exception as exc:
        return {"ok": False, "connected": True, "error": str(exc)}


def sf_search_records(org_id: str, soql: str) -> dict[str, Any]:
    """Run a SOQL query against Salesforce (e.g. 'SELECT Id, Name FROM Lead LIMIT 10')."""
    q = quote(soql.strip(), safe="")
    return _sf_request(org_id, "GET", f"/services/data/{_SF_API_VERSION}/query?q={q}")


def sf_create_lead(
    org_id: str,
    last_name: str,
    company: str,
    email: str = "",
    status: str = "Open - Not Contacted",
) -> dict[str, Any]:
    """Create a Lead record in Salesforce."""
    payload: dict[str, Any] = {"LastName": last_name, "Company": company, "Status": status}
    if email:
        payload["Email"] = email
    return _sf_request(org_id, "POST", f"/services/data/{_SF_API_VERSION}/sobjects/Lead/", payload)


def sf_create_opportunity(
    org_id: str,
    name: str,
    stage_name: str = "Qualification",
    close_date: str = "2026-12-31",
    amount: float | None = None,
    account_id: str = "",
    extra_fields_json: str = "{}",
) -> dict[str, Any]:
    """Create an Opportunity record in Salesforce (supports custom fields via extra_fields_json)."""
    payload: dict[str, Any] = {
        "Name": name,
        "StageName": stage_name,
        "CloseDate": close_date,
    }
    if amount is not None:
        payload["Amount"] = float(amount)
    if account_id:
        payload["AccountId"] = account_id
    if extra_fields_json:
        try:
            extra = json.loads(extra_fields_json)
            if isinstance(extra, dict):
                payload.update(extra)
        except Exception:
            pass
    return _sf_request(org_id, "POST", f"/services/data/{_SF_API_VERSION}/sobjects/Opportunity/", payload)


def sf_update_opportunity_stage(org_id: str, opportunity_id: str, stage_name: str) -> dict[str, Any]:
    """Update the StageName of an existing Salesforce Opportunity."""
    return _sf_request(
        org_id,
        "PATCH",
        f"/services/data/{_SF_API_VERSION}/sobjects/Opportunity/{opportunity_id}",
        {"StageName": stage_name},
    )


_ALLOWED_RECORD_UPDATE_OBJECTS = frozenset({"Contact", "Lead", "Account", "Opportunity", "Case", "Task"})
_ALLOWED_RECORD_UPDATE_FIELDS = frozenset({
    "Email", "Phone", "MobilePhone", "Title", "Company", "Description",
    "StageName", "Amount", "CloseDate", "NextStep", "Probability",
    "Status", "Priority", "Subject", "Rating", "Industry",
    "Name", "FirstName", "LastName",
})


def sf_update_record(org_id: str, object_name: str, record_id: str, fields: dict[str, Any]) -> dict[str, Any]:
    """Update allowlisted fields (e.g. Email, Phone, MobilePhone, Title) on an existing Salesforce record."""
    obj = (object_name or "").strip()
    rid = (record_id or "").strip()
    if obj not in _ALLOWED_RECORD_UPDATE_OBJECTS:
        return {"ok": False, "error": f"Object '{obj}' is not allowlisted for direct record updates."}
    if not rid or not re.match(r"^[A-Za-z0-9]{15,18}$", rid):
        return {"ok": False, "error": "Invalid Salesforce record ID."}
    clean_fields = {k: v for k, v in (fields or {}).items() if k in _ALLOWED_RECORD_UPDATE_FIELDS}
    if not clean_fields:
        return {"ok": False, "error": "No allowlisted fields provided to update."}
    res = _sf_request(
        org_id,
        "PATCH",
        f"/services/data/{_SF_API_VERSION}/sobjects/{obj}/{rid}",
        clean_fields,
    )
    if res.get("ok"):
        return {"ok": True, "id": rid, "object": obj, "updated_fields": clean_fields}
    return res


def sf_log_meeting_task(
    org_id: str,
    subject: str,
    description: str,
    who_id: str = "",
    what_id: str = "",
) -> dict[str, Any]:
    """Log a completed meeting summary or follow-up as a Salesforce Task."""
    payload: dict[str, Any] = {"Subject": subject, "Description": description, "Status": "Completed"}
    if who_id:
        payload["WhoId"] = who_id
    if what_id:
        payload["WhatId"] = what_id
    return _sf_request(org_id, "POST", f"/services/data/{_SF_API_VERSION}/sobjects/Task/", payload)


def sf_list_objects(org_id: str) -> dict[str, Any]:
    """List available Salesforce sObjects for admin/setup inspection."""
    res = _sf_request(org_id, "GET", f"/services/data/{_SF_API_VERSION}/sobjects/")
    if not res.get("ok"):
        return res
    objs = (res.get("data") or {}).get("sobjects") or []
    return {
        "ok": True,
        "connected": True,
        "count": len(objs),
        "objects": [{"name": o.get("name"), "label": o.get("label")} for o in objs[:30]],
    }


def sf_describe_object(org_id: str, object_name: str) -> dict[str, Any]:
    """Describe fields, types, picklists, and relationships for a Salesforce sObject (e.g. 'Lead', 'Opportunity')."""
    res = _sf_request(org_id, "GET", f"/services/data/{_SF_API_VERSION}/sobjects/{object_name.strip()}/describe/")
    if not res.get("ok"):
        return res
    raw = res.get("data") or {}
    fields = raw.get("fields") or []
    picklists: dict[str, list[str]] = {}
    relationships: list[dict[str, Any]] = []
    compact_fields: list[dict[str, Any]] = []
    for f in fields[:120]:
        fname = f.get("name")
        ftype = f.get("type")
        entry: dict[str, Any] = {
            "name": fname,
            "type": ftype,
            "label": f.get("label"),
            "nillable": f.get("nillable"),
            "custom": f.get("custom"),
        }
        if ftype in ("picklist", "multipicklist") and f.get("picklistValues"):
            vals = [pv.get("value") for pv in f.get("picklistValues") or [] if pv.get("active", True) and pv.get("value")]
            if vals:
                picklists[str(fname)] = vals
                entry["picklistValues"] = vals
        if f.get("referenceTo"):
            entry["referenceTo"] = f.get("referenceTo")
            entry["relationshipName"] = f.get("relationshipName")
            relationships.append(
                {
                    "field": fname,
                    "relationshipName": f.get("relationshipName"),
                    "referenceTo": f.get("referenceTo"),
                }
            )
        compact_fields.append(entry)
    child_rels = [
        {
            "childSObject": cr.get("childSObject"),
            "field": cr.get("field"),
            "relationshipName": cr.get("relationshipName"),
        }
        for cr in (raw.get("childRelationships") or [])[:40]
        if cr.get("relationshipName")
    ]
    return {
        "ok": True,
        "connected": True,
        "object": object_name,
        "label": raw.get("label"),
        "fields": compact_fields,
        "picklists": picklists,
        "relationships": relationships,
        "child_relationships": child_rels,
    }


def sf_validate_soql_fields(org_id: str, object_name: str, field_names: list[str]) -> dict[str, Any]:
    """Validate requested SOQL field names or labels against live sObject describe metadata."""
    desc = sf_describe_object(org_id, object_name)
    if not desc.get("ok"):
        return desc
    by_lower: dict[str, str] = {}
    by_label: dict[str, str] = {}
    for f in desc.get("fields") or []:
        api = str(f.get("name") or "")
        lbl = str(f.get("label") or "")
        if api:
            by_lower[api.lower()] = api
        if lbl:
            by_label[lbl.lower()] = api
    valid: list[str] = []
    invalid: list[str] = []
    resolved: dict[str, str] = {}
    for raw_name in field_names:
        key = str(raw_name or "").strip()
        if not key:
            continue
        match = by_lower.get(key.lower()) or by_label.get(key.lower())
        if match:
            valid.append(match)
            resolved[key] = match
        else:
            invalid.append(key)
    return {
        "ok": len(invalid) == 0,
        "object": object_name,
        "valid_fields": valid,
        "invalid_fields": invalid,
        "resolved_map": resolved,
    }


def sf_pipeline_summary(org_id: str) -> dict[str, Any]:
    """Get open Salesforce Opportunity counts and amounts grouped by StageName."""
    soql = "SELECT StageName, COUNT(Id) total, SUM(Amount) amount FROM Opportunity WHERE IsClosed = false GROUP BY StageName"
    return sf_search_records(org_id, soql)


def sf_open_tasks_summary(org_id: str) -> dict[str, Any]:
    """List open Salesforce follow-up Tasks ordered by due date."""
    soql = "SELECT Id, Subject, Status, Priority, ActivityDate FROM Task WHERE IsClosed = false ORDER BY ActivityDate ASC LIMIT 20"
    return sf_search_records(org_id, soql)


# --- Salesforce Reports & Dashboards (Analytics REST API) ---
def sf_list_reports(org_id: str) -> dict[str, Any]:
    """List Salesforce Reports in the org."""
    return sf_search_records(org_id, "SELECT Id, Name, DeveloperName, FolderName, Format FROM Report ORDER BY LastModifiedDate DESC LIMIT 25")


def _compact_report_result(res: dict[str, Any]) -> dict[str, Any]:
    """Keep essential report ID, metadata filters, totals, and top rows to avoid blowing LLM token limits."""
    if not res.get("ok"):
        return res
    d = res.get("data") or {}
    meta = d.get("reportMetadata") or {}
    fact = d.get("factMap") or {}
    totals = (fact.get("T!T") or {}).get("aggregates") or []
    rows = ((fact.get("T!T") or {}).get("rows") or [])[:15]
    return {
        "ok": True,
        "connected": True,
        "id": meta.get("id") or d.get("id") or "",
        "name": meta.get("name") or d.get("name") or "",
        "reportFormat": meta.get("reportFormat"),
        "standardDateFilter": meta.get("standardDateFilter"),
        "reportFilters": meta.get("reportFilters"),
        "groupingsDown": meta.get("groupingsDown"),
        "totals": totals,
        "sample_rows": rows,
    }


def sf_run_report(org_id: str, report_id: str) -> dict[str, Any]:
    """Run a Salesforce Report by ID and return its summary & top 15 rows."""
    return _compact_report_result(
        _sf_request(org_id, "GET", f"/services/data/{_SF_API_VERSION}/analytics/reports/{report_id.strip()}")
    )


def sf_run_report_full(org_id: str, report_id: str) -> dict[str, Any]:
    """Run a Salesforce Report with includeDetails=true and extract all rows across all groupings."""
    rid = report_id.strip()
    res = _sf_request(
        org_id,
        "GET",
        f"/services/data/{_SF_API_VERSION}/analytics/reports/{rid}?includeDetails=true",
    )
    if not res.get("ok"):
        return res
    d = res.get("data") or {}
    meta = d.get("reportMetadata") or {}
    ext = d.get("reportExtendedMetadata") or {}
    col_info = ext.get("detailColumnInfo") or {}
    detail_cols = meta.get("detailColumns") or []
    headers = [str((col_info.get(c) or {}).get("label") or c) for c in detail_cols]

    fact_map = d.get("factMap") or {}
    all_rows: list[list[Any]] = []
    # Collect rows from T!T (tabular) and any grouping buckets (summary/matrix)
    for bucket in fact_map.values():
        if not isinstance(bucket, dict):
            continue
        for row in bucket.get("rows") or []:
            cells = row.get("dataCells") or []
            all_rows.append([c.get("label") if c.get("label") is not None else c.get("value", "") for c in cells])

    return {
        "ok": True,
        "connected": True,
        "id": meta.get("id") or d.get("id") or rid,
        "name": meta.get("name") or d.get("name") or rid,
        "headers": headers,
        "rows": all_rows,
        "total_rows": len(all_rows),
    }


def sf_create_report(
    org_id: str,
    name: str,
    report_type: str = "Opportunity",
    columns: list[str] | None = None,
    group_by: str = "",
    report_format: str = "TABULAR",
    folder_id: str = "",
    standard_date_column: str = "",
    standard_date_duration: str = "",
    report_filters: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Create a new Salesforce Report via Analytics REST API with optional date/field filters."""
    cols = columns or (
        ["OPPORTUNITY_NAME", "STAGE_NAME", "AMOUNT", "CLOSE_DATE"]
        if report_type == "Opportunity"
        else ["FIRST_NAME", "LAST_NAME", "COMPANY", "STATUS"]
    )
    # Normalize custom field columns (e.g. BUSINESS_PRIORITY__C -> Opportunity.Business_Priority__c)
    if any(str(c).lower().endswith("__c") and "." not in str(c) for c in cols):
        desc = sf_describe_object(org_id, report_type)
        field_map = {
            str(f.get("name") or "").lower(): str(f.get("name") or "")
            for f in (desc.get("fields") or [])
            if f.get("name")
        }
        if not field_map:
            tq = _sf_request(
                org_id,
                "GET",
                f"/services/data/{_SF_API_VERSION}/tooling/query?q=SELECT+DeveloperName+FROM+CustomField+WHERE+TableEnumOrId='{report_type}'",
            )
            for rec in (tq.get("data") or {}).get("records") or []:
                dev = str(rec.get("DeveloperName") or "")
                if dev:
                    api_n = f"{dev}__c"
                    field_map[api_n.lower()] = api_n
        else:
            tq = _sf_request(
                org_id,
                "GET",
                f"/services/data/{_SF_API_VERSION}/tooling/query?q=SELECT+DeveloperName+FROM+CustomField+WHERE+TableEnumOrId='{report_type}'",
            )
            for rec in (tq.get("data") or {}).get("records") or []:
                dev = str(rec.get("DeveloperName") or "")
                if dev:
                    api_n = f"{dev}__c"
                    field_map.setdefault(api_n.lower(), api_n)
        norm_cols: list[str] = []
        for c in cols:
            cs = str(c).strip()
            if cs.lower().endswith("__c") and "." not in cs:
                exact = field_map.get(cs.lower(), cs)
                norm_cols.append(f"{report_type}.{exact}")
            else:
                norm_cols.append(cs)
        cols = norm_cols
    if report_filters:
        norm_filters: list[dict[str, Any]] = []
        for flt in report_filters:
            fcopy = dict(flt)
            col_s = str(fcopy.get("column") or "").strip()
            if col_s.lower().endswith("__c") and "." not in col_s:
                fcopy["column"] = f"{report_type}.{col_s}"
            norm_filters.append(fcopy)
        report_filters = norm_filters
    fmt = "SUMMARY" if group_by.strip() else (report_format or "TABULAR").upper()
    if fmt == "SUMMARY" and group_by.strip():
        grp_low = group_by.strip().lower()
        cols = [c for c in cols if str(c).strip().lower() != grp_low]
    meta: dict[str, Any] = {
        "name": name.strip()[:40],
        "reportType": {"type": report_type.strip()},
        "reportFormat": fmt,
        "detailColumns": cols,
    }
    if fmt == "SUMMARY" and group_by.strip():
        meta["groupingsDown"] = [{"name": group_by.strip(), "sortOrder": "Asc", "dateGranularity": "None"}]
        if report_type == "Opportunity":
            meta["aggregates"] = ["s!AMOUNT", "RowCount"]
    if standard_date_column.strip() or standard_date_duration.strip():
        sdf: dict[str, Any] = {}
        if standard_date_column.strip():
            sdf["column"] = standard_date_column.strip()
        if standard_date_duration.strip():
            dur = standard_date_duration.strip().upper()
            sdf["durationValue"] = "CUSTOM" if dur == "ALL_TIME" else dur
        meta["standardDateFilter"] = sdf
    if report_filters:
        meta["reportFilters"] = report_filters
    if folder_id.strip():
        meta["folderId"] = folder_id.strip()
    res = _sf_request(org_id, "POST", f"/services/data/{_SF_API_VERSION}/analytics/reports", {"reportMetadata": meta})
    if not res.get("ok") and "is not one of the picklist choices" in str(res.get("error") or ""):
        # Salesforce Analytics REST API rejects some standard reportTypes (e.g. Activity); fall back to Metadata API
        import xml.etree.ElementTree as ET
        from xml.sax.saxutils import escape

        creds = _load_creds(org_id)
        if creds:
            base_url, token = creds
            dev_name = "".join(c if c.isalnum() or c == "_" else "_" for c in name.strip()[:35]).strip("_") or "AVTARA_Report"
            full_rep_name = f"unfiled$public/{dev_name}"
            col_xml = "".join(f"<columns><field>{escape(str(c))}</field></columns>" for c in cols)
            flt_xml = ""
            if report_filters:
                items_xml = "".join(
                    f"<criteriaItems><column>{escape(str(f.get('column') or ''))}</column>"
                    f"<isUnlocked>true</isUnlocked>"
                    f"<operator>{escape(str(f.get('operator') or 'equals'))}</operator>"
                    f"<value>{escape(str(f.get('value') or ''))}</value></criteriaItems>"
                    for f in report_filters
                )
                flt_xml = f"<filter>{items_xml}</filter>"
            date_col = standard_date_column.strip() or ("DUE_DATE" if "activity" in report_type.lower() else "CLOSE_DATE")
            grp_xml = ""
            rep_fmt_xml = "Tabular"
            if group_by.strip():
                rep_fmt_xml = "Summary"
                grp_xml = f"<groupingsDown><dateGranularity>Day</dateGranularity><field>{escape(group_by.strip())}</field><sortOrder>Asc</sortOrder></groupingsDown>"
            soap_body = f"""<?xml version="1.0" encoding="utf-8"?>
<env:Envelope xmlns:env="http://schemas.xmlsoap.org/soap/envelope/" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
  <env:Header><SessionHeader xmlns="http://soap.sforce.com/2006/04/metadata"><sessionId>{escape(token)}</sessionId></SessionHeader></env:Header>
  <env:Body>
    <createMetadata xmlns="http://soap.sforce.com/2006/04/metadata">
      <metadata xsi:type="Report">
        <fullName>{escape(full_rep_name)}</fullName>
        <name>{escape(name.strip()[:40])}</name>
        <reportType>{escape(report_type.strip())}</reportType>
        <format>{rep_fmt_xml}</format>
        {col_xml}
        {grp_xml}
        {flt_xml}
        <scope>organization</scope>
        <showDetails>true</showDetails>
        <timeFrameFilter><dateColumn>{escape(date_col)}</dateColumn><interval>INTERVAL_CUSTOM</interval></timeFrameFilter>
      </metadata>
    </createMetadata>
  </env:Body>
</env:Envelope>"""
            s_url = f"{base_url.rstrip('/')}/services/Soap/m/61.0"
            s_hdr = {"Content-Type": "text/xml; charset=UTF-8", "SOAPAction": '""'}
            s_resp = httpx.post(s_url, headers=s_hdr, content=soap_body.encode("utf-8"), timeout=20.0)
            if s_resp.status_code < 400:
                root = ET.fromstring(s_resp.text)
                succ = root.find(".//{http://soap.sforce.com/2006/04/metadata}success")
                if succ is not None and (succ.text or "").lower() == "true":
                    q_rep = sf_search_records(org_id, f"SELECT Id, Name FROM Report WHERE DeveloperName='{dev_name}' ORDER BY CreatedDate DESC LIMIT 1")
                    recs = (q_rep.get("data") or {}).get("records") or []
                    if recs:
                        return sf_run_report(org_id, recs[0]["Id"])
    return _compact_report_result(res)


def sf_update_report(
    org_id: str,
    report_id: str,
    name: str = "",
    standard_date_column: str = "",
    standard_date_duration: str = "",
    report_filters: list[dict[str, Any]] | None = None,
    group_by: str = "",
    columns: list[str] | None = None,
) -> dict[str, Any]:
    """Edit/update an existing Salesforce Report in place (PATCH) without creating a duplicate."""
    rid = report_id.strip()
    desc = _sf_request(org_id, "GET", f"/services/data/{_SF_API_VERSION}/analytics/reports/{rid}/describe")
    if not desc.get("ok"):
        return desc
    meta = dict((desc.get("data") or {}).get("reportMetadata") or {})
    if name.strip():
        meta["name"] = name.strip()
    if columns:
        meta["detailColumns"] = columns
    if group_by.strip():
        meta["reportFormat"] = "SUMMARY"
        meta["groupingsDown"] = [{"name": group_by.strip(), "sortOrder": "Asc", "dateGranularity": "None"}]
    if standard_date_column.strip() or standard_date_duration.strip():
        sdf = dict(meta.get("standardDateFilter") or {})
        if standard_date_column.strip():
            sdf["column"] = standard_date_column.strip()
        if standard_date_duration.strip():
            dur = standard_date_duration.strip().upper()
            if dur == "ALL_TIME":
                sdf["durationValue"] = "CUSTOM"
                sdf.pop("startDate", None)
                sdf.pop("endDate", None)
            else:
                sdf["durationValue"] = dur
        meta["standardDateFilter"] = sdf
    if report_filters is not None:
        meta["reportFilters"] = report_filters
    return _compact_report_result(
        _sf_request(
            org_id,
            "PATCH",
            f"/services/data/{_SF_API_VERSION}/analytics/reports/{rid}",
            {"reportMetadata": meta},
        )
    )


def sf_list_dashboards(org_id: str) -> dict[str, Any]:
    """List Salesforce Dashboards in the org."""
    return sf_search_records(org_id, "SELECT Id, Title, DeveloperName, FolderName FROM Dashboard ORDER BY LastModifiedDate DESC LIMIT 25")


def sf_get_dashboard(org_id: str, dashboard_id: str) -> dict[str, Any]:
    """Get a Salesforce Dashboard's components and data by ID."""
    return _sf_request(org_id, "GET", f"/services/data/{_SF_API_VERSION}/analytics/dashboards/{dashboard_id.strip()}")


def sf_create_dashboard(
    org_id: str,
    name: str,
    report_id: str,
    chart_type: str = "Column",
    title: str = "",
    folder_id: str = "",
) -> dict[str, Any]:
    """Create a new Salesforce Dashboard backed by a Report ID via Analytics REST API."""
    viz = chart_type.strip() or "Column"
    comp: dict[str, Any] = {
        "header": title.strip() or name.strip(),
        "reportId": report_id.strip(),
        "type": "Metric" if viz.lower() == "metric" else "Chart",
        "properties": {"visualizationType": viz},
    }
    payload: dict[str, Any] = {
        "name": name.strip(),
        "components": [comp],
        "layout": {"gridLayout": {"numColumns": 12, "rowHeight": 80, "components": [{"colspan": 6, "column": 0, "row": 0, "rowspan": 4}]}},
    }
    if folder_id.strip():
        payload["folderId"] = folder_id.strip()
    return _sf_request(org_id, "POST", f"/services/data/{_SF_API_VERSION}/analytics/dashboards", payload)


def sf_create_multi_component_dashboard(
    org_id: str,
    name: str,
    components: list[dict[str, Any]],
    folder_id: str = "",
) -> dict[str, Any]:
    """Create a multi-component Salesforce Dashboard with automatic 12-column grid layout."""
    if not components:
        return {"ok": False, "error": "At least one dashboard component is required."}
    sf_comps: list[dict[str, Any]] = []
    layout_comps: list[dict[str, int]] = []
    col_cursor = 0
    row_cursor = 0
    max_rowspan = 0
    for comp in components:
        viz = str(comp.get("chart_type") or "Column").strip()
        if viz.lower() == "table":
            viz = "FlexTable"
        rid = str(comp.get("report_id") or comp.get("reportId") or "").strip()
        colspan = max(3, min(12, int(comp.get("colspan") or (4 if viz.lower() == "metric" else 6))))
        rowspan = max(4, min(10, int(comp.get("rowspan") or (4 if viz.lower() == "metric" else 8))))
        if col_cursor + colspan > 12:
            col_cursor = 0
            row_cursor += max_rowspan or 8
            max_rowspan = 0

        props: dict[str, Any] = {
            "visualizationType": viz,
            "useReportChart": False,
            "aggregates": [{"name": str(comp.get("aggregate") or "RowCount")}],
        }
        if rid:
            rdesc = _sf_request(org_id, "GET", f"/services/data/{_SF_API_VERSION}/analytics/reports/{rid}/describe")
            rmeta = (rdesc.get("data") or {}).get("reportMetadata") or {}
            rfmt = str(rmeta.get("reportFormat") or "").upper()
            if rmeta and rfmt not in ("SUMMARY", "MATRIX"):
                return {
                    "ok": False,
                    "error": f"Dashboard component '{comp.get('header') or rid}' requires a SUMMARY or MATRIX report with groupings (report '{rid}' is {rfmt or 'TABULAR'}).",
                }
            if viz.lower() not in ("metric", "flextable", "table") and not str(comp.get("group_by") or "").strip():
                gdown = rmeta.get("groupingsDown") or []
                gacross = rmeta.get("groupingsAcross") or []
                grp_src = gdown or gacross
                if grp_src and isinstance(grp_src[0], dict):
                    grp_name = str(grp_src[0].get("name") or "")
                    if grp_name:
                        props["groupings"] = [{"name": grp_name, "sortOrder": "Asc"}]
        elif viz.lower() not in ("metric", "flextable", "table") and str(comp.get("group_by") or "").strip():
            props["groupings"] = [{"name": str(comp.get("group_by")).strip(), "sortOrder": "Asc"}]

        sf_comps.append(
            {
                "header": str(comp.get("header") or comp.get("title") or "Component").strip(),
                "reportId": rid,
                "type": "Report",
                "properties": props,
            }
        )
        layout_comps.append(
            {"colspan": colspan, "column": col_cursor, "row": row_cursor, "rowspan": rowspan}
        )
        col_cursor += colspan
        max_rowspan = max(max_rowspan, rowspan)

    resolved_folder = folder_id.strip()
    if not resolved_folder:
        fq = sf_search_records(org_id, "SELECT Id FROM Folder WHERE Type='Dashboard' LIMIT 1")
        frecs = (fq.get("data") or {}).get("records") or []
        if frecs:
            resolved_folder = str(frecs[0]["Id"])
        else:
            dq = sf_search_records(org_id, "SELECT FolderId FROM Dashboard LIMIT 1")
            drecs = (dq.get("data") or {}).get("records") or []
            if drecs:
                resolved_folder = str(drecs[0].get("FolderId") or "")

    payload: dict[str, Any] = {
        "name": name.strip()[:40],
        "components": sf_comps,
        "layout": {"gridLayout": True, "numColumns": 12, "rowHeight": 36, "components": layout_comps},
    }
    if resolved_folder:
        payload["folderId"] = resolved_folder
    res = _sf_request(org_id, "POST", f"/services/data/{_SF_API_VERSION}/analytics/dashboards", payload)
    if res.get("ok") and isinstance(res.get("data"), dict):
        did = res["data"].get("id") or ""
        st = get_salesforce_status(org_id)
        inst = (st.get("instance_url") or "").rstrip("/")
        if did and inst:
            res["dashboard_id"] = did
            res["dashboard_url"] = f"{inst}/lightning/r/Dashboard/{did}/view"
    return res


# --- Salesforce Developer Tools (Tooling API: Apex, Triggers, LWC, Debug Logs) ---
def sf_tooling_query(org_id: str, soql: str) -> dict[str, Any]:
    """Run a Salesforce Tooling API SOQL query (e.g. ApexClass, ApexTrigger, ValidationRule, ApexLog)."""
    q = quote(soql.strip(), safe="")
    return _sf_request(org_id, "GET", f"/services/data/{_SF_API_VERSION}/tooling/query?q={q}")


def sf_list_apex_code(org_id: str, kind: str = "ApexClass", name_filter: str = "") -> dict[str, Any]:
    """List ApexClass, ApexTrigger, or LightningComponentBundle metadata in Salesforce."""
    allowed = {"ApexClass", "ApexTrigger", "LightningComponentBundle"}
    obj = kind if kind in allowed else "ApexClass"
    cols = "Id, DeveloperName, ApiVersion" if obj == "LightningComponentBundle" else "Id, Name, Status, ApiVersion, LengthWithoutComments"
    name_col = "DeveloperName" if obj == "LightningComponentBundle" else "Name"
    where = f" WHERE {name_col} LIKE '%{name_filter.strip()}%'" if name_filter.strip() else ""
    return sf_tooling_query(org_id, f"SELECT {cols} FROM {obj}{where} ORDER BY {name_col} ASC LIMIT 30")


def sf_read_apex_source(org_id: str, name: str, kind: str = "ApexClass") -> dict[str, Any]:
    """Read the source code Body of an ApexClass or ApexTrigger by exact Name."""
    obj = "ApexTrigger" if kind == "ApexTrigger" else "ApexClass"
    safe_name = name.strip().replace("'", "\\'")
    return sf_tooling_query(org_id, f"SELECT Id, Name, ApiVersion, Status, Body FROM {obj} WHERE Name = '{safe_name}' LIMIT 1")


def sf_get_debug_logs(org_id: str, limit: int = 10) -> dict[str, Any]:
    """List recent Salesforce ApexLog debug logs."""
    lim = max(1, min(int(limit), 25))
    return sf_tooling_query(
        org_id,
        f"SELECT Id, Application, DurationMilliseconds, Operation, Status, StartTime, LogLength FROM ApexLog ORDER BY StartTime DESC LIMIT {lim}",
    )


def sf_run_anonymous_apex(org_id: str, apex_code: str) -> dict[str, Any]:
    """Execute Anonymous Apex in Salesforce via Tooling API and return compile/execution status."""
    encoded = quote(apex_code.strip(), safe="")
    return _sf_request(org_id, "GET", f"/services/data/{_SF_API_VERSION}/tooling/executeAnonymous?anonymousBody={encoded}")


def sf_create_apex_class(org_id: str, name: str, body: str, api_version: float = 61.0) -> dict[str, Any]:
    """Create a new ApexClass in Salesforce (Developer Edition / Sandbox) via Tooling API."""
    return _sf_request(
        org_id,
        "POST",
        f"/services/data/{_SF_API_VERSION}/tooling/sobjects/ApexClass",
        {"Name": name.strip(), "Body": body, "ApiVersion": api_version},
    )


def sf_create_apex_trigger(
    org_id: str,
    name: str,
    table_enum_or_id: str,
    body: str,
    api_version: float = 61.0,
) -> dict[str, Any]:
    """Create a new ApexTrigger on an object (e.g. 'Lead', 'Opportunity') via Tooling API."""
    return _sf_request(
        org_id,
        "POST",
        f"/services/data/{_SF_API_VERSION}/tooling/sobjects/ApexTrigger",
        {
            "Name": name.strip(),
            "TableEnumOrId": table_enum_or_id.strip(),
            "Body": body,
            "ApiVersion": api_version,
        },
    )


def sf_update_apex_code(org_id: str, name: str, body: str, kind: str = "ApexTrigger") -> dict[str, Any]:
    """Update an ex
    isting ApexClass or ApexTrigger in place via Tooling MetadataContainer (One-Trigger-Per-Object)."""
    existing = sf_read_apex_source(org_id, name, kind=kind)
    if not existing.get("ok"):
        return existing
    recs = (existing.get("data") or {}).get("records") or []
    if not recs:
        return {"ok": False, "connected": True, "error": f"{kind} '{name}' not found."}
    entity_id = recs[0]["Id"]

    cont = _sf_request(
        org_id,
        "POST",
        f"/services/data/{_SF_API_VERSION}/tooling/sobjects/MetadataContainer",
        {"Name": f"AVTARA_{name[:20]}_{int(datetime.now(timezone.utc).timestamp())}"},
    )
    if not cont.get("ok"):
        return cont
    cont_id = (cont.get("data") or {}).get("id")

    member_obj = "ApexTriggerMember" if kind == "ApexTrigger" else "ApexClassMember"
    mem = _sf_request(
        org_id,
        "POST",
        f"/services/data/{_SF_API_VERSION}/tooling/sobjects/{member_obj}",
        {"MetadataContainerId": cont_id, "ContentEntityId": entity_id, "Body": body},
    )
    if not mem.get("ok"):
        return mem

    deploy = _sf_request(
        org_id,
        "POST",
        f"/services/data/{_SF_API_VERSION}/tooling/sobjects/ContainerAsyncRequest",
        {"MetadataContainerId": cont_id, "IsCheckOnly": False},
    )
    return {"ok": deploy.get("ok", False), "connected": True, "updated": name, "kind": kind, "deploy": deploy.get("data")}


def sf_list_flows(org_id: str) -> dict[str, Any]:
    """List existing Salesforce Flows in the org."""
    return sf_search_records(
        org_id,
        "SELECT Id, ApiName, Label, ProcessType, TriggerType, IsActive FROM FlowDefinitionView ORDER BY LastModifiedDate DESC LIMIT 25",
    )


def _deploy_flow_version(
    org_id: str,
    flow_api_name: str,
    meta: dict[str, Any],
    activate: bool = True,
) -> dict[str, Any]:
    """Create Flow or deploy a new active version on the SAME FlowDefinition if it already exists."""
    clean_api = "".join(c if c.isalnum() or c == "_" else "_" for c in flow_api_name.strip()).strip("_") or "AVTARA_Flow"
    safe = clean_api.replace("'", "\\'")
    existing = sf_tooling_query(
        org_id,
        f"SELECT Id, DefinitionId, VersionNumber, Status FROM Flow WHERE Definition.DeveloperName = '{safe}' ORDER BY VersionNumber DESC LIMIT 1",
    )
    recs = ((existing.get("data") or {}).get("records") or []) if existing.get("ok") else []

    if not recs:
        return _sf_request(
            org_id,
            "POST",
            f"/services/data/{_SF_API_VERSION}/tooling/sobjects/Flow",
            {"FullName": clean_api, "Metadata": meta},
        )

    latest = recs[0]
    def_id = latest.get("DefinitionId")
    cur_ver = int(latest.get("VersionNumber") or 1)
    next_ver = cur_ver + 1

    # Always deploy as the next version on the SAME Flow (FullName: ApiName-N)
    res = _sf_request(
        org_id,
        "POST",
        f"/services/data/{_SF_API_VERSION}/tooling/sobjects/Flow",
        {"FullName": f"{clean_api}-{next_ver}", "Metadata": meta},
    )
    if not res.get("ok"):
        # Fallback: try plain FullName if org rejects -N suffix
        res = _sf_request(
            org_id,
            "POST",
            f"/services/data/{_SF_API_VERSION}/tooling/sobjects/Flow",
            {"FullName": clean_api, "Metadata": meta},
        )
    if res.get("ok") and activate and def_id:
        _sf_request(
            org_id,
            "PATCH",
            f"/services/data/{_SF_API_VERSION}/tooling/sobjects/FlowDefinition/{def_id}",
            {"Metadata": {"activeVersionNumber": next_ver}},
        )
    if res.get("ok"):
        res["flow_api_name"] = clean_api
        res["version"] = next_ver
    return res


def sf_create_record_triggered_flow(
    org_id: str,
    flow_api_name: str,
    label: str,
    object_name: str,
    condition_field: str,
    condition_value: str,
    update_field: str,
    update_value: str,
    record_trigger_type: str = "CreateAndUpdate",
    activate: bool = True,
) -> dict[str, Any]:
    """Create a Salesforce Before-Save Record-Triggered Flow via Tooling API."""
    clean_api = "".join(c if c.isalnum() or c == "_" else "_" for c in flow_api_name.strip()).strip("_") or "AVTARA_Auto_Flow"
    meta: dict[str, Any] = {
        "apiVersion": 61.0,
        "label": label.strip() or clean_api,
        "processType": "AutoLaunchedFlow",
        "status": "Active" if activate else "Draft",
        "start": {
            "locationX": 50,
            "locationY": 0,
            "object": object_name.strip(),
            "recordTriggerType": record_trigger_type,
            "triggerType": "RecordBeforeSave",
            "filterLogic": "and",
            "filters": [
                {
                    "field": condition_field.strip(),
                    "operator": "EqualTo",
                    "value": {"stringValue": condition_value},
                }
            ],
            "connector": {"targetReference": "Set_Field_Values"},
        },
        "recordUpdates": [
            {
                "name": "Set_Field_Values",
                "label": f"Set {update_field.strip()}",
                "locationX": 176,
                "locationY": 287,
                "inputAssignments": [
                    {
                        "field": update_field.strip(),
                        "value": {"stringValue": update_value},
                    }
                ],
                "inputReference": "$Record",
            }
        ],
    }
    return _deploy_flow_version(org_id, clean_api, meta, activate=activate)


def sf_get_flow_metadata(org_id: str, flow_api_name: str) -> dict[str, Any]:
    """Fetch the latest version's full Flow Metadata JSON for inspecting or editing any Flow."""
    safe = flow_api_name.strip().replace("'", "\\'")
    res = sf_tooling_query(
        org_id,
        f"SELECT Id, VersionNumber, Status, Metadata FROM Flow WHERE Definition.DeveloperName = '{safe}' ORDER BY VersionNumber DESC LIMIT 1",
    )
    if not res.get("ok"):
        return res
    recs = (res.get("data") or {}).get("records") or []
    if not recs:
        return {"ok": False, "connected": True, "error": f"Flow '{flow_api_name}' not found."}
    return {"ok": True, "connected": True, "flow": recs[0]}


def sf_create_flow_advanced(
    org_id: str,
    flow_api_name: str,
    metadata: dict[str, Any],
    activate: bool = True,
) -> dict[str, Any]:
    """Create or deploy a new Flow version with ANY Salesforce Flow elements (decisions, recordLookups, recordCreates, recordUpdates, recordDeletes, actionCalls, assignments, loops, scheduledPaths, screens, variables, formulas)."""
    clean_api = "".join(c if c.isalnum() or c == "_" else "_" for c in flow_api_name.strip()).strip("_") or "AVTARA_Custom_Flow"
    meta = dict(metadata or {})
    start_obj = dict(meta.get("start") or {})
    for k in ("recordTriggerType", "triggerType", "object"):
        if k in meta:
            val = meta.pop(k)
            start_obj.setdefault(k, val)
    if start_obj:
        if not start_obj.get("connector") and not start_obj.get("scheduledPaths"):
            first_target = ""
            for key in ("decisions", "recordLookups", "recordUpdates", "recordCreates", "actionCalls", "assignments", "screens"):
                items = meta.get(key)
                if isinstance(items, list) and items and isinstance(items[0], dict) and items[0].get("name"):
                    first_target = str(items[0]["name"])
                    break
            if not first_target:
                return {
                    "ok": False,
                    "error": "Flow has no elements connected to Start. Provide decisions/recordUpdates/recordCreates/actionCalls or use sf_create_after_save_task_flow / sf_create_record_triggered_flow.",
                }
            start_obj["connector"] = {"targetReference": first_target}
        meta["start"] = start_obj
    meta.setdefault("apiVersion", 61.0)
    meta.setdefault("label", clean_api.replace("_", " "))
    meta.setdefault("processType", "AutoLaunchedFlow")
    meta["status"] = "Active" if activate else meta.get("status", "Draft")
    return _deploy_flow_version(org_id, clean_api, meta, activate=activate)


def sf_rest_api(
    org_id: str,
    method: str,
    path: str,
    body: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Call any Salesforce REST or Tooling API endpoint (path must start with /services/data/)."""
    clean_method = (method or "GET").strip().upper()
    if clean_method not in {"GET", "POST", "PATCH", "DELETE"}:
        return {"ok": False, "error": f"Unsupported HTTP method: {clean_method}"}
    clean_path = path.strip()
    if not clean_path.startswith("/services/data/"):
        return {"ok": False, "error": "path must start with /services/data/ (e.g. /services/data/v61.0/sobjects/...)"}
    if clean_method == "DELETE":
        from .guardrails import evaluate_guardrail

        gr = evaluate_guardrail(org_id, "sf_rest_delete", clean_path, method="DELETE")
        if not gr["allowed"]:
            return {"ok": False, "blocked": True, "error": gr["violations"][0], "guardrail": gr}
    return _sf_request(org_id, clean_method, clean_path, body)


def sf_create_custom_object(
    org_id: str,
    object_api_name: str,
    label: str,
    plural_label: str = "",
    name_field_label: str = "Name",
    name_field_type: str = "Text",
    display_format: str = "",
    sharing_model: str = "ReadWrite",
    description: str = "",
) -> dict[str, Any]:
    """Create a CustomObject in Salesforce via Metadata API (SOAP createMetadata)."""
    import xml.etree.ElementTree as ET
    from xml.sax.saxutils import escape

    creds = _load_creds(org_id)
    if not creds:
        return {"ok": False, "connected": False, "error": "Salesforce is not connected."}
    base_url, token = creds
    raw_api = "".join(c if c.isalnum() or c == "_" else "_" for c in (object_api_name or label).strip()).strip("_")
    if not raw_api.endswith("__c"):
        raw_api = f"{raw_api}__c"
    lbl = (label or raw_api.removesuffix("__c")).strip()
    plbl = (plural_label or f"{lbl}s").strip()
    nf_type = "AutoNumber" if str(name_field_type).lower() == "autonumber" else "Text"
    nf_fmt = f"<displayFormat>{escape(display_format or 'REC-{0000}')}</displayFormat>" if nf_type == "AutoNumber" else ""

    soap_body = f"""<?xml version="1.0" encoding="utf-8"?>
<env:Envelope xmlns:env="http://schemas.xmlsoap.org/soap/envelope/" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
  <env:Header>
    <SessionHeader xmlns="http://soap.sforce.com/2006/04/metadata">
      <sessionId>{escape(token)}</sessionId>
    </SessionHeader>
  </env:Header>
  <env:Body>
    <createMetadata xmlns="http://soap.sforce.com/2006/04/metadata">
      <metadata xsi:type="CustomObject">
        <fullName>{escape(raw_api)}</fullName>
        <label>{escape(lbl)}</label>
        <pluralLabel>{escape(plbl)}</pluralLabel>
        <description>{escape(description or f'Created by AVTARA Alex')}</description>
        <deploymentStatus>Deployed</deploymentStatus>
        <sharingModel>{escape(sharing_model or 'ReadWrite')}</sharingModel>
        <nameField>
          <type>{nf_type}</type>
          <label>{escape(name_field_label or f'{lbl} Name')}</label>
          {nf_fmt}
        </nameField>
      </metadata>
    </createMetadata>
  </env:Body>
</env:Envelope>"""

    url = f"{base_url.rstrip('/')}/services/Soap/m/61.0"
    headers = {"Content-Type": "text/xml; charset=UTF-8", "SOAPAction": '""'}
    resp = httpx.post(url, headers=headers, content=soap_body.encode("utf-8"), timeout=20.0)
    if resp.status_code == 401 or "INVALID_SESSION_ID" in resp.text:
        new_tok = _refresh_sf_access_token(org_id)
        if new_tok:
            soap_body = soap_body.replace(escape(token), escape(new_tok))
            resp = httpx.post(url, headers=headers, content=soap_body.encode("utf-8"), timeout=20.0)
    if resp.status_code >= 400:
        return {"ok": False, "connected": True, "status": resp.status_code, "error": resp.text[:400]}
    try:
        root = ET.fromstring(resp.text)
        success_el = root.find(".//{http://soap.sforce.com/2006/04/metadata}success")
        full_el = root.find(".//{http://soap.sforce.com/2006/04/metadata}fullName")
        msg_el = root.find(".//{http://soap.sforce.com/2006/04/metadata}message")
        ok = success_el is not None and (success_el.text or "").lower() == "true"
        if not ok:
            return {"ok": False, "connected": True, "error": (msg_el.text if msg_el is not None else resp.text[:300])}
        return {"ok": True, "connected": True, "data": {"id": full_el.text if full_el is not None else raw_api, "fullName": raw_api}}
    except Exception as exc:
        return {"ok": False, "connected": True, "error": str(exc)}


def sf_create_custom_field(
    org_id: str,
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
) -> dict[str, Any]:
    """Create a CustomField (Text, Picklist, Formula, Number, Checkbox, Date, etc.) via Salesforce Tooling API."""
    obj = (object_api_name or "Lead").strip()
    raw_api = "".join(c if c.isalnum() or c == "_" else "_" for c in (field_api_name or field_label).strip()).strip("_")
    if not raw_api.endswith("__c"):
        raw_api = f"{raw_api}__c"
    full_name = f"{obj}.{raw_api}"
    ftype = (field_type or "Text").strip()
    meta: dict[str, Any] = {
        "label": (field_label or raw_api.removesuffix("__c")).strip(),
        "description": description or f"Created by AVTARA Alex on {obj}",
    }
    if ftype.lower() == "formula" or formula.strip():
        meta["type"] = (formula_return_type or "Text").strip()
        meta["formula"] = formula.strip()
        meta["formulaTreatBlanksAs"] = "BlankAsZero"
    elif ftype.lower() == "picklist":
        vals = [v.strip() for v in (picklist_values or "").split(",") if v.strip()]
        meta["type"] = "Picklist"
        meta["valueSet"] = {
            "restricted": False,
            "valueSetDefinition": {
                "sorted": False,
                "value": [
                    {"fullName": v, "label": v, "default": idx == 0}
                    for idx, v in enumerate(vals or ["Default"])
                ],
            },
        }
    elif ftype.lower() in ("number", "currency", "percent"):
        meta["type"] = ftype.capitalize()
        meta["precision"] = 18
        meta["scale"] = 2
        meta["required"] = bool(required)
    elif ftype.lower() == "checkbox":
        meta["type"] = "Checkbox"
        meta["defaultValue"] = "false"
    elif ftype.lower() == "longtextarea":
        meta["type"] = "LongTextArea"
        meta["length"] = max(256, int(length or 32768))
        meta["visibleLines"] = 3
    elif ftype.lower() in ("date", "datetime", "email", "phone", "url", "textarea"):
        type_map = {"date": "Date", "datetime": "DateTime", "email": "Email", "phone": "Phone", "url": "Url", "textarea": "TextArea"}
        meta["type"] = type_map[ftype.lower()]
        meta["required"] = bool(required)
    else:
        meta["type"] = "Text"
        meta["length"] = min(255, max(1, int(length or 255)))
        meta["required"] = bool(required)
    res = _sf_request(
        org_id,
        "POST",
        "/services/data/v61.0/tooling/sobjects/CustomField",
        {"FullName": full_name, "Metadata": meta},
    )
    if res.get("ok") and not meta.get("required"):
        # Grant Field-Level Security (Read/Edit) to System Administrator so describe/SOQL/Reports see it immediately
        try:
            ps = _sf_request(
                org_id,
                "GET",
                "/services/data/v61.0/query?q=SELECT+Id+FROM+PermissionSet+WHERE+IsOwnedByProfile=true+AND+Profile.Name='System+Administrator'+LIMIT+1",
            )
            recs = (ps.get("data") or {}).get("records") or []
            if recs:
                _sf_request(
                    org_id,
                    "POST",
                    "/services/data/v61.0/sobjects/FieldPermissions",
                    {
                        "ParentId": recs[0]["Id"],
                        "SobjectType": obj,
                        "Field": full_name,
                        "PermissionsRead": True,
                        "PermissionsEdit": True,
                    },
                )
        except Exception:
            pass
    return res


def sf_create_scheduled_followup_flow(
    org_id: str,
    flow_api_name: str,
    label: str,
    object_name: str = "Lead",
    day_offsets: list[int] | None = None,
    stop_statuses: list[str] | None = None,
    activate: bool = True,
) -> dict[str, Any]:
    """Create an After-Save Record-Triggered Flow with Scheduled Paths (e.g. Day 1, 3, 7) and Status stop Decisions."""
    days = [int(d) for d in (day_offsets or [1, 3, 7]) if int(d) > 0]
    stops = [s.strip() for s in (stop_statuses or ["Qualified", "Closed - Converted"]) if s.strip()]
    clean_api = "".join(c if c.isalnum() or c == "_" else "_" for c in flow_api_name.strip()).strip("_") or "AVTARA_FollowUp_Schedule"

    scheduled_paths: list[dict[str, Any]] = []
    decisions: list[dict[str, Any]] = []
    record_creates: list[dict[str, Any]] = []

    for idx, day in enumerate(days):
        dec_name = f"Check_Status_Day_{day}"
        task_name = f"Create_Task_Day_{day}"
        path_name = f"Day_{day}_FollowUp"

        scheduled_paths.append(
            {
                "name": path_name,
                "label": f"Day {day} Follow-Up",
                "offsetNumber": day,
                "offsetUnit": "Days",
                "timeSource": "RecordField",
                "recordField": "CreatedDate",
                "pathType": "AsyncAfterCommit",
                "connector": {"targetReference": dec_name},
            }
        )

        conditions = [
            {
                "leftValueReference": "$Record.Status",
                "operator": "NotEqualTo",
                "rightValue": {"stringValue": st},
            }
            for st in stops
        ]
        if object_name.strip().lower() == "lead":
            conditions.append(
                {
                    "leftValueReference": "$Record.IsConverted",
                    "operator": "EqualTo",
                    "rightValue": {"booleanValue": False},
                }
            )

        decisions.append(
            {
                "name": dec_name,
                "label": f"Continue Day {day}?",
                "locationX": 250 + idx * 220,
                "locationY": 250,
                "defaultConnectorLabel": "Stop (Qualified/Converted)",
                "rules": [
                    {
                        "name": f"Send_Day_{day}",
                        "label": "Still Active",
                        "conditionLogic": "and",
                        "conditions": conditions,
                        "connector": {"targetReference": task_name},
                    }
                ],
            }
        )

        record_creates.append(
            {
                "name": task_name,
                "label": f"Day {day} Follow-Up Task",
                "locationX": 250 + idx * 220,
                "locationY": 400,
                "object": "Task",
                "inputAssignments": [
                    {"field": "Subject", "value": {"stringValue": f"Day {day} Lead Follow-Up"}},
                    {"field": "Status", "value": {"stringValue": "Not Started"}},
                    {"field": "Priority", "value": {"stringValue": "Normal"}},
                    {"field": "WhoId", "value": {"elementReference": "$Record.Id"}},
                ],
            }
        )

    meta: dict[str, Any] = {
        "apiVersion": 61.0,
        "label": label.strip() or clean_api,
        "processType": "AutoLaunchedFlow",
        "status": "Active" if activate else "Draft",
        "start": {
            "locationX": 50,
            "locationY": 0,
            "object": object_name.strip(),
            "recordTriggerType": "Create",
            "triggerType": "RecordAfterSave",
            "scheduledPaths": scheduled_paths,
        },
        "decisions": decisions,
        "recordCreates": record_creates,
    }
    return _deploy_flow_version(org_id, clean_api, meta, activate=activate)


def sf_create_after_save_task_flow(
    org_id: str,
    flow_api_name: str,
    label: str,
    object_name: str = "Opportunity",
    criteria_conditions: list[dict[str, Any]] | None = None,
    task_subject: str = "Follow Up - Opportunity",
    due_date_field: str = "Next_Follow_Up_Date__c",
    owner_field: str = "OwnerId",
    relate_field: str = "Id",
    record_trigger_type: str = "CreateAndUpdate",
    activate: bool = True,
) -> dict[str, Any]:
    """Create and activate an After-Save Record-Triggered Flow that checks criteria and creates a related Task."""
    clean_api = "".join(c if c.isalnum() or c == "_" else "_" for c in flow_api_name.strip()).strip("_") or "Auto_Follow_Up_Task_Flow"
    obj = object_name.strip() or "Opportunity"
    conds = criteria_conditions or [
        {"field": "Amount", "operator": "GreaterThan", "value": 500000, "value_type": "number"},
        {"field": "Follow_Up_Required__c", "operator": "EqualTo", "value": True, "value_type": "boolean"},
    ]

    flow_conds: list[dict[str, Any]] = []
    for c in conds:
        val = c.get("value")
        vtype = str(c.get("value_type") or "").lower()
        if vtype == "boolean" or isinstance(val, bool):
            right_val = {"booleanValue": bool(val)}
        elif vtype == "number" or isinstance(val, (int, float)):
            right_val = {"numberValue": float(val)}
        else:
            right_val = {"stringValue": str(val)}
        flow_conds.append(
            {
                "leftValueReference": f"$Record.{str(c['field']).strip()}",
                "operator": str(c.get("operator") or "EqualTo"),
                "rightValue": right_val,
            }
        )

    input_assignments = [
        {"field": "Subject", "value": {"stringValue": task_subject}},
        {"field": "Status", "value": {"stringValue": "Not Started"}},
        {"field": "Priority", "value": {"stringValue": "High"}},
        {"field": "OwnerId", "value": {"elementReference": f"$Record.{owner_field}"}},
    ]
    if due_date_field.strip():
        input_assignments.append({"field": "ActivityDate", "value": {"elementReference": f"$Record.{due_date_field.strip()}"}})
    if obj.lower() in ("lead", "contact"):
        input_assignments.append({"field": "WhoId", "value": {"elementReference": f"$Record.{relate_field}"}})
    else:
        input_assignments.append({"field": "WhatId", "value": {"elementReference": f"$Record.{relate_field}"}})

    meta: dict[str, Any] = {
        "apiVersion": 61.0,
        "label": label.strip() or clean_api,
        "processType": "AutoLaunchedFlow",
        "status": "Active" if activate else "Draft",
        "start": {
            "locationX": 50,
            "locationY": 0,
            "object": obj,
            "recordTriggerType": record_trigger_type,
            "triggerType": "RecordAfterSave",
            "connector": {"targetReference": "Check_Criteria"},
        },
        "decisions": [
            {
                "name": "Check_Criteria",
                "label": "Check Follow-Up Criteria",
                "locationX": 176,
                "locationY": 323,
                "defaultConnectorLabel": "Criteria Not Met",
                "rules": [
                    {
                        "name": "Meets_Criteria",
                        "label": "Meets Criteria",
                        "conditionLogic": "and",
                        "conditions": flow_conds,
                        "doesRequireRecordChangedToMeetCriteria": True,
                        "connector": {"targetReference": "Create_Follow_Up_Task"},
                    }
                ],
            }
        ],
        "recordCreates": [
            {
                "name": "Create_Follow_Up_Task",
                "label": "Create Follow-Up Task",
                "locationX": 50,
                "locationY": 443,
                "object": "Task",
                "inputAssignments": input_assignments,
            }
        ],
    }
    return _deploy_flow_version(org_id, clean_api, meta, activate=activate)


def sf_delete_record(org_id: str, object_name: str, record_id: str) -> dict[str, Any]:
    """Delete a Salesforce record by object API name and ID (requires approval)."""
    obj = object_name.strip()
    rid = record_id.strip()
    res = _sf_request(org_id, "DELETE", f"/services/data/{_SF_API_VERSION}/sobjects/{obj}/{rid}")
    if not res.get("ok"):
        return res
    return {"ok": True, "deleted": True, "object": obj, "id": rid}


def sf_undelete_record(org_id: str, object_name: str, record_id: str) -> dict[str, Any]:
    """Undelete a Salesforce record from the Recycle Bin via Partner SOAP API (requires approval)."""
    import xml.etree.ElementTree as ET
    from xml.sax.saxutils import escape

    obj = object_name.strip()
    rid = record_id.strip()
    conn = _sf_get_row(org_id)
    if not conn:
        return {"ok": False, "connected": False, "error": "Salesforce is not connected for this organization."}
    inst = conn["instance_url"].rstrip("/")
    tok = decrypt_secret(conn["token_enc"])
    soap_body = f"""<?xml version="1.0" encoding="utf-8"?>
<env:Envelope xmlns:env="http://schemas.xmlsoap.org/soap/envelope/" xmlns:urn="urn:partner.soap.sforce.com">
  <env:Header>
    <urn:SessionHeader><urn:sessionId>{escape(tok)}</urn:sessionId></urn:SessionHeader>
  </env:Header>
  <env:Body>
    <urn:undelete>
      <urn:ids>{escape(rid)}</urn:ids>
    </urn:undelete>
  </env:Body>
</env:Envelope>"""
    r = httpx.post(
        f"{inst}/services/Soap/u/{_SF_API_VERSION.lstrip('v')}",
        headers={"Content-Type": "text/xml; charset=UTF-8", "SOAPAction": "undelete"},
        content=soap_body.encode("utf-8"),
        timeout=30.0,
    )
    if r.status_code >= 400:
        return {"ok": False, "status_code": r.status_code, "error": r.text[:400]}
    try:
        root = ET.fromstring(r.text)
        succ = root.find(".//{urn:partner.soap.sforce.com}success")
        if succ is not None and (succ.text or "").lower() == "true":
            return {"ok": True, "undeleted": True, "object": obj, "id": rid}
        msg_el = root.find(".//{urn:partner.soap.sforce.com}message")
        return {"ok": False, "error": msg_el.text if msg_el is not None else "Undelete failed"}
    except Exception as exc:
        return {"ok": False, "error": f"SOAP undelete parse error: {exc}"}


def sf_bulk_records(
    org_id: str,
    object_name: str,
    operation: str,
    records: list[dict[str, Any]] | None = None,
    record_ids: list[str] | None = None,
    all_or_none: bool = False,
) -> dict[str, Any]:
    """Bulk create, update, or delete Salesforce records via Composite SObjects API (requires approval)."""
    obj = object_name.strip()
    op = (operation or "").strip().lower()
    if op not in ("create", "update", "delete"):
        return {"ok": False, "error": f"Unsupported bulk operation '{operation}'. Use 'create', 'update', or 'delete'."}

    succeeded_ids: list[str] = []
    errors: list[dict[str, Any]] = []

    if op in ("create", "update"):
        rows = list(records or [])
        if not rows:
            return {"ok": False, "error": "records list cannot be empty for create/update."}
        method = "POST" if op == "create" else "PATCH"
        for i in range(0, len(rows), 200):
            batch = rows[i : i + 200]
            payload = {
                "allOrNone": bool(all_or_none),
                "records": [{"attributes": {"type": obj}, **dict(r)} for r in batch],
            }
            res = _sf_request(org_id, method, f"/services/data/{_SF_API_VERSION}/composite/sobjects", payload)
            if not res.get("ok"):
                return res
            items = res.get("data") if isinstance(res.get("data"), list) else (res.get("data") or {}).get("results") or []
            for item in items:
                if item.get("success"):
                    if item.get("id"):
                        succeeded_ids.append(str(item["id"]))
                else:
                    errors.append({"id": item.get("id"), "errors": item.get("errors")})
    else:
        ids = [str(x).strip() for x in (record_ids or []) if str(x).strip()]
        if not ids:
            return {"ok": False, "error": "record_ids list cannot be empty for delete."}
        for i in range(0, len(ids), 200):
            batch_ids = ids[i : i + 200]
            qs = urlencode({"ids": ",".join(batch_ids), "allOrNone": str(bool(all_or_none)).lower()})
            res = _sf_request(org_id, "DELETE", f"/services/data/{_SF_API_VERSION}/composite/sobjects?{qs}")
            if not res.get("ok"):
                return res
            items = res.get("data") if isinstance(res.get("data"), list) else (res.get("data") or {}).get("results") or []
            for item in items:
                if item.get("success"):
                    if item.get("id"):
                        succeeded_ids.append(str(item["id"]))
                else:
                    errors.append({"id": item.get("id"), "errors": item.get("errors")})

    return {
        "ok": len(errors) == 0,
        "operation": op,
        "object": obj,
        "succeeded_count": len(succeeded_ids),
        "error_count": len(errors),
        "ids": succeeded_ids,
        "errors": errors,
    }


def _build_lwc_meta_xml(
    api_version: float = 61.0,
    is_exposed: bool = True,
    targets: list[str] | None = None,
    master_label: str = "",
    description: str = "",
) -> str:
    """Generate a valid LightningComponentBundle .js-meta.xml with App/Experience Builder targets."""
    from xml.sax.saxutils import escape

    default_targets = [
        "lightning__AppPage",
        "lightning__RecordPage",
        "lightning__HomePage",
        "lightningCommunity__Page",
        "lightningCommunity__Default",
    ]
    target_list = targets if targets is not None else (default_targets if is_exposed else [])
    targets_xml = ""
    if target_list:
        inner = "\n".join(f"        <target>{escape(str(t).strip())}</target>" for t in target_list if str(t).strip())
        targets_xml = f"\n    <targets>\n{inner}\n    </targets>"
    label_xml = f"\n    <masterLabel>{escape(master_label)}</masterLabel>" if master_label.strip() else ""
    desc_xml = f"\n    <description>{escape(description)}</description>" if description.strip() else ""
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<LightningComponentBundle xmlns="http://soap.sforce.com/2006/04/metadata">\n'
        f"    <apiVersion>{api_version}</apiVersion>\n"
        f"    <isExposed>{'true' if is_exposed else 'false'}</isExposed>"
        f"{label_xml}{desc_xml}{targets_xml}\n"
        "</LightningComponentBundle>\n"
    )


def sf_deploy_lwc(
    org_id: str,
    component_name: str,
    html_body: str,
    js_body: str,
    meta_xml: str = "",
    targets: list[str] | None = None,
    is_exposed: bool = True,
    description: str = "",
    api_version: float = 61.0,
) -> dict[str, Any]:
    """Create or update a Lightning Web Component bundle (.html, .js, .js-meta.xml) via Tooling API."""
    cname = component_name.strip()
    if not cname or not cname[0].islower() or not all(ch.isalnum() for ch in cname):
        return {"ok": False, "error": "component_name must be camelCase alphanumeric starting with a lowercase letter."}
    resolved_meta = meta_xml.strip() or _build_lwc_meta_xml(
        api_version=api_version,
        is_exposed=is_exposed,
        targets=targets,
        master_label=cname,
        description=description,
    )

    q = sf_tooling_query(org_id, f"SELECT Id, DeveloperName FROM LightningComponentBundle WHERE DeveloperName='{cname}' LIMIT 1")
    existing = ((q.get("data") or {}).get("records") or []) if q.get("ok") else []
    if existing:
        bundle_id = str(existing[0]["Id"])
    else:
        b_res = _sf_request(
            org_id,
            "POST",
            f"/services/data/{_SF_API_VERSION}/tooling/sobjects/LightningComponentBundle",
            {
                "FullName": cname,
                "Metadata": {
                    "apiVersion": api_version,
                    "isExposed": bool(is_exposed),
                    "description": description or f"{cname} LWC deployed by AVTARA",
                },
            },
        )
        if not b_res.get("ok"):
            return b_res
        bundle_id = str((b_res.get("data") or {}).get("id") or "")

    existing_res = sf_tooling_query(
        org_id,
        f"SELECT Id, FilePath, Format FROM LightningComponentResource WHERE LightningComponentBundleId='{bundle_id}'",
    )
    by_path: dict[str, str] = {}
    if existing_res.get("ok"):
        for r in (existing_res.get("data") or {}).get("records") or []:
            if r.get("FilePath") and r.get("Id"):
                by_path[str(r["FilePath"])] = str(r["Id"])

    files = [
        (f"lwc/{cname}/{cname}.js", "js", js_body),
        (f"lwc/{cname}/{cname}.html", "html", html_body),
        (f"lwc/{cname}/{cname}.js-meta.xml", "xml", resolved_meta),
    ]
    deployed_resources: list[dict[str, Any]] = []
    for fpath, fmt, source in files:
        if fpath in by_path:
            rid = by_path[fpath]
            r_res = _sf_request(
                org_id,
                "PATCH",
                f"/services/data/{_SF_API_VERSION}/tooling/sobjects/LightningComponentResource/{rid}",
                {"Source": source},
            )
            if not r_res.get("ok"):
                return r_res
            deployed_resources.append({"id": rid, "filePath": fpath, "format": fmt, "action": "updated"})
        else:
            r_res = _sf_request(
                org_id,
                "POST",
                f"/services/data/{_SF_API_VERSION}/tooling/sobjects/LightningComponentResource",
                {
                    "LightningComponentBundleId": bundle_id,
                    "FilePath": fpath,
                    "Format": fmt,
                    "Source": source,
                },
            )
            if not r_res.get("ok"):
                return r_res
            deployed_resources.append(
                {"id": (r_res.get("data") or {}).get("id"), "filePath": fpath, "format": fmt, "action": "created"}
            )

    return {
        "ok": True,
        "id": bundle_id,
        "bundle_id": bundle_id,
        "component_name": cname,
        "is_exposed": bool(is_exposed),
        "targets": targets if targets is not None else (["lightning__AppPage", "lightning__RecordPage", "lightning__HomePage", "lightningCommunity__Page", "lightningCommunity__Default"] if is_exposed else []),
        "resources": deployed_resources,
    }


def sf_read_lwc(org_id: str, component_name: str) -> dict[str, Any]:
    """Read a deployed Lightning Web Component bundle and its source resources."""
    cname = component_name.strip()
    q = sf_tooling_query(
        org_id,
        f"SELECT Id, DeveloperName, ApiVersion, IsExposed, MasterLabel, Description FROM LightningComponentBundle WHERE DeveloperName='{cname}' LIMIT 1",
    )
    if not q.get("ok"):
        return q
    recs = (q.get("data") or {}).get("records") or []
    if not recs:
        return {"ok": False, "error": f"LightningComponentBundle '{cname}' not found."}
    bundle = recs[0]
    bid = str(bundle["Id"])
    res_q = sf_tooling_query(
        org_id,
        f"SELECT Id, FilePath, Format, Source FROM LightningComponentResource WHERE LightningComponentBundleId='{bid}'",
    )
    resources = ((res_q.get("data") or {}).get("records") or []) if res_q.get("ok") else []
    return {
        "ok": True,
        "bundle": bundle,
        "component_name": cname,
        "bundle_id": bid,
        "resources": [{"id": r.get("Id"), "filePath": r.get("FilePath"), "format": r.get("Format"), "source": r.get("Source")} for r in resources],
    }


def sf_delete_lwc(org_id: str, component_name: str) -> dict[str, Any]:
    """Delete an existing Lightning Web Component bundle by DeveloperName (requires approval)."""
    cname = component_name.strip()
    q = sf_tooling_query(org_id, f"SELECT Id FROM LightningComponentBundle WHERE DeveloperName='{cname}' LIMIT 1")
    if not q.get("ok"):
        return q
    recs = (q.get("data") or {}).get("records") or []
    if not recs:
        return {"ok": False, "error": f"LightningComponentBundle '{cname}' not found."}
    bid = str(recs[0]["Id"])
    d_res = _sf_request(org_id, "DELETE", f"/services/data/{_SF_API_VERSION}/tooling/sobjects/LightningComponentBundle/{bid}")
    if not d_res.get("ok"):
        return d_res
    return {"ok": True, "deleted": True, "bundle_id": bid, "component_name": cname}


def sf_run_apex_tests(
    org_id: str,
    class_names: list[str] | None = None,
    test_suite_names: list[str] | None = None,
    max_failed_tests: int = -1,
) -> dict[str, Any]:
    """Execute Apex unit tests synchronously via Tooling API and return pass/fail, coverage, and rollback guidance."""
    payload: dict[str, Any] = {"maxFailedTests": max_failed_tests}
    if class_names:
        payload["tests"] = [{"className": str(c).strip()} for c in class_names if str(c).strip()]
    if test_suite_names:
        payload["suiteNames"] = ",".join(str(s).strip() for s in test_suite_names if str(s).strip())
    if "tests" not in payload and "suiteNames" not in payload:
        return {"ok": False, "error": "Provide class_names or test_suite_names to run Apex tests."}

    res = _sf_request(org_id, "POST", f"/services/data/{_SF_API_VERSION}/tooling/runTestsSynchronous", payload)
    if not res.get("ok"):
        return res
    data = res.get("data") or {}
    failures = data.get("failures") or []
    successes = data.get("successes") or []
    coverage_items = []
    for cov in data.get("codeCoverage") or []:
        locs = int(cov.get("numLocations") or 0)
        uncovered = int(cov.get("numLocationsNotCovered") or 0)
        pct = round(((locs - uncovered) / locs) * 100.0, 2) if locs > 0 else 100.0
        coverage_items.append({"name": cov.get("name"), "numLocations": locs, "numLocationsNotCovered": uncovered, "coveragePercent": pct})
    out: dict[str, Any] = {
        "ok": len(failures) == 0,
        "num_tests_run": int(data.get("numTestsRun") or (len(failures) + len(successes))),
        "num_failures": len(failures),
        "failures": failures,
        "successes": successes,
        "code_coverage": coverage_items,
        "total_time_ms": data.get("totalTime"),
    }
    if failures:
        out["rollback_guidance"] = (
            "One or more Apex tests failed. Inspect failure stackTraces above, revert or patch the failing ApexClass/ApexTrigger "
            "via sf_update_apex_code, and re-run sf_run_apex_tests before promoting changes."
        )
    return out


def sf_get_apex_test_results(org_id: str, async_job_id: str = "") -> dict[str, Any]:
    """Retrieve ApexTestResult rows and ApexCodeCoverageAggregate metrics via Tooling API."""
    where = f" WHERE AsyncApexJobId='{async_job_id.strip()}'" if async_job_id.strip() else ""
    t_res = sf_tooling_query(
        org_id,
        f"SELECT Id, ApexClass.Name, MethodName, Outcome, Message, StackTrace, RunTime FROM ApexTestResult{where} ORDER BY SystemModstamp DESC LIMIT 50",
    )
    if not t_res.get("ok"):
        return t_res
    c_res = sf_tooling_query(
        org_id,
        "SELECT ApexClassOrTrigger.Name, NumLinesCovered, NumLinesUncovered FROM ApexCodeCoverageAggregate ORDER BY SystemModstamp DESC LIMIT 50",
    )
    cov_rows = []
    for row in ((c_res.get("data") or {}).get("records") or []) if c_res.get("ok") else []:
        covered = int(row.get("NumLinesCovered") or 0)
        uncovered = int(row.get("NumLinesUncovered") or 0)
        total = covered + uncovered
        cov_rows.append(
            {
                "name": (row.get("ApexClassOrTrigger") or {}).get("Name"),
                "numLinesCovered": covered,
                "numLinesUncovered": uncovered,
                "coveragePercent": round((covered / total) * 100.0, 2) if total > 0 else 100.0,
            }
        )
    return {
        "ok": True,
        "test_results": (t_res.get("data") or {}).get("records") or [],
        "code_coverage": cov_rows,
    }


# ---------------------------------------------------------------------------
# Server-side Write Role Check & Auditable Approval Gate (Defense-in-Depth)
# ---------------------------------------------------------------------------
import contextvars  # noqa: E402
import functools  # noqa: E402
import inspect  # noqa: E402

MUTATING_SF_TOOLS: frozenset[str] = frozenset(
    {
        "sf_create_lead",
        "sf_create_opportunity",
        "sf_update_opportunity_stage",
        "sf_update_record",
        "sf_log_meeting_task",
        "sf_delete_record",
        "sf_undelete_record",
        "sf_bulk_records",
        "sf_create_report",
        "sf_update_report",
        "sf_create_dashboard",
        "sf_create_multi_component_dashboard",
        "sf_create_apex_class",
        "sf_create_apex_trigger",
        "sf_update_apex_code",
        "sf_run_anonymous_apex",
        "sf_deploy_lwc",
        "sf_delete_lwc",
        "sf_create_record_triggered_flow",
        "sf_create_after_save_task_flow",
        "sf_create_flow_advanced",
        "sf_create_custom_object",
        "sf_create_custom_field",
        "sf_create_scheduled_followup_flow",
        "sf_create_email_flow",
        "sf_rest_api",
    }
)

_SF_ACTOR_CTX: contextvars.ContextVar[dict[str, str]] = contextvars.ContextVar(
    "_sf_actor_ctx", default={"role": "member", "actor": "system"}
)
_SF_APPROVED_EXEC_CTX: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "_sf_approved_exec_ctx", default=False
)
_RAW_SF_MUTATORS: dict[str, Any] = {}


def set_sf_actor_context(role: str, actor: str) -> contextvars.Token[dict[str, str]]:
    """Bind the authenticated caller role & actor identity for downstream Salesforce tool calls."""
    return _SF_ACTOR_CTX.set({"role": (role or "member").lower(), "actor": actor or "chat-user"})


def _verify_sf_write_read_after_write(
    org_id: str,
    tool_name: str,
    arguments: dict[str, Any],
    res: dict[str, Any],
) -> dict[str, Any]:
    """Perform a read-after-write check in Salesforce for mutating operations."""
    if not isinstance(res, dict) or not res.get("ok"):
        return res
    data = res.get("data") if isinstance(res.get("data"), dict) else {}
    rec_id = str(res.get("id") or data.get("id") or res.get("dashboard_id") or "").strip()

    try:
        if tool_name in ("sf_create_lead", "sf_create_opportunity", "sf_update_opportunity_stage", "sf_log_meeting_task"):
            sobj_map = {
                "sf_create_lead": "Lead",
                "sf_create_opportunity": "Opportunity",
                "sf_update_opportunity_stage": "Opportunity",
                "sf_log_meeting_task": "Task",
            }
            target_id = rec_id or str(arguments.get("opportunity_id") or "").strip()
            if target_id:
                chk = _sf_request(org_id, "GET", f"/services/data/{_SF_API_VERSION}/sobjects/{sobj_map[tool_name]}/{target_id}")
                if not chk.get("ok"):
                    return {**res, "ok": False, "verified_read": False, "error": f"Read-after-write check failed for {sobj_map[tool_name]} {target_id}."}
        elif tool_name == "sf_create_custom_field":
            obj = str(arguments.get("object_api_name") or "").strip()
            dev = str(arguments.get("field_api_name") or "").strip().removesuffix("__c")
            if obj and dev:
                chk = sf_tooling_query(org_id, f"SELECT Id FROM CustomField WHERE TableEnumOrId='{obj}' AND DeveloperName='{dev}'")
                if chk.get("ok") and not ((chk.get("data") or {}).get("records") or []):
                    return {**res, "ok": False, "verified_read": False, "error": f"Read-after-write check failed: CustomField {obj}.{dev}__c not found."}
        elif tool_name == "sf_create_custom_object":
            dev = str(arguments.get("object_api_name") or "").strip().removesuffix("__c")
            if dev:
                chk = sf_tooling_query(org_id, f"SELECT Id FROM CustomObject WHERE DeveloperName='{dev}'")
                if chk.get("ok") and not ((chk.get("data") or {}).get("records") or []):
                    return {**res, "ok": False, "verified_read": False, "error": f"Read-after-write check failed: CustomObject {dev}__c not found."}
        elif tool_name in (
            "sf_create_after_save_task_flow",
            "sf_create_record_triggered_flow",
            "sf_create_flow_advanced",
            "sf_create_email_flow",
            "sf_create_scheduled_followup_flow",
        ):
            fname = str(arguments.get("flow_api_name") or "").strip()
            if fname:
                chk = sf_search_records(org_id, f"SELECT Id, ApiName, IsActive FROM FlowDefinitionView WHERE ApiName='{fname}' LIMIT 1")
                recs = (chk.get("data") or {}).get("records") or []
                if chk.get("ok") and not recs:
                    return {**res, "ok": False, "verified_read": False, "error": f"Read-after-write check failed: Flow '{fname}' not found."}
                if recs and arguments.get("activate", True) and not recs[0].get("IsActive"):
                    return {**res, "ok": False, "verified_read": False, "error": f"Read-after-write check failed: Flow '{fname}' is not Active."}
        elif tool_name in ("sf_create_report", "sf_update_report") and rec_id:
            chk = _sf_request(org_id, "GET", f"/services/data/{_SF_API_VERSION}/analytics/reports/{rec_id}/describe")
            if not chk.get("ok"):
                return {**res, "ok": False, "verified_read": False, "error": f"Read-after-write check failed for Report {rec_id}."}
        elif tool_name in ("sf_create_dashboard", "sf_create_multi_component_dashboard") and rec_id:
            chk = _sf_request(org_id, "GET", f"/services/data/{_SF_API_VERSION}/analytics/dashboards/{rec_id}/describe")
            if not chk.get("ok"):
                return {**res, "ok": False, "verified_read": False, "error": f"Read-after-write check failed for Dashboard {rec_id}."}
        elif tool_name == "sf_delete_record":
            obj = str(arguments.get("object_name") or "").strip()
            rid = str(arguments.get("record_id") or "").strip()
            if obj and rid:
                chk = _sf_request(org_id, "GET", f"/services/data/{_SF_API_VERSION}/sobjects/{obj}/{rid}")
                if chk.get("ok"):
                    return {**res, "ok": False, "verified_read": False, "error": f"Read-after-write check failed: {obj} {rid} still exists after delete."}
        elif tool_name == "sf_undelete_record":
            obj = str(arguments.get("object_name") or "").strip()
            rid = str(arguments.get("record_id") or "").strip()
            if obj and rid:
                chk = _sf_request(org_id, "GET", f"/services/data/{_SF_API_VERSION}/sobjects/{obj}/{rid}")
                if not chk.get("ok"):
                    return {**res, "ok": False, "verified_read": False, "error": f"Read-after-write check failed: {obj} {rid} not accessible after undelete."}
        elif tool_name == "sf_bulk_records":
            obj = str(arguments.get("object_name") or "").strip()
            op = str(arguments.get("operation") or "").strip().lower()
            ids = res.get("ids") or []
            if obj and ids:
                first_id = str(ids[0]).strip()
                chk = _sf_request(org_id, "GET", f"/services/data/{_SF_API_VERSION}/sobjects/{obj}/{first_id}")
                if op in ("create", "update") and not chk.get("ok"):
                    return {**res, "ok": False, "verified_read": False, "error": f"Read-after-write check failed for bulk {op} {obj} {first_id}."}
                if op == "delete" and chk.get("ok"):
                    return {**res, "ok": False, "verified_read": False, "error": f"Read-after-write check failed: bulk-deleted {obj} {first_id} still exists."}
        elif tool_name == "sf_deploy_lwc":
            cname = str(arguments.get("component_name") or "").strip()
            if cname:
                chk = sf_read_lwc(org_id, cname)
                resources = chk.get("resources") or []
                paths = [str(r.get("filePath") or "") for r in resources]
                has_html = any(p.endswith(".html") for p in paths)
                has_js = any(p.endswith(".js") and not p.endswith(".js-meta.xml") for p in paths)
                has_meta = any(p.endswith(".js-meta.xml") for p in paths)
                if not chk.get("ok") or not (has_html and has_js and has_meta):
                    return {**res, "ok": False, "verified_read": False, "error": f"Read-after-write check failed: LWC '{cname}' bundle/resources incomplete."}
                if len(paths) != len(set(paths)):
                    return {**res, "ok": False, "verified_read": False, "error": f"Read-after-write check failed: LWC '{cname}' has duplicate resource paths."}
                if arguments.get("is_exposed", True):
                    meta_src = next((str(r.get("source") or "") for r in resources if str(r.get("filePath") or "").endswith(".js-meta.xml")), "")
                    if "<isExposed>true</isExposed>" not in meta_src:
                        return {**res, "ok": False, "verified_read": False, "error": f"Read-after-write check failed: LWC '{cname}' isExposed=true missing in .js-meta.xml."}
        elif tool_name == "sf_delete_lwc":
            cname = str(arguments.get("component_name") or "").strip()
            if cname:
                chk = sf_tooling_query(org_id, f"SELECT Id FROM LightningComponentBundle WHERE DeveloperName='{cname}' LIMIT 1")
                if chk.get("ok") and ((chk.get("data") or {}).get("records") or []):
                    return {**res, "ok": False, "verified_read": False, "error": f"Read-after-write check failed: LWC '{cname}' still exists after delete."}
        elif tool_name in ("sf_create_apex_class", "sf_create_apex_trigger", "sf_update_apex_code"):
            aname = str(arguments.get("name") or "").strip()
            kind = "ApexTrigger" if tool_name == "sf_create_apex_trigger" else str(arguments.get("kind") or "ApexClass")
            if aname:
                chk = sf_tooling_query(org_id, f"SELECT Id, Name, IsValid FROM {kind} WHERE Name='{aname}' LIMIT 1")
                recs = (chk.get("data") or {}).get("records") or []
                if chk.get("ok") and not recs:
                    return {**res, "ok": False, "verified_read": False, "error": f"Read-after-write check failed: {kind} '{aname}' not found."}
                if recs and recs[0].get("IsValid") is False:
                    return {**res, "ok": False, "verified_read": False, "error": f"Read-after-write check failed: {kind} '{aname}' failed compilation (IsValid=false)."}
        res["verified_read"] = True
    except Exception:
        pass
    return res


def execute_approved_sf_write(
    org_id: str,
    tool_name: str,
    arguments: dict[str, Any],
    *,
    actor: str = "admin",
    actor_role: str = "admin",
) -> dict[str, Any]:
    """Execute an allowlisted mutating Salesforce tool ONLY after owner/admin approval."""
    if (actor_role or "").lower() not in ("owner", "admin"):
        raise PermissionError("Only an organization owner or admin can execute approved Salesforce writes.")
    raw_fn = _RAW_SF_MUTATORS.get(tool_name)
    if raw_fn is None:
        raise ValueError(f"Unsupported or non-allowlisted Salesforce write tool: {tool_name}")
    token_actor = set_sf_actor_context(actor_role, actor)
    token_exec = _SF_APPROVED_EXEC_CTX.set(True)
    try:
        call_kwargs = dict(arguments or {})
        call_kwargs["org_id"] = org_id
        res = raw_fn(**call_kwargs)
        return _verify_sf_write_read_after_write(org_id, tool_name, call_kwargs, res)
    finally:
        _SF_APPROVED_EXEC_CTX.reset(token_exec)
        _SF_ACTOR_CTX.reset(token_actor)


def _wrap_mutating_sf_tool(name: str, fn: Any) -> Any:
    _RAW_SF_MUTATORS[name] = fn
    sig = inspect.signature(fn)

    @functools.wraps(fn)
    def _guarded(*args: Any, **kwargs: Any) -> dict[str, Any]:
        bound = sig.bind(*args, **kwargs)
        bound.apply_defaults()
        all_args = dict(bound.arguments)
        org_id = str(all_args.get("org_id") or "")

        # Read-only GET requests via sf_rest_api do not require write approval
        if name == "sf_rest_api" and str(all_args.get("method") or "GET").strip().upper() == "GET":
            return fn(*args, **kwargs)
        # Blocked destructive DELETE calls must fail guardrail check immediately before queuing approval
        if name == "sf_rest_api" and str(all_args.get("method") or "").strip().upper() == "DELETE":
            from .guardrails import evaluate_guardrail

            gr = evaluate_guardrail(org_id, "sf_rest_delete", str(all_args.get("path") or ""), method="DELETE")
            if not gr["allowed"]:
                return {"ok": False, "blocked": True, "error": gr["violations"][0], "guardrail": gr}

        if _SF_APPROVED_EXEC_CTX.get():
            return fn(*args, **kwargs)

        from .enterprise_connectors import propose_enterprise_write

        actor_info = _SF_ACTOR_CTX.get()
        actor = actor_info.get("actor") or "chat-user"
        actor_role = actor_info.get("role") or "member"
        clean_args = {k: v for k, v in all_args.items() if k != "org_id"}
        target_id = str(
            clean_args.get("opportunity_id")
            or clean_args.get("report_id")
            or clean_args.get("flow_api_name")
            or clean_args.get("name")
            or clean_args.get("field_api_name")
            or clean_args.get("object_name")
            or clean_args.get("path")
            or name
        )[:120]
        approval = propose_enterprise_write(
            org_id,
            system_key="salesforce",
            operation=name,
            target_id=target_id,
            summary=f"[{actor_role}] {name} ({target_id})",
            payload={"sf_tool": name, "arguments": clean_args, "actor_role": actor_role},
            requested_by=actor,
        )
        return {
            "ok": False,
            "pending_approval": True,
            "approval": approval,
            "error": (
                f"Approval required: Salesforce write '{name}' was queued as approval #{approval['id']} "
                "and requires an owner/admin to approve it before execution."
            ),
        }

    return _guarded


for _tool_name in sorted(MUTATING_SF_TOOLS):
    _orig = globals().get(_tool_name)
    if callable(_orig):
        globals()[_tool_name] = _wrap_mutating_sf_tool(_tool_name, _orig)


_SF_META_CACHE: dict[tuple[str, str], tuple[float, Any]] = {}
_SF_META_TTL = 600.0


def _sf_cached_meta(org_id: str, key: str, path: str) -> dict[str, Any]:
    import time

    now = time.monotonic()
    hit = _SF_META_CACHE.get((org_id, key))
    if hit and (now - hit[0]) < _SF_META_TTL:
        return hit[1]
    res = sf_rest_api(org_id, "GET", path)
    if res.get("ok") and isinstance(res.get("data"), dict):
        _SF_META_CACHE[(org_id, key)] = (now, res["data"])
        return res["data"]
    return {}


def sf_dynamic_chart_records(org_id: str, title: str, label: str) -> dict[str, Any]:
    """Dynamically resolve ANY Salesforce standard/custom SObject & field via Salesforce REST Describe API and fetch matching records."""
    import re

    clean_title = (title or "").strip()
    low_title = clean_title.lower()
    # Split "X by Y" so object matching focuses on the part before "by" and field matching on the part after "by"
    by_parts = re.split(r"\bby\b", low_title, maxsplit=1)
    obj_hint = by_parts[0].strip() if len(by_parts) > 1 else low_title
    field_hint = by_parts[1].strip() if len(by_parts) > 1 else low_title

    # 1. Discover all queryable SObjects from Salesforce standard /sobjects API
    global_meta = _sf_cached_meta(org_id, "__sobjects__", f"/services/data/{_SF_API_VERSION}/sobjects")
    sobjects = [s for s in (global_meta.get("sobjects") or []) if s.get("queryable")]
    if not sobjects:
        return {"ok": False, "source": "salesforce", "label": label, "error": "Could not load Salesforce SObjects metadata.", "columns": [], "rows": []}

    def _norm(txt: str) -> str:
        return re.sub(r"[^a-z0-9]+", " ", (txt or "").lower()).strip()

    norm_obj_hint = _norm(obj_hint)
    norm_full = _norm(low_title)
    if re.search(r"\b(opp|opps|deal|deals|pipeline)\b", norm_obj_hint):
        norm_obj_hint += " opportunity opportunities"

    best_obj: dict[str, Any] | None = None
    best_obj_score = 0
    for s in sobjects:
        name = str(s.get("name") or "")
        lbl = str(s.get("label") or "")
        plbl = str(s.get("labelPlural") or "")
        # Skip system/history/share/feed objects unless explicitly named
        if name.endswith(("History", "Share", "Feed", "ChangeEvent")) and name.lower() not in low_title:
            continue
        cands = {c for c in (_norm(name), _norm(lbl), _norm(plbl), _norm(name.removesuffix("__c"))) if c}
        score = 0
        for c in cands:
            if not c or len(c) < 3:
                continue
            if re.search(rf"\b{re.escape(c)}\b", norm_obj_hint):
                score = max(score, 100 + len(c))
            elif re.search(rf"\b{re.escape(c)}\b", norm_full):
                score = max(score, 50 + len(c))
        if score > best_obj_score:
            best_obj_score = score
            best_obj = s

    if not best_obj:
        best_obj = next((s for s in sobjects if s.get("name") == "Opportunity"), sobjects[0])
    sobject_name = str(best_obj["name"])

    # 2. Describe the resolved SObject via Salesforce standard /sobjects/{name}/describe API
    desc = _sf_cached_meta(org_id, sobject_name, f"/services/data/{_SF_API_VERSION}/sobjects/{sobject_name}/describe")
    fields = desc.get("fields") or []
    if not fields:
        return {"ok": False, "source": "salesforce", "label": label, "error": f"Could not describe {sobject_name}.", "columns": [], "rows": []}

    norm_field_hint = _norm(field_hint)
    filterable = [f for f in fields if f.get("filterable")]
    best_field: dict[str, Any] | None = None
    best_field_score = 0
    for f in filterable:
        fname = str(f.get("name") or "")
        flbl = str(f.get("label") or "")
        fbase = fname.removesuffix("__c")
        rel = str(f.get("relationshipName") or "")
        cands = {c for c in (_norm(fname), _norm(flbl), _norm(fbase), _norm(rel)) if c and len(c) >= 3}
        score = 0
        for c in cands:
            if c == norm_field_hint:
                score = max(score, 200 + len(c))
            elif re.search(rf"\b{re.escape(c)}\b", norm_field_hint):
                score = max(score, 120 + len(c))
            elif re.search(rf"\b{re.escape(c)}\b", norm_full):
                score = max(score, 40 + len(c))
        if score > best_field_score:
            best_field_score = score
            best_field = f

    if not best_field:
        for fallback_name in ("StageName", "Status", "Industry", "Type", "Priority", "LeadSource", "Origin"):
            best_field = next((f for f in filterable if f.get("name") == fallback_name), None)
            if best_field:
                break
    if not best_field:
        best_field = next((f for f in filterable if f.get("type") in ("picklist", "string", "combobox")), filterable[0])

    # 3. Build WHERE clause dynamically for the matched field type
    ftype = str(best_field.get("type") or "string").lower()
    fname = str(best_field["name"])
    rel_name = str(best_field.get("relationshipName") or "")
    where_col = f"{rel_name}.Name" if (ftype == "reference" and rel_name) else fname

    safe_label = (label or "").strip().replace("\\", "\\\\").replace("'", "\\'")
    is_empty = (label or "").strip().lower() in ("", "unspecified", "unknown", "none", "null", "(empty)", "n/a")
    if is_empty:
        where_clause = f"{where_col} = null"
    elif ftype == "boolean" and safe_label.lower() in ("true", "false"):
        where_clause = f"{where_col} = {safe_label.lower()}"
    elif ftype in ("int", "double", "currency", "percent"):
        num_clean = safe_label.replace("$", "").replace(",", "").replace("%", "").strip()
        where_clause = f"{where_col} = {num_clean}" if re.match(r"^-?\d+(?:\.\d+)?$", num_clean) else f"{where_col} = '{safe_label}'"
    else:
        where_clause = f"{where_col} = '{safe_label}'"

    # 4. Dynamically choose readable display columns from describe metadata
    preferred_order = [
        "Name", "CaseNumber", "Subject", "Title", "Status", "StageName", "Priority",
        "Amount", "Type", "LeadSource", "Industry", "Origin", "Company", "Email",
        "Phone", "CloseDate", "Probability", "CreatedDate",
    ]
    by_name = {str(f.get("name")): f for f in fields}
    selected_fields: list[tuple[str, str]] = []  # (soql_expr, display_label)
    seen_exprs: set[str] = set()

    def _add_field(f_obj: dict[str, Any]) -> None:
        if len(selected_fields) >= 6:
            return
        fn = str(f_obj.get("name") or "")
        ft = str(f_obj.get("type") or "").lower()
        fl = str(f_obj.get("label") or fn)
        rn = str(f_obj.get("relationshipName") or "")
        if ft in ("address", "location", "base64", "encryptedstring", "textarea"):
            return
        expr = f"{rn}.Name" if (ft == "reference" and rn) else fn
        if expr in seen_exprs or expr == "Id":
            return
        seen_exprs.add(expr)
        selected_fields.append((expr, fl))

    name_field = next((f for f in fields if f.get("nameField")), None)
    if name_field:
        _add_field(name_field)
    _add_field(best_field)
    if "AccountId" in by_name and by_name["AccountId"].get("relationshipName"):
        _add_field(by_name["AccountId"])
    for pname in preferred_order:
        if pname in by_name:
            _add_field(by_name[pname])
    for f in fields:
        if len(selected_fields) >= 6:
            break
        if f.get("type") in ("string", "picklist", "currency", "date", "email", "phone"):
            _add_field(f)

    select_cols = ", ".join(["Id"] + [expr for expr, _ in selected_fields])
    order_col = "CreatedDate DESC" if "CreatedDate" in by_name else ""
    soql = f"SELECT {select_cols} FROM {sobject_name} WHERE {where_clause}" + (f" ORDER BY {order_col}" if order_col else "") + " LIMIT 200"

    res = sf_rest_api(org_id, "GET", f"/services/data/{_SF_API_VERSION}/query/?q={quote(soql)}")
    if not res.get("ok"):
        return {"ok": False, "source": "salesforce", "label": label, "error": res.get("error") or f"Salesforce {sobject_name} query failed", "columns": [], "rows": []}

    recs = (res.get("data") or {}).get("records") or []
    columns = [disp for _, disp in selected_fields]
    rows: list[dict[str, Any]] = []
    for r in recs:
        row_dict: dict[str, Any] = {}
        for expr, disp in selected_fields:
            if "." in expr:
                p1, p2 = expr.split(".", 1)
                val = (r.get(p1) or {}).get(p2) if isinstance(r.get(p1), dict) else ""
            else:
                val = r.get(expr)
            if isinstance(val, str) and re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}", val):
                val = val[:10]
            row_dict[disp] = "" if val is None else val
        rows.append(row_dict)

    return {
        "ok": True,
        "source": "salesforce",
        "object": sobject_name,
        "field": where_col,
        "label": label,
        "columns": columns,
        "rows": rows,
    }
