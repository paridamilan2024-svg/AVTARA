"""Enterprise multi-system connectors (Uniware, SAP, Company Website API, Salesforce) with allow-listed adapters, source-of-truth mapping, discrepancy detection, and approval-gated writes."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import re
import sqlite3
from typing import Any

import httpx

from .crypto import decrypt_secret, encrypt_secret
from .salesforce_service import get_salesforce_status, sf_rest_api
from . import store
from .store import ensure_org

VALID_SYSTEMS = ("uniware", "sap", "website", "hubspot", "zoho", "google_workspace")

SOURCE_OF_TRUTH: dict[str, dict[str, str]] = {
    "order_fulfillment": {
        "owner": "uniware",
        "label": "Uniware (Warehouse & Fulfillment)",
        "fields": "Order status, warehouse, packing, dispatch, tracking",
    },
    "delivery_invoice": {
        "owner": "sap",
        "label": "SAP (ERP, Delivery & Invoicing)",
        "fields": "Delivery status, invoice number, invoice status, billing amount",
    },
    "customer_crm": {
        "owner": "salesforce",
        "label": "Salesforce (CRM & Relationships)",
        "fields": "Account, contact, opportunity, account owner",
    },
    "support_portal": {
        "owner": "website",
        "label": "Company Website / Support API",
        "fields": "Support cases, web portal notes, customer tickets",
    },
}

ALLOWLISTED_OPERATIONS: dict[str, list[str]] = {
    "uniware": ["get_order_status", "request_order_update (approval-gated)"],
    "sap": ["get_invoice_status", "get_delivery_status", "request_invoice_hold_or_release (approval-gated)"],
    "website": ["get_support_case", "get_web_order_note", "update_support_case (approval-gated)"],
    "salesforce": ["find_customer", "query_opportunities", "plan_salesforce_task (approval-gated)"],
    "hubspot": ["search_objects", "create_or_update_object (approval-gated)"],
    "zoho": ["search_records", "create_or_update_record (approval-gated)"],
    "google_workspace": ["list_drive_files", "create_doc_or_sheet (approval-gated)"],
}

_SANDBOX_ORDERS: dict[str, dict[str, Any]] = {
    "123": {
        "uniware": {
            "order_id": "123",
            "status": "DISPATCHED",
            "warehouse": "BLR-FC-01",
            "carrier": "BlueDart",
            "tracking_id": "BD99281741",
            "items": [{"sku": "IND-VALVE-40", "qty": 4}],
        },
        "sap": {
            "order_id": "123",
            "delivery_status": "IN_TRANSIT",
            "invoice_number": "SAP-INV-2026-8841",
            "invoice_status": "INVOICED_PAID",
            "currency": "USD",
            "amount": 14800.00,
        },
        "website": {
            "case_id": "CASE-4491",
            "order_id": "123",
            "status": "Open - Delivery ETA requested",
            "priority": "Medium",
            "customer_email": "ops@acme-industrial.com",
        },
    },
    "124": {
        "uniware": {
            "order_id": "124",
            "status": "PACKED",
            "warehouse": "DEL-FC-02",
            "carrier": "Delhivery",
            "tracking_id": "DL44019288",
            "items": [{"sku": "PUMP-HX-12", "qty": 2}],
        },
        "sap": {
            "order_id": "124",
            "delivery_status": "PENDING_PGI",
            "invoice_number": "SAP-INV-2026-8849",
            "invoice_status": "PENDING_INVOICE",
            "currency": "USD",
            "amount": 6400.00,
        },
        "website": {
            "case_id": "CASE-4502",
            "order_id": "124",
            "status": "Resolved",
            "priority": "Low",
            "customer_email": "procurement@globalmfg.com",
        },
    },
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _conn() -> sqlite3.Connection:
    if store.use_supabase():
        raise RuntimeError("SQLite enterprise_connectors accessed while Supabase is enabled")
    db_file = store._db_path()
    db_file.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_file), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """CREATE TABLE IF NOT EXISTS enterprise_connectors (
            org_id TEXT NOT NULL,
            system_key TEXT NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 1,
            base_url TEXT NOT NULL DEFAULT '',
            auth_type TEXT NOT NULL DEFAULT 'bearer',
            product_variant TEXT NOT NULL DEFAULT '',
            credentials_enc TEXT NOT NULL DEFAULT '',
            scopes_json TEXT NOT NULL DEFAULT '[]',
            status TEXT NOT NULL DEFAULT 'not_configured',
            last_checked_at TEXT NOT NULL DEFAULT '',
            last_error TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL,
            PRIMARY KEY (org_id, system_key)
        )"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS enterprise_action_approvals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            org_id TEXT NOT NULL,
            system_key TEXT NOT NULL,
            operation TEXT NOT NULL,
            target_id TEXT NOT NULL,
            summary TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            requested_by TEXT NOT NULL DEFAULT '',
            approved_by TEXT NOT NULL DEFAULT '',
            result_json TEXT NOT NULL DEFAULT '{}',
            idempotency_key TEXT NOT NULL DEFAULT '',
            receipt_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            decided_at TEXT NOT NULL DEFAULT ''
        )"""
    )
    for col, default_val in (("idempotency_key", "''"), ("receipt_json", "'{}'")):
        try:
            conn.execute(f"ALTER TABLE enterprise_action_approvals ADD COLUMN {col} TEXT NOT NULL DEFAULT {default_val}")
        except sqlite3.OperationalError:
            pass
    conn.commit()
    return conn


def _get_row(org_id: str, system_key: str) -> dict[str, Any] | None:
    if store.use_supabase():
        rows = store._sb_get(
            "enterprise_connectors",
            {"org_id": f"eq.{org_id}", "system_key": f"eq.{system_key}", "limit": "1"},
        )
        return dict(rows[0]) if rows else None
    conn = _conn()
    try:
        r = conn.execute(
            "SELECT * FROM enterprise_connectors WHERE org_id=? AND system_key=?",
            (org_id, system_key),
        ).fetchone()
        return dict(r) if r else None
    finally:
        conn.close()


def save_enterprise_connector(
    org_id: str,
    system_key: str,
    *,
    base_url: str,
    auth_type: str = "bearer",
    product_variant: str = "",
    secret_value: str = "",
    sandbox_mode: bool = False,
) -> dict[str, Any]:
    """Save encrypted credentials & config for Uniware, SAP, or Company Website API (never returns secrets)."""
    key = system_key.strip().lower()
    if key not in VALID_SYSTEMS:
        raise ValueError(f"Unsupported system_key: {system_key}")
    ensure_org(org_id)

    clean_url = "sandbox://demo" if sandbox_mode else base_url.strip().rstrip("/")
    if not sandbox_mode:
        from .config import validate_public_url

        clean_url = validate_public_url(clean_url).rstrip("/")

    existing = _get_row(org_id, key)
    enc = existing["credentials_enc"] if existing else ""
    if secret_value.strip():
        enc = encrypt_secret(secret_value.strip())
    elif sandbox_mode and not enc:
        enc = encrypt_secret("sandbox-demo-token")

    if not enc:
        raise ValueError("API credential / token is required on first setup")

    scopes = ALLOWLISTED_OPERATIONS[key]
    now = _now()
    status = "connected" if sandbox_mode else "configured"
    if store.use_supabase():
        store._sb_upsert(
            "enterprise_connectors",
            {
                "org_id": org_id,
                "system_key": key,
                "enabled": True,
                "base_url": clean_url,
                "auth_type": auth_type.strip().lower() or "bearer",
                "product_variant": product_variant.strip(),
                "credentials_enc": enc,
                "scopes_json": json.dumps(scopes),
                "status": status,
                "last_checked_at": now if sandbox_mode else "",
                "last_error": "",
                "updated_at": now,
            },
            on_conflict="org_id,system_key",
        )
    else:
        conn = _conn()
        try:
            conn.execute(
                """INSERT INTO enterprise_connectors
                   (org_id, system_key, enabled, base_url, auth_type, product_variant, credentials_enc, scopes_json, status, last_checked_at, last_error, updated_at)
                   VALUES (?, ?, 1, ?, ?, ?, ?, ?, ?, ?, '', ?)
                   ON CONFLICT(org_id, system_key) DO UPDATE SET
                     enabled=1,
                     base_url=excluded.base_url,
                     auth_type=excluded.auth_type,
                     product_variant=excluded.product_variant,
                     credentials_enc=excluded.credentials_enc,
                     scopes_json=excluded.scopes_json,
                     status=excluded.status,
                     last_checked_at=excluded.last_checked_at,
                     last_error='',
                     updated_at=excluded.updated_at""",
                (
                    org_id,
                    key,
                    clean_url,
                    auth_type.strip().lower() or "bearer",
                    product_variant.strip(),
                    enc,
                    json.dumps(scopes),
                    status,
                    now if sandbox_mode else "",
                    now,
                ),
            )
            conn.commit()
        finally:
            conn.close()
    return get_enterprise_connector_status(org_id, key)


def get_enterprise_connector_status(org_id: str, system_key: str) -> dict[str, Any]:
    row = _get_row(org_id, system_key)
    if not row:
        return {
            "system_key": system_key,
            "connected": False,
            "status": "not_configured",
            "base_url": "",
            "auth_type": "bearer",
            "product_variant": "",
            "sandbox": False,
            "scopes": ALLOWLISTED_OPERATIONS.get(system_key, []),
            "last_checked_at": "",
            "last_error": "",
            "secret_saved": False,
        }
    return {
        "system_key": system_key,
        "connected": row["status"] in ("connected", "configured") and bool(row["credentials_enc"]),
        "status": row["status"],
        "base_url": row["base_url"],
        "auth_type": row["auth_type"],
        "product_variant": row["product_variant"],
        "sandbox": row["base_url"] == "sandbox://demo",
        "scopes": json.loads(row["scopes_json"] or "[]"),
        "last_checked_at": row["last_checked_at"],
        "last_error": row["last_error"],
        "secret_saved": bool(row["credentials_enc"]),
    }


def list_all_enterprise_connectors(org_id: str) -> dict[str, Any]:
    sf = get_salesforce_status(org_id)
    systems = {
        "salesforce": {
            "system_key": "salesforce",
            "connected": bool(sf.get("connected")),
            "status": "connected" if sf.get("connected") else "not_configured",
            "base_url": sf.get("instance_url") or "",
            "auth_type": "oauth2",
            "product_variant": "Salesforce CRM REST/SOQL",
            "sandbox": False,
            "scopes": ALLOWLISTED_OPERATIONS["salesforce"],
            "last_checked_at": sf.get("updated_at") or "",
            "last_error": "",
            "secret_saved": bool(sf.get("connected")),
        },
        "uniware": get_enterprise_connector_status(org_id, "uniware"),
        "sap": get_enterprise_connector_status(org_id, "sap"),
        "website": get_enterprise_connector_status(org_id, "website"),
    }
    return {
        "ok": True,
        "systems": systems,
        "source_of_truth": SOURCE_OF_TRUTH,
    }


def test_enterprise_connector(org_id: str, system_key: str) -> dict[str, Any]:
    key = system_key.strip().lower()
    if key == "salesforce":
        sf = get_salesforce_status(org_id)
        return {
            "ok": bool(sf.get("connected")),
            "system_key": "salesforce",
            "status": "connected" if sf.get("connected") else "not_configured",
            "checked_at": _now(),
            "detail": f"Connected to {sf.get('instance_url')}" if sf.get("connected") else "Salesforce not connected",
        }
    row = _get_row(org_id, key)
    if not row or not row.get("credentials_enc"):
        return {
            "ok": False,
            "system_key": key,
            "status": "not_configured",
            "checked_at": _now(),
            "detail": f"{key} is not configured yet.",
        }
    now = _now()
    if row["base_url"] == "sandbox://demo":
        status, err, ok = "connected", "", True
        detail = f"{key.upper()} sandbox connector verified."
    else:
        secret = decrypt_secret(row["credentials_enc"])
        headers = _build_auth_headers(row["auth_type"], secret)
        try:
            from .config import validate_public_url

            safe_url = validate_public_url(row["base_url"])
            resp = httpx.get(safe_url, headers=headers, timeout=8.0, follow_redirects=False)
            ok = resp.status_code < 500
            status = "connected" if ok else "error"
            err = "" if ok else f"HTTP {resp.status_code}"
            detail = f"HTTP {resp.status_code} from {row['base_url']}"
        except Exception as exc:
            ok, status, err, detail = False, "error", str(exc)[:200], str(exc)[:200]

    if store.use_supabase():
        store._sb_patch(
            "enterprise_connectors",
            {"org_id": f"eq.{org_id}", "system_key": f"eq.{key}"},
            {"status": status, "last_checked_at": now, "last_error": err, "updated_at": now},
        )
    else:
        conn = _conn()
        try:
            conn.execute(
                "UPDATE enterprise_connectors SET status=?, last_checked_at=?, last_error=?, updated_at=? WHERE org_id=? AND system_key=?",
                (status, now, err, now, org_id, key),
            )
            conn.commit()
        finally:
            conn.close()
    return {"ok": ok, "system_key": key, "status": status, "checked_at": now, "detail": detail}


def _build_auth_headers(auth_type: str, secret: str) -> dict[str, str]:
    if auth_type == "api_key":
        return {"X-API-Key": secret, "Accept": "application/json"}
    if auth_type == "basic":
        import base64

        tok = base64.b64encode(secret.encode("utf-8")).decode("ascii")
        return {"Authorization": f"Basic {tok}", "Accept": "application/json"}
    return {"Authorization": f"Bearer {secret}", "Accept": "application/json"}


def _safe_id(raw: str) -> str:
    clean = re.sub(r"[^A-Za-z0-9._-]", "", (raw or "").strip())
    if not clean:
        raise ValueError("Invalid identifier")
    return clean[:64]


def _call_allowlisted_get(org_id: str, system_key: str, path: str, sandbox_data: dict[str, Any]) -> dict[str, Any]:
    checked_at = _now()
    row = _get_row(org_id, system_key)
    if not row or not row.get("credentials_enc"):
        return {
            "ok": False,
            "source": system_key,
            "status": "not_configured",
            "checked_at": checked_at,
            "error": f"{system_key} connector is not configured. Configure it in Connectors.",
        }
    if row["base_url"] == "sandbox://demo":
        return {
            "ok": True,
            "source": system_key,
            "status": "sandbox",
            "checked_at": checked_at,
            "data": sandbox_data,
        }
    secret = decrypt_secret(row["credentials_enc"])
    headers = _build_auth_headers(row["auth_type"], secret)
    url = f"{row['base_url']}{path}"
    try:
        resp = httpx.get(url, headers=headers, timeout=10.0)
        if resp.status_code >= 400:
            return {
                "ok": False,
                "source": system_key,
                "status": f"http_{resp.status_code}",
                "checked_at": checked_at,
                "error": resp.text[:250],
            }
        data = resp.json() if resp.content else {}
        return {"ok": True, "source": system_key, "status": "live", "checked_at": checked_at, "data": data}
    except Exception as exc:
        return {"ok": False, "source": system_key, "status": "error", "checked_at": checked_at, "error": str(exc)[:200]}


def get_uniware_order_status(org_id: str, order_id: str) -> dict[str, Any]:
    """Allow-listed read operation: fetch order fulfillment status from Uniware."""
    oid = _safe_id(order_id)
    demo = _SANDBOX_ORDERS.get(oid, {}).get(
        "uniware",
        {"order_id": oid, "status": "PROCESSING", "warehouse": "BLR-FC-01", "carrier": "Pending", "tracking_id": ""},
    )
    return _call_allowlisted_get(org_id, "uniware", f"/services/rest/v1/oms/saleOrder/get?code={oid}", demo)


def get_sap_invoice_status(org_id: str, order_id: str) -> dict[str, Any]:
    """Allow-listed read operation: fetch delivery and invoice status from SAP."""
    oid = _safe_id(order_id)
    demo = _SANDBOX_ORDERS.get(oid, {}).get(
        "sap",
        {"order_id": oid, "delivery_status": "OPEN", "invoice_number": "", "invoice_status": "NOT_INVOICED"},
    )
    return _call_allowlisted_get(org_id, "sap", f"/api/orders/{oid}/invoice-status", demo)


def get_website_support_case(org_id: str, order_id: str) -> dict[str, Any]:
    """Allow-listed read operation: fetch support case for an order from the Company Website API."""
    oid = _safe_id(order_id)
    demo = _SANDBOX_ORDERS.get(oid, {}).get(
        "website",
        {"order_id": oid, "case_id": "NONE", "status": "No open support case"},
    )
    return _call_allowlisted_get(org_id, "website", f"/api/support/cases?order_id={oid}", demo)


def find_salesforce_customer(org_id: str, query_text: str) -> dict[str, Any]:
    """Allow-listed read operation: search Salesforce Account & Opportunity records safely."""
    checked_at = _now()
    sf = get_salesforce_status(org_id)
    if not sf.get("connected"):
        return {
            "ok": False,
            "source": "salesforce",
            "status": "not_configured",
            "checked_at": checked_at,
            "error": "Salesforce is not connected.",
        }
    clean = re.sub(r"[^A-Za-z0-9 _.-]", "", (query_text or "").strip())[:40]
    soql = (
        f"SELECT Id, Name, StageName, Amount, Account.Name FROM Opportunity "
        f"WHERE Name LIKE '%{clean}%' OR Account.Name LIKE '%{clean}%' LIMIT 5"
        if clean
        else "SELECT Id, Name, StageName, Amount, Account.Name FROM Opportunity ORDER BY LastModifiedDate DESC LIMIT 5"
    )
    try:
        res = sf_rest_api(org_id, "GET", "/query", params={"q": soql})
        return {
            "ok": True,
            "source": "salesforce",
            "status": "live",
            "checked_at": checked_at,
            "records": res.get("records", []),
        }
    except Exception as exc:
        return {"ok": False, "source": "salesforce", "status": "error", "checked_at": checked_at, "error": str(exc)[:200]}


def lookup_order_across_systems(org_id: str, order_id: str) -> dict[str, Any]:
    """Query Uniware, SAP, Salesforce, and Company Website API for an order and detect cross-system discrepancies."""
    oid = _safe_id(order_id)
    uniware = get_uniware_order_status(org_id, oid)
    sap = get_sap_invoice_status(org_id, oid)
    website = get_website_support_case(org_id, oid)
    sf = find_salesforce_customer(org_id, oid)

    discrepancies: list[str] = []
    if uniware.get("ok") and sap.get("ok"):
        u_st = str((uniware.get("data") or {}).get("status") or "").upper()
        s_del = str((sap.get("data") or {}).get("delivery_status") or "").upper()
        s_inv = str((sap.get("data") or {}).get("invoice_status") or "").upper()
        if u_st == "DISPATCHED" and s_del in ("OPEN", "PENDING_PGI"):
            discrepancies.append(f"Uniware reports DISPATCHED, whereas SAP delivery_status is still {s_del}.")
        if u_st in ("CANCELLED", "RETURNED") and "PAID" in s_inv:
            discrepancies.append(f"Uniware order is {u_st}, whereas SAP invoice_status is {s_inv}.")

    return {
        "ok": True,
        "order_id": oid,
        "checked_at": _now(),
        "source_of_truth": SOURCE_OF_TRUTH,
        "systems": {
            "uniware": uniware,
            "sap": sap,
            "salesforce": sf,
            "website": website,
        },
        "discrepancies": discrepancies,
    }


def enforce_company_policies(
    org_id: str,
    *,
    system_key: str,
    operation: str,
    target_id: str,
    summary: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Explicitly evaluate org policies before any sensitive write; blocks prohibited actions and returns matched citations."""
    from .knowledge_service import search_company_policies

    query = f"{system_key} {operation} {summary}".strip()
    kb = search_company_policies(org_id, query)
    matches = (kb.get("matches") or [])[:3]
    op_low = operation.lower()
    for m in matches:
        excerpt = (m.get("excerpt") or "").lower()
        if any(w in excerpt for w in ("strictly prohibited", "never allow", "forbidden")) and (
            op_low in excerpt or system_key.lower() in excerpt
        ):
            raise PermissionError(
                f"Blocked by company policy '{m.get('citation') or m.get('title', 'Policy')}': {m.get('excerpt', '')[:160]}"
            )
    return {
        "enforced": True,
        "decision": "approval_required",
        "matched_policies": [
            {"citation": m.get("citation") or m.get("title", ""), "excerpt": (m.get("excerpt") or "")[:180]} for m in matches
        ],
    }


