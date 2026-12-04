"""End-to-end tests for Plan -> Approve -> Execute -> Verify, Flow, Dashboard, 3-Sheet Excel, and Resume-on-Error."""
from __future__ import annotations

import io
from unittest.mock import patch

import pytest
from openpyxl import load_workbook

from app import email_agents, salesforce_service, store, workflow_planner

TEST_ORG = "4566c476-0e7d-4b0a-84ab-ca78603fc2c3"


def _cleanup_plan(plan_id: int) -> None:
    conn = store._conn()
    try:
        conn.execute("DELETE FROM workflow_plans WHERE id=?", (plan_id,))
        conn.commit()
    finally:
        conn.close()


def test_discoverable_tool_catalog_has_schemas_permissions_and_verification():
    catalog = workflow_planner.get_discoverable_tool_catalog(TEST_ORG)
    by_name = {c["tool_name"]: c for c in catalog}
    for req in (
        "sf_create_custom_field",
        "sf_create_opportunity",
        "sf_create_after_save_task_flow",
        "sf_create_report",
        "sf_create_multi_component_dashboard",
        "send_workflow_summary_email",
    ):
        assert req in by_name
        assert "input_schema" in by_name[req]
        assert "output_schema" in by_name[req]
        assert "permissions" in by_name[req]
        assert "side_effects" in by_name[req]
        assert "verification_method" in by_name[req]


def test_after_save_task_flow_and_multi_component_dashboard_payloads():
    captured_calls: list[tuple[str, str, dict]] = []

    def fake_sf_req(org_id: str, method: str, path: str, body=None):
        captured_calls.append((method, path, body or {}))
        if "/tooling/query" in path:
            return {"ok": True, "data": {"records": []}}
        if "FlowDefinitionView" in path:
            return {"ok": True, "data": {"records": [{"Id": "300XX0000001", "ApiName": "Opp_FollowUp_Automation", "IsActive": True}]}}
        if "/tooling/sobjects/Flow" in path:
            return {"ok": True, "data": {"id": "301XX0000001", "success": True}}
        if "/analytics/dashboards" in path:
            return {"ok": True, "data": {"id": "01ZXX0000001"}}
        return {"ok": True, "data": {}}

    with patch.object(salesforce_service, "_sf_request", side_effect=fake_sf_req), patch.object(
        salesforce_service, "get_salesforce_status", return_value={"connected": True, "instance_url": "https://example.my.salesforce.com"}
    ):
        fl_res = salesforce_service.execute_approved_sf_write(
            TEST_ORG,
            "sf_create_after_save_task_flow",
            {
                "flow_api_name": "Opp_FollowUp_Automation",
                "label": "Opportunity Follow-Up Automation",
                "object_name": "Opportunity",
                "task_subject": "Follow Up - Opportunity",
                "due_date_field": "Next_Follow_Up_Date__c",
                "activate": True,
            },
            actor="admin@company.com",
            actor_role="admin",
        )
        assert fl_res["ok"] is True

        dash_res = salesforce_service.execute_approved_sf_write(
            TEST_ORG,
            "sf_create_multi_component_dashboard",
            {
                "name": "Opportunity Follow-Up Dashboard",
                "components": [
                    {"header": "Total High-Value Opps", "report_id": "00O1", "chart_type": "Metric"},
                    {"header": "Opps by Stage", "report_id": "00O1", "chart_type": "Column"},
                    {"header": "Pending Follow-Up Tasks", "report_id": "00O3", "chart_type": "Table"},
                ],
            },
            actor="admin@company.com",
            actor_role="admin",
        )
        assert dash_res["ok"] is True
        assert dash_res["dashboard_id"] == "01ZXX0000001"
        assert "01ZXX0000001" in dash_res["dashboard_url"]

    flow_post = next(b for m, p, b in captured_calls if "/tooling/sobjects/Flow" in p and m == "POST")
    assert flow_post["Metadata"]["start"]["triggerType"] == "RecordAfterSave"
    assert flow_post["Metadata"]["status"] == "Active"
    assert flow_post["Metadata"]["recordCreates"][0]["object"] == "Task"
    assert flow_post["Metadata"]["decisions"][0]["rules"][0]["doesRequireRecordChangedToMeetCriteria"] is True

    dash_post = next(b for m, p, b in captured_calls if "/analytics/dashboards" in p and m == "POST")
    assert len(dash_post["components"]) == 3


def test_three_report_excel_bundle_full_rows_and_partial_failure():
    # Return >15 rows (22 rows) to verify sf_run_report_full does not truncate to 15 sample rows
    def fake_sf_req_full(org_id: str, method: str, path: str, body=None):
        if "00OFAIL" in path:
            return {"ok": False, "error": "Report 00OFAIL not accessible"}
        rid = path.split("/analytics/reports/")[1].split("?")[0]
        rows = [
            {"dataCells": [{"label": f"Opp {i}", "value": f"Opp {i}"}, {"label": str(550000 + i * 1000), "value": 550000 + i * 1000}]}
            for i in range(22)
        ]
        return {
            "ok": True,
            "data": {
                "reportMetadata": {"id": rid, "name": f"Report_{rid}", "detailColumns": ["OPPORTUNITY_NAME", "AMOUNT"]},
                "reportExtendedMetadata": {
                    "detailColumnInfo": {
                        "OPPORTUNITY_NAME": {"label": "Opportunity Name"},
                        "AMOUNT": {"label": "Amount"},
                    }
                },
                "factMap": {"T!T": {"rows": rows}},
            },
        }

    with patch.object(salesforce_service, "_sf_request", side_effect=fake_sf_req_full):
        bundle = email_agents.export_reports_to_multi_sheet_excel(TEST_ORG, ["00O1", "00O2", "00O3"])
        assert bundle["ok"] is True
        assert len(bundle["sheets"]) == 3
        wb = load_workbook(io.BytesIO(bundle["excel_bytes"]))
        assert len(wb.sheetnames) == 3
        # Header + 22 data rows = 23 rows per sheet (proves no 15-row truncation)
        assert wb[wb.sheetnames[0]].max_row == 23
        assert wb[wb.sheetnames[0]].cell(1, 1).value == "Opportunity Name"

        # Partial failure: if one report fails, email summary must NOT report ok=True
        partial = email_agents.send_workflow_summary_email(
            TEST_ORG,
            to_email="paridamilan2024@gmail.com",
            subject="Partial Failure Test",
            report_ids=["00O1", "00OFAIL"],
            dry_run=True,
        )
        assert partial["ok"] is False
        assert partial["errors"]

        # Disallowed external recipient must be rejected
        with pytest.raises(PermissionError):
            email_agents.send_workflow_summary_email(
                TEST_ORG,
                to_email="random-outsider@evil.com",
                subject="Leak",
                report_ids=["00O1", "00O2", "00O3"],
                dry_run=True,
            )

        # Authorized recipient succeeds in dry_run
        sent = email_agents.send_workflow_summary_email(
            TEST_ORG,
            to_email="paridamilan2024@gmail.com",
            subject="Opportunity Follow-Up Automation Results",
            report_ids=["00O1", "00O2", "00O3"],
            dashboard_url="https://example.my.salesforce.com/lightning/r/Dashboard/01ZXX0000001/view",
            opportunity_ids=["0061", "0062", "0063", "0064", "0065"],
            flow_name="Opp_FollowUp_Automation",
            flow_status="Active",
            dry_run=True,
        )
        assert sent["ok"] is True
        assert len(sent["sheets"]) == 3
        assert sent["attachment_bytes_len"] > 0
        assert "01ZXX0000001" in sent["body"]
        assert "Opp_FollowUp_Automation" in sent["body"]


