"""Enterprise Governance Service: Scoped Context Memory (Personal / Project / Org)
and Cost & Monthly Budget Controls (dual Supabase + SQLite backend).
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from typing import Any

from . import store

VALID_VISIBILITIES = ("personal", "project", "org")

# Approximate per-action USD cost estimates for transparent org budgeting
_MODEL_COST_TABLE: dict[str, float] = {
    "gemini-3.5-flash-lite": 0.0008,
    "gemini-3.5-flash": 0.0025,
    "gemini-2.5-flash": 0.0025,
    "gemini-3.8-live": 0.0120,  # per minute / session chunk
    "copilot-assist": 0.0020,
    "task": 0.0035,
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _month_prefix() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m")


def _conn() -> sqlite3.Connection:
    if store.use_supabase():
        raise RuntimeError("SQLite governance_service accessed while Supabase is enabled")
    db_file = store._db_path()
    db_file.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(str(db_file), check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.execute(
        """CREATE TABLE IF NOT EXISTS scoped_memories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            org_id TEXT NOT NULL,
            visibility TEXT NOT NULL DEFAULT 'org',
            owner_email TEXT NOT NULL DEFAULT '',
            project_key TEXT NOT NULL DEFAULT '',
            title TEXT NOT NULL DEFAULT '',
            content TEXT NOT NULL,
            source TEXT NOT NULL DEFAULT 'manual',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )"""
    )
    c.execute(
        """CREATE TABLE IF NOT EXISTS org_budgets (
            org_id TEXT PRIMARY KEY,
            monthly_limit_usd REAL NOT NULL DEFAULT 50.0,
            alert_threshold_pct INTEGER NOT NULL DEFAULT 80,
            hard_stop INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL
        )"""
    )
    c.execute(
        """CREATE TABLE IF NOT EXISTS cost_usage_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            org_id TEXT NOT NULL,
            task_id INTEGER,
            category TEXT NOT NULL DEFAULT 'task',
            model TEXT NOT NULL DEFAULT 'gemini-3.5-flash',
            estimated_usd REAL NOT NULL DEFAULT 0.0,
            actual_usd REAL NOT NULL DEFAULT 0.0,
            meta_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL
        )"""
    )
    c.commit()
    return c


# ── Scoped Context Memory (Personal / Project / Org) ──────────────────────────


def _normalize_vis(visibility: str) -> str:
    v = (visibility or "org").strip().lower()
    if v not in VALID_VISIBILITIES:
        raise ValueError(f"Invalid visibility '{visibility}'. Must be one of: {', '.join(VALID_VISIBILITIES)}.")
    return v


def create_scoped_memory(
    org_id: str,
    *,
    visibility: str = "org",
    owner_email: str = "",
    project_key: str = "",
    title: str = "",
    content: str = "",
    source: str = "manual",
) -> dict[str, Any]:
    vis = _normalize_vis(visibility)
    clean_content = (content or "").strip()
    if not clean_content:
        raise ValueError("Memory content is required.")
    clean_owner = (owner_email or "").strip().lower()
    clean_proj = (project_key or "").strip().lower()
    clean_title = (title or clean_content[:60]).strip()
    now = _now()

    payload = {
        "org_id": org_id,
        "visibility": vis,
        "owner_email": clean_owner,
        "project_key": clean_proj if vis == "project" else "",
        "title": clean_title,
        "content": clean_content,
        "source": (source or "manual").strip().lower(),
        "created_at": now,
        "updated_at": now,
    }
    if store.use_supabase():
        rows = store._sb_post("scoped_memories", payload)
        return dict(rows[0]) if rows else payload

    with _conn() as c:
        cur = c.execute(
            """INSERT INTO scoped_memories
               (org_id, visibility, owner_email, project_key, title, content, source, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                payload["org_id"],
                payload["visibility"],
                payload["owner_email"],
                payload["project_key"],
                payload["title"],
                payload["content"],
                payload["source"],
                payload["created_at"],
                payload["updated_at"],
            ),
        )
        row = c.execute("SELECT * FROM scoped_memories WHERE id = ?", (cur.lastrowid,)).fetchone()
        return dict(row) if row else {**payload, "id": cur.lastrowid}


