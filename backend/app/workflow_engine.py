"""Per-organization Visual Agent Workflow Builder & Preview Execution Engine."""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from typing import Any

from . import store
from .guardrails import evaluate_guardrail


def default_workflow_graph() -> dict[str, Any]:
    return {
        "name": "AVTARA Enterprise Alex Workflow",
        "published": True,
        "nodes": [
            {"id": "start", "type": "start", "label": "Start (Voice / Chat / Sheet)", "x": 40, "y": 170, "config": {"input": "user_message"}},
            {"id": "classifier", "type": "classifier", "label": "Intent Classifier (JSON)", "x": 270, "y": 170, "config": {"routes": ["sf_build", "sf_crm", "sf_dev", "meeting"]}},
            {"id": "guardrail", "type": "guardrail", "label": "Org Guardrails Check", "x": 500, "y": 170, "config": {"block_deletes": True, "flow_first": True}},
            {"id": "router", "type": "if_else", "label": "If / Else Branch", "x": 730, "y": 170, "config": {"field": "route"}},
            {"id": "sf_build", "type": "loop_critic", "label": "SF Build & Critic Loop", "x": 970, "y": 40, "config": {"agent": "sf_build_review_loop", "max_iterations": 2}},
            {"id": "sf_crm", "type": "agent", "label": "SF CRM & SOQL Agent", "x": 970, "y": 140, "config": {"agent": "sf_crm_agent"}},
            {"id": "sf_dev", "type": "agent", "label": "SF Developer (Apex)", "x": 970, "y": 240, "config": {"agent": "sf_developer_agent"}},
            {"id": "meeting", "type": "agent", "label": "Meeting & Calendar Agent", "x": 970, "y": 340, "config": {"agent": "avtara_alex"}},
            {"id": "end", "type": "end", "label": "Rich Widget / Voice Reply", "x": 1220, "y": 170, "config": {"widget": True}},
        ],
        "edges": [
            {"from": "start", "to": "classifier"},
            {"from": "classifier", "to": "guardrail"},
            {"from": "guardrail", "to": "router"},
            {"from": "router", "to": "sf_build", "label": "sf_build"},
            {"from": "router", "to": "sf_crm", "label": "sf_crm"},
            {"from": "router", "to": "sf_dev", "label": "sf_dev"},
            {"from": "router", "to": "meeting", "label": "meeting"},
            {"from": "sf_build", "to": "end"},
            {"from": "sf_crm", "to": "end"},
            {"from": "sf_dev", "to": "end"},
            {"from": "meeting", "to": "end"},
        ],
    }


def _ensure_table() -> None:
    if store.use_supabase():
        return
    store.init_db()
    with store._lock, store._conn() as c:
        c.execute(
            """
            CREATE TABLE IF NOT EXISTS org_workflows (
                org_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                nodes_json TEXT NOT NULL,
                edges_json TEXT NOT NULL,
                published INTEGER NOT NULL DEFAULT 1,
                updated_at TEXT NOT NULL
            )
            """
        )


def get_org_workflow(org_id: str) -> dict[str, Any]:
    if store.use_supabase():
        rows = store._sb_get("org_workflows", {"org_id": f"eq.{org_id}", "limit": "1"})
        row = rows[0] if rows else None
    else:
        _ensure_table()
        with store._lock, store._conn() as c:
            row = c.execute("SELECT * FROM org_workflows WHERE org_id = ?", (org_id,)).fetchone()
    if not row:
        d = default_workflow_graph()
        return {"org_id": org_id, **d, "updated_at": ""}
    return {
        "org_id": org_id,
        "name": row["name"],
        "nodes": json.loads(row["nodes_json"] or "[]"),
        "edges": json.loads(row["edges_json"] or "[]"),
        "published": bool(row["published"]),
        "updated_at": row["updated_at"],
    }


