"""Per-org encrypted Salesforce REST client and tools for AVTARA & Google ADK sub-agents."""
from __future__ import annotations

import base64
import hashlib
import json
import os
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
_PKCE_VERIFIERS: dict[str, str] = {}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _sf_conn() -> sqlite3.Connection:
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
    with _sf_conn() as c:
        row = c.execute(
            "SELECT client_id, client_secret_enc, login_url FROM salesforce_connections WHERE org_id = ?",
            (org_id,),
        ).fetchone()
    cid = (row["client_id"] if row else "") or os.getenv("SALESFORCE_CLIENT_ID", "").strip()
    csec = (
        decrypt_secret(row["client_secret_enc"]) if row and row["client_secret_enc"] else ""
    ) or os.getenv("SALESFORCE_CLIENT_SECRET", "").strip()
    lurl = ((row["login_url"] if row else "") or os.getenv("SALESFORCE_LOGIN_URL", "https://login.salesforce.com")).strip().rstrip("/")
    return cid, csec, lurl


def build_sf_oauth_url(org_id: str, redirect_uri: str) -> str:
    """Build the Salesforce OAuth 2.0 authorization URL (with PKCE S256) for 1-click sign-in."""
    cid, _, lurl = _get_oauth_app(org_id)
    if not cid:
        raise RuntimeError("Salesforce Connected App Client ID is not configured yet.")
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
    _PKCE_VERIFIERS[org_id] = verifier
    params = {
        "response_type": "code",
        "client_id": cid,
        "redirect_uri": redirect_uri,
        "scope": "api refresh_token",
        "state": org_id,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    return f"{lurl}/services/oauth2/authorize?{urlencode(params)}"


def exchange_sf_oauth_code(org_id: str, code: str, redirect_uri: str) -> dict[str, Any]:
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
    verifier = _PKCE_VERIFIERS.pop(org_id, "")
    if verifier:
        form_data["code_verifier"] = verifier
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
    with _sf_conn() as c:
        row = c.execute(
            "SELECT instance_url, refresh_enc FROM salesforce_connections WHERE org_id = ?",
            (org_id,),
        ).fetchone()
    if not row or not row["refresh_enc"]:
        return ""
    refresh_tok = decrypt_secret(row["refresh_enc"])
    cid, csec, lurl = _get_oauth_app(org_id)
    if not refresh_tok or not cid or not csec:
        return ""
    resp = httpx.post(
        f"{lurl}/services/oauth2/token",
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
        connect_salesforce(org_id, data.get("instance_url") or row["instance_url"], new_tok, refresh_tok)
        return new_tok
    return ""


def get_salesforce_status(org_id: str) -> dict[str, Any]:
    """Return whether Salesforce is connected for this org (without exposing tokens)."""
    cid, csec, lurl = _get_oauth_app(org_id)
    oauth_ready = bool(cid and csec)
    with _sf_conn() as c:
        row = c.execute(
            "SELECT instance_url, token_enc, refresh_enc, updated_at FROM salesforce_connections WHERE org_id = ?",
            (org_id,),
        ).fetchone()
    if not row or not row["token_enc"]:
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
                "Cannot auto-refresh tokens—user must paste a new Access Token in /connectors."
            ),
        }
    return {
        "ok": True,
        "connected": True,
        "verified": True,
        "instance_url": st.get("instance_url", ""),
    }


def _load_creds(org_id: str) -> tuple[str, str] | None:
    with _sf_conn() as c:
        row = c.execute(
            "SELECT instance_url, token_enc FROM salesforce_connections WHERE org_id = ?",
            (org_id,),
        ).fetchone()
    if not row or not row["token_enc"]:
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