def list_scoped_memories(
    org_id: str,
    *,
    viewer_email: str = "",
    visibility: str | None = None,
    project_key: str | None = None,
    limit: int = 60,
) -> list[dict[str, Any]]:
    """Return memories visible to `viewer_email`:
    - 'org': visible to all members of org_id
    - 'project': visible to all members of org_id (optionally filtered by project_key)
    - 'personal': strictly visible ONLY to `owner_email == viewer_email`
    """
    viewer = (viewer_email or "").strip().lower()
    vis_filter = _normalize_vis(visibility) if visibility else None
    proj_filter = (project_key or "").strip().lower() if project_key else None

    if store.use_supabase():
        params: dict[str, str] = {"org_id": f"eq.{org_id}", "order": "id.desc", "limit": str(limit * 2)}
        if vis_filter:
            params["visibility"] = f"eq.{vis_filter}"
        rows = [dict(r) for r in store._sb_get("scoped_memories", params)]
    else:
        with _conn() as c:
            if vis_filter:
                db_rows = c.execute(
                    "SELECT * FROM scoped_memories WHERE org_id = ? AND visibility = ? ORDER BY id DESC LIMIT ?",
                    (org_id, vis_filter, limit * 2),
                ).fetchall()
            else:
                db_rows = c.execute(
                    "SELECT * FROM scoped_memories WHERE org_id = ? ORDER BY id DESC LIMIT ?",
                    (org_id, limit * 2),
                ).fetchall()
            rows = [dict(r) for r in db_rows]

    visible: list[dict[str, Any]] = []
    for r in rows:
        vis = str(r.get("visibility") or "org").lower()
        owner = str(r.get("owner_email") or "").lower()
        proj = str(r.get("project_key") or "").lower()
        if vis == "personal":
            if not viewer or owner != viewer:
                continue
        if proj_filter and vis == "project" and proj != proj_filter:
            continue
        visible.append(r)
        if len(visible) >= limit:
            break
    return visible


def delete_scoped_memory(
    org_id: str,
    memory_id: int,
    *,
    viewer_email: str = "",
    is_admin: bool = False,
) -> dict[str, Any]:
    viewer = (viewer_email or "").strip().lower()
    if store.use_supabase():
        rows = store._sb_get("scoped_memories", {"org_id": f"eq.{org_id}", "id": f"eq.{int(memory_id)}", "limit": "1"})
        if not rows:
            raise ValueError("Memory item not found.")
        row = dict(rows[0])
    else:
        with _conn() as c:
            r = c.execute(
                "SELECT * FROM scoped_memories WHERE org_id = ? AND id = ?",
                (org_id, int(memory_id)),
            ).fetchone()
            if not r:
                raise ValueError("Memory item not found.")
            row = dict(r)

    vis = str(row.get("visibility") or "org").lower()
    owner = str(row.get("owner_email") or "").lower()
    if vis == "personal" and owner and viewer and owner != viewer:
        raise PermissionError("You can only delete your own personal memories.")
    if vis in ("org", "project") and not is_admin and owner and viewer and owner != viewer:
        raise PermissionError("Only the creator or an org admin can delete shared memories.")

    if store.use_supabase():
        store._sb_delete("scoped_memories", {"org_id": f"eq.{org_id}", "id": f"eq.{int(memory_id)}"})
    else:
        with _conn() as c:
            c.execute("DELETE FROM scoped_memories WHERE org_id = ? AND id = ?", (org_id, int(memory_id)))
    return {"ok": True, "deleted_id": int(memory_id)}


def get_scoped_memory_prompt_block(org_id: str, viewer_email: str = "", project_key: str = "") -> str:
    items = list_scoped_memories(org_id, viewer_email=viewer_email, project_key=project_key or None, limit=15)
    if not items:
        return ""
    lines = ["Scoped Context Memory (respect visibility boundaries):"]
    for it in items:
        scope = it.get("visibility", "org").upper()
        if scope == "PROJECT" and it.get("project_key"):
            scope = f"PROJECT:{it['project_key']}"
        lines.append(f"- [{scope}] {it.get('title') or 'Note'}: {it.get('content', '')[:300]}")
    return "\n".join(lines)


# ── Cost & Monthly Budget Controls ────────────────────────────────────────────


def estimate_cost_usd(category: str = "task", model: str = "gemini-3.5-flash") -> float:
    m = (model or "").strip().lower()
    if m in _MODEL_COST_TABLE:
        return _MODEL_COST_TABLE[m]
    return _MODEL_COST_TABLE.get((category or "task").strip().lower(), 0.0025)


def get_org_budget(org_id: str) -> dict[str, Any]:
    default = {
        "org_id": org_id,
        "monthly_limit_usd": 50.0,
        "alert_threshold_pct": 80,
        "hard_stop": False,
        "updated_at": "",
    }
    if store.use_supabase():
        rows = store._sb_get("org_budgets", {"org_id": f"eq.{org_id}", "limit": "1"})
        if not rows:
            return default
        r = dict(rows[0])
        return {
            "org_id": org_id,
            "monthly_limit_usd": float(r.get("monthly_limit_usd") or 50.0),
            "alert_threshold_pct": int(r.get("alert_threshold_pct") or 80),
            "hard_stop": bool(r.get("hard_stop")),
            "updated_at": str(r.get("updated_at") or ""),
        }
    with _conn() as c:
        r = c.execute("SELECT * FROM org_budgets WHERE org_id = ?", (org_id,)).fetchone()
        if not r:
            return default
        d = dict(r)
        return {
            "org_id": org_id,
            "monthly_limit_usd": float(d.get("monthly_limit_usd") or 50.0),
            "alert_threshold_pct": int(d.get("alert_threshold_pct") or 80),
            "hard_stop": bool(d.get("hard_stop")),
            "updated_at": str(d.get("updated_at") or ""),
        }


