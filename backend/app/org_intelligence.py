"""Per-organization Business Rules, Architecture & Configuration Learning Engine."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from typing import Any

from . import store
from .salesforce_service import (
    get_salesforce_status,
    sf_list_apex_code,
    sf_list_flows,
    sf_list_reports,
    sf_tooling_query,
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _conn() -> sqlite3.Connection:
    if store.use_supabase():
        raise RuntimeError("SQLite org_intelligence accessed while Supabase is enabled")
    db_file = store._db_path()
    db_file.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(str(db_file), check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.execute(
        """CREATE TABLE IF NOT EXISTS org_intelligence_profiles (
            org_id TEXT PRIMARY KEY,
            summary TEXT NOT NULL,
            details_json TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )"""
    )
    c.execute(
        """CREATE TABLE IF NOT EXISTS org_learned_rules (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            org_id TEXT NOT NULL,
            category TEXT NOT NULL,
            rule_text TEXT NOT NULL,
            created_at TEXT NOT NULL
        )"""
    )
    c.commit()
    return c


def record_learned_lesson(org_id: str, category: str, rule_text: str) -> dict[str, Any]:
    """Persist a learned preference, verified pattern, or error-avoidance rule for this org."""
    store.ensure_org(org_id)
    clean = (rule_text or "").strip()
    if not clean:
        return {"ok": False}
    cat = (category or "pattern").strip().lower()
    if store.use_supabase():
        dup = store._sb_get("org_learned_rules", {"org_id": f"eq.{org_id}", "rule_text": f"eq.{clean}", "limit": "1"})
        if not dup:
            store._sb_post("org_learned_rules", {"org_id": org_id, "category": cat, "rule_text": clean})
        return {"ok": True, "category": cat, "rule": clean}
    with _conn() as c:
        dup = c.execute(
            "SELECT id FROM org_learned_rules WHERE org_id = ? AND rule_text = ? LIMIT 1",
            (org_id, clean),
        ).fetchone()
        if not dup:
            c.execute(
                "INSERT INTO org_learned_rules (org_id, category, rule_text, created_at) VALUES (?, ?, ?, ?)",
                (org_id, cat, clean, _now()),
            )
    return {"ok": True, "category": cat, "rule": clean}


def list_learned_lessons(org_id: str, limit: int = 20) -> list[dict[str, Any]]:
    if store.use_supabase():
        return store._sb_get(
            "org_learned_rules",
            {"org_id": f"eq.{org_id}", "order": "id.desc", "limit": str(limit), "select": "id,category,rule_text,created_at"},
        )
    with _conn() as c:
        rows = c.execute(
            "SELECT id, category, rule_text, created_at FROM org_learned_rules WHERE org_id = ? ORDER BY id DESC LIMIT ?",
            (org_id, limit),
        ).fetchall()
    return [dict(r) for r in rows]


def analyze_company_context(org_id: str) -> dict[str, Any]:
    """Inspect Salesforce metadata (Flows, Apex, Validation Rules, Reports) + AVTARA tasks/memory and save learned profile."""
    store.ensure_org(org_id)
    sf_st = get_salesforce_status(org_id)
    details: dict[str, Any] = {
        "sf_connected": bool(sf_st.get("connected")),
        "instance_url": sf_st.get("instance_url", ""),
        "flows": [],
        "triggers": [],
        "apex_classes": [],
        "validation_rules": [],
        "reports": [],
        "past_tasks": [],
    }

    if sf_st.get("connected"):
        fl = sf_list_flows(org_id)
        if fl.get("ok"):
            details["flows"] = [
                f"{r.get('ApiName')} ({r.get('TriggerType')}, active={r.get('IsActive')})"
                for r in ((fl.get("data") or {}).get("records") or [])[:25]
            ]
        tr = sf_list_apex_code(org_id, kind="ApexTrigger")
        if tr.get("ok"):
            details["triggers"] = [
                f"{r.get('Name')} ({r.get('Status')})"
                for r in ((tr.get("data") or {}).get("records") or [])[:20]
            ]
        cls = sf_list_apex_code(org_id, kind="ApexClass")
        if cls.get("ok"):
            details["apex_classes"] = [
                r.get("Name") for r in ((cls.get("data") or {}).get("records") or [])[:20] if r.get("Name")
            ]
        vr = sf_tooling_query(
            org_id,
            "SELECT ValidationName, Active, EntityDefinition.QualifiedApiName FROM ValidationRule WHERE Active = true LIMIT 20",
        )
        if vr.get("ok"):
            details["validation_rules"] = [
                f"{((r.get('EntityDefinition') or {}).get('QualifiedApiName') or '?')}.{r.get('ValidationName')}"
                for r in ((vr.get("data") or {}).get("records") or [])
            ]
        rp = sf_list_reports(org_id)
        if rp.get("ok"):
            details["reports"] = [
                f"{r.get('Name')} ({r.get('Id')})"
                for r in ((rp.get("data") or {}).get("records") or [])[:15]
            ]

    tasks = store.list_tasks(org_id, limit=15)
    details["past_tasks"] = [f"[{t.get('status')}] {t.get('title')}" for t in tasks]

    lines: list[str] = [f"Company System Profile (org={org_id}):"]
    if details["sf_connected"]:
        lines.append(f"- Salesforce Instance: {details['instance_url']}")
        if details["flows"]:
            lines.append(f"- Existing Flows ({len(details['flows'])}): {', '.join(details['flows'][:12])}")
        if details["triggers"]:
            lines.append(f"- Existing Apex Triggers ({len(details['triggers'])}): {', '.join(details['triggers'][:10])}")
        if details["apex_classes"]:
            lines.append(f"- Existing Apex Classes ({len(details['apex_classes'])}): {', '.join(details['apex_classes'][:10])}")
        if details["validation_rules"]:
            lines.append(f"- Active Validation Rules: {', '.join(details['validation_rules'][:10])}")
        if details["reports"]:
            lines.append(f"- Existing Reports: {', '.join(details['reports'][:8])}")
    else:
        lines.append("- Salesforce: Not connected yet.")
    if details["past_tasks"]:
        lines.append(f"- Recent Task History: {'; '.join(details['past_tasks'][:8])}")
    lessons = list_learned_lessons(org_id, limit=12)
    if lessons:
        lines.append("- Learned Business Rules & Lessons: " + "; ".join(f"[{l['category']}] {l['rule_text']}" for l in lessons))

    summary = "\n".join(lines)
    now = _now()
    if store.use_supabase():
        store._sb_upsert(
            "org_intelligence_profiles",
            {"org_id": org_id, "summary": summary, "details_json": json.dumps(details), "updated_at": now},
            on_conflict="org_id",
        )
        return {"ok": True, "org_id": org_id, "summary": summary, "details": details, "updated_at": now}
    with _conn() as c:
        c.execute(
            """INSERT INTO org_intelligence_profiles (org_id, summary, details_json, updated_at)
               VALUES (?, ?, ?, ?)
               ON CONFLICT(org_id) DO UPDATE SET
                 summary=excluded.summary,
                 details_json=excluded.details_json,
                 updated_at=excluded.updated_at""",
            (org_id, summary, json.dumps(details), now),
        )
    return {"ok": True, "org_id": org_id, "summary": summary, "details": details, "updated_at": now}


def get_org_profile(org_id: str) -> dict[str, Any]:
    """Return the cached company intelligence profile, or build one on first access."""
    if store.use_supabase():
        rows = store._sb_get("org_intelligence_profiles", {"org_id": f"eq.{org_id}", "limit": "1"})
        row = rows[0] if rows else None
    else:
        with _conn() as c:
            row = c.execute(
                "SELECT summary, details_json, updated_at FROM org_intelligence_profiles WHERE org_id = ?",
                (org_id,),
            ).fetchone()
    if not row:
        return analyze_company_context(org_id)
    try:
        details = json.loads(row["details_json"] or "{}")
    except Exception:
        details = {}
    return {"ok": True, "org_id": org_id, "summary": row["summary"], "details": details, "updated_at": row["updated_at"]}


def get_org_profile_summary(org_id: str) -> str:
    """Return compact company business-rules, architecture & learned lessons summary for prompts."""
    base = get_org_profile(org_id).get("summary") or ""
    lessons = list_learned_lessons(org_id, limit=10)
    if lessons and "Learned Business Rules & Lessons:" not in base:
        base += "\n- Learned Business Rules & Lessons: " + "; ".join(f"[{l['category']}] {l['rule_text']}" for l in lessons)
    return base
