"""Dynamic MCP Client, OpenAPI Importer & Provider-Neutral Unified Tool Registry."""
from __future__ import annotations

from datetime import datetime, timezone
import ipaddress
import json
import os
import re
import socket
import sqlite3
from typing import Any
from urllib.parse import urlparse

import httpx
import jsonschema

from .crypto import decrypt_secret, encrypt_secret
from . import enterprise_connectors as ec
from . import store
from .store import ensure_org


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _validate_outbound_url(raw_url: str) -> str:
    """Enforce outbound HTTP(S) egress controls (block loopback, link-local, metadata, and RFC1918 IPs)."""
    clean = (raw_url or "").strip()
    parsed = urlparse(clean)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        raise ValueError(f"Outbound URL must be a valid http:// or https:// URL: {clean}")

    allow_private = os.getenv("MCP_ALLOW_PRIVATE_NETWORKS", "").strip().lower() in ("1", "true", "yes")
    if allow_private:
        return clean

    host = parsed.hostname.strip().lower()
    if host in ("localhost", "localhost.localdomain") or host.endswith(".local") or host.endswith(".internal"):
        raise ValueError(f"Blocked outbound URL host '{host}' (internal/loopback hostnames are not permitted).")

    try:
        addrs = {info[4][0] for info in socket.getaddrinfo(host, None)}
    except socket.gaierror:
        # If DNS cannot resolve yet, still validate literal IP if provided
        addrs = {host}

    for addr in addrs:
        try:
            ip = ipaddress.ip_address(addr.split("%")[0])
        except ValueError:
            continue
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified:
            raise ValueError(f"Blocked outbound URL '{host}' resolving to non-public IP '{ip}'.")
    return clean


def _validate_tool_arguments(schema: dict[str, Any] | None, args: dict[str, Any]) -> None:
    """Enforce the tool's stored JSON Schema against caller arguments before approval or execution."""
    if not isinstance(args, dict):
        raise ValueError("Tool arguments must be a JSON object.")
    if not schema or not isinstance(schema, dict):
        return
    try:
        jsonschema.validate(instance=args, schema=schema)
    except jsonschema.ValidationError as exc:
        path = ".".join(str(p) for p in exc.absolute_path) or "<root>"
        raise ValueError(f"Argument schema validation failed at '{path}': {exc.message}") from exc


def _insert_plugin_source(
    org_id: str,
    *,
    name: str,
    source_type: str,
    base_url: str,
    auth_type: str,
    credentials_enc: str,
    now: str,
) -> int:
    if store.use_supabase():
        rows = store._sb_post(
            "plugin_sources",
            {
                "org_id": org_id,
                "name": name,
                "source_type": source_type,
                "base_url": base_url,
                "auth_type": auth_type,
                "credentials_enc": credentials_enc,
                "status": "connected",
                "last_synced_at": now,
                "created_at": now,
            },
        )
        return int(rows[0]["id"])
    conn = _conn()
    try:
        cur = conn.execute(
            """INSERT INTO plugin_sources
               (org_id, name, source_type, base_url, auth_type, credentials_enc, status, last_synced_at, created_at)
               VALUES (?, ?, ?, ?, ?, ?, 'connected', ?, ?)""",
            (org_id, name, source_type, base_url, auth_type, credentials_enc, now, now),
        )
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


def _insert_registry_tool(
    org_id: str,
    *,
    source_id: int,
    source_type: str,
    source_name: str,
    tool_name: str,
    description: str,
    input_schema_json: str,
    http_method: str,
    http_path: str,
    approval_required: bool,
    now: str,
) -> int:
    if store.use_supabase():
        rows = store._sb_post(
            "registry_tools",
            {
                "org_id": org_id,
                "source_id": source_id,
                "source_type": source_type,
                "source_name": source_name,
                "tool_name": tool_name,
                "description": description,
                "input_schema_json": input_schema_json,
                "http_method": http_method,
                "http_path": http_path,
                "enabled": True,
                "approval_required": bool(approval_required),
                "allowed_roles_json": '["owner","admin","member"]',
                "created_at": now,
            },
        )
        return int(rows[0]["id"])
    conn = _conn()
    try:
        cur = conn.execute(
            """INSERT INTO registry_tools
               (org_id, source_id, source_type, source_name, tool_name, description, input_schema_json, http_method, http_path, enabled, approval_required, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)""",
            (
                org_id,
                source_id,
                source_type,
                source_name,
                tool_name,
                description,
                input_schema_json,
                http_method,
                http_path,
                1 if approval_required else 0,
                now,
            ),
        )
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