def update_org_budget(
    org_id: str,
    *,
    monthly_limit_usd: float,
    alert_threshold_pct: int = 80,
    hard_stop: bool = False,
) -> dict[str, Any]:
    limit_val = max(1.0, round(float(monthly_limit_usd), 2))
    pct_val = max(1, min(100, int(alert_threshold_pct)))
    now = _now()
    if store.use_supabase():
        existing = store._sb_get("org_budgets", {"org_id": f"eq.{org_id}", "limit": "1"})
        payload = {
            "org_id": org_id,
            "monthly_limit_usd": limit_val,
            "alert_threshold_pct": pct_val,
            "hard_stop": bool(hard_stop),
            "updated_at": now,
        }
        if existing:
            store._sb_patch("org_budgets", {"org_id": f"eq.{org_id}"}, payload)
        else:
            store._sb_post("org_budgets", payload)
        return get_org_budget(org_id)

    with _conn() as c:
        c.execute(
            """INSERT INTO org_budgets (org_id, monthly_limit_usd, alert_threshold_pct, hard_stop, updated_at)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(org_id) DO UPDATE SET
                 monthly_limit_usd=excluded.monthly_limit_usd,
                 alert_threshold_pct=excluded.alert_threshold_pct,
                 hard_stop=excluded.hard_stop,
                 updated_at=excluded.updated_at""",
            (org_id, limit_val, pct_val, 1 if hard_stop else 0, now),
        )
    return get_org_budget(org_id)


def record_cost_usage(
    org_id: str,
    *,
    category: str = "task",
    model: str = "gemini-3.5-flash",
    estimated_usd: float | None = None,
    actual_usd: float | None = None,
    task_id: int | None = None,
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    est = round(float(estimated_usd if estimated_usd is not None else estimate_cost_usd(category, model)), 4)
    act = round(float(actual_usd if actual_usd is not None else est), 4)
    now = _now()
    payload = {
        "org_id": org_id,
        "task_id": int(task_id) if task_id is not None else None,
        "category": (category or "task").strip().lower(),
        "model": (model or "gemini-3.5-flash").strip(),
        "estimated_usd": est,
        "actual_usd": act,
        "meta_json": json.dumps(meta or {}),
        "created_at": now,
    }
    if store.use_supabase():
        rows = store._sb_post("cost_usage_logs", payload)
        return dict(rows[0]) if rows else payload

    with _conn() as c:
        cur = c.execute(
            """INSERT INTO cost_usage_logs
               (org_id, task_id, category, model, estimated_usd, actual_usd, meta_json, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                payload["org_id"],
                payload["task_id"],
                payload["category"],
                payload["model"],
                payload["estimated_usd"],
                payload["actual_usd"],
                payload["meta_json"],
                payload["created_at"],
            ),
        )
        return {**payload, "id": cur.lastrowid}


def get_cost_summary(org_id: str, limit: int = 30) -> dict[str, Any]:
    budget = get_org_budget(org_id)
    month_pfx = _month_prefix()
    if store.use_supabase():
        rows = [
            dict(r)
            for r in store._sb_get(
                "cost_usage_logs",
                {"org_id": f"eq.{org_id}", "order": "id.desc", "limit": "250"},
            )
        ]
    else:
        with _conn() as c:
            rows = [
                dict(r)
                for r in c.execute(
                    "SELECT * FROM cost_usage_logs WHERE org_id = ? ORDER BY id DESC LIMIT 250",
                    (org_id,),
                ).fetchall()
            ]

    month_rows = [r for r in rows if str(r.get("created_at") or "").startswith(month_pfx)]
    month_spend = round(sum(float(r.get("actual_usd") or r.get("estimated_usd") or 0.0) for r in month_rows), 4)
    by_category: dict[str, float] = {}
    for r in month_rows:
        cat = str(r.get("category") or "task")
        by_category[cat] = round(by_category.get(cat, 0.0) + float(r.get("actual_usd") or 0.0), 4)

    limit_usd = float(budget["monthly_limit_usd"])
    pct_used = round((month_spend / limit_usd) * 100.0, 2) if limit_usd > 0 else 0.0
    alert_triggered = pct_used >= float(budget["alert_threshold_pct"])
    hard_stop_reached = bool(budget["hard_stop"]) and month_spend >= limit_usd

    return {
        "month": month_pfx,
        "month_spend_usd": month_spend,
        "monthly_limit_usd": limit_usd,
        "alert_threshold_pct": int(budget["alert_threshold_pct"]),
        "hard_stop": bool(budget["hard_stop"]),
        "pct_used": pct_used,
        "alert_triggered": alert_triggered,
        "hard_stop_reached": hard_stop_reached,
        "by_category": by_category,
        "recent_logs": month_rows[:limit],
    }


def check_budget_allowed(org_id: str) -> dict[str, Any]:
    summary = get_cost_summary(org_id, limit=5)
    if summary["hard_stop_reached"]:
        return {
            "allowed": False,
            "reason": (
                f"Monthly AI budget cap (${summary['monthly_limit_usd']:.2f}) reached "
                f"(current spend: ${summary['month_spend_usd']:.4f}). Increase budget in Settings to continue."
            ),
            "summary": summary,
        }
    return {"allowed": True, "reason": "", "summary": summary}