def save_org_workflow(
    org_id: str,
    name: str,
    nodes: list[dict[str, Any]],
    edges: list[dict[str, Any]],
    published: bool = True,
) -> dict[str, Any]:
    store.ensure_org(org_id)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    clean_name = (name or "AVTARA Enterprise Alex Workflow").strip()
    if store.use_supabase():
        store._sb_upsert(
            "org_workflows",
            {
                "org_id": org_id,
                "name": clean_name,
                "nodes_json": json.dumps(nodes),
                "edges_json": json.dumps(edges),
                "published": bool(published),
                "updated_at": now,
            },
            on_conflict="org_id",
        )
        return {
            "org_id": org_id,
            "name": clean_name,
            "nodes": nodes,
            "edges": edges,
            "published": bool(published),
            "updated_at": now,
        }
    _ensure_table()
    with store._lock, store._conn() as c:
        c.execute(
            """
            INSERT INTO org_workflows (org_id, name, nodes_json, edges_json, published, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(org_id) DO UPDATE SET
                name = excluded.name,
                nodes_json = excluded.nodes_json,
                edges_json = excluded.edges_json,
                published = excluded.published,
                updated_at = excluded.updated_at
            """,
            (org_id, clean_name, json.dumps(nodes), json.dumps(edges), 1 if published else 0, now),
        )
    return {
        "org_id": org_id,
        "name": clean_name,
        "nodes": nodes,
        "edges": edges,
        "published": bool(published),
        "updated_at": now,
    }


def classify_intent(message: str) -> dict[str, Any]:
    """Fast deterministic intent classifier matching the visual workflow's Classifier node."""
    low = (message or "").lower()
    if any(w in low for w in ("apex", "apex trigger", "lwc", "test class", "anonymous apex")) or (
        "trigger" in low and "record-triggered" not in low and "flow" not in low
    ):
        return {"route": "sf_dev", "confidence": 0.94, "reason": "Apex/code keyword detected"}
    if any(w in low for w in ("flow", "custom field", "picklist", "formula", "automate", "scoring", "validation rule", "create field")):
        return {"route": "sf_build", "confidence": 0.95, "reason": "Salesforce declarative build/schema task detected"}
    if any(w in low for w in ("how many", "count", "soql", "pipeline", "opportunity", "leads created", "report", "dashboard")):
        return {"route": "sf_crm", "confidence": 0.93, "reason": "Salesforce CRM/Analytics read query detected"}
    if any(w in low for w in ("meeting", "schedule", "calendar", "invite", "zoom", "meet.google", "teams")):
        return {"route": "meeting", "confidence": 0.95, "reason": "Meeting/Calendar intent detected"}
    if any(w in low for w in ("lead", "salesforce", "account", "contact")):
        return {"route": "sf_build", "confidence": 0.85, "reason": "General Salesforce task"}
    return {"route": "meeting", "confidence": 0.80, "reason": "Default assistant/meeting route"}


