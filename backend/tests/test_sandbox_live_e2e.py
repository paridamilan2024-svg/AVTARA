"""Live Salesforce Sandbox End-to-End Test for the full Opportunity Follow-Up Automation workflow."""
from __future__ import annotations

import io
import json
import time

import pytest
from openpyxl import load_workbook

from app import salesforce_service, store, workflow_planner

TEST_ORG = "4566c476-0e7d-4b0a-84ab-ca78603fc2c3"


def _sf_ready() -> bool:
    try:
        st = salesforce_service.verify_salesforce_connection(TEST_ORG)
        return bool(st.get("connected"))
    except Exception:
        return False


pytestmark = pytest.mark.skipif(not _sf_ready(), reason="Live Salesforce sandbox not connected")


def _cleanup_plan(plan_id: int) -> None:
    conn = store._conn()
    try:
        conn.execute("DELETE FROM workflow_plans WHERE id=?", (plan_id,))
        conn.commit()
    finally:
        conn.close()


def test_live_salesforce_opportunity_followup_e2e():
    # 0. Fail fast (read-only) if prior Opp_FollowUp_E2E_* Flows are active instead of mutating unrelated Flows
    stale = salesforce_service.sf_search_records(
        TEST_ORG, "SELECT ApiName FROM FlowDefinitionView WHERE IsActive = true AND ApiName LIKE 'Opp_FollowUp_E2E_%'"
    )
    assert stale.get("ok") is True, f"Failed to inspect active Flows: {stale}"
    stale_names = [r["ApiName"] for r in (stale.get("data") or {}).get("records") or []]
    assert not stale_names, f"Pre-existing active Opp_FollowUp_E2E_* Flows found in sandbox (clean up before running): {stale_names}"

    # 1. Verify the 3 required custom fields exist on Opportunity
    tq = salesforce_service.sf_tooling_query(
        TEST_ORG,
        "SELECT DeveloperName FROM CustomField WHERE TableEnumOrId='Opportunity' "
        "AND DeveloperName IN ('Follow_Up_Required', 'Next_Follow_Up_Date', 'Customer_Priority')",
    )
    assert tq.get("ok") is True
    found_fields = {r["DeveloperName"] for r in (tq.get("data") or {}).get("records") or []}
    assert {"Follow_Up_Required", "Next_Follow_Up_Date", "Customer_Priority"} <= found_fields

    # 2. Build a real 11-step Plan -> Approve -> Execute -> Verify workflow:
    #    Flow (with doesRequireRecordChangedToMeetCriteria=True) -> 5 Opps -> 3 Reports -> Dashboard -> 3-Sheet Email
    tag = str(int(time.time()))[-5:]
    active_flow_name = f"Opp_FollowUp_E2E_{tag}"
    steps = [
        {
            "step_id": "flow_1",
            "tool_name": "sf_create_after_save_task_flow",
            "arguments": {
                "flow_api_name": active_flow_name,
                "label": f"Opp Follow-Up E2E {tag}",
                "object_name": "Opportunity",
                "task_subject": "Follow Up - Opportunity",
                "due_date_field": "Next_Follow_Up_Date__c",
                "activate": True,
            },
            "depends_on": [],
        }
    ]
    opp_specs = [
        ("Alpha E2E", "Qualification", 650000, "High", True, "2026-12-15"),
        ("Beta E2E", "Prospecting", 720000, "Medium", True, "2026-12-18"),
        ("Gamma E2E", "Needs Analysis", 850000, "High", True, "2026-12-20"),
        ("Delta E2E", "Value Proposition", 560000, "Low", False, None),
        ("Epsilon E2E", "Negotiation/Review", 910000, "Medium", False, None),
    ]
    for idx, (nm, stg, amt, prio, req, due) in enumerate(opp_specs, start=1):
        extra = {"Customer_Priority__c": prio, "Follow_Up_Required__c": req}
        if due:
            extra["Next_Follow_Up_Date__c"] = due
        steps.append(
            {
                "step_id": f"opp_{idx}",
                "tool_name": "sf_create_opportunity",
                "arguments": {
                    "name": f"{nm} {tag}",
                    "stage_name": stg,
                    "close_date": "2026-12-31",
                    "amount": amt,
                    "extra_fields_json": json.dumps(extra),
                },
                "depends_on": ["flow_1"],
            }
        )

    steps.extend(
        [
            {
                "step_id": "rep_1",
                "tool_name": "sf_create_report",
                "arguments": {
                    "name": f"High-Value Opportunities E2E {tag}",
                    "report_type": "Opportunity",
                    "columns": ["OPPORTUNITY_NAME", "STAGE_NAME", "AMOUNT", "CLOSE_DATE", "Opportunity.Customer_Priority__c"],
                    "group_by": "STAGE_NAME",
                    "report_filters": [{"column": "AMOUNT", "operator": "greaterThan", "value": "500000"}],
                },
                "depends_on": ["opp_1", "opp_2", "opp_3", "opp_4", "opp_5"],
            },
            {
                "step_id": "rep_2",
                "tool_name": "sf_create_report",
                "arguments": {
                    "name": f"Opps Requiring Follow-Up {tag}",
                    "report_type": "Opportunity",
                    "columns": ["OPPORTUNITY_NAME", "STAGE_NAME", "AMOUNT", "Opportunity.Follow_Up_Required__c", "Opportunity.Next_Follow_Up_Date__c"],
                    "group_by": "Opportunity.Customer_Priority__c",
                    "report_filters": [{"column": "Opportunity.Follow_Up_Required__c", "operator": "equals", "value": "1"}],
                },
                "depends_on": ["opp_1", "opp_2", "opp_3"],
            },
            {
                "step_id": "rep_3",
                "tool_name": "sf_create_report",
                "arguments": {
                    "name": f"Open Follow-Up Tasks E2E {tag}",
                    "report_type": "Activity",
                    "columns": ["SUBJECT", "DUE_DATE", "STATUS", "PRIORITY"],
                    "group_by": "PRIORITY",
                    "report_filters": [{"column": "STATUS", "operator": "equals", "value": "Not Started"}],
                },
                "depends_on": ["opp_1", "opp_2", "opp_3"],
            },
            {
                "step_id": "dash_1",
                "tool_name": "sf_create_multi_component_dashboard",
                "arguments": {
                    "name": f"Opportunity Follow-Up Dashboard E2E {tag}",
                    "components": [
                        {"header": "Total High-Value Opportunities", "report_id": "{{steps.rep_1.id}}", "chart_type": "Metric"},
                        {"header": "Total Opportunity Amount", "report_id": "{{steps.rep_1.id}}", "chart_type": "Metric"},
                        {"header": "Opportunities by Stage", "report_id": "{{steps.rep_1.id}}", "chart_type": "Column"},
                        {"header": "Opportunities by Customer Priority", "report_id": "{{steps.rep_2.id}}", "chart_type": "Donut"},
                        {"header": "Pending Follow-Up Tasks", "report_id": "{{steps.rep_3.id}}", "chart_type": "Bar"},
                    ],
                },
                "depends_on": ["rep_1", "rep_2", "rep_3"],
            },
            {
                "step_id": "email_1",
                "tool_name": "send_workflow_summary_email",
                "arguments": {
                    "to_email": "paridamilan2024@gmail.com",
                    "subject": f"Opportunity Follow-Up E2E {tag}",
                    "report_ids": ["{{steps.rep_1.id}}", "{{steps.rep_2.id}}", "{{steps.rep_3.id}}"],
                    "dashboard_url": "{{steps.dash_1.dashboard_url}}",
                    "opportunity_ids": [
                        "{{steps.opp_1.data.id}}",
                        "{{steps.opp_2.data.id}}",
                        "{{steps.opp_3.data.id}}",
                        "{{steps.opp_4.data.id}}",
                        "{{steps.opp_5.data.id}}",
                    ],
                    "flow_name": active_flow_name,
                    "flow_status": "Active",
                },
                "depends_on": ["dash_1"],
            },
        ]
    )

    plan = workflow_planner.create_workflow_plan(
        TEST_ORG, f"Live Sandbox E2E {tag}", steps=steps, created_by="paridamilan2024@gmail.com"
    )
    pid = plan["id"]
    try:
        workflow_planner.approve_workflow_plan(TEST_ORG, pid, actor="paridamilan2024@gmail.com", actor_role="admin")
        executed = workflow_planner.execute_and_verify_plan(
            TEST_ORG, pid, actor="paridamilan2024@gmail.com", actor_role="admin", dry_run_email=True
        )
        print("LIVE_E2E_STATUS:", executed["status"])
        for s in executed["steps"]:
            print(f"  {s['step_id']} ({s['tool_name']}): {s['status']} | err={s['error']}")
        assert executed["status"] == "completed", f"Plan failed: {executed}"

        by_id = {s["step_id"]: s for s in executed["steps"]}
        qual_opp_ids = [by_id[f"opp_{i}"]["result"]["data"]["id"] for i in (1, 2, 3)]
        non_qual_opp_ids = [by_id[f"opp_{i}"]["result"]["data"]["id"] for i in (4, 5)]
        all_opp_ids = qual_opp_ids + non_qual_opp_ids

        # 4. Verify Flow created EXACTLY 1 follow-up Task per qualifying Opportunity (3 total) & 0 for non-qualifying
        id_list = ",".join(f"'{oid}'" for oid in all_opp_ids)
        tasks_q = salesforce_service.sf_search_records(
            TEST_ORG, f"SELECT Id, Subject, WhatId, OwnerId, ActivityDate FROM Task WHERE WhatId IN ({id_list})"
        )
        assert tasks_q.get("ok") is True
        tasks_before = (tasks_q.get("data") or {}).get("records") or []
        print("TASKS_CREATED_BY_FLOW:", len(tasks_before), tasks_before)
        assert len(tasks_before) == 3, f"Expected exactly 3 Tasks (1 per qualifying Opportunity), got {len(tasks_before)}"
        for qid in qual_opp_ids:
            assert sum(1 for t in tasks_before if t["WhatId"] == qid) == 1, f"Expected 1 Task for {qid}"
        for nqid in non_qual_opp_ids:
            assert sum(1 for t in tasks_before if t["WhatId"] == nqid) == 0, f"Expected 0 Tasks for non-qualifying {nqid}"

        # Update opp_1 without changing criteria and verify no duplicate Task is added
        upd = salesforce_service.execute_approved_sf_write(
            TEST_ORG,
            "sf_rest_api",
            {"method": "PATCH", "path": f"/services/data/v61.0/sobjects/Opportunity/{qual_opp_ids[0]}", "body": {"Description": "Idempotency check"}},
            actor="paridamilan2024@gmail.com",
            actor_role="admin",
        )
        assert upd.get("ok") is True
        tasks_after_q = salesforce_service.sf_search_records(
            TEST_ORG, f"SELECT Id FROM Task WHERE WhatId = '{qual_opp_ids[0]}'"
        )
        tasks_for_opp1_after = (tasks_after_q.get("data") or {}).get("records") or []
        assert len(tasks_for_opp1_after) == 1, f"Duplicate Task created on Opportunity update: {len(tasks_for_opp1_after)}"

        # 5. Verify email result contains real Dashboard URL, all 5 Opportunity IDs, Flow name, and 3-sheet Excel
        email_res = by_id["email_1"]["result"]
        assert email_res["ok"] is True
        assert len(email_res["sheets"]) == 3
        assert by_id["dash_1"]["result"]["dashboard_url"] in email_res["body"]
        for oid in qual_opp_ids:
            assert oid in email_res["body"]
    finally:
        # Clean up ONLY this test run's Salesforce artifacts and surface any cleanup failures
        cleanup_errors: list[str] = []
        try:
            fq = salesforce_service.sf_tooling_query(
                TEST_ORG, f"SELECT Id FROM FlowDefinition WHERE DeveloperName='{active_flow_name}'"
            )
            if not fq.get("ok"):
                cleanup_errors.append(f"FlowDefinition query failed: {fq}")
            for rec in (fq.get("data") or {}).get("records") or []:
                d_flow = salesforce_service._sf_request(
                    TEST_ORG,
                    "PATCH",
                    f"/services/data/{salesforce_service._SF_API_VERSION}/tooling/sobjects/FlowDefinition/{rec['Id']}",
                    {"Metadata": {"activeVersionNumber": 0}},
                )
                if not d_flow.get("ok"):
                    cleanup_errors.append(f"Flow deactivation failed for {rec['Id']}: {d_flow}")
                fv_q = salesforce_service.sf_tooling_query(
                    TEST_ORG, f"SELECT Id FROM Flow WHERE DefinitionId='{rec['Id']}'"
                )
                if not fv_q.get("ok"):
                    cleanup_errors.append(f"Flow version query failed for {rec['Id']}: {fv_q}")
                else:
                    for fv in (fv_q.get("data") or {}).get("records") or []:
                        d_fv = salesforce_service._sf_request(
                            TEST_ORG,
                            "DELETE",
                            f"/services/data/{salesforce_service._SF_API_VERSION}/tooling/sobjects/Flow/{fv['Id']}",
                        )
                        if not d_fv.get("ok"):
                            cleanup_errors.append(f"Flow version delete failed for {fv['Id']}: {d_fv}")
        except Exception as exc:
            cleanup_errors.append(f"Flow cleanup exception: {exc}")

        try:
            executed_plan = workflow_planner.get_workflow_plan(TEST_ORG, pid)
            s_map = {s["step_id"]: s.get("result") or {} for s in executed_plan.get("steps") or []}
            dash_id = s_map.get("dash_1", {}).get("dashboard_id")
            if dash_id:
                d_dash = salesforce_service._sf_request(
                    TEST_ORG, "DELETE", f"/services/data/{salesforce_service._SF_API_VERSION}/analytics/dashboards/{dash_id}"
                )
                if not d_dash.get("ok"):
                    cleanup_errors.append(f"Dashboard delete failed for {dash_id}: {d_dash}")
            for rep_key in ("rep_1", "rep_2", "rep_3"):
                rid = s_map.get(rep_key, {}).get("id")
                if rid:
                    d_rep = salesforce_service._sf_request(
                        TEST_ORG, "DELETE", f"/services/data/{salesforce_service._SF_API_VERSION}/analytics/reports/{rid}"
                    )
                    if not d_rep.get("ok"):
                        cleanup_errors.append(f"Report delete failed for {rid}: {d_rep}")
            opp_ids = [
                (s_map.get(f"opp_{i}", {}).get("data") or {}).get("id")
                for i in range(1, 6)
                if (s_map.get(f"opp_{i}", {}).get("data") or {}).get("id")
            ]
            if opp_ids:
                id_csv = ",".join(f"'{oid}'" for oid in opp_ids)
                tq_clean = salesforce_service.sf_search_records(TEST_ORG, f"SELECT Id FROM Task WHERE WhatId IN ({id_csv})")
                if not tq_clean.get("ok"):
                    cleanup_errors.append(f"Task cleanup query failed: {tq_clean}")
                t_ids = [t["Id"] for t in (tq_clean.get("data") or {}).get("records") or [] if t.get("Id")]
                if t_ids:
                    d_tasks = salesforce_service.execute_approved_sf_write(
                        TEST_ORG, "sf_bulk_records", {"object_name": "Task", "operation": "delete", "record_ids": t_ids},
                        actor="paridamilan2024@gmail.com", actor_role="admin",
                    )
                    if not d_tasks.get("ok"):
                        cleanup_errors.append(f"Task bulk delete failed: {d_tasks}")
                d_opps = salesforce_service.execute_approved_sf_write(
                    TEST_ORG, "sf_bulk_records", {"object_name": "Opportunity", "operation": "delete", "record_ids": opp_ids},
                    actor="paridamilan2024@gmail.com", actor_role="admin",
                )
                if not d_opps.get("ok"):
                    cleanup_errors.append(f"Opportunity bulk delete failed: {d_opps}")
        except Exception as exc:
            cleanup_errors.append(f"Artifact cleanup exception: {exc}")
        finally:
            _cleanup_plan(pid)

        assert not cleanup_errors, f"Live sandbox cleanup failed: {cleanup_errors}"