def _conn() -> sqlite3.Connection:
    if store.use_supabase():
        raise RuntimeError("SQLite tool registry accessed while Supabase is enabled")
    db_file = store._db_path()
    db_file.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_file), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """CREATE TABLE IF NOT EXISTS plugin_sources (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            org_id TEXT NOT NULL,
            name TEXT NOT NULL,
            source_type TEXT NOT NULL,
            base_url TEXT NOT NULL,
            auth_type TEXT NOT NULL DEFAULT 'none',
            credentials_enc TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'connected',
            last_synced_at TEXT NOT NULL DEFAULT '',
            last_error TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        )"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS registry_tools (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            org_id TEXT NOT NULL,
            source_id INTEGER NOT NULL,
            source_type TEXT NOT NULL,
            source_name TEXT NOT NULL,
            tool_name TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            input_schema_json TEXT NOT NULL DEFAULT '{}',
            http_method TEXT NOT NULL DEFAULT 'POST',
            http_path TEXT NOT NULL DEFAULT '',
            enabled INTEGER NOT NULL DEFAULT 1,
            approval_required INTEGER NOT NULL DEFAULT 0,
            allowed_roles_json TEXT NOT NULL DEFAULT '["owner","admin","member"]',
            created_at TEXT NOT NULL
        )"""
    )
    conn.commit()
    return conn


def _auth_headers(auth_type: str, enc: str) -> dict[str, str]:
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    if not enc or auth_type == "none":
        return headers
    secret = decrypt_secret(enc)
    if auth_type == "api_key":
        headers["X-API-Key"] = secret
    elif auth_type == "basic":
        import base64

        headers["Authorization"] = "Basic " + base64.b64encode(secret.encode("utf-8")).decode("ascii")
    else:
        headers["Authorization"] = f"Bearer {secret}"
    return headers


def _parse_mcp_response(resp: httpx.Response) -> dict[str, Any]:
    ctype = (resp.headers.get("content-type") or "").lower()
    if "text/event-stream" in ctype:
        for ln in resp.text.splitlines():
            if ln.startswith("data:"):
                payload = ln[5:].strip()
                if payload:
                    try:
                        return json.loads(payload)
                    except Exception:
                        continue
        return {}
    return resp.json() if resp.content else {}


def _mcp_rpc(url: str, headers: dict[str, str], method: str, params: dict[str, Any] | None = None, req_id: int = 1) -> dict[str, Any]:
    safe_url = _validate_outbound_url(url)
    body: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
    if params is not None:
        body["params"] = params
    resp = httpx.post(safe_url, headers=headers, json=body, timeout=12.0, follow_redirects=False)
    if resp.status_code >= 400:
        raise RuntimeError(f"MCP HTTP {resp.status_code}: {resp.text[:200]}")
    data = _parse_mcp_response(resp)
    if data.get("error"):
        err = data["error"]
        raise RuntimeError(err.get("message") if isinstance(err, dict) else str(err))
    return data.get("result") or {}