def run_workflow_preview(org_id: str, message: str, dry_run: bool = True) -> dict[str, Any]:
    """Execute the org's saved visual workflow step-by-step and return an auditable node trace."""
    wf = get_org_workflow(org_id)
    trace: list[dict[str, Any]] = []
    t0 = time.perf_counter()

    # 1. Start node
    trace.append({"node_id": "start", "label": "Start", "type": "start", "status": "ok", "ms": 1, "output": f"Input: {message[:120]}"})

    # 2. Classifier node
    t1 = time.perf_counter()
    cls = classify_intent(message)
    trace.append({
        "node_id": "classifier",
        "label": "Intent Classifier",
        "type": "classifier",
        "status": "ok",
        "ms": max(1, int((time.perf_counter() - t1) * 1000)),
        "output": f"route={cls['route']} ({int(cls['confidence'] * 100)}%) — {cls['reason']}",
    })

    # 3. Guardrail node
    t2 = time.perf_counter()
    gr = evaluate_guardrail(org_id, "sf_plan", message)
    trace.append({
        "node_id": "guardrail",
        "label": "Org Guardrails Check",
        "type": "guardrail",
        "status": gr["status"],
        "ms": max(1, int((time.perf_counter() - t2) * 1000)),
        "output": "; ".join(gr["violations"] or gr["warnings"] or ["All org guardrails passed."]),
    })
    if not gr["allowed"]:
        trace.append({"node_id": "end", "label": "End (Blocked)", "type": "end", "status": "blocked", "ms": 1, "output": gr["violations"][0]})
        return {
            "ok": False,
            "blocked": True,
            "route": cls["route"],
            "guardrail": gr,
            "trace": trace,
            "reply": gr["violations"][0],
            "total_ms": max(1, int((time.perf_counter() - t0) * 1000)),
        }

    # 4. If/Else Router node
    route = cls["route"]
    trace.append({"node_id": "router", "label": "If / Else Branch", "type": "if_else", "status": "ok", "ms": 1, "output": f"Matched branch → {route}"})

    # 5. Specialist Agent / Loop & Critic node
    t3 = time.perf_counter()
    if dry_run:
        agent_out = f"[Dry-Run Preview] Would invoke `{route}` with org context & learned rules."
        if route == "sf_build":
            agent_out = "[Dry-Run Preview] Would invoke `sf_build_review_loop` (Builder → Critic Loop, max 2 iterations) after user approval."
    else:
        from .adk_runner import run_adk_chat

        res = run_adk_chat(org_id, message, session_id=f"wf_preview_{org_id}")
        agent_out = res.get("reply") or "Done."

    node_match = next((n for n in wf["nodes"] if n.get("id") == route), {"id": route, "label": route, "type": "agent"})
    trace.append({
        "node_id": node_match["id"],
        "label": node_match.get("label", route),
        "type": node_match.get("type", "agent"),
        "status": "ok",
        "ms": max(1, int((time.perf_counter() - t3) * 1000)),
        "output": agent_out[:300],
    })

    # 6. End node
    trace.append({"node_id": "end", "label": "Rich Widget / Voice Reply", "type": "end", "status": "ok", "ms": 1, "output": "Response ready for Chat Widget / Voice."})
    return {
        "ok": True,
        "blocked": False,
        "route": route,
        "guardrail": gr,
        "trace": trace,
        "reply": agent_out,
        "total_ms": max(1, int((time.perf_counter() - t0) * 1000)),
    }


# ---------------------------------------------------------------------------
# Custom User-Built Automation Flows (Per-Org Visual Flow Builder + Runner + SF Deploy)
# ---------------------------------------------------------------------------

def _ensure_custom_flows_table() -> None:
    if store.use_supabase():
        return
    store.init_db()
    with store._lock, store._conn() as c:
        c.execute(
            """
            CREATE TABLE IF NOT EXISTS org_custom_flows (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                org_id TEXT NOT NULL,
                name TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                nodes_json TEXT NOT NULL,
                edges_json TEXT NOT NULL,
                published INTEGER NOT NULL DEFAULT 1,
                sf_flow_api_name TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL
            )
            """
        )