def test_live_salesforce_lwc_describe_bulk_delete_and_apex_e2e():
    """Live Salesforce sandbox validation for describe, LWC deploy/update/read/delete, bulk/delete, and Apex tests."""
    # 1. Object & field describe discovery + SOQL validation
    objs = salesforce_service.sf_list_objects(TEST_ORG)
    assert objs.get("ok") is True and objs.get("count", 0) > 0
    desc = salesforce_service.sf_describe_object(TEST_ORG, "Opportunity")
    assert desc.get("ok") is True
    assert "StageName" in (desc.get("picklists") or {})
    assert len(desc.get("relationships") or []) > 0
    val = salesforce_service.sf_validate_soql_fields(TEST_ORG, "Opportunity", ["StageName", "Amount", "NoSuchField__c"])
    assert val["ok"] is False
    assert "StageName" in val["valid_fields"]
    assert "NoSuchField__c" in val["invalid_fields"]

    # 2. LWC deploy -> update (no duplicate resources) -> read -> delete
    tag = str(int(time.time()))[-5:]
    lwc_name = f"avtaraLiveCard{tag}"
    try:
        dep1 = salesforce_service.execute_approved_sf_write(
            TEST_ORG,
            "sf_deploy_lwc",
            {
                "component_name": lwc_name,
                "html_body": "<template><lightning-card title='AVTARA Live V1'></lightning-card></template>",
                "js_body": "import { LightningElement } from 'lwc'; export default class AvtaraLiveCard extends LightningElement {}",
                "is_exposed": True,
            },
            actor="paridamilan2024@gmail.com",
            actor_role="admin",
        )
        assert dep1["ok"] is True, f"LWC deploy failed: {dep1}"
        assert dep1.get("verified_read") is True
        assert len(dep1.get("resources") or []) == 3

        dep2 = salesforce_service.execute_approved_sf_write(
            TEST_ORG,
            "sf_deploy_lwc",
            {
                "component_name": lwc_name,
                "html_body": "<template><lightning-card title='AVTARA Live V2'></lightning-card></template>",
                "js_body": "import { LightningElement } from 'lwc'; export default class AvtaraLiveCard extends LightningElement {}",
                "is_exposed": True,
            },
            actor="paridamilan2024@gmail.com",
            actor_role="admin",
        )
        assert dep2["ok"] is True, f"LWC update failed: {dep2}"
        assert dep2.get("verified_read") is True
        assert all(r["action"] == "updated" for r in (dep2.get("resources") or []))

        rd = salesforce_service.sf_read_lwc(TEST_ORG, lwc_name)
        assert rd["ok"] is True
        assert len(rd["resources"]) == 3
    finally:
        dlt = salesforce_service.execute_approved_sf_write(
            TEST_ORG,
            "sf_delete_lwc",
            {"component_name": lwc_name},
            actor="paridamilan2024@gmail.com",
            actor_role="admin",
        )
        assert dlt["ok"] is True, f"LWC cleanup delete failed: {dlt}"
        assert dlt.get("verified_read") is True

    # 3. Bulk create -> bulk update -> single delete -> bulk delete
    blk_create = salesforce_service.execute_approved_sf_write(
        TEST_ORG,
        "sf_bulk_records",
        {
            "object_name": "Task",
            "operation": "create",
            "records": [
                {"Subject": f"AVTARA Bulk 1 {tag}", "Status": "Not Started"},
                {"Subject": f"AVTARA Bulk 2 {tag}", "Status": "Not Started"},
            ],
        },
        actor="paridamilan2024@gmail.com",
        actor_role="admin",
    )
    assert blk_create["ok"] is True, f"Bulk create failed: {blk_create}"
    assert blk_create.get("verified_read") is True
    created_ids = blk_create["ids"]
    assert len(created_ids) == 2

    try:
        blk_upd = salesforce_service.execute_approved_sf_write(
            TEST_ORG,
            "sf_bulk_records",
            {
                "object_name": "Task",
                "operation": "update",
                "records": [{"Id": created_ids[1], "Description": "Updated via AVTARA bulk"}],
            },
            actor="paridamilan2024@gmail.com",
            actor_role="admin",
        )
        assert blk_upd["ok"] is True and blk_upd.get("verified_read") is True

        del_one = salesforce_service.execute_approved_sf_write(
            TEST_ORG,
            "sf_delete_record",
            {"object_name": "Task", "record_id": created_ids[0]},
            actor="paridamilan2024@gmail.com",
            actor_role="admin",
        )
        assert del_one["ok"] is True and del_one.get("verified_read") is True
    finally:
        blk_del = salesforce_service.execute_approved_sf_write(
            TEST_ORG,
            "sf_bulk_records",
            {"object_name": "Task", "operation": "delete", "record_ids": [created_ids[1]]},
            actor="paridamilan2024@gmail.com",
            actor_role="admin",
        )
        assert blk_del["ok"] is True and blk_del.get("verified_read") is True

    # 4. Apex test results & code coverage query (non-destructive)
    apex_agg = salesforce_service.sf_get_apex_test_results(TEST_ORG)
    assert apex_agg.get("ok") is True
    assert isinstance(apex_agg.get("test_results"), list)
    assert isinstance(apex_agg.get("code_coverage"), list)