def test_workflow_plan_validation_and_full_13_step_api_sequence():
    from fastapi.testclient import TestClient
    from app import main
    from app.auth import AuthContext, require_role

    # 1. Argument schema validation rejects invalid step before saving
    with pytest.raises(ValueError, match="argument validation failed"):
        workflow_planner.create_workflow_plan(
            TEST_ORG,
            "Bad args",
            steps=[{"step_id": "s1", "tool_name": "sf_create_custom_field", "arguments": {"object_api_name": "Opportunity"}}],
        )

    # 2. Dependency validation rejects forward/missing depends_on before saving
    with pytest.raises(ValueError, match="invalid/forward/cyclic depends_on"):
        workflow_planner.create_workflow_plan(
            TEST_ORG,
            "Bad deps",
            steps=[
                {
                    "step_id": "s1",
                    "tool_name": "sf_create_custom_field",
                    "arguments": {"object_api_name": "Opportunity", "field_label": "F", "field_api_name": "F__c", "field_type": "Checkbox"},
                    "depends_on": ["nonexistent"],
                }
            ],
        )

    # 3. Full 13-step sequence (3 fields -> 5 Opps -> Flow -> 3 Reports -> Dashboard -> Email) via API routes
    steps = [
        {"step_id": "f1", "tool_name": "sf_create_custom_field", "arguments": {"object_api_name": "Opportunity", "field_label": "Follow-Up Required", "field_api_name": "Follow_Up_Required__c", "field_type": "Checkbox"}},
        {"step_id": "f2", "tool_name": "sf_create_custom_field", "arguments": {"object_api_name": "Opportunity", "field_label": "Next Follow-Up Date", "field_api_name": "Next_Follow_Up_Date__c", "field_type": "Date"}},
        {"step_id": "f3", "tool_name": "sf_create_custom_field", "arguments": {"object_api_name": "Opportunity", "field_label": "Customer Priority", "field_api_name": "Customer_Priority__c", "field_type": "Picklist", "picklist_values": "High,Medium,Low"}},
        *[
            {
                "step_id": f"opp_{i}",
                "tool_name": "sf_create_opportunity",
                "arguments": {"name": f"High Value Deal {i}", "stage_name": "Qualification", "close_date": "2026-12-31", "amount": 550000 + i * 50000},
                "depends_on": ["f1", "f2", "f3"],
            }
            for i in range(1, 6)
        ],
        {"step_id": "flow_1", "tool_name": "sf_create_after_save_task_flow", "arguments": {"flow_api_name": "Opp_FollowUp_Auto", "label": "Opp FollowUp Auto", "object_name": "Opportunity"}, "depends_on": ["f1", "f2"]},
        {"step_id": "rep_1", "tool_name": "sf_create_report", "arguments": {"name": "High-Value Opportunities Report", "report_type": "Opportunity"}, "depends_on": ["opp_1"]},
        {"step_id": "rep_2", "tool_name": "sf_create_report", "arguments": {"name": "Opportunities Requiring Follow-Up Report", "report_type": "Opportunity"}, "depends_on": ["opp_1"]},
        {"step_id": "rep_3", "tool_name": "sf_create_report", "arguments": {"name": "Open Follow-Up Tasks Report", "report_type": "Activity"}, "depends_on": ["flow_1"]},
        {
            "step_id": "dash_1",
            "tool_name": "sf_create_multi_component_dashboard",
            "arguments": {"name": "Opportunity Follow-Up Dashboard", "components": [{"header": "Total High-Value Opps", "report_id": "00O1", "chart_type": "Metric"}]},
            "depends_on": ["rep_1", "rep_2", "rep_3"],
        },
        {
            "step_id": "email_1",
            "tool_name": "send_workflow_summary_email",
            "arguments": {"to_email": "paridamilan2024@gmail.com", "subject": "Opportunity Follow-Up Automation Complete"},
            "depends_on": ["dash_1"],
        },
    ]

    main.app.dependency_overrides[require_role("owner", "admin", "member")] = lambda: AuthContext(
        user_id="mem-1", org_id=TEST_ORG, role="member", email="member@company.com"
    )
    main.app.dependency_overrides[require_role("owner", "admin")] = lambda: AuthContext(
        user_id="adm-1", org_id=TEST_ORG, role="admin", email="paridamilan2024@gmail.com"
    )
    client = TestClient(main.app)
    created = client.post("/api/org/workflows/plan", json={"goal": "Full Opportunity Follow-Up Automation", "steps": steps})
    assert created.status_code == 200
    pid = created.json()["plan"]["id"]
    try:
        appr = client.post(f"/api/org/workflows/{pid}/approve")
        assert appr.status_code == 200
        assert appr.json()["plan"]["status"] == "approved"

        def fake_sf_exec(org_id, tool_name, arguments, *, actor, actor_role):
            if tool_name == "sf_create_multi_component_dashboard":
                return {"ok": True, "dashboard_id": "01ZMOCK1", "dashboard_url": "https://example.my.salesforce.com/lightning/r/Dashboard/01ZMOCK1/view"}
            return {"ok": True, "id": f"ID_{tool_name}", "data": {"id": f"ID_{tool_name}"}}

        with patch.object(salesforce_service, "execute_approved_sf_write", side_effect=fake_sf_exec), patch.object(
            email_agents, "_try_send_smtp", return_value=True
        ):
            exec_res = client.post(f"/api/org/workflows/{pid}/execute")
            assert exec_res.status_code == 200
            plan_out = exec_res.json()["plan"]
            assert plan_out["status"] == "completed"
            assert len(plan_out["steps"]) == 14
            assert all(s["status"] == "verified" for s in plan_out["steps"])
    finally:
        main.app.dependency_overrides.clear()
        _cleanup_plan(pid)