def default_custom_flow_templates() -> list[dict[str, Any]]:
    return [
        {
            "key": "lead_field_update",
            "name": "Lead Industry Auto-Update",
            "description": "When Lead Industry = IT, set Description to Technology Lead.",
            "nodes": [
                {"id": "trig_1", "type": "trigger", "label": "Lead Created / Updated", "x": 40, "y": 140, "config": {"object": "Lead", "event": "CreateAndUpdate"}},
                {"id": "cond_1", "type": "condition", "label": "If Industry = IT", "x": 290, "y": 140, "config": {"field": "Industry", "operator": "equals", "value": "IT"}},
                {"id": "act_1", "type": "sf_update", "label": "Set Description = Technology Lead", "x": 550, "y": 80, "config": {"object": "Lead", "field": "Description", "value": "Technology Lead"}},
                {"id": "end_1", "type": "end", "label": "Done", "x": 820, "y": 140, "config": {}},
            ],
            "edges": [
                {"from": "trig_1", "to": "cond_1"},
                {"from": "cond_1", "to": "act_1", "label": "true"},
                {"from": "act_1", "to": "end_1"},
            ],
        },
        {
            "key": "vip_lead_task",
            "name": "High-Value Lead Follow-Up",
            "description": "If AnnualRevenue >= 100000, create a follow-up Task and send alert email.",
            "nodes": [
                {"id": "trig_1", "type": "trigger", "label": "Lead Created", "x": 40, "y": 140, "config": {"object": "Lead", "event": "Create"}},
                {"id": "cond_1", "type": "condition", "label": "AnnualRevenue >= 100000", "x": 290, "y": 140, "config": {"field": "AnnualRevenue", "operator": "gte", "value": "100000"}},
                {"id": "act_1", "type": "sf_task", "label": "Create Follow-Up Task", "x": 550, "y": 70, "config": {"subject": "Call VIP Lead", "priority": "High"}},
                {"id": "act_2", "type": "sf_email", "label": "Send VIP Alert Email", "x": 550, "y": 210, "config": {"to": "$Record.Email", "subject": "Welcome VIP Lead", "body": "Thank you for contacting us!"}},
                {"id": "end_1", "type": "end", "label": "Done", "x": 820, "y": 140, "config": {}},
            ],
            "edges": [
                {"from": "trig_1", "to": "cond_1"},
                {"from": "cond_1", "to": "act_1", "label": "true"},
                {"from": "act_1", "to": "act_2"},
                {"from": "act_2", "to": "end_1"},
            ],
        },
    ]


def _row_to_custom_flow(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "org_id": row["org_id"],
        "name": row["name"],
        "description": row["description"],
        "nodes": json.loads(row["nodes_json"] or "[]"),
        "edges": json.loads(row["edges_json"] or "[]"),
        "published": bool(row["published"]),
        "sf_flow_api_name": row["sf_flow_api_name"] or "",
        "updated_at": row["updated_at"],
    }


def list_custom_flows(org_id: str) -> list[dict[str, Any]]:
    if store.use_supabase():
        rows = store._sb_get("org_custom_flows", {"org_id": f"eq.{org_id}", "order": "id.desc"})
        return [_row_to_custom_flow(r) for r in rows]
    _ensure_custom_flows_table()
    with store._lock, store._conn() as c:
        rows = c.execute(
            "SELECT * FROM org_custom_flows WHERE org_id = ? ORDER BY id DESC",
            (org_id,),
        ).fetchall()
    return [_row_to_custom_flow(r) for r in rows]


def get_custom_flow(org_id: str, flow_id: int) -> dict[str, Any] | None:
    if store.use_supabase():
        rows = store._sb_get("org_custom_flows", {"id": f"eq.{flow_id}", "org_id": f"eq.{org_id}", "limit": "1"})
        return _row_to_custom_flow(rows[0]) if rows else None
    _ensure_custom_flows_table()
    with store._lock, store._conn() as c:
        row = c.execute(
            "SELECT * FROM org_custom_flows WHERE id = ? AND org_id = ?",
            (flow_id, org_id),
        ).fetchone()
    return _row_to_custom_flow(row) if row else None