def propose_enterprise_write(
    org_id: str,
    *,
    system_key: str,
    operation: str,
    target_id: str,
    summary: str,
    payload: dict[str, Any],
    requested_by: str = "user",
    idempotency_key: str = "",
) -> dict[str, Any]:
    """Create an approval-gated write proposal with explicit policy check, idempotency guard, and exact write preview."""
    key = system_key.strip().lower()
    if key not in (*VALID_SYSTEMS, "salesforce", "itsm", "email"):
        raise ValueError(f"Unsupported system_key: {system_key}")
    ensure_org(org_id)
    if key == "email":
        safe_target = re.sub(r"[^A-Za-z0-9._@+-]", "", (target_id or "").strip())[:120]
        if not safe_target or "@" not in safe_target:
            raise ValueError("Valid recipient email address is required")
    else:
        safe_target = _safe_id(target_id)

    clean_idem = (idempotency_key or "").strip()[:120]
    existing_recent = list_enterprise_approvals(org_id, limit=25)
    for ex in existing_recent:
        if clean_idem and (ex.get("idempotency_key") or "") == clean_idem and ex.get("status") in ("pending", "executed"):
            return {**ex, "deduplicated": True}
        if (
            not clean_idem
            and ex.get("status") == "pending"
            and ex.get("system_key") == key
            and ex.get("operation") == operation
            and ex.get("target_id") == safe_target
            and (ex.get("summary") or "").strip() == summary.strip()
        ):
            return {**ex, "deduplicated": True}
    clean_payload = dict(payload or {})
    policy_check = enforce_company_policies(
        org_id,
        system_key=key,
        operation=operation,
        target_id=safe_target,
        summary=summary,
        payload=clean_payload,
    )
    enriched_payload = {
        **clean_payload,
        "policy_check": policy_check,
        "approval_preview": {
            "exact_system": key,
            "exact_operation": operation,
            "exact_target": safe_target,
            "exact_data": {k: v for k, v in clean_payload.items() if k not in ("policy_check", "approval_preview")},
        },
    }
    now = _now()
    if store.use_supabase():
        rows = store._sb_post(
            "enterprise_action_approvals",
            {
                "org_id": org_id,
                "system_key": key,
                "operation": operation,
                "target_id": safe_target,
                "summary": summary.strip(),
                "payload_json": json.dumps(enriched_payload),
                "status": "pending",
                "requested_by": requested_by,
                "idempotency_key": clean_idem,
                "receipt_json": "{}",
                "created_at": now,
            },
        )
        aid = int(rows[0]["id"])
    else:
        conn = _conn()
        try:
            cur = conn.execute(
                """INSERT INTO enterprise_action_approvals
                   (org_id, system_key, operation, target_id, summary, payload_json, status, requested_by, idempotency_key, receipt_json, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?, '{}', ?)""",
                (org_id, key, operation, safe_target, summary.strip(), json.dumps(enriched_payload), requested_by, clean_idem, now),
            )
            conn.commit()
            aid = int(cur.lastrowid)
        finally:
            conn.close()
    return get_enterprise_approval(org_id, aid)


