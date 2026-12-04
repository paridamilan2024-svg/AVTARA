"""Focused security, approval-authorization, ADK-agent, and MCP-registry tests."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import adk_runner, email_agents, enterprise_connectors, main, mcp_registry, salesforce_service, store
from app.auth import AuthContext, require_role

TEST_ORG = "4566c476-0e7d-4b0a-84ab-ca78603fc2c3"


@pytest.fixture(autouse=True)
def _clean_overrides():
    yield
    main.app.dependency_overrides.clear()


def _delete_approval(aid: int) -> None:
    conn = store._conn()
    try:
        conn.execute("DELETE FROM enterprise_action_approvals WHERE id=?", (aid,))
        conn.commit()
    finally:
        conn.close()


def test_inbound_email_endpoint_blocks_deploy_approval_and_spoofing():
    main.app.dependency_overrides[require_role("owner", "admin", "member")] = lambda: AuthContext(
        user_id="member-1", org_id=TEST_ORG, role="member", email="member@company.com"
    )
    client = TestClient(main.app)
    resp = client.post(
        "/api/org/agents/inbound-email",
        json={
            "to_email": "alexavtara@gmail.com",
            "sender_email": "owner@company.com",
            "subject": "Re: Task",
            "body": "APPROVE DEPLOY TASK-1050",
        },
    )
    assert resp.status_code == 403


def test_imap_deploy_approval_requires_authorized_owner_or_admin():
    with pytest.raises(PermissionError):
        email_agents.process_inbound_agent_email(
            TEST_ORG,
            to_email="alexavtara@gmail.com",
            sender_email="attacker@evil.com",
            subject="Re: Task",
            body="APPROVE DEPLOY TASK-1050",
            allow_deploy_commands=True,
        )


def test_salesforce_mutating_tools_require_approval_and_role():
    for fn, kwargs in [
        (salesforce_service.sf_create_lead, {"org_id": TEST_ORG, "last_name": "Doe", "company": "Acme"}),
        (salesforce_service.sf_create_report, {"org_id": TEST_ORG, "name": "TestReport"}),
        (salesforce_service.sf_create_dashboard, {"org_id": TEST_ORG, "name": "TestDash", "report_id": "00O000000000001"}),
        (salesforce_service.sf_rest_api, {"org_id": TEST_ORG, "method": "POST", "path": "/services/data/v61.0/sobjects/Lead/"}),
    ]:
        res = fn(**kwargs)
        assert res["ok"] is False
        assert res["pending_approval"] is True
        _delete_approval(res["approval"]["id"])

    with pytest.raises(PermissionError):
        salesforce_service.execute_approved_sf_write(
            TEST_ORG, "sf_create_lead", {"last_name": "X", "company": "Y"}, actor_role="member"
        )


def test_generic_connector_approval_does_not_fake_success():
    ap = enterprise_connectors.propose_enterprise_write(
        TEST_ORG,
        system_key="sap",
        operation="update_order",
        target_id="ORD-1",
        summary="Test generic",
        payload={"note": "test"},
        requested_by="tester",
    )
    try:
        decided = enterprise_connectors.decide_enterprise_write(TEST_ORG, ap["id"], approved=True, actor="admin@company.com")
        assert decided["status"] == "failed"
        assert decided["result"]["ok"] is False
    finally:
        _delete_approval(ap["id"])


def test_adk_runner_registers_org_bound_email_agent():
    tools = adk_runner.build_org_agent_tools(TEST_ORG)
    names = [t.agent.name for t in tools]
    assert "email_agent" in names
    assert "email_agent" in adk_runner._AGENT_META


def test_mcp_registry_ssrf_schema_and_qualified_ids():
    # 1. SSRF / egress controls block loopback, metadata, and private IPs
    for bad_url in (
        "http://127.0.0.1:8000/mcp",
        "http://localhost:8080/openapi.json",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.5/api",
        "file:///etc/passwd",
    ):
        with pytest.raises(ValueError):
            mcp_registry._validate_outbound_url(bad_url)

    # 2. Register two OpenAPI sources with identical operationId/tool_name to test disambiguation + schema
    spec = {
        "openapi": "3.0.0",
        "servers": [{"url": "https://api.example.com"}],
        "paths": {
            "/items": {
                "get": {
                    "operationId": "dup_list_items",
                    "parameters": [
                        {"name": "limit", "in": "query", "required": True, "schema": {"type": "integer"}}
                    ],
                }
            }
        },
    }
    s1 = mcp_registry.import_openapi_spec(TEST_ORG, name="SrcOne", spec_json=spec, base_url_override="https://api.example.com")
    s2 = mcp_registry.import_openapi_spec(TEST_ORG, name="SrcTwo", spec_json=spec, base_url_override="https://api.example.com")
    sid1, sid2 = s1["source_id"], s2["source_id"]

    try:
        # Unqualified ambiguous name must be rejected
        with pytest.raises(ValueError, match="Ambiguous tool name"):
            mcp_registry.execute_registry_tool(TEST_ORG, "dup_list_items", {"limit": 5})

        # Qualified name must enforce schema (missing required 'limit')
        qual1 = f"openapi:{sid1}:dup_list_items"
        with pytest.raises(ValueError, match="Argument schema validation failed"):
            mcp_registry.execute_registry_tool(TEST_ORG, qual1, {})

        # Wrong type for 'limit' must also fail schema validation
        with pytest.raises(ValueError, match="Argument schema validation failed"):
            mcp_registry.execute_registry_tool(TEST_ORG, qual1, {"limit": "not-an-int"})
    finally:
        conn = store._conn()
        try:
            conn.execute("DELETE FROM registry_tools WHERE source_id IN (?, ?)", (sid1, sid2))
            conn.execute("DELETE FROM plugin_sources WHERE id IN (?, ?)", (sid1, sid2))
            conn.commit()
        finally:
            conn.close()