def save_custom_flow(
    org_id: str,
    name: str,
    nodes: list[dict[str, Any]],
    edges: list[dict[str, Any]],
    *,
    flow_id: int | None = None,
    description: str = "",
    published: bool = True,
    sf_flow_api_name: str | None = None,
) -> dict[str, Any]:
    store.ensure_org(org_id)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    clean_name = (name or "Untitled Automation Flow").strip()
    if store.use_supabase():
        if flow_id:
            existing_rows = store._sb_get("org_custom_flows", {"id": f"eq.{flow_id}", "org_id": f"eq.{org_id}", "limit": "1"})
            if existing_rows:
                api_name = existing_rows[0].get("sf_flow_api_name", "") if sf_flow_api_name is None else sf_flow_api_name
                updated = store._sb_patch(
                    "org_custom_flows",
                    {"id": f"eq.{flow_id}", "org_id": f"eq.{org_id}"},
                    {
                        "name": clean_name,
                        "description": description,
                        "nodes_json": json.dumps(nodes),
                        "edges_json": json.dumps(edges),
                        "published": bool(published),
                        "sf_flow_api_name": api_name,
                        "updated_at": now,
                    },
                )
                return _row_to_custom_flow(updated[0])
        created = store._sb_post(
            "org_custom_flows",
            {
                "org_id": org_id,
                "name": clean_name,
                "description": description,
                "nodes_json": json.dumps(nodes),
                "edges_json": json.dumps(edges),
                "published": bool(published),
                "sf_flow_api_name": sf_flow_api_name or "",
                "updated_at": now,
            },
        )
        return _row_to_custom_flow(created[0])
    _ensure_custom_flows_table()
    with store._lock, store._conn() as c:
        if flow_id:
            existing = c.execute(
                "SELECT * FROM org_custom_flows WHERE id = ? AND org_id = ?",
                (flow_id, org_id),
            ).fetchone()
            if existing:
                api_name = existing["sf_flow_api_name"] if sf_flow_api_name is None else sf_flow_api_name
                c.execute(
                    """
                    UPDATE org_custom_flows
                    SET name = ?, description = ?, nodes_json = ?, edges_json = ?, published = ?, sf_flow_api_name = ?, updated_at = ?
                    WHERE id = ? AND org_id = ?
                    """,
                    (clean_name, description, json.dumps(nodes), json.dumps(edges), 1 if published else 0, api_name, now, flow_id, org_id),
                )
                row = c.execute("SELECT * FROM org_custom_flows WHERE id = ?", (flow_id,)).fetchone()
                return _row_to_custom_flow(row)
        cur = c.execute(
            """
            INSERT INTO org_custom_flows (org_id, name, description, nodes_json, edges_json, published, sf_flow_api_name, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (org_id, clean_name, description, json.dumps(nodes), json.dumps(edges), 1 if published else 0, sf_flow_api_name or "", now),
        )
        row = c.execute("SELECT * FROM org_custom_flows WHERE id = ?", (cur.lastrowid,)).fetchone()
        return _row_to_custom_flow(row)


def delete_custom_flow(org_id: str, flow_id: int) -> bool:
    if store.use_supabase():
        rows = store._sb_delete("org_custom_flows", {"id": f"eq.{flow_id}", "org_id": f"eq.{org_id}"})
        return len(rows) > 0
    _ensure_custom_flows_table()
    with store._lock, store._conn() as c:
        cur = c.execute("DELETE FROM org_custom_flows WHERE id = ? AND org_id = ?", (flow_id, org_id))
        return cur.rowcount > 0


def _eval_condition(record: dict[str, Any], cfg: dict[str, Any]) -> bool:
    field = str(cfg.get("field") or "").strip()
    op = str(cfg.get("operator") or "equals").strip().lower()
    expected = str(cfg.get("value") or "").strip()
    actual_raw = record.get(field)
    actual = "" if actual_raw is None else str(actual_raw).strip()
    if op in ("equals", "==", "="):
        return actual.lower() == expected.lower()
    if op in ("not_equals", "!="):
        return actual.lower() != expected.lower()
    if op == "contains":
        return expected.lower() in actual.lower()
    try:
        a_num, e_num = float(actual or 0), float(expected or 0)
        if op in ("gte", ">="):
            return a_num >= e_num
        if op in ("gt", ">"):
            return a_num > e_num
        if op in ("lte", "<="):
            return a_num <= e_num
        if op in ("lt", "<"):
            return a_num < e_num
    except ValueError:
        pass
    return False


def run_custom_flow(
    org_id: str,
    flow_id: int,
    sample_record: dict[str, Any] | None = None,
    dry_run: bool = True,
    override_nodes: list[dict[str, Any]] | None = None,
    override_edges: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Walk and execute a user's custom automation flow graph node-by-node."""
    flow = get_custom_flow(org_id, flow_id)
    if not flow:
        raise KeyError("Custom flow not found for this org")
    nodes = override_nodes if override_nodes is not None else flow["nodes"]
    edges = override_edges if override_edges is not None else flow["edges"]
    nodes_by_id = {n["id"]: n for n in nodes if n.get("id")}
    record = dict(sample_record or {"Industry": "IT", "AnnualRevenue": 150000, "LastName": "Milan", "Email": "milan@example.com"})

    # Find entry node (trigger/start or node with no incoming edges)
    incoming = {e["to"] for e in edges if e.get("to")}
    cur_node = next((n for n in nodes if n.get("type") in ("trigger", "start")), None)
    if not cur_node:
        cur_node = next((n for n in nodes if n.get("id") not in incoming), None)
    if not cur_node:
        return {"ok": False, "error": "Flow has no start/trigger node.", "trace": [], "record": record}

    trace: list[dict[str, Any]] = []
    visited: set[str] = set()
    t0 = time.perf_counter()

    while cur_node and cur_node["id"] not in visited and len(visited) < 25:
        nid = cur_node["id"]
        visited.add(nid)
        ntype = cur_node.get("type", "agent")
        cfg = cur_node.get("config") or {}
        nt0 = time.perf_counter()
        branch_label: str | None = None
        status = "ok"
        output = ""

        if ntype in ("trigger", "start"):
            output = f"Triggered on {cfg.get('object', 'Lead')} ({cfg.get('event', 'CreateAndUpdate')})"
        elif ntype == "guardrail":
            gr = evaluate_guardrail(org_id, "sf_plan", json.dumps(record))
            status = gr["status"]
            output = "; ".join(gr["violations"] or gr["warnings"] or ["All org guardrails passed."])
            if not gr["allowed"]:
                trace.append({"node_id": nid, "label": cur_node.get("label", nid), "type": ntype, "status": "blocked", "ms": 1, "output": output})
                return {"ok": False, "blocked": True, "trace": trace, "record": record, "total_ms": max(1, int((time.perf_counter() - t0) * 1000))}
        elif ntype == "condition":
            matched = _eval_condition(record, cfg)
            branch_label = "true" if matched else "false"
            fld = cfg.get("field")
            actual_val = record.get(fld)
            status = "ok" if matched else "warning"
            output = f"{fld} {cfg.get('operator', 'equals')} '{cfg.get('value')}' (actual: '{actual_val}') → {branch_label.upper()}"
        elif ntype == "sf_update":
            fld = str(cfg.get("field") or "Description").strip()
            val = cfg.get("value", "")
            record[fld] = val
            output = f"{'[Dry-Run] ' if dry_run else ''}Set {cfg.get('object', 'Lead')}.{fld} = '{val}'"
        elif ntype == "sf_task":
            subj = cfg.get("subject") or "Follow up"
            output = f"{'[Dry-Run] ' if dry_run else ''}Created Salesforce Task: '{subj}' (Priority: {cfg.get('priority', 'Normal')})"
        elif ntype == "sf_email":
            to_addr = cfg.get("to") or "$Record.Email"
            subj = cfg.get("subject") or "Notification"
            output = f"{'[Dry-Run] ' if dry_run else ''}Queued Email to {to_addr}: '{subj}'"
        elif ntype == "ai_agent":
            prompt = str(cfg.get("prompt") or cur_node.get("label") or "")
            if dry_run:
                output = f"[Dry-Run] AI Agent would run: {prompt[:120]}"
            else:
                from .adk_runner import run_adk_chat

                res = run_adk_chat(org_id, f"{prompt}\nRecord context: {json.dumps(record)}", session_id=f"cflow_{org_id}_{flow_id}")
                output = (res.get("reply") or "Done.")[:240]
        elif ntype == "join":
            incoming_from = [e["from"] for e in edges if e.get("to") == nid]
            mode_val = cfg.get("mode", "merge")
            output = f"Joined {len(incoming_from)} incoming branch(es) ({', '.join(incoming_from) or 'none'}) [mode={mode_val}]"
        elif ntype == "end":
            output = "Automation completed."
        else:
            output = f"Executed {ntype}: {cur_node.get('label', nid)}"

        trace.append({
            "node_id": nid,
            "label": cur_node.get("label", nid),
            "type": ntype,
            "status": status,
            "ms": max(1, int((time.perf_counter() - nt0) * 1000)),
            "output": output,
        })

        # Pick next outgoing edge
        outs = [e for e in edges if e.get("from") == nid]
        nxt_edge = None
        if branch_label is not None:
            nxt_edge = next((e for e in outs if str(e.get("label") or "").strip().lower() == branch_label), None)
            if not nxt_edge and branch_label == "true":
                nxt_edge = next((e for e in outs if not str(e.get("label") or "").strip()), None)
            if not nxt_edge and branch_label == "false":
                trace.append({
                    "node_id": f"{nid}_stop",
                    "label": "Condition Not Met",
                    "type": "end",
                    "status": "warning",
                    "ms": 0,
                    "output": "Condition evaluated to FALSE and no 'false' branch is connected — downstream actions skipped.",
                })
        else:
            nxt_edge = outs[0] if outs else None
        cur_node = nodes_by_id.get(nxt_edge["to"]) if nxt_edge else None

    return {
        "ok": True,
        "blocked": False,
        "flow_id": flow_id,
        "trace": trace,
        "record": record,
        "total_ms": max(1, int((time.perf_counter() - t0) * 1000)),
    }


def deploy_custom_flow_to_salesforce(org_id: str, flow_id: int) -> dict[str, Any]:
    """Compile a user's visual Trigger -> Condition -> Update/Email custom flow into a real active Salesforce Flow."""
    flow = get_custom_flow(org_id, flow_id)
    if not flow:
        raise KeyError("Custom flow not found for this org")
    gr = evaluate_guardrail(org_id, "sf_plan", flow["name"] + " " + flow["description"])
    if not gr["allowed"]:
        return {"ok": False, "blocked": True, "error": gr["violations"][0]}

    trig = next((n for n in flow["nodes"] if n.get("type") == "trigger"), None)
    cond = next((n for n in flow["nodes"] if n.get("type") == "condition"), None)
    upd = next((n for n in flow["nodes"] if n.get("type") == "sf_update"), None)
    email = next((n for n in flow["nodes"] if n.get("type") == "sf_email"), None)

    obj = ((trig or {}).get("config") or {}).get("object") or "Lead"
    cond_cfg = (cond or {}).get("config") or {}
    c_field = str(cond_cfg.get("field") or "Industry").strip()
    c_val = str(cond_cfg.get("value") or "IT").strip()
    api_name = flow["sf_flow_api_name"] or "".join(c if c.isalnum() or c == "_" else "_" for c in flow["name"]).strip("_") or f"AVTARA_Custom_Flow_{flow_id}"

    from . import salesforce_service

    if email and not upd:
        ecfg = email.get("config") or {}
        res = salesforce_service.sf_create_email_flow(
            org_id,
            flow_api_name=api_name,
            label=flow["name"],
            object_name=obj,
            recipient_email=str(ecfg.get("to") or "$Record.Email"),
            subject=str(ecfg.get("subject") or flow["name"]),
            body=str(ecfg.get("body") or "Automated notification from AVTARA."),
            condition_field=c_field if cond else "",
            condition_value=c_val if cond else "",
            activate=True,
        )
    else:
        ucfg = (upd or {}).get("config") or {}
        res = salesforce_service.sf_create_record_triggered_flow(
            org_id,
            flow_api_name=api_name,
            label=flow["name"],
            object_name=obj,
            condition_field=c_field,
            condition_value=c_val,
            update_field=str(ucfg.get("field") or "Description"),
            update_value=str(ucfg.get("value") or "Updated by AVTARA"),
            activate=True,
        )

    if res.get("ok"):
        save_custom_flow(
            org_id,
            flow["name"],
            flow["nodes"],
            flow["edges"],
            flow_id=flow_id,
            description=flow["description"],
            published=True,
            sf_flow_api_name=api_name,
        )
    return {**res, "flow_api_name": api_name}
