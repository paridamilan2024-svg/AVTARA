"""Per-org Task Platform Sync (Google Sheets, Jira/Notion/ClickUp CSV or JSON feeds) -> Pending Approval."""
from __future__ import annotations

import csv
import io
import re
import sqlite3
from datetime import datetime, timezone
from typing import Any

import httpx

from . import store
from .sf_task_planner import plan_salesforce_task


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _conn() -> sqlite3.Connection:
    if store.use_supabase():
        raise RuntimeError("SQLite task_platform_sources accessed while Supabase is enabled")
    db_file = store._db_path()
    db_file.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(str(db_file), check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.execute(
        """CREATE TABLE IF NOT EXISTS task_platform_sources (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            org_id TEXT NOT NULL,
            platform TEXT NOT NULL,
            name TEXT NOT NULL,
            url TEXT NOT NULL,
            last_synced_at TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        )"""
    )
    c.commit()
    return c


def normalize_sheet_csv_url(url: str) -> str:
    """Convert a Google Sheets share/edit URL into a direct CSV export URL."""
    clean = (url or "").strip()
    m = re.search(r"docs\.google\.com/spreadsheets/d/([a-zA-Z0-9_-]+)", clean)
    if not m:
        return clean
    if "/export?" in clean and "format=csv" in clean:
        return clean
    if "/pub?" in clean and "output=csv" in clean:
        return clean
    sheet_id = m.group(1)
    gid_m = re.search(r"[?&#]gid=(\d+)", clean)
    gid_q = f"&gid={gid_m.group(1)}" if gid_m else ""
    return f"https://docs.google.com/spreadsheets/d/{sheet_id}/export?format=csv{gid_q}"


def list_task_sources(org_id: str) -> list[dict[str, Any]]:
    if store.use_supabase():
        return store._sb_get(
            "task_platform_sources",
            {"org_id": f"eq.{org_id}", "order": "id.desc", "select": "id,org_id,platform,name,url,last_synced_at,created_at"},
        )
    with _conn() as c:
        rows = c.execute(
            "SELECT id, org_id, platform, name, url, last_synced_at, created_at FROM task_platform_sources WHERE org_id = ? ORDER BY id DESC",
            (org_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def add_task_source(org_id: str, platform: str, name: str, url: str) -> dict[str, Any]:
    store.ensure_org(org_id)
    clean_url = url.strip()
    if not clean_url.startswith(("http://", "https://")):
        raise ValueError("Platform URL must start with http:// or https://")
    clean_plat = (platform or "google_sheets").strip()
    clean_name = (name or "Google Sheet").strip()
    if store.use_supabase():
        rows = store._sb_post(
            "task_platform_sources",
            {"org_id": org_id, "platform": clean_plat, "name": clean_name, "url": clean_url},
        )
        return rows[0] if rows else {}
    with _conn() as c:
        cur = c.execute(
            "INSERT INTO task_platform_sources (org_id, platform, name, url, created_at) VALUES (?, ?, ?, ?, ?)",
            (org_id, clean_plat, clean_name, clean_url, _now()),
        )
        row = c.execute("SELECT * FROM task_platform_sources WHERE id = ?", (cur.lastrowid,)).fetchone()
    return dict(row)


def delete_task_source(org_id: str, sid: int) -> bool:
    if store.use_supabase():
        rows = store._sb_delete("task_platform_sources", {"id": f"eq.{sid}", "org_id": f"eq.{org_id}"})
        return len(rows) > 0
    with _conn() as c:
        cur = c.execute("DELETE FROM task_platform_sources WHERE id = ? AND org_id = ?", (sid, org_id))
        return cur.rowcount > 0


def _extract_tasks_from_payload(raw_text: str, content_type: str = "") -> list[str]:
    txt = (raw_text or "").strip()
    if not txt:
        return []
    if "json" in content_type.lower() or txt.startswith(("[", "{")):
        import json

        data = json.loads(txt)
        items = data if isinstance(data, list) else (data.get("tasks") or data.get("issues") or data.get("records") or [])
        out: list[str] = []
        for item in items:
            if isinstance(item, str) and item.strip():
                out.append(item.strip())
            elif isinstance(item, dict):
                t = (
                    item.get("task")
                    or item.get("title")
                    or item.get("summary")
                    or item.get("name")
                    or item.get("description")
                    or ""
                )
                desc = item.get("details") or item.get("description") or ""
                full = f"{t}: {desc}".strip(": ") if desc and desc != t else str(t).strip()
                if full:
                    out.append(full)
        return out

    # CSV parsing (Google Sheets, Jira CSV export, etc.)
    reader = csv.reader(io.StringIO(txt))
    rows = [r for r in reader if any(cell.strip() for cell in r)]
    if not rows:
        return []
    headers = [h.strip().lower() for h in rows[0]]
    task_cols = [i for i, h in enumerate(headers) if any(k in h for k in ("task", "title", "summary", "requirement", "prompt", "description", "issue"))]
    status_cols = [i for i, h in enumerate(headers) if "status" in h]
    has_header = bool(task_cols or status_cols or any(h in ("id", "name", "priority", "date") for h in headers))
    data_rows = rows[1:] if has_header else rows
    col_idx = task_cols[0] if task_cols else 0

    out = []
    for r in data_rows:
        if col_idx >= len(r):
            continue
        if status_cols and status_cols[0] < len(r):
            st_val = r[status_cols[0]].strip().lower()
            if st_val in ("done", "completed", "closed", "cancelled"):
                continue
        val = r[col_idx].strip()
        if val:
            out.append(val)
    return out


def sync_task_sources(org_id: str, source_id: int | None = None) -> dict[str, Any]:
    """Fetch tasks from connected platform(s), analyze each new task via Alex, and queue as pending_approval."""
    sources = list_task_sources(org_id)
    if source_id is not None:
        sources = [s for s in sources if s["id"] == source_id]
    if not sources:
        return {"ok": False, "error": "No connected task platform found. Connect a Google Sheet or feed first."}

    existing_titles = {(t.get("title") or "").strip().lower() for t in store.list_tasks(org_id, limit=200)}
    created_ids: list[int] = []
    errors: list[str] = []

    for src in sources:
        fetch_url = normalize_sheet_csv_url(src["url"]) if src["platform"] == "google_sheets" else src["url"]
        try:
            resp = httpx.get(fetch_url, follow_redirects=True, timeout=15.0)
            if resp.status_code >= 400:
                errors.append(f"{src['name']}: HTTP {resp.status_code} (make sure the Google Sheet is shared as 'Anyone with the link can view').")
                continue
            tasks = _extract_tasks_from_payload(resp.text, resp.headers.get("content-type", ""))
        except Exception as exc:
            errors.append(f"{src['name']}: {exc}")
            continue

        for t_txt in tasks[:15]:
            plan_title = f"SF Plan: {t_txt[:60]}".lower()
            exec_title = f"SF Executed: {t_txt[:60]}".lower()
            if plan_title in existing_titles or exec_title in existing_titles:
                continue
            planned = plan_salesforce_task(org_id, t_txt)
            created_ids.append(planned["task_id"])
            existing_titles.add(plan_title)

        if store.use_supabase():
            store._sb_patch("task_platform_sources", {"id": f"eq.{src['id']}"}, {"last_synced_at": _now()})
        else:
            with _conn() as c:
                c.execute("UPDATE task_platform_sources SET last_synced_at = ? WHERE id = ?", (_now(), src["id"]))

    return {
        "ok": len(errors) == 0 or len(created_ids) > 0,
        "synced": len(created_ids),
        "task_ids": created_ids,
        "errors": errors,
    }