def test_workflow_plan_crash_and_resume_with_reference_passing():
    steps = [
        {
            "step_id": "s1",
            "tool_name": "sf_create_report",
            "arguments": {"name": "CrashResume Rep 1", "report_type": "Opportunity"},
            "depends_on": [],
        },
        {
            "step_id": "s2",
            "tool_name": "sf_create_multi_component_dashboard",
            "arguments": {
                "name": "CrashResume Dash",
                "components": [{"header": "Opps", "report_id": "{{steps.s1.id}}", "chart_type": "Metric"}],
            },
            "depends_on": ["s1"],
        },
        {
            "step_id": "s3",
            "tool_name": "send_workflow_summary_email",
            "arguments": {
                "to_email": "paridamilan2024@gmail.com",
                "subject": "CrashResume Done",
                "dashboard_url": "{{steps.s2.dashboard_url}}",
            },
            "depends_on": ["s2"],
        },
    ]
    plan = workflow_planner.create_workflow_plan(TEST_ORG, "Crash Resume Test", steps=steps, created_by="admin@company.com")
    pid = plan["id"]
    try:
        workflow_planner.approve_workflow_plan(TEST_ORG, pid, actor="admin@company.com", actor_role="admin")
        calls = {"s1": 0, "s2": 0}

        def fake_exec(org_id, tool_name, arguments, *, actor, actor_role):
            if tool_name == "sf_create_report":
                calls["s1"] += 1
                return {"ok": True, "id": "00OCRASH1"}
            if tool_name == "sf_create_multi_component_dashboard":
                calls["s2"] += 1
                assert arguments["components"][0]["report_id"] == "00OCRASH1"
                if calls["s2"] == 1:
                    return {"ok": False, "status": 400, "error": "Simulated pre-commit validation error"}
                return {"ok": True, "dashboard_id": "01ZCRASH1", "dashboard_url": "https://example.my.salesforce.com/lightning/r/Dashboard/01ZCRASH1/view"}
            return {"ok": True}

        with patch.object(salesforce_service, "execute_approved_sf_write", side_effect=fake_exec):
            crashed = workflow_planner.execute_and_verify_plan(
                TEST_ORG, pid, actor="admin@company.com", actor_role="admin", dry_run_email=True
            )
            assert crashed["status"] == "paused_on_error"
            assert crashed["steps"][0]["status"] == "verified"
            assert crashed["steps"][1]["status"] == "failed"
            assert "Simulated pre-commit validation error" in crashed["steps"][1]["error"]

            # Reload from DB and resume: s1 must NOT re-run; s2 + s3 complete using persisted s1 output
            resumed = workflow_planner.execute_and_verify_plan(
                TEST_ORG, pid, actor="admin@company.com", actor_role="admin", dry_run_email=True
            )
            assert resumed["status"] == "completed"
            assert calls == {"s1": 1, "s2": 2}
            assert "01ZCRASH1" in resumed["steps"][2]["result"]["body"]
    finally:
        _cleanup_plan(pid)