def discover_mcp_server(
    org_id: str,
    *,
    name: str,
    mcp_url: str,
    auth_type: str = "none",
    secret_value: str = "",
) -> dict[str, Any]:
    """Connect to an MCP server over HTTP, run initialize + tools/list, and register discovered tools."""
    ensure_org(org_id)
    clean_url = _validate_outbound_url(mcp_url)

    enc = encrypt_secret(secret_value.strip()) if secret_value.strip() else ""
    headers = _auth_headers(auth_type, enc)
    _mcp_rpc(
        clean_url,
        headers,
        "initialize",
        {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "AVTARA", "version": "1.0.0"},
        },
        req_id=1,
    )
    res = _mcp_rpc(clean_url, headers, "tools/list", {}, req_id=2)
    tools = res.get("tools") or []

    now = _now()
    source_name = name.strip() or "MCP Server"
    source_id = _insert_plugin_source(
        org_id,
        name=source_name,
        source_type="mcp",
        base_url=clean_url,
        auth_type=auth_type,
        credentials_enc=enc,
        now=now,
    )
    registered = []
    for t in tools:
        tname = re.sub(r"[^A-Za-z0-9_.-]", "_", str(t.get("name") or "").strip())
        if not tname:
            continue
        desc = str(t.get("description") or f"MCP tool {tname}")
        schema = t.get("inputSchema") or {"type": "object", "properties": {}}
        mutating = any(w in tname.lower() for w in ("create", "update", "delete", "write", "send", "cancel", "approve", "set"))
        tid = _insert_registry_tool(
            org_id,
            source_id=source_id,
            source_type="mcp",
            source_name=source_name,
            tool_name=tname,
            description=desc,
            input_schema_json=json.dumps(schema),
            http_method="RPC",
            http_path=tname,
            approval_required=mutating,
            now=now,
        )
        registered.append({"id": tid, "tool_name": tname, "approval_required": mutating})
    return {"ok": True, "source_id": source_id, "tools_discovered": len(registered), "tools": registered}


def import_openapi_spec(
    org_id: str,
    *,
    name: str,
    spec_url: str = "",
    spec_json: dict[str, Any] | None = None,
    base_url_override: str = "",
    auth_type: str = "none",
    secret_value: str = "",
) -> dict[str, Any]:
    """Import an OpenAPI 3.x / Swagger 2.0 spec and register allow-listed operations into the Tool Registry."""
    ensure_org(org_id)
    if spec_json is None:
        clean_spec_url = _validate_outbound_url(spec_url)
        resp = httpx.get(clean_spec_url, timeout=12.0, follow_redirects=False)
        if resp.status_code >= 400:
            raise RuntimeError(f"Failed to fetch OpenAPI spec: HTTP {resp.status_code}")
        spec = resp.json()
    else:
        spec = spec_json

    servers = spec.get("servers") or []
    base_url = base_url_override.strip().rstrip("/") or (
        str(servers[0].get("url") or "").rstrip("/") if servers and isinstance(servers[0], dict) else ""
    )
    if not base_url and spec_url:
        p = urlparse(spec_url.strip())
        base_url = f"{p.scheme}://{p.netloc}"
    if not base_url:
        raise ValueError("Could not determine API base_url from OpenAPI spec; please provide base_url.")
    base_url = _validate_outbound_url(base_url)

    enc = encrypt_secret(secret_value.strip()) if secret_value.strip() else ""
    now = _now()
    paths = spec.get("paths") or {}
    source_name = name.strip() or (spec.get("info", {}).get("title") or "OpenAPI Plugin")
    source_id = _insert_plugin_source(
        org_id,
        name=source_name,
        source_type="openapi",
        base_url=base_url,
        auth_type=auth_type,
        credentials_enc=enc,
        now=now,
    )
    registered = []
    for path, methods in list(paths.items())[:40]:
        if not isinstance(methods, dict):
            continue
        for method, op in methods.items():
            m_up = method.upper()
            if m_up not in ("GET", "POST", "PUT", "PATCH", "DELETE") or not isinstance(op, dict):
                continue
            op_id = op.get("operationId") or f"{m_up.lower()}_{re.sub(r'[^a-zA-Z0-9]+', '_', path).strip('_')}"
            tname = re.sub(r"[^A-Za-z0-9_.-]", "_", str(op_id))[:64]
            desc = str(op.get("summary") or op.get("description") or f"{m_up} {path}")[:240]
            props: dict[str, Any] = {}
            req_fields: list[str] = []
            for prm in op.get("parameters") or []:
                if isinstance(prm, dict) and prm.get("name"):
                    pname = str(prm["name"])
                    pschema = prm.get("schema") if isinstance(prm.get("schema"), dict) else {"type": "string"}
                    props[pname] = {"type": pschema.get("type", "string"), "description": str(prm.get("description") or "")}
                    if prm.get("required"):
                        req_fields.append(pname)
            if m_up in ("POST", "PUT", "PATCH"):
                props["body"] = {"type": "object", "description": "JSON request body"}
            schema = {"type": "object", "properties": props, "required": req_fields}
            approval_req = m_up != "GET"
            tid = _insert_registry_tool(
                org_id,
                source_id=source_id,
                source_type="openapi",
                source_name=source_name,
                tool_name=tname,
                description=desc,
                input_schema_json=json.dumps(schema),
                http_method=m_up,
                http_path=path,
                approval_required=approval_req,
                now=now,
            )
            registered.append({"id": tid, "tool_name": tname, "method": m_up, "path": path, "approval_required": approval_req})
    return {"ok": True, "source_id": source_id, "tools_imported": len(registered), "tools": registered}