def get_enterprise_approval(org_id: str, action_id: int) -> dict[str, Any]:
    if store.use_supabase():
        rows = store._sb_get(
            "enterprise_action_approvals",
            {"org_id": f"eq.{org_id}", "id": f"eq.{action_id}", "limit": "1"},
        )
        if not rows:
            raise ValueError("Approval action not found")
        d = dict(rows[0])
    else:
        conn = _conn()
        try:
            r = conn.execute(
                "SELECT * FROM enterprise_action_approvals WHERE org_id=? AND id=?",
                (org_id, action_id),
            ).fetchone()
            if not r:
                raise ValueError("Approval action not found")
            d = dict(r)
        finally:
            conn.close()
    d["payload"] = json.loads(d.pop("payload_json") or "{}")
    d["result"] = json.loads(d.pop("result_json") or "{}")
    d["receipt"] = json.loads(d.pop("receipt_json") or "{}")
    return d


def list_enterprise_approvals(org_id: str, limit: int = 30) -> list[dict[str, Any]]:
    if store.use_supabase():
        rows = store._sb_get(
            "enterprise_action_approvals",
            {"org_id": f"eq.{org_id}", "order": "id.desc", "limit": str(limit)},
        )
    else:
        conn = _conn()
        try:
            rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM enterprise_action_approvals WHERE org_id=? ORDER BY id DESC LIMIT ?",
                    (org_id, limit),
                ).fetchall()
            ]
        finally:
            conn.close()
    out = []
    for r in rows:
        d = dict(r)
        d["payload"] = json.loads(d.pop("payload_json") or "{}")
        d["result"] = json.loads(d.pop("result_json") or "{}")
        d["receipt"] = json.loads(d.pop("receipt_json") or "{}")
        out.append(d)
    return out