def sf_update_opportunity_stage(org_id: str, opportunity_id: str, stage_name: str) -> dict[str, Any]:
    """Update the StageName of an existing Salesforce Opportunity."""
    return _sf_request(
        org_id,
        "PATCH",
        f"/services/data/{_SF_API_VERSION}/sobjects/Opportunity/{opportunity_id}",
        {"StageName": stage_name},
    )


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
    """Describe fields and picklist metadata for a Salesforce sObject (e.g. 'Lead', 'Opportunity')."""
    res = _sf_request(org_id, "GET", f"/services/data/{_SF_API_VERSION}/sobjects/{object_name.strip()}/describe/")
    if not res.get("ok"):
        return res
    fields = (res.get("data") or {}).get("fields") or []
    return {
        "ok": True,
        "connected": True,
        "object": object_name,
        "fields": [{"name": f.get("name"), "type": f.get("type"), "label": f.get("label")} for f in fields[:40]],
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
    """Run a Salesforce Report by ID and return its summary & rows."""
    return _compact_report_result(
        _sf_request(org_id, "GET", f"/services/data/{_SF_API_VERSION}/analytics/reports/{report_id.strip()}")
    )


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
    fmt = "SUMMARY" if group_by.strip() else (report_format or "TABULAR").upper()
    meta: dict[str, Any] = {
        "name": name.strip(),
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
    return _compact_report_result(
        _sf_request(org_id, "POST", f"/services/data/{_SF_API_VERSION}/analytics/reports", {"reportMetadata": meta})
    )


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
    return _sf_request(
        org_id,
        "POST",
        "/services/data/v61.0/tooling/sobjects/CustomField",
        {"FullName": full_name, "Metadata": meta},
    )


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


def sf_create_email_flow(
    org_id: str,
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
) -> dict[str, Any]:
    """Create a Salesforce After-Save Record-Triggered Flow that sends an email and optionally updates a field."""
    rec = recipient_email.strip()
    if not rec or rec.lower().endswith("@example.com"):
        return {
            "ok": False,
            "connected": True,
            "error": "Recipient email is missing. Ask the user for the exact email address or pass '$Record.Email' to use the Lead/record Email field.",
        }
    is_ref = rec.startswith("$Record.") or rec.startswith("{!$Record.")
    clean_ref = rec.removeprefix("{!").removesuffix("}")
    email_val = {"elementReference": clean_ref} if is_ref else {"stringValue": rec}

    clean_api = "".join(c if c.isalnum() or c == "_" else "_" for c in flow_api_name.strip()).strip("_") or "AVTARA_Email_Flow"
    start_cfg: dict[str, Any] = {
        "locationX": 50,
        "locationY": 0,
        "object": object_name.strip(),
        "recordTriggerType": record_trigger_type,
        "triggerType": "RecordAfterSave",
        "connector": {"targetReference": "Send_Notification_Email"},
    }
    if is_ref and clean_ref == "$Record.Email":
        start_cfg["filterLogic"] = "and"
        start_cfg["filters"] = [{"field": "Email", "operator": "IsNull", "value": {"booleanValue": False}}]

    email_action: dict[str, Any] = {
        "name": "Send_Notification_Email",
        "label": "Send Email",
        "locationX": 176,
        "locationY": 323,
        "actionName": "emailSimple",
        "actionType": "emailSimple",
        "flowTransactionModel": "CurrentTransaction",
        "inputParameters": [
            {"name": "emailAddresses", "value": email_val},
            {"name": "emailSubject", "value": {"stringValue": subject.strip()}},
            {"name": "emailBody", "value": {"stringValue": body.strip()}},
        ],
    }
    meta: dict[str, Any] = {
        "apiVersion": 61.0,
        "label": label.strip() or clean_api,
        "processType": "AutoLaunchedFlow",
        "status": "Active" if activate else "Draft",
        "start": start_cfg,
        "actionCalls": [email_action],
    }
    if update_field.strip():
        email_action["connector"] = {"targetReference": "Update_After_Email"}
        meta["recordUpdates"] = [
            {
                "name": "Update_After_Email",
                "label": f"Update {update_field.strip()}",
                "locationX": 176,
                "locationY": 431,
                "inputAssignments": [
                    {"field": update_field.strip(), "value": {"stringValue": update_value}}
                ],
                "inputReference": "$Record",
            }
        ]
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
    return _sf_request(
        org_id,
        "POST",
        "/services/data/v61.0/tooling/sobjects/CustomField",
        {"FullName": full_name, "Metadata": meta},
    )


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