def list_registry_tools(org_id: str) -> dict[str, Any]:
    if store.use_supabase():
        src_rows = store._sb_get("plugin_sources", {"org_id": f"eq.{org_id}", "order": "id.desc"})
        tool_rows = store._sb_get("registry_tools", {"org_id": f"eq.{org_id}", "order": "id.desc"})
    else:
        conn = _conn()
        try:
            src_rows = [dict(r) for r in conn.execute("SELECT * FROM plugin_sources WHERE org_id=? ORDER BY id DESC", (org_id,)).fetchall()]
            tool_rows = [dict(r) for r in conn.execute("SELECT * FROM registry_tools WHERE org_id=? ORDER BY id DESC", (org_id,)).fetchall()]
        finally:
            conn.close()

    sources = [
        {
            "id": r["id"],
            "name": r["name"],
            "source_type": r["source_type"],
            "base_url": r["base_url"],
            "status": r["status"],
            "last_synced_at": r["last_synced_at"],
        }
        for r in src_rows
    ]
    tools = []
    for r in tool_rows:
        tools.append({
            "id": r["id"],
            "source_id": r["source_id"],
            "source_type": r["source_type"],
            "source_name": r["source_name"],
            "tool_name": r["tool_name"],
            "qualified_name": f"{r['source_type']}:{r['source_id']}:{r['tool_name']}",
            "description": r["description"],
            "input_schema": json.loads(r["input_schema_json"] or "{}"),
            "http_method": r["http_method"],
            "http_path": r["http_path"],
            "enabled": bool(r["enabled"]),
            "approval_required": bool(r["approval_required"]),
            "allowed_roles": json.loads(r["allowed_roles_json"] or '["owner","admin","member"]'),
        })
    return {"ok": True, "sources": sources, "tools": tools}


def update_registry_tool(
    org_id: str,
    tool_id: int,
    *,
    enabled: bool | None = None,
    approval_required: bool | None = None,
    allowed_roles: list[str] | None = None,
) -> dict[str, Any]:
    if store.use_supabase():
        rows = store._sb_get("registry_tools", {"org_id": f"eq.{org_id}", "id": f"eq.{tool_id}", "limit": "1"})
        if not rows:
            raise ValueError("Tool not found")
        r = rows[0]
        patch: dict[str, Any] = {}
        if enabled is not None:
            patch["enabled"] = bool(enabled)
        if approval_required is not None:
            patch["approval_required"] = bool(approval_required)
        if allowed_roles is not None:
            patch["allowed_roles_json"] = json.dumps(allowed_roles)
        if patch:
            store._sb_patch("registry_tools", {"org_id": f"eq.{org_id}", "id": f"eq.{tool_id}"}, patch)
    else:
        conn = _conn()
        try:
            r = conn.execute("SELECT * FROM registry_tools WHERE org_id=? AND id=?", (org_id, tool_id)).fetchone()
            if not r:
                raise ValueError("Tool not found")
            new_en = int(enabled) if enabled is not None else r["enabled"]
            new_ap = int(approval_required) if approval_required is not None else r["approval_required"]
            new_roles = json.dumps(allowed_roles) if allowed_roles is not None else r["allowed_roles_json"]
            conn.execute(
                "UPDATE registry_tools SET enabled=?, approval_required=?, allowed_roles_json=? WHERE org_id=? AND id=?",
                (new_en, new_ap, new_roles, org_id, tool_id),
            )
            conn.commit()
        finally:
            conn.close()
    tools = list_registry_tools(org_id)["tools"]
    return next(t for t in tools if t["id"] == tool_id)