def _update_enterprise_approval(
    org_id: str,
    action_id: int,
    *,
    status: str,
    actor: str,
    now: str,
    result: dict[str, Any] | None = None,
    receipt: dict[str, Any] | None = None,
) -> None:
    eff_receipt = receipt if receipt is not None else ((result or {}).get("receipt") if isinstance(result, dict) else None)
    if store.use_supabase():
        patch: dict[str, Any] = {"status": status, "approved_by": actor, "decided_at": now}
        if result is not None:
            patch["result_json"] = json.dumps(result)
        if eff_receipt is not None:
            patch["receipt_json"] = json.dumps(eff_receipt)
        store._sb_patch(
            "enterprise_action_approvals",
            {"org_id": f"eq.{org_id}", "id": f"eq.{action_id}"},
            patch,
        )
        return
    conn = _conn()
    try:
        if result is not None and eff_receipt is not None:
            conn.execute(
                "UPDATE enterprise_action_approvals SET status=?, approved_by=?, decided_at=?, result_json=?, receipt_json=? WHERE org_id=? AND id=?",
                (status, actor, now, json.dumps(result), json.dumps(eff_receipt), org_id, action_id),
            )
        elif result is not None:
            conn.execute(
                "UPDATE enterprise_action_approvals SET status=?, approved_by=?, decided_at=?, result_json=? WHERE org_id=? AND id=?",
                (status, actor, now, json.dumps(result), org_id, action_id),
            )
        else:
            conn.execute(
                "UPDATE enterprise_action_approvals SET status=?, approved_by=?, decided_at=? WHERE org_id=? AND id=?",
                (status, actor, now, org_id, action_id),
            )
        conn.commit()
    finally:
        conn.close()