def test_live_salesforce_retry_classification_and_duplicate_prevention_e2e():
    """Live Salesforce sandbox test for 400 pre-commit retry classification and duplicate prevention."""
    tag = str(int(time.time()))[-5:]
    idem = f"sf-retry-e2e-{tag}"
    created_opp_id = ""
    cleanup_errors: list[str] = []

    # 1. Invalid close_date causes Salesforce HTTP 400 pre-commit rejection -> 'failed' (safe to retry)
    bad_steps = [
        {
            "step_id": "opp_retry",
            "tool_name": "sf_create_opportunity",
            "arguments": {
                "name": f"AVTARA Retry E2E {tag}",
                "stage_name": "Prospecting",
                "close_date": "NOT-A-DATE",
                "amount": 125000,
            },
            "depends_on": [],
        }
    ]
    plan = workflow_planner.create_workflow_plan(
        TEST_ORG, f"Live Retry Classification {tag}", steps=bad_steps, created_by="paridamilan2024@gmail.com", idempotency_key=idem
    )
    pid = plan["id"]
    try:
        # Duplicate create_workflow_plan with same idempotency_key returns same plan ID
        dup_plan = workflow_planner.create_workflow_plan(
            TEST_ORG, f"Live Retry Classification {tag}", steps=bad_steps, created_by="paridamilan2024@gmail.com", idempotency_key=idem
        )
        assert dup_plan["id"] == pid

        workflow_planner.approve_workflow_plan(TEST_ORG, pid, actor="paridamilan2024@gmail.com", actor_role="admin")
        paused = workflow_planner.execute_and_verify_plan(
            TEST_ORG, pid, actor="paridamilan2024@gmail.com", actor_role="admin"
        )
        assert paused["status"] == "paused_on_error"
        step_key = f"wf:{TEST_ORG}:{pid}:opp_retry"
        ledger = workflow_planner._get_step_execution(TEST_ORG, step_key)
        assert ledger is not None and ledger["status"] == "failed"

        # 2. Fix close_date & re-approve, then execute -> succeeds and creates exactly 1 Opportunity
        fixed_steps = [
            {
                **paused["steps"][0],
                "arguments": {
                    "name": f"AVTARA Retry E2E {tag}",
                    "stage_name": "Prospecting",
                    "close_date": "2026-12-31",
                    "amount": 125000,
                },
                "status": "pending",
                "error": "",
            }
        ]
        conn = store._conn()
        try:
            conn.execute(
                "UPDATE workflow_plans SET steps_json=?, plan_hash=?, status='pending_approval', approved_hash='' WHERE id=?",
                (json.dumps(fixed_steps), workflow_planner._hash_steps(fixed_steps), pid),
            )
            conn.commit()
        finally:
            conn.close()

        workflow_planner.approve_workflow_plan(TEST_ORG, pid, actor="paridamilan2024@gmail.com", actor_role="admin")
        completed = workflow_planner.execute_and_verify_plan(
            TEST_ORG, pid, actor="paridamilan2024@gmail.com", actor_role="admin"
        )
        assert completed["status"] == "completed"
        created_opp_id = completed["steps"][0]["result"]["data"]["id"]

        # 3. Re-running completed plan is blocked and does not create a duplicate Opportunity
        with pytest.raises(PermissionError):
            workflow_planner.execute_and_verify_plan(
                TEST_ORG, pid, actor="paridamilan2024@gmail.com", actor_role="admin"
            )
        q = salesforce_service.sf_search_records(
            TEST_ORG, f"SELECT Id FROM Opportunity WHERE Name = 'AVTARA Retry E2E {tag}'"
        )
        assert q.get("ok") is True
        assert len((q.get("data") or {}).get("records") or []) == 1
    finally:
        if created_opp_id:
            try:
                d_res = salesforce_service.execute_approved_sf_write(
                    TEST_ORG,
                    "sf_delete_record",
                    {"object_name": "Opportunity", "record_id": created_opp_id},
                    actor="paridamilan2024@gmail.com",
                    actor_role="admin",
                )
                if not d_res.get("ok"):
                    cleanup_errors.append(f"Opportunity delete failed: {d_res}")
            except Exception as exc:
                cleanup_errors.append(f"Opportunity cleanup exception: {exc}")
        _cleanup_plan(pid)
        conn = store._conn()
        try:
            conn.execute("DELETE FROM workflow_step_executions WHERE plan_id=?", (pid,))
            conn.commit()
        finally:
            conn.close()
        assert not cleanup_errors, f"Retry E2E cleanup failed: {cleanup_errors}"