def _lookup_tool_with_source(org_id: str, tool_name: str) -> dict[str, Any] | None:
    """Resolve a tool by source-qualified ID ('<source_type>:<source_id>:<tool_name>') or unambiguous tool_name."""
    clean_name = (tool_name or "").strip()
    qualified_match = re.match(r"^(mcp|openapi):(\d+):(.+)$", clean_name)
    source_id_filter: int | None = int(qualified_match.group(2)) if qualified_match else None
    raw_tool_name = qualified_match.group(3) if qualified_match else clean_name

    if store.use_supabase():
        filters: dict[str, str] = {"org_id": f"eq.{org_id}", "tool_name": f"eq.{raw_tool_name}"}
        if source_id_filter is not None:
            filters["source_id"] = f"eq.{source_id_filter}"
        t_rows = store._sb_get("registry_tools", filters)
        if not t_rows:
            return None
        if len(t_rows) > 1 and source_id_filter is None:
            opts = ", ".join(f"{r.get('source_type')}:{r.get('source_id')}:{r.get('tool_name')}" for r in t_rows[:5])
            raise ValueError(f"Ambiguous tool name '{raw_tool_name}'. Use a source-qualified ID: {opts}")
        tool = dict(t_rows[0])
        s_rows = store._sb_get(
            "plugin_sources",
            {"org_id": f"eq.{org_id}", "id": f"eq.{tool['source_id']}", "limit": "1"},
        )
        if not s_rows:
            return None
        src = s_rows[0]
        tool["base_url"] = src["base_url"]
        tool["auth_type"] = src["auth_type"]
        tool["credentials_enc"] = src["credentials_enc"]
        return tool

    conn = _conn()
    try:
        if source_id_filter is not None:
            rows = conn.execute(
                "SELECT t.*, s.base_url, s.auth_type, s.credentials_enc FROM registry_tools t JOIN plugin_sources s ON t.source_id = s.id WHERE t.org_id=? AND t.source_id=? AND t.tool_name=?",
                (org_id, source_id_filter, raw_tool_name),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT t.*, s.base_url, s.auth_type, s.credentials_enc FROM registry_tools t JOIN plugin_sources s ON t.source_id = s.id WHERE t.org_id=? AND t.tool_name=?",
                (org_id, raw_tool_name),
            ).fetchall()
        if not rows:
            return None
        if len(rows) > 1 and source_id_filter is None:
            opts = ", ".join(f"{r['source_type']}:{r['source_id']}:{r['tool_name']}" for r in rows[:5])
            raise ValueError(f"Ambiguous tool name '{raw_tool_name}'. Use a source-qualified ID: {opts}")
        return dict(rows[0])
    finally:
        conn.close()


def execute_registry_tool(
    org_id: str,
    tool_name: str,
    arguments: dict[str, Any] | None = None,
    *,
    actor_role: str = "member",
    actor: str = "user",
    skip_approval: bool = False,
) -> dict[str, Any]:
    """Execute a registered MCP/OpenAPI tool with RBAC, schema validation, SSRF egress controls, and approval-gate enforcement."""
    args = arguments or {}
    row = _lookup_tool_with_source(org_id, tool_name)
    if not row:
        raise ValueError(f"Tool '{tool_name}' not found in registry")
    if not row["enabled"]:
        raise PermissionError(f"Tool '{tool_name}' is disabled by admin")
    allowed_roles = json.loads(row["allowed_roles_json"] or '["owner","admin","member"]')
    if actor_role not in allowed_roles:
        raise PermissionError(f"Role '{actor_role}' is not permitted to run '{tool_name}'")

    schema = json.loads(row.get("input_schema_json") or "{}")
    _validate_tool_arguments(schema, args)
    qualified_id = f"{row['source_type']}:{row['source_id']}:{row['tool_name']}"

    if row["approval_required"] and not skip_approval:
        ap = ec.propose_enterprise_write(
            org_id,
            system_key=row["source_type"] if row["source_type"] in ec.VALID_SYSTEMS else "website",
            operation=f"{row['source_name']}:{row['tool_name']}",
            target_id=str(args.get("id") or args.get("order_id") or qualified_id),
            summary=f"Execute {row['source_name']} tool `{qualified_id}` with {json.dumps(args)[:180]}",
            payload={
                "registry_tool": True,
                "tool_id": row["id"],
                "tool_name": qualified_id,
                "arguments": args,
            },
            requested_by=actor,
        )
        return {"ok": True, "status": "approval_required", "approval": ap}

    headers = _auth_headers(row["auth_type"], row["credentials_enc"])
    checked_at = _now()
    if row["source_type"] == "mcp":
        res = _mcp_rpc(row["base_url"], headers, "tools/call", {"name": row["tool_name"], "arguments": args}, req_id=3)
        return {"ok": True, "source": row["source_name"], "tool": qualified_id, "checked_at": checked_at, "result": res}

    # OpenAPI HTTP execution
    path = str(row["http_path"] or "")
    q_params: dict[str, Any] = {}
    body_payload = args.get("body") if isinstance(args.get("body"), dict) else None
    for k, v in args.items():
        if k == "body":
            continue
        if f"{{{k}}}" in path:
            path = path.replace(f"{{{k}}}", str(v))
        else:
            q_params[k] = v
    url = _validate_outbound_url(f"{row['base_url'].rstrip('/')}{path}")
    resp = httpx.request(row["http_method"], url, headers=headers, params=q_params or None, json=body_payload, timeout=12.0, follow_redirects=False)
    try:
        data = resp.json() if resp.content else {}
    except Exception:
        data = {"raw": resp.text[:500]}
    return {
        "ok": resp.status_code < 400,
        "source": row["source_name"],
        "tool": tool_name,
        "status_code": resp.status_code,
        "checked_at": checked_at,
        "data": data,
    }