def decide_enterprise_write(org_id: str, action_id: int, approved: bool, actor: str) -> dict[str, Any]:
    """Approve or reject a pending enterprise write action, executing real plugin/connector writes and recording verifiable receipts."""
    item = get_enterprise_approval(org_id, action_id)
    if item["status"] != "pending":
        return {**item, "already_decided": True}

    now = _now()
    if not approved:
        _update_enterprise_approval(org_id, action_id, status="rejected", actor=actor, now=now)
        return get_enterprise_approval(org_id, action_id)

    payload = item.get("payload") or {}
    result: dict[str, Any]

    # Real execution for approved MCP / OpenAPI registry tools
    if payload.get("registry_tool") or payload.get("tool_name"):
        from .mcp_registry import execute_registry_tool

        tool_name = str(payload.get("tool_name") or "")
        tool_args = payload.get("arguments") if isinstance(payload.get("arguments"), dict) else {}
        try:
            exec_res = execute_registry_tool(
                org_id,
                tool_name,
                tool_args,
                actor_role="admin",
                actor=actor,
                skip_approval=True,
            )
            ok = bool(exec_res.get("ok", True))
            status = "executed" if ok else "failed"
            result = {
                **exec_res,
                "mode": "registry_tool_execution",
                "executed_at": now,
            }
        except Exception as exc:
            status = "failed"
            result = {
                "ok": False,
                "mode": "registry_tool_execution",
                "tool": tool_name,
                "error": str(exc),
                "executed_at": now,
            }
        _update_enterprise_approval(org_id, action_id, status=status, actor=actor, now=now, result=result)
        return get_enterprise_approval(org_id, action_id)

    sys_key = item["system_key"]
    if sys_key == "salesforce" and payload.get("sf_tool"):
        from . import salesforce_service

        sf_tool = str(payload.get("sf_tool") or "")
        sf_args = payload.get("arguments") if isinstance(payload.get("arguments"), dict) else {}
        try:
            exec_res = salesforce_service.execute_approved_sf_write(
                org_id,
                sf_tool,
                sf_args,
                actor=actor,
                actor_role="admin",
            )
            ok = bool(exec_res.get("ok", True))
            status = "executed" if ok else "failed"
            sf_rec_id = str(
                exec_res.get("id")
                or (exec_res.get("data") or {}).get("id")
                or exec_res.get("dashboard_id")
                or ""
            )
            receipt = {
                "type": "salesforce_record_id",
                "id": sf_rec_id,
                "url": str(exec_res.get("dashboard_url") or ""),
                "tool": sf_tool,
                "recorded_at": now,
            } if ok else {}
            result = {
                **exec_res,
                "mode": "salesforce_write_execution",
                "receipt": receipt,
                "executed_at": now,
            }
        except Exception as exc:
            status = "failed"
            result = {
                "ok": False,
                "mode": "salesforce_write_execution",
                "tool": sf_tool,
                "error": str(exc),
                "executed_at": now,
            }
        _update_enterprise_approval(org_id, action_id, status=status, actor=actor, now=now, result=result)
        return get_enterprise_approval(org_id, action_id)

    if sys_key == "itsm" and item["operation"] == "create_it_ticket":
        title = str(payload.get("title") or item.get("target_id") or "IT Ops Incident").strip()
        priority = str(payload.get("priority") or "High").strip()
        category = str(payload.get("category") or "IT Ops").strip()
        desc = str(payload.get("description") or "").strip()
        ticket_code = f"INC-{action_id:04d}"
        receipt = {
            "type": "itsm_ticket",
            "id": ticket_code,
            "category": category,
            "priority": priority,
            "recorded_at": now,
        }
        task = store.create_task(
            org_id,
            title=f"[{ticket_code}] ({priority} · {category}) {title}" + (f" — {desc[:180]}" if desc else ""),
            status="open",
            result=f"Assigned to IT Ops (created by {actor})",
            source="itsm",
            owner="IT Ops",
            owner_type="human",
            priority=priority.lower() if priority.lower() in ("low", "medium", "high", "urgent") else "high",
            receipts_json=json.dumps([receipt]),
        )
        status = "executed"
        result = {
            "ok": True,
            "system": "itsm",
            "operation": "create_it_ticket",
            "ticket_code": ticket_code,
            "task_id": task.get("id"),
            "priority": priority,
            "category": category,
            "receipt": receipt,
            "executed_at": now,
        }
        _update_enterprise_approval(org_id, action_id, status=status, actor=actor, now=now, result=result)
        return get_enterprise_approval(org_id, action_id)

    if sys_key == "skills" and item["operation"] == "activate_auto_skill":
        from .auto_skill_service import activate_skill

        skill_spec = payload.get("skill") if isinstance(payload.get("skill"), dict) else payload
        res = activate_skill(org_id, skill_spec)
        status = "executed" if res.get("ok") else "failed"
        result = {"ok": bool(res.get("ok")), "system": "skills", "operation": "activate_auto_skill", "skill": res.get("skill"), "executed_at": now}
        _update_enterprise_approval(org_id, action_id, status=status, actor=actor, now=now, result=result)
        return get_enterprise_approval(org_id, action_id)

    if sys_key == "email" and item["operation"] in ("send_customer_followup", "send_email"):
        from .email_agents import _try_send_smtp, ensure_default_agents

        to_email = str(payload.get("to_email") or item.get("target_id") or "").strip()
        cc_addrs = str(payload.get("cc") or "").strip()
        subj = str(payload.get("subject") or "Quick Follow-Up").strip()
        body_txt = str(payload.get("body") or "").strip()
        agents = ensure_default_agents(org_id)
        sender_ag = next((a for a in agents if a.get("extra_email")), None) or (
            agents[0] if agents else {"org_id": org_id, "extra_email": ""}
        )
        from_addr = (sender_ag.get("extra_email") or sender_ag.get("email_address") or "alex.developer@avtara.ai").strip()
        if not to_email or "@" not in to_email or not body_txt:
            status = "failed"
            result = {"ok": False, "error": "Missing recipient email or message body."}
        else:
            att_name = ""
            att_bytes: bytes | None = None
            rows_exported = 0
            sf_obj = str(payload.get("attach_salesforce_object") or "").strip()
            has_phone_only = bool(payload.get("attach_has_phone_only"))
            if sf_obj in ("Contact", "Lead", "Opportunity", "Account", "Case", "Task"):
                import io
                import openpyxl
                from openpyxl.styles import Font
                from .salesforce_service import sf_search_records

                sf_fields_map = {
                    "Contact": ["Id", "Name", "Email", "Phone", "MobilePhone", "Title"],
                    "Lead": ["Id", "Name", "Company", "Email", "Phone", "MobilePhone", "Status"],
                    "Opportunity": ["Id", "Name", "StageName", "Amount", "CloseDate"],
                    "Account": ["Id", "Name", "Phone", "Industry", "Type"],
                    "Case": ["Id", "CaseNumber", "Subject", "Status", "Priority"],
                    "Task": ["Id", "Subject", "Status", "Priority", "ActivityDate"],
                }
                cols = sf_fields_map[sf_obj]
                where_part = ""
                if has_phone_only and sf_obj in ("Contact", "Lead"):
                    where_part = " WHERE (Phone != null OR MobilePhone != null)"
                elif has_phone_only and sf_obj == "Account":
                    where_part = " WHERE Phone != null"
                soql = f"SELECT {', '.join(cols)} FROM {sf_obj}{where_part} ORDER BY CreatedDate DESC LIMIT 500"
                qres = sf_search_records(org_id, soql)
                recs = (qres.get("data") or {}).get("records") or [] if qres.get("ok") else []
                wb = openpyxl.Workbook()
                ws = wb.active
                ws.title = f"{sf_obj}s"
                ws.append(cols)
                for cell in ws[1]:
                    cell.font = Font(bold=True)
                for r in recs:
                    ws.append([r.get(c, "") if r.get(c) is not None else "" for c in cols])
                for col_cells in ws.columns:
                    max_len = max(len(str(c.value or "")) for c in col_cells)
                    ws.column_dimensions[col_cells[0].column_letter].width = min(max(max_len + 3, 12), 42)
                buf = io.BytesIO()
                wb.save(buf)
                att_name = f"Salesforce_{sf_obj}s.xlsx"
                att_bytes = buf.getvalue()
                rows_exported = len(recs)

            receipt_out: dict[str, Any] = {}
            ok_send = _try_send_smtp(
                from_addr,
                to_email,
                subj,
                body_txt,
                attachment_name=att_name,
                attachment_bytes=att_bytes,
                cc_addrs=cc_addrs,
                agent=sender_ag,
                receipt_out=receipt_out,
            )
            status = "executed" if ok_send else "failed"
            receipt = (
                {
                    "type": "email_message_id",
                    "provider": receipt_out.get("provider") or "smtp",
                    "id": receipt_out.get("id") or f"avtara-mail-{action_id}",
                    "thread_id": receipt_out.get("thread_id") or "",
                    "sent_to": to_email,
                    "attachment": att_name,
                    "rows_exported": rows_exported,
                    "recorded_at": now,
                }
                if ok_send
                else {}
            )
            result = {
                "ok": ok_send,
                "system": "email",
                "operation": item["operation"],
                "sent_to": to_email,
                "cc": cc_addrs,
                "subject": subj,
                "attachment": att_name,
                "rows_exported": rows_exported,
                "receipt": receipt,
                "executed_at": now,
                **({} if ok_send else {"error": "Email delivery failed (connect Gmail OAuth or SMTP in Settings)"}),
            }
        _update_enterprise_approval(org_id, action_id, status=status, actor=actor, now=now, result=result)
        return get_enterprise_approval(org_id, action_id)

    row = _get_row(org_id, sys_key) if sys_key in VALID_SYSTEMS else None
    if sys_key in VALID_SYSTEMS and (not row or not row.get("credentials_enc")):
        status = "failed"
        result = {"ok": False, "error": f"{sys_key} connector is not configured."}
    elif sys_key in VALID_SYSTEMS and row and row["base_url"] == "sandbox://demo":
        status = "executed"
        result = {
            "ok": True,
            "mode": "sandbox",
            "system": sys_key,
            "operation": item["operation"],
            "target_id": item["target_id"],
            "payload": payload,
            "executed_at": now,
        }
    elif sys_key in VALID_SYSTEMS and (row or sys_key == "google_workspace"):
        from .config import validate_public_url

        default_bases = {
            "hubspot": "https://api.hubapi.com",
            "zoho": "https://www.zohoapis.com",
            "google_workspace": "https://www.googleapis.com",
        }
        base_url = ((row or {}).get("base_url") or default_bases.get(sys_key, "")).strip().rstrip("/")
        auth_type = (row or {}).get("auth_type") or "bearer"
        secret = decrypt_secret((row or {}).get("credentials_enc") or "")
        if not secret and sys_key == "google_workspace":
            from .calendar_service import _get_org_gcal_access_token

            secret = _get_org_gcal_access_token(org_id)
            auth_type = "bearer"
        if not base_url or not secret:
            status = "failed"
            result = {"ok": False, "error": f"{sys_key} live credentials or base_url not configured.", "executed_at": now}
        else:
            op = str(item.get("operation") or "").lower()
            method = str(payload.get("http_method") or ("PATCH" if "update" in op else "POST")).upper()
            if method not in ("POST", "PUT", "PATCH", "DELETE"):
                method = "POST"
            ep = str(payload.get("endpoint_path") or "").strip()
            if not ep:
                if sys_key == "uniware":
                    ep = "/services/rest/v1/oms/saleOrder/hold" if "hold" in op else "/services/rest/v1/oms/saleOrder/unhold"
                elif sys_key == "sap":
                    ep = "/sap/opu/odata/sap/API_BILLING_DOCUMENT_SRV/A_BillingDocument"
                elif sys_key == "hubspot":
                    obj = str(payload.get("object_type") or "deals").strip("/")
                    ep = f"/crm/v3/objects/{obj}" + (f"/{item['target_id']}" if method == "PATCH" and item.get("target_id") else "")
                elif sys_key == "zoho":
                    mod = str(payload.get("module") or "Deals").strip("/")
                    ep = f"/crm/v6/{mod}"
                elif sys_key == "google_workspace":
                    ep = "/drive/v3/files" if "doc" in op or "drive" in op else "/v4/spreadsheets"
                else:
                    ep = f"/api/orders/{item.get('target_id') or ''}".rstrip("/")
            target_url = f"{base_url}/{ep.lstrip('/')}"
            try:
                safe_url = validate_public_url(target_url)
                headers = _build_auth_headers(auth_type, secret)
                if sys_key == "zoho" and auth_type == "bearer":
                    headers["Authorization"] = f"Zoho-oauthtoken {secret}"
                body_json = payload.get("body") if isinstance(payload.get("body"), dict) else {
                    k: v for k, v in payload.items() if k not in ("http_method", "endpoint_path", "object_type", "module")
                }
                resp = httpx.request(method, safe_url, headers=headers, json=body_json, timeout=15.0, follow_redirects=False)
                ok = 200 <= resp.status_code < 300
                status = "executed" if ok else "failed"
                try:
                    resp_body = resp.json() if resp.content else {}
                except Exception:
                    resp_body = {"raw": resp.text[:400]}
                result = {
                    "ok": ok,
                    "mode": "live",
                    "system": sys_key,
                    "operation": item["operation"],
                    "target_id": item["target_id"],
                    "http_status": resp.status_code,
                    "response": resp_body,
                    "executed_at": now,
                    **({} if ok else {"error": f"HTTP {resp.status_code} from {sys_key}"}),
                }
            except Exception as exc:
                status = "failed"
                result = {"ok": False, "mode": "live", "system": sys_key, "error": str(exc)[:300], "executed_at": now}
    else:
        status = "failed"
        result = {
            "ok": False,
            "mode": "unsupported_execution",
            "system": sys_key,
            "operation": item["operation"],
            "target_id": item["target_id"],
            "error": f"Unsupported system '{sys_key}' ({item['operation']}).",
            "executed_at": now,
        }

    _update_enterprise_approval(org_id, action_id, status=status, actor=actor, now=now, result=result)
    return get_enterprise_approval(org_id, action_id)