def test_mcp_and_openapi_real_http_execution(monkeypatch):
    import json as _json
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from app import mcp_registry

    monkeypatch.setenv("MCP_ALLOW_PRIVATE_NETWORKS", "true")

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def do_POST(self):
            ln = int(self.headers.get("Content-Length") or 0)
            req = _json.loads(self.rfile.read(ln).decode("utf-8"))
            method = req.get("method")
            if method == "initialize":
                res = {"protocolVersion": "2024-11-05", "serverInfo": {"name": "test-mcp"}}
            elif method == "tools/list":
                res = {
                    "tools": [
                        {
                            "name": "echo_order",
                            "description": "Echo an order",
                            "inputSchema": {
                                "type": "object",
                                "required": ["order_id"],
                                "properties": {"order_id": {"type": "string"}},
                            },
                        }
                    ]
                }
            elif method == "tools/call":
                args = (req.get("params") or {}).get("arguments") or {}
                res = {"content": [{"type": "text", "text": f"ECHO:{args.get('order_id')}"}]}
            else:
                res = {}
            body = _json.dumps({"jsonrpc": "2.0", "id": req.get("id", 1), "result": res}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            body = _json.dumps({"order_id": "ORD-77", "status": "shipped"}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

    srv = HTTPServer(("127.0.0.1", 0), _Handler)
    port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    mcp_sid = None
    oa_sid = None
    try:
        disc = mcp_registry.discover_mcp_server(TEST_ORG, name="LiveLocalMCP", mcp_url=f"http://127.0.0.1:{port}/mcp")
        mcp_sid = disc["source_id"]
        qual_mcp = f"mcp:{mcp_sid}:echo_order"
        exec_mcp = mcp_registry.execute_registry_tool(TEST_ORG, qual_mcp, {"order_id": "ORD-42"})
        assert exec_mcp["ok"] is True
        assert exec_mcp["result"]["content"][0]["text"] == "ECHO:ORD-42"

        spec = {
            "openapi": "3.0.0",
            "servers": [{"url": f"http://127.0.0.1:{port}"}],
            "paths": {
                "/orders/{order_id}": {
                    "get": {
                        "operationId": "get_live_order",
                        "parameters": [{"name": "order_id", "in": "path", "required": True, "schema": {"type": "string"}}],
                    }
                }
            },
        }
        oa = mcp_registry.import_openapi_spec(TEST_ORG, name="LiveLocalOpenAPI", spec_json=spec, base_url_override=f"http://127.0.0.1:{port}")
        oa_sid = oa["source_id"]
        exec_oa = mcp_registry.execute_registry_tool(TEST_ORG, f"openapi:{oa_sid}:get_live_order", {"order_id": "ORD-77"})
        assert exec_oa["ok"] is True
        assert exec_oa["data"]["status"] == "shipped"
    finally:
        srv.shutdown()
        srv.server_close()
        conn = store._conn()
        try:
            for sid in (mcp_sid, oa_sid):
                if sid:
                    conn.execute("DELETE FROM registry_tools WHERE source_id=?", (sid,))
                    conn.execute("DELETE FROM plugin_sources WHERE id=?", (sid,))
            conn.commit()
        finally:
            conn.close()


def test_salesforce_read_after_write_verification_blocks_ghost_writes():
    def fake_req(org_id, method, path, body=None):
        if method == "POST" and "/sobjects/Lead/" in path:
            return {"ok": True, "data": {"id": "00QFAKE1"}}
        if method == "GET" and "/sobjects/Lead/00QFAKE1" in path:
            return {"ok": False, "status": 404, "error": "NOT_FOUND"}
        return {"ok": True, "data": {}}

    with patch.object(salesforce_service, "_sf_request", side_effect=fake_req):
        res = salesforce_service.execute_approved_sf_write(
            TEST_ORG, "sf_create_lead", {"last_name": "Ghost", "company": "Test"}, actor="admin", actor_role="admin"
        )
        assert res["ok"] is False
        assert res["verified_read"] is False
        assert "Read-after-write check failed" in res["error"]


def test_plan_approve_execute_verify_and_resume_after_failure():
    steps = [
        {
            "step_id": "step_field",
            "tool_name": "sf_create_custom_field",
            "arguments": {
                "object_api_name": "Opportunity",
                "field_label": "Follow-Up Required",
                "field_api_name": "Follow_Up_Required__c",
                "field_type": "Checkbox",
            },
            "depends_on": [],
            "expected_result": "Field created",
        },
        {
            "step_id": "step_opp",
            "tool_name": "sf_create_opportunity",
            "arguments": {
                "name": "Enterprise Deal 1",
                "stage_name": "Qualification",
                "close_date": "2026-12-31",
                "amount": 650000,
            },
            "depends_on": ["step_field"],
            "expected_result": "Opportunity created",
        },
        {
            "step_id": "step_email",
            "tool_name": "send_workflow_summary_email",
            "arguments": {
                "to_email": "paridamilan2024@gmail.com",
                "subject": "Workflow Complete",
                "opportunity_ids": ["006MOCK1"],
            },
            "depends_on": ["step_opp"],
            "expected_result": "Summary email prepared",
        },
    ]
    plan = workflow_planner.create_workflow_plan(TEST_ORG, "Opportunity Follow-Up E2E", steps=steps, created_by="admin@company.com")
    pid = plan["id"]
    try:
        # Cannot execute before approval
        with pytest.raises(PermissionError):
            workflow_planner.execute_and_verify_plan(TEST_ORG, pid, actor="admin@company.com", actor_role="admin", dry_run_email=True)

        # Member cannot approve
        with pytest.raises(PermissionError):
            workflow_planner.approve_workflow_plan(TEST_ORG, pid, actor="member@company.com", actor_role="member")

        # Owner/admin approves
        approved = workflow_planner.approve_workflow_plan(TEST_ORG, pid, actor="admin@company.com", actor_role="admin")
        assert approved["status"] == "approved"

        # Simulate failure on step_opp, verify step_field stays verified and plan pauses
        call_count = {"field": 0, "opp": 0}

        def fake_exec_fail_opp(org_id, tool_name, arguments, *, actor, actor_role):
            if tool_name == "sf_create_custom_field":
                call_count["field"] += 1
                return {"ok": True, "data": {"id": "00NMOCK1"}}
            if tool_name == "sf_create_opportunity":
                call_count["opp"] += 1
                if call_count["opp"] == 1:
                    return {"ok": False, "status": 400, "error": "Simulated validation error"}
                return {"ok": True, "data": {"id": "006MOCK1"}}
            return {"ok": True}

        with patch.object(salesforce_service, "execute_approved_sf_write", side_effect=fake_exec_fail_opp):
            paused = workflow_planner.execute_and_verify_plan(
                TEST_ORG, pid, actor="admin@company.com", actor_role="admin", dry_run_email=True
            )
            assert paused["status"] == "paused_on_error"
            assert paused["steps"][0]["status"] == "verified"
            assert paused["steps"][1]["status"] == "failed"
            assert paused["steps"][2]["status"] == "pending"

            # Resume from error: step_field must NOT be re-run; step_opp + step_email complete!
            resumed = workflow_planner.execute_and_verify_plan(
                TEST_ORG, pid, actor="admin@company.com", actor_role="admin", dry_run_email=True
            )
            assert resumed["status"] == "completed"
            assert call_count["field"] == 1
            assert call_count["opp"] == 2
            assert all(s["status"] == "verified" for s in resumed["steps"])
    finally:
        _cleanup_plan(pid)


def test_lwc_deploy_read_delete_and_read_after_write_verification():
    # Direct unapproved call must queue approval
    queued = salesforce_service.sf_deploy_lwc(
        TEST_ORG,
        component_name="oppFollowUpCard",
        html_body="<template><p>Follow Up</p></template>",
        js_body="import { LightningElement } from 'lwc'; export default class OppFollowUpCard extends LightningElement {}",
    )
    assert queued["ok"] is False
    assert queued.get("pending_approval") is True

    lwc_store: dict[str, Any] = {"bundle": None, "resources": []}
    captured_posts: list[dict[str, Any]] = []

    def fake_sf_req(org_id: str, method: str, path: str, body=None):
        if "/tooling/query" in path:
            if "LightningComponentResource" in path:
                return {"ok": True, "data": {"records": lwc_store["resources"]}}
            if "LightningComponentBundle" in path:
                recs = [lwc_store["bundle"]] if lwc_store["bundle"] else []
                return {"ok": True, "data": {"records": recs}}
        if method == "POST" and path.endswith("/tooling/sobjects/LightningComponentBundle"):
            lwc_store["bundle"] = {"Id": "0RbXX0000001", "DeveloperName": body["FullName"], "IsExposed": True}
            return {"ok": True, "data": {"id": "0RbXX0000001", "success": True}}
        if method == "POST" and path.endswith("/tooling/sobjects/LightningComponentResource"):
            captured_posts.append(body)
            rid = f"0RdXX000000{len(lwc_store['resources']) + 1}"
            lwc_store["resources"].append(
                {"Id": rid, "FilePath": body["FilePath"], "Format": body["Format"], "Source": body["Source"]}
            )
            return {"ok": True, "data": {"id": rid, "success": True}}
        if method == "DELETE" and "/tooling/sobjects/LightningComponentBundle/0RbXX0000001" in path:
            lwc_store["bundle"] = None
            lwc_store["resources"] = []
            return {"ok": True, "data": {}}
        return {"ok": True, "data": {}}

    with patch.object(salesforce_service, "_sf_request", side_effect=fake_sf_req):
        dep = salesforce_service.execute_approved_sf_write(
            TEST_ORG,
            "sf_deploy_lwc",
            {
                "component_name": "oppFollowUpCard",
                "html_body": "<template><p>Follow Up</p></template>",
                "js_body": "import { LightningElement } from 'lwc'; export default class OppFollowUpCard extends LightningElement {}",
                "is_exposed": True,
            },
            actor="admin@company.com",
            actor_role="admin",
        )
        assert dep["ok"] is True
        assert dep["verified_read"] is True
        assert dep["bundle_id"] == "0RbXX0000001"
        assert len(captured_posts) == 3
        meta_src = next(p["Source"] for p in captured_posts if p["FilePath"].endswith(".js-meta.xml"))
        assert "lightningCommunity__Page" in meta_src
        assert "lightning__RecordPage" in meta_src

        rd = salesforce_service.sf_read_lwc(TEST_ORG, "oppFollowUpCard")
        assert rd["ok"] is True
        assert len(rd["resources"]) == 3

        dlt = salesforce_service.execute_approved_sf_write(
            TEST_ORG, "sf_delete_lwc", {"component_name": "oppFollowUpCard"}, actor="admin@company.com", actor_role="admin"
        )
        assert dlt["ok"] is True
        assert dlt["verified_read"] is True


def test_object_describe_picklists_relationships_and_soql_validation():
    mock_desc = {
        "ok": True,
        "data": {
            "label": "Opportunity",
            "fields": [
                {"name": "Id", "type": "id", "label": "Opportunity ID", "nillable": False, "custom": False},
                {
                    "name": "StageName",
                    "type": "picklist",
                    "label": "Stage",
                    "nillable": False,
                    "custom": False,
                    "picklistValues": [
                        {"value": "Prospecting", "active": True},
                        {"value": "Negotiation/Review", "active": True},
                    ],
                },
                {
                    "name": "AccountId",
                    "type": "reference",
                    "label": "Account ID",
                    "nillable": True,
                    "custom": False,
                    "referenceTo": ["Account"],
                    "relationshipName": "Account",
                },
            ],
            "childRelationships": [{"childSObject": "Task", "field": "WhatId", "relationshipName": "Tasks"}],
        },
    }
    with patch.object(salesforce_service, "_sf_request", return_value=mock_desc):
        desc = salesforce_service.sf_describe_object(TEST_ORG, "Opportunity")
        assert desc["ok"] is True
        assert "StageName" in desc["picklists"]
        assert desc["picklists"]["StageName"] == ["Prospecting", "Negotiation/Review"]
        assert desc["relationships"][0]["relationshipName"] == "Account"
        assert desc["child_relationships"][0]["childSObject"] == "Task"

        val_ok = salesforce_service.sf_validate_soql_fields(TEST_ORG, "Opportunity", ["Stage", "AccountId"])
        assert val_ok["ok"] is True
        assert val_ok["resolved_map"]["Stage"] == "StageName"

        val_bad = salesforce_service.sf_validate_soql_fields(TEST_ORG, "Opportunity", ["StageName", "Fake_Field__c"])
        assert val_bad["ok"] is False
        assert val_bad["invalid_fields"] == ["Fake_Field__c"]


def test_record_delete_bulk_operations_and_apex_tests():
    deleted_ids: set[str] = set()

    def fake_sf_req(org_id: str, method: str, path: str, body=None):
        if method == "DELETE" and "/sobjects/Opportunity/006DEL1" in path:
            deleted_ids.add("006DEL1")
            return {"ok": True, "data": {}}
        if method == "GET" and "/sobjects/Opportunity/006DEL1" in path:
            if "006DEL1" in deleted_ids:
                return {"ok": False, "status_code": 404, "error": "NOT_FOUND"}
            return {"ok": True, "data": {"Id": "006DEL1"}}
        if method == "POST" and "/composite/sobjects" in path:
            return {"ok": True, "data": [{"id": "006BLK1", "success": True}, {"id": "006BLK2", "success": True}]}
        if method == "GET" and "/sobjects/Opportunity/006BLK1" in path:
            return {"ok": True, "data": {"Id": "006BLK1"}}
        if method == "POST" and "/tooling/runTestsSynchronous" in path:
            if body and body.get("tests", [{}])[0].get("className") == "FailingTest":
                return {
                    "ok": True,
                    "data": {
                        "numTestsRun": 2,
                        "failures": [{"name": "FailingTest", "methodName": "testFail", "message": "Assertion failed"}],
                        "successes": [{"name": "FailingTest", "methodName": "testPass"}],
                        "codeCoverage": [{"name": "OppService", "numLocations": 20, "numLocationsNotCovered": 4}],
                    },
                }
            return {
                "ok": True,
                "data": {
                    "numTestsRun": 2,
                    "failures": [],
                    "successes": [{"name": "OppServiceTest", "methodName": "testCreate"}],
                    "codeCoverage": [{"name": "OppService", "numLocations": 20, "numLocationsNotCovered": 2}],
                },
            }
        if "/tooling/query" in path and "ApexTestResult" in path:
            return {"ok": True, "data": {"records": [{"Id": "07M1", "Outcome": "Pass", "MethodName": "testCreate"}]}}
        if "/tooling/query" in path and "ApexCodeCoverageAggregate" in path:
            return {
                "ok": True,
                "data": {"records": [{"ApexClassOrTrigger": {"Name": "OppService"}, "NumLinesCovered": 18, "NumLinesUncovered": 2}]},
            }
        return {"ok": True, "data": {}}

    with patch.object(salesforce_service, "_sf_request", side_effect=fake_sf_req):
        del_res = salesforce_service.execute_approved_sf_write(
            TEST_ORG,
            "sf_delete_record",
            {"object_name": "Opportunity", "record_id": "006DEL1"},
            actor="admin@company.com",
            actor_role="admin",
        )
        assert del_res["ok"] is True
        assert del_res["verified_read"] is True

        blk_res = salesforce_service.execute_approved_sf_write(
            TEST_ORG,
            "sf_bulk_records",
            {"object_name": "Opportunity", "operation": "create", "records": [{"Name": "A"}, {"Name": "B"}]},
            actor="admin@company.com",
            actor_role="admin",
        )
        assert blk_res["ok"] is True
        assert blk_res["verified_read"] is True
        assert blk_res["ids"] == ["006BLK1", "006BLK2"]

        pass_res = salesforce_service.sf_run_apex_tests(TEST_ORG, class_names=["OppServiceTest"])
        assert pass_res["ok"] is True
        assert pass_res["code_coverage"][0]["coveragePercent"] == 90.0

        fail_res = salesforce_service.sf_run_apex_tests(TEST_ORG, class_names=["FailingTest"])
        assert fail_res["ok"] is False
        assert fail_res["num_failures"] == 1
        assert "rollback_guidance" in fail_res

        agg_res = salesforce_service.sf_get_apex_test_results(TEST_ORG)
        assert agg_res["ok"] is True
        assert agg_res["code_coverage"][0]["coveragePercent"] == 90.0


def test_workflow_worker_locking_timeout_and_cancellation():
    import time
    import pytest

    orig_sb = store.use_supabase
    store.use_supabase = lambda: False
    try:
        plan = workflow_planner.create_workflow_plan(
            TEST_ORG,
            "Lock & Cancel Test",
            steps=[
                {
                    "step_id": "s1",
                    "tool_name": "sf_validate_soql_fields",
                    "arguments": {"object_name": "Opportunity", "field_names": ["Id"]},
                    "depends_on": [],
                }
            ],
            created_by="admin@company.com",
        )
        pid = plan["id"]

        # Simulate active worker lock
        workflow_planner._acquire_plan_lock(TEST_ORG, pid, "other-worker:123")
        try:
            with pytest.raises(RuntimeError, match="currently locked"):
                workflow_planner.execute_and_verify_plan(TEST_ORG, pid, actor="admin@company.com", actor_role="admin")
        finally:
            workflow_planner._release_plan_lock(TEST_ORG, pid, "other-worker:123")

        # Timeout enforcement pauses plan cleanly
        def slow_validate(org_id: str, object_name: str, field_names: list[str]):
            time.sleep(0.05)
            return {"ok": True, "valid_fields": field_names}

        with patch.object(salesforce_service, "sf_validate_soql_fields", side_effect=slow_validate):
            timed_out = workflow_planner.execute_and_verify_plan(
                TEST_ORG, pid, actor="admin@company.com", actor_role="admin", step_timeout_seconds=0.01
            )
            assert timed_out["status"] == "paused_on_error"
            assert "exceeded timeout" in timed_out["steps"][0]["error"]

        # Cancel blocks further execution
        cancelled = workflow_planner.cancel_workflow_plan(TEST_ORG, pid, actor="admin@company.com", actor_role="admin")
        assert cancelled["status"] == "cancelled"
        with pytest.raises(PermissionError, match="cancelled"):
            workflow_planner.execute_and_verify_plan(TEST_ORG, pid, actor="admin@company.com", actor_role="admin")
    finally:
        store.use_supabase = orig_sb


def test_security_credential_rotation_and_plan_hash_tamper_detection():
    import json
    import pytest

    orig_sb = store.use_supabase
    store.use_supabase = lambda: False
    try:
        # Credential rotation overwrites encrypted token for same org
        res_org = store.create_org("Rotation Test Org")["id"]
        salesforce_service.connect_salesforce(res_org, "https://rot.my.salesforce.com", "token-v1")
        row1 = salesforce_service._sf_get_row(res_org)
        salesforce_service.connect_salesforce(res_org, "https://rot.my.salesforce.com", "token-v2")
        row2 = salesforce_service._sf_get_row(res_org)
        assert row1 is not None and row2 is not None
        assert row1["token_enc"] != row2["token_enc"]
        assert salesforce_service.decrypt_secret(row2["token_enc"]) == "token-v2"

        # Plan hash tamper detection: modifying step arguments after approval must block execution
        plan = workflow_planner.create_workflow_plan(
            TEST_ORG,
            "Tamper Detection",
            steps=[
                {
                    "step_id": "s1",
                    "tool_name": "sf_create_opportunity",
                    "arguments": {"name": "Safe Opp", "stage_name": "Prospecting", "close_date": "2026-12-31"},
                    "depends_on": [],
                }
            ],
            created_by="admin@company.com",
        )
        pid = plan["id"]
        workflow_planner.approve_workflow_plan(TEST_ORG, pid, actor="admin@company.com", actor_role="admin")

        # Tamper with stored steps_json directly in SQLite
        tampered = plan["steps"]
        tampered[0]["arguments"]["name"] = "Tampered Opp"
        conn = store._conn()
        try:
            conn.execute("UPDATE workflow_plans SET steps_json=? WHERE id=?", (json.dumps(tampered), pid))
            conn.commit()
        finally:
            conn.close()

        with pytest.raises(PermissionError, match="not approved for its exact current payload"):
            workflow_planner.execute_and_verify_plan(TEST_ORG, pid, actor="admin@company.com", actor_role="admin")
    finally:
        store.use_supabase = orig_sb


def test_supabase_worker_locking_and_background_queue_execution():
    from concurrent.futures import ThreadPoolExecutor
    from datetime import datetime, timezone
    import threading
    import time
    from fastapi.testclient import TestClient
    import pytest
    from app.main import app

    # 1. Verify atomic Supabase DB-level worker lock under simultaneous concurrent claims
    orig_sb = store.use_supabase
    sb_lock = threading.Lock()
    sb_row: dict[str, Any] = {"locked_by": "", "locked_at": ""}

    def fake_sb_patch_atomic(table: str, filters: dict[str, str], payload: dict[str, Any]):
        assert table == "workflow_plans"
        with sb_lock:
            if "or" in filters:
                # Atomic conditional claim: (locked_by == '' or locked_at < stale_before)
                stale_before = filters["or"].split("locked_at.lt.")[1].rstrip(")")
                if sb_row["locked_by"] == "" or sb_row["locked_at"] < stale_before:
                    sb_row.update(payload)
                    return [dict(sb_row)]
                return []
            if "locked_by" in filters and filters["locked_by"].startswith("eq."):
                expected = filters["locked_by"][3:]
                if sb_row["locked_by"] != expected:
                    return []
            sb_row.update(payload)
            return [dict(sb_row)]

    store.use_supabase = lambda: True
    try:
        with patch.object(store, "_sb_patch", side_effect=fake_sb_patch_atomic):
            barrier = threading.Barrier(2)
            outcomes: list[str] = []

            def try_claim(worker_name: str):
                barrier.wait(timeout=5)
                try:
                    workflow_planner._acquire_plan_lock(TEST_ORG, 9991, worker_name)
                    outcomes.append(f"won:{worker_name}")
                except RuntimeError:
                    outcomes.append(f"lost:{worker_name}")

            with ThreadPoolExecutor(max_workers=2) as pool:
                f1 = pool.submit(try_claim, "replica-1")
                f2 = pool.submit(try_claim, "replica-2")
                f1.result(timeout=5)
                f2.result(timeout=5)

            wins = [o for o in outcomes if o.startswith("won:")]
            losses = [o for o in outcomes if o.startswith("lost:")]
            assert len(wins) == 1 and len(losses) == 1

            # Simulate stale lock (>300s old) -> another replica recovers it
            sb_row["locked_at"] = datetime(2020, 1, 1, tzinfo=timezone.utc).isoformat(timespec="seconds")
            workflow_planner._acquire_plan_lock(TEST_ORG, 9991, "replica-3")
            assert sb_row["locked_by"] == "replica-3"

            workflow_planner._release_plan_lock(TEST_ORG, 9991, "replica-3")
            assert sb_row["locked_by"] == ""
    finally:
        store.use_supabase = orig_sb

    # 2. Verify SQLite idempotency_key deduplication, cooperative mid-step cancellation, and ?background=true API route
    store.use_supabase = lambda: False
    try:
        steps = [
            {
                "step_id": "s1",
                "tool_name": "sf_validate_soql_fields",
                "arguments": {"object_name": "Opportunity", "field_names": ["Id"]},
                "depends_on": [],
            },
            {
                "step_id": "s2",
                "tool_name": "sf_validate_soql_fields",
                "arguments": {"object_name": "Opportunity", "field_names": ["Name"]},
                "depends_on": ["s1"],
            },
        ]
        idem_tag = str(int(time.time() * 1000))
        p_a = workflow_planner.create_workflow_plan(
            TEST_ORG, "Idempotent Plan", steps=steps, created_by="admin@company.com", idempotency_key=f"idem-key-{idem_tag}"
        )
        p_b = workflow_planner.create_workflow_plan(
            TEST_ORG, "Idempotent Plan", steps=steps, created_by="admin@company.com", idempotency_key=f"idem-key-{idem_tag}"
        )
        assert p_a["id"] == p_b["id"]

        # Cooperative cancellation while step 1 is running
        step_calls: list[str] = []

        def cancel_during_step1(org_id: str, object_name: str, field_names: list[str]):
            step_calls.append(field_names[0])
            if field_names[0] == "Id":
                workflow_planner.cancel_workflow_plan(TEST_ORG, p_a["id"], actor="admin@company.com", actor_role="admin")
            return {"ok": True, "valid_fields": field_names}

        with patch.object(salesforce_service, "sf_validate_soql_fields", side_effect=cancel_during_step1):
            res_cancel = workflow_planner.execute_and_verify_plan(
                TEST_ORG, p_a["id"], actor="admin@company.com", actor_role="admin"
            )
            assert res_cancel["status"] == "cancelled"
            assert step_calls == ["Id"]  # step 2 must NOT run

        # API route POST /api/org/workflows/{plan_id}/execute?background=true + /cancel
        client = TestClient(app)
        p_bg = workflow_planner.create_workflow_plan(
            TEST_ORG,
            "Background API Plan",
            steps=[steps[0]],
            created_by="admin@company.com",
            idempotency_key=f"idem-bg-{idem_tag}",
        )
        with patch.object(
            salesforce_service, "sf_validate_soql_fields", return_value={"ok": True, "valid_fields": ["Id"]}
        ):
            r_exec = client.post(
                f"/api/org/workflows/{p_bg['id']}/execute?background=true",
                headers={"X-Org-Id": TEST_ORG, "X-Role": "admin", "X-User": "admin@company.com"},
            )
            assert r_exec.status_code == 200
            body = r_exec.json()
            assert body["ok"] is True
            assert body["queued"] is True

            # Poll until background worker completes
            for _ in range(30):
                cur = workflow_planner.get_workflow_plan(TEST_ORG, p_bg["id"])
                if cur["status"] == "completed":
                    break
                time.sleep(0.05)
            assert cur["status"] == "completed"
    finally:
        store.use_supabase = orig_sb


def test_lock_renewal_and_in_progress_crash_recovery():
    import time
    import pytest

    orig_sb = store.use_supabase
    store.use_supabase = lambda: False
    try:
        idem = f"recover-ip-{int(time.time() * 1000)}"
        plan = workflow_planner.create_workflow_plan(
            TEST_ORG,
            "Crash Recovery In-Progress",
            steps=[
                {
                    "step_id": "s1",
                    "tool_name": "sf_validate_soql_fields",
                    "arguments": {"object_name": "Opportunity", "field_names": ["Id"]},
                    "depends_on": [],
                }
            ],
            created_by="admin@company.com",
            idempotency_key=idem,
        )
        pid = plan["id"]

        # Verify lock heartbeat renewal works for owner and fails if stolen
        workflow_planner._acquire_plan_lock(TEST_ORG, pid, "hb-worker")
        workflow_planner._renew_plan_lock(TEST_ORG, pid, "hb-worker")
        with pytest.raises(RuntimeError, match="Lost worker lock"):
            workflow_planner._renew_plan_lock(TEST_ORG, pid, "other-worker")
        workflow_planner._release_plan_lock(TEST_ORG, pid, "hb-worker")

        # Simulate crashed process leaving plan in_progress with stale lock
        conn = store._conn()
        try:
            conn.execute(
                "UPDATE workflow_plans SET status='in_progress', locked_by='dead-worker', locked_at='2020-01-01T00:00:00+00:00' WHERE id=?",
                (pid,),
            )
            conn.commit()
        finally:
            conn.close()

        with patch.object(
            salesforce_service, "sf_validate_soql_fields", return_value={"ok": True, "valid_fields": ["Id"]}
        ):
            recovered = workflow_planner.recover_and_run_queued_plans(TEST_ORG)
            assert recovered >= 1
            for _ in range(40):
                cur = workflow_planner.get_workflow_plan(TEST_ORG, pid)
                if cur["status"] == "completed":
                    break
                time.sleep(0.05)
            assert cur["status"] == "completed"
    finally:
        store.use_supabase = orig_sb


def test_rpc_lock_claim_and_background_heartbeat_during_slow_step():
    from concurrent.futures import ThreadPoolExecutor
    import threading
    import time

    # 1. Verify _acquire_plan_lock calls store._sb_rpc('claim_workflow_plan_lock', ...) atomically
    orig_sb = store.use_supabase
    rpc_lock = threading.Lock()
    rpc_row = {"locked_by": "", "locked_at": ""}

    def fake_sb_rpc(fn_name: str, payload: dict[str, Any]):
        assert fn_name == "claim_workflow_plan_lock"
        with rpc_lock:
            if rpc_row["locked_by"] == "" or rpc_row["locked_at"] < payload["p_stale_before"]:
                rpc_row["locked_by"] = payload["p_worker_id"]
                rpc_row["locked_at"] = payload["p_now"]
                return [{"id": payload["p_plan_id"], "locked_by": payload["p_worker_id"]}]
            return []

    store.use_supabase = lambda: True
    try:
        with patch.object(store, "_sb_rpc", side_effect=fake_sb_rpc) as mock_rpc:
            barrier = threading.Barrier(2)
            res: list[str] = []

            def claim(name: str):
                barrier.wait(timeout=5)
                try:
                    workflow_planner._acquire_plan_lock(TEST_ORG, 8881, name)
                    res.append("won")
                except RuntimeError:
                    res.append("lost")

            with ThreadPoolExecutor(max_workers=2) as pool:
                f1 = pool.submit(claim, "w1")
                f2 = pool.submit(claim, "w2")
                f1.result(timeout=5)
                f2.result(timeout=5)
            assert res.count("won") == 1 and res.count("lost") == 1
            assert mock_rpc.call_count == 2
    finally:
        store.use_supabase = orig_sb

    # 2. Verify background heartbeat renews lock lease while a slow step is executing
    store.use_supabase = lambda: False
    try:
        idem = f"hb-slow-{int(time.time() * 1000)}"
        plan = workflow_planner.create_workflow_plan(
            TEST_ORG,
            "Slow Step Heartbeat",
            steps=[
                {
                    "step_id": "s1",
                    "tool_name": "sf_validate_soql_fields",
                    "arguments": {"object_name": "Opportunity", "field_names": ["Id"]},
                    "depends_on": [],
                }
            ],
            created_by="admin@company.com",
            idempotency_key=idem,
        )
        renew_calls: list[str] = []
        orig_renew = workflow_planner._renew_plan_lock

        def spy_renew(org_id: str, plan_id: int, worker_id: str):
            renew_calls.append(worker_id)
            return orig_renew(org_id, plan_id, worker_id)

        def slow_step(org_id: str, object_name: str, field_names: list[str]):
            time.sleep(0.12)
            return {"ok": True, "valid_fields": field_names}

        with patch.object(workflow_planner, "_renew_plan_lock", side_effect=spy_renew), patch.object(
            salesforce_service, "sf_validate_soql_fields", side_effect=slow_step
        ):
            out = workflow_planner.execute_and_verify_plan(
                TEST_ORG,
                plan["id"],
                actor="admin@company.com",
                actor_role="admin",
                heartbeat_interval_seconds=0.03,
            )
            assert out["status"] == "completed"
            # >= 1 before step + >= 2 from background heartbeat during 120ms sleep
            assert len(renew_calls) >= 2
    finally:
        store.use_supabase = orig_sb


def test_heartbeat_loss_aborts_execution_and_step_idempotency_prevents_duplicate_writes():
    import time
    import pytest

    orig_sb = store.use_supabase
    store.use_supabase = lambda: False
    try:
        # 1. Heartbeat loss during a running step aborts execution instead of continuing
        idem1 = f"hb-abort-{int(time.time() * 1000)}"
        p1 = workflow_planner.create_workflow_plan(
            TEST_ORG,
            "Heartbeat Loss Abort",
            steps=[
                {
                    "step_id": "s1",
                    "tool_name": "sf_validate_soql_fields",
                    "arguments": {"object_name": "Opportunity", "field_names": ["Id"]},
                    "depends_on": [],
                }
            ],
            created_by="admin@company.com",
            idempotency_key=idem1,
        )

        def fail_renew(org_id: str, plan_id: int, worker_id: str):
            raise RuntimeError("Lost worker lock in DB")

        def slow_ok(org_id: str, object_name: str, field_names: list[str]):
            time.sleep(0.08)
            return {"ok": True, "valid_fields": field_names}

        with patch.object(workflow_planner, "_renew_plan_lock", side_effect=fail_renew), patch.object(
            salesforce_service, "sf_validate_soql_fields", side_effect=slow_ok
        ):
            with pytest.raises(RuntimeError, match="Lost worker lock"):
                workflow_planner.execute_and_verify_plan(
                    TEST_ORG, p1["id"], actor="admin@company.com", actor_role="admin", heartbeat_interval_seconds=0.02
                )

        # 2. Interrupted mid-write ('started' in workflow_step_executions) blocks blind duplicate write on recovery
        idem2 = f"step-idem-{int(time.time() * 1000)}"
        p2 = workflow_planner.create_workflow_plan(
            TEST_ORG,
            "Mid-Write Crash Guard",
            steps=[
                {
                    "step_id": "write_1",
                    "tool_name": "sf_create_opportunity",
                    "arguments": {"name": "Idem Opp", "stage_name": "Prospecting", "close_date": "2026-12-31"},
                    "depends_on": [],
                }
            ],
            created_by="admin@company.com",
            idempotency_key=idem2,
        )
        workflow_planner.approve_workflow_plan(TEST_ORG, p2["id"], actor="admin@company.com", actor_role="admin")
        step_key = f"wf:{TEST_ORG}:{p2['id']}:write_1"
        workflow_planner._mark_step_execution(TEST_ORG, p2["id"], "write_1", step_key, "started", {})

        write_calls: list[str] = []
        with patch.object(salesforce_service, "execute_approved_sf_write", side_effect=lambda *a, **kw: write_calls.append("called")):
            out = workflow_planner.execute_and_verify_plan(TEST_ORG, p2["id"], actor="admin@company.com", actor_role="admin")
            assert out["status"] == "paused_on_error"
            assert "Ambiguous or interrupted write" in out["steps"][0]["error"]
            assert write_calls == []
    finally:
        store.use_supabase = orig_sb


def test_supabase_migrations_enable_rls_and_lock_rpc_grants():
    from pathlib import Path

    mig_dir = Path(__file__).resolve().parents[2] / "supabase" / "migrations"
    sql_012 = (mig_dir / "012_workflow_plans.sql").read_text(encoding="utf-8")
    sql_013 = (mig_dir / "013_workflow_plan_locking.sql").read_text(encoding="utf-8")

    assert "ENABLE ROW LEVEL SECURITY" in sql_012
    assert "public.is_org_member(org_id)" in sql_012
    assert "public.is_org_admin(org_id)" in sql_012

    assert "ENABLE ROW LEVEL SECURITY" in sql_013
    assert "public.is_org_member(org_id::uuid)" in sql_013
    assert "public.is_org_admin(org_id::uuid)" in sql_013
    assert "REVOKE ALL ON FUNCTION public.claim_workflow_plan_lock" in sql_013
    assert "TO service_role" in sql_013
    assert "p_org_id::uuid" in sql_013


def test_ambiguous_write_failure_blocks_blind_retry_while_4xx_allows_retry():
    import time

    orig_sb = store.use_supabase
    store.use_supabase = lambda: False
    try:
        # 1. Timeout / 5xx / unknown error -> recorded as 'ambiguous'; blind retry is blocked
        idem_amb = f"ambig-{int(time.time() * 1000)}"
        p_amb = workflow_planner.create_workflow_plan(
            TEST_ORG,
            "Ambiguous Timeout Plan",
            steps=[
                {
                    "step_id": "w1",
                    "tool_name": "sf_create_opportunity",
                    "arguments": {"name": "Ambig Opp", "stage_name": "Prospecting", "close_date": "2026-12-31"},
                    "depends_on": [],
                }
            ],
            created_by="admin@company.com",
            idempotency_key=idem_amb,
        )
        workflow_planner.approve_workflow_plan(TEST_ORG, p_amb["id"], actor="admin@company.com", actor_role="admin")

        calls: list[str] = []

        def timeout_write(*args, **kwargs):
            calls.append("timeout")
            return {"ok": False, "error": "ReadTimeout: Salesforce response timed out"}

        with patch.object(salesforce_service, "execute_approved_sf_write", side_effect=timeout_write):
            res1 = workflow_planner.execute_and_verify_plan(TEST_ORG, p_amb["id"], actor="admin@company.com", actor_role="admin")
            assert res1["status"] == "paused_on_error"
            assert len(calls) == 1

            # Second execute attempt must NOT re-invoke execute_approved_sf_write!
            res2 = workflow_planner.execute_and_verify_plan(TEST_ORG, p_amb["id"], actor="admin@company.com", actor_role="admin")
            assert res2["status"] == "paused_on_error"
            assert "Ambiguous or interrupted write" in res2["steps"][0]["error"]
            assert len(calls) == 1

        # 2. Deterministic 400 client rejection -> recorded as 'failed'; retry is allowed
        idem_4xx = f"4xx-{int(time.time() * 1000)}"
        p_4xx = workflow_planner.create_workflow_plan(
            TEST_ORG,
            "Deterministic 400 Retry Plan",
            steps=[
                {
                    "step_id": "w1",
                    "tool_name": "sf_create_opportunity",
                    "arguments": {"name": "400 Opp", "stage_name": "Prospecting", "close_date": "2026-12-31"},
                    "depends_on": [],
                }
            ],
            created_by="admin@company.com",
            idempotency_key=idem_4xx,
        )
        workflow_planner.approve_workflow_plan(TEST_ORG, p_4xx["id"], actor="admin@company.com", actor_role="admin")

        attempt = {"n": 0}

        def fail_400_then_ok(*args, **kwargs):
            attempt["n"] += 1
            if attempt["n"] == 1:
                return {"ok": False, "status": 400, "error": "REQUIRED_FIELD_MISSING"}
            return {"ok": True, "data": {"id": "006RETRY1"}}

        with patch.object(salesforce_service, "execute_approved_sf_write", side_effect=fail_400_then_ok):
            r1 = workflow_planner.execute_and_verify_plan(TEST_ORG, p_4xx["id"], actor="admin@company.com", actor_role="admin")
            assert r1["status"] == "paused_on_error"
            r2 = workflow_planner.execute_and_verify_plan(TEST_ORG, p_4xx["id"], actor="admin@company.com", actor_role="admin")
            assert r2["status"] == "completed"
            assert attempt["n"] == 2

        # 3. Salesforce 409 Conflict (could indicate partial/duplicate side effect) -> treated as 'ambiguous'
        idem_409 = f"409-{int(time.time() * 1000)}"
        p_409 = workflow_planner.create_workflow_plan(
            TEST_ORG,
            "Ambiguous 409 Plan",
            steps=[
                {
                    "step_id": "w1",
                    "tool_name": "sf_create_opportunity",
                    "arguments": {"name": "409 Opp", "stage_name": "Prospecting", "close_date": "2026-12-31"},
                    "depends_on": [],
                }
            ],
            created_by="admin@company.com",
            idempotency_key=idem_409,
        )
        workflow_planner.approve_workflow_plan(TEST_ORG, p_409["id"], actor="admin@company.com", actor_role="admin")
        calls_409 = {"n": 0}

        def fail_409(*args, **kwargs):
            calls_409["n"] += 1
            return {"ok": False, "status": 409, "error": "CONFLICT"}

        with patch.object(salesforce_service, "execute_approved_sf_write", side_effect=fail_409):
            c1 = workflow_planner.execute_and_verify_plan(TEST_ORG, p_409["id"], actor="admin@company.com", actor_role="admin")
            assert c1["status"] == "paused_on_error"
            c2 = workflow_planner.execute_and_verify_plan(TEST_ORG, p_409["id"], actor="admin@company.com", actor_role="admin")
            assert "Ambiguous or interrupted write" in c2["steps"][0]["error"]
            assert calls_409["n"] == 1
    finally:
        store.use_supabase = orig_sb


def test_two_separate_os_processes_concurrent_lock_claim_and_standalone_worker():
    import subprocess
    import sys
    import time
    from pathlib import Path

    orig_sb = store.use_supabase
    store.use_supabase = lambda: False
    try:
        idem = f"multiproc-{int(time.time() * 1000)}"
        plan = workflow_planner.create_workflow_plan(
            TEST_ORG,
            "Multi-Process Lock Claim",
            steps=[
                {
                    "step_id": "s1",
                    "tool_name": "sf_validate_soql_fields",
                    "arguments": {"object_name": "Opportunity", "field_names": ["Id"]},
                    "depends_on": [],
                }
            ],
            created_by="admin@company.com",
            idempotency_key=idem,
        )
        pid = plan["id"]
        backend_dir = str(Path(__file__).resolve().parents[1])
        script = (
            "import sys, time\n"
            "from app import workflow_planner\n"
            f"pid={pid}\norg={TEST_ORG!r}\nwid=sys.argv[1]\n"
            "time.sleep(0.05)\n"
            "try:\n"
            "  workflow_planner._acquire_plan_lock(org, pid, wid)\n"
            "  print('WON')\n"
            "except RuntimeError:\n"
            "  print('LOST')\n"
        )
        p1 = subprocess.Popen(
            [sys.executable, "-c", script, "proc-1"],
            cwd=backend_dir,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        p2 = subprocess.Popen(
            [sys.executable, "-c", script, "proc-2"],
            cwd=backend_dir,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        out1, err1 = p1.communicate(timeout=15)
        out2, err2 = p2.communicate(timeout=15)
        assert p1.returncode == 0, err1
        assert p2.returncode == 0, err2
        results = [out1.strip(), out2.strip()]
        assert results.count("WON") == 1 and results.count("LOST") == 1

        # Clean up lock and verify standalone worker poll cycle executes cleanly
        conn = store._conn()
        try:
            conn.execute("UPDATE workflow_plans SET locked_by='', locked_at='' WHERE id=?", (pid,))
            conn.commit()
        finally:
            conn.close()

        from app import worker

        worker.run_worker(poll_interval_seconds=0.05, max_cycles=1)
    finally:
        store.use_supabase = orig_sb