def get_provider_neutral_tools(org_id: str) -> list[dict[str, Any]]:
    """Export all enabled Enterprise + MCP + OpenAPI tools in provider-neutral JSON Schema format."""
    built_in = [
        {
            "name": "lookup_order_across_systems",
            "description": "Look up an order across Uniware, SAP, Salesforce, and Company Website API, returning sources, timestamps, and discrepancies.",
            "parameters": {
                "type": "object",
                "properties": {"order_id": {"type": "string", "description": "Order ID to look up"}},
                "required": ["order_id"],
            },
        },
        {
            "name": "find_salesforce_customer",
            "description": "Search Salesforce Accounts and Opportunities safely.",
            "parameters": {
                "type": "object",
                "properties": {"query_text": {"type": "string", "description": "Customer or opportunity search term"}},
                "required": ["query_text"],
            },
        },
        {
            "name": "propose_enterprise_write",
            "description": "Propose a mutating write action in Uniware, SAP, Website, or Salesforce for human approval.",
            "parameters": {
                "type": "object",
                "properties": {
                    "system_key": {"type": "string", "description": "uniware, sap, website, or salesforce"},
                    "operation": {"type": "string"},
                    "target_id": {"type": "string"},
                    "summary": {"type": "string"},
                },
                "required": ["system_key", "operation", "target_id", "summary"],
            },
        },
    ]
    reg = list_registry_tools(org_id)["tools"]
    for t in reg:
        if t["enabled"]:
            built_in.append({
                "name": t["tool_name"],
                "description": f"[{t['source_name']}] {t['description']}",
                "parameters": t["input_schema"] or {"type": "object", "properties": {}},
            })
    return built_in


def dispatch_provider_tool(org_id: str, tool_name: str, args: dict[str, Any], actor_role: str = "member", actor: str = "user") -> dict[str, Any]:
    """Execute a tool by name from either built-in enterprise adapters or the dynamic MCP/OpenAPI registry."""
    if tool_name == "lookup_order_across_systems":
        return ec.lookup_order_across_systems(org_id, str(args.get("order_id") or ""))
    if tool_name == "find_salesforce_customer":
        return ec.find_salesforce_customer(org_id, str(args.get("query_text") or ""))
    if tool_name == "propose_enterprise_write":
        return ec.propose_enterprise_write(
            org_id,
            system_key=str(args.get("system_key") or "sap"),
            operation=str(args.get("operation") or "update"),
            target_id=str(args.get("target_id") or ""),
            summary=str(args.get("summary") or "Proposed action"),
            payload=args,
            requested_by=actor,
        )
    return execute_registry_tool(org_id, tool_name, args, actor_role=actor_role, actor=actor)