_OP_LABELS = {
    "create_it_ticket": "Create IT Ops Ticket",
    "activate_auto_skill": "Activate Learned Auto-Skill",
    "send_customer_followup": "Send Customer Follow-Up Email",
    "send_email": "Send Email",
    "sf_create_custom_object": "Create Custom Object",
    "sf_create_custom_field": "Create Custom Field",
    "sf_create_opportunity": "Create Opportunity",
    "sf_create_lead": "Create Lead",
    "sf_update_opportunity_stage": "Update Opportunity Stage",
    "sf_log_meeting_task": "Log Meeting Task",
    "sf_create_after_save_task_flow": "Create After-Save Flow",
    "sf_create_record_triggered_flow": "Create Record-Triggered Flow",
    "sf_create_email_flow": "Create Email Flow",
    "sf_create_scheduled_followup_flow": "Create Scheduled Flow",
    "sf_create_flow_advanced": "Create Flow",
    "sf_create_report": "Create Report",
    "sf_update_report": "Update Report",
    "sf_create_dashboard": "Create Dashboard",
    "sf_create_multi_component_dashboard": "Create Dashboard",
    "sf_create_apex_class": "Create Apex Class",
    "sf_create_apex_trigger": "Create Apex Trigger",
    "sf_rest_api": "Salesforce API Action",
}


def format_approval_line(ap: dict[str, Any], *, include_result: bool = False) -> str:
    """Format a pending or executed approval into a short, human-readable line with key details."""
    op = str(ap.get("operation") or "Action")
    label = _OP_LABELS.get(op, op.replace("_", " ").title())
    target = str(ap.get("target_id") or "").strip()
    aid = ap.get("id")
    base = f"{label} ({target}) — Ref #{aid}" if target else f"{label} — Ref #{aid}"
    if not include_result:
        return base
    res = ap.get("result") or {}
    if ap.get("status") == "executed":
        rec_id = res.get("id") or (res.get("data") or {}).get("id") or res.get("dashboard_id") or ""
        url = res.get("dashboard_url") or ""
        detail = f"ID: {rec_id}" if rec_id else "Completed"
        if url:
            detail += f" | {url}"
        return f"{base}: {detail}"
    err = str(res.get("error") or "Failed")
    # Extract clean Salesforce message if JSON array string
    m = re.search(r'"message"\s*:\s*"([^"]+)"', err)
    clean_err = m.group(1) if m else err[:160]
    return f"{base}: Failed — {clean_err}"
