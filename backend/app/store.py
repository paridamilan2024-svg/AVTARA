"""Multi-tenant data store: Supabase Postgres REST when configured, isolated SQLite fallback per APP_ENV."""
from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import sqlite3
import threading
from typing import Any
import urllib.parse
import urllib.request
import uuid

from .config import BACKEND_DIR, get_settings
from .crypto import decrypt_secret, encrypt_secret

_lock = threading.Lock()
DB_PATH: Path | None = None


def _db_path() -> Path:
    if DB_PATH is not None:
        return DB_PATH
    env = get_settings()["app_env"]
    return BACKEND_DIR / "data" / f"avtara_{env}.db"


def _conn() -> sqlite3.Connection:
    p = _db_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(p, check_same_thread=False)
    c.row_factory = sqlite3.Row
    return c


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def init_db() -> None:
    with _lock, _conn() as c:
        c.executescript(
            """
            CREATE TABLE IF NOT EXISTS organizations (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                plan TEXT NOT NULL DEFAULT 'free',
                owner_key TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS free_trial_claims (
                owner_key TEXT PRIMARY KEY,
                org_id TEXT NOT NULL,
                claimed_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS org_members (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                org_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                email TEXT NOT NULL DEFAULT '',
                role TEXT NOT NULL DEFAULT 'owner',
                created_at TEXT NOT NULL,
                UNIQUE(org_id, user_id)
            );
            CREATE TABLE IF NOT EXISTS tool_executions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                org_id TEXT NOT NULL,
                actor TEXT NOT NULL DEFAULT 'system',
                tool_name TEXT NOT NULL,
                idempotency_key TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL,
                request_json TEXT NOT NULL DEFAULT '{}',
                response_json TEXT NOT NULL DEFAULT '{}',
                error TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS org_ai_configs (
                org_id TEXT PRIMARY KEY,
                provider TEXT NOT NULL DEFAULT 'gemini',
                model TEXT NOT NULL DEFAULT 'gemini-3.5-flash-lite',
                api_key_enc TEXT NOT NULL DEFAULT '',
                base_url TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS meetings (
                id TEXT PRIMARY KEY,
                org_id TEXT NOT NULL,
                meet_url TEXT NOT NULL DEFAULT '',
                bot_id TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'idle',
                summary TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS meeting_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                org_id TEXT NOT NULL,
                meeting_id TEXT NOT NULL DEFAULT '',
                speaker TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                org_id TEXT NOT NULL,
                title TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                result TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS voice_usage (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                org_id TEXT NOT NULL,
                seconds INTEGER NOT NULL DEFAULT 0,
                month_ym TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS known_faces (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                org_id TEXT NOT NULL,
                person_name TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'Teammate',
                photo_b64 TEXT NOT NULL DEFAULT '',
                voice_hint TEXT NOT NULL DEFAULT '',
                visual_notes TEXT NOT NULL DEFAULT '',
                voice_embedding TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS calendar_configs (
                org_id TEXT PRIMARY KEY,
                ical_url TEXT NOT NULL DEFAULT '',
                auto_join INTEGER NOT NULL DEFAULT 1,
                lead_minutes INTEGER NOT NULL DEFAULT 1,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS scheduled_meetings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                org_id TEXT NOT NULL,
                uid TEXT NOT NULL,
                title TEXT NOT NULL DEFAULT '',
                meet_url TEXT NOT NULL,
                platform TEXT NOT NULL DEFAULT 'google_meet',
                start_at TEXT NOT NULL,
                end_at TEXT NOT NULL DEFAULT '',
                joined INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                UNIQUE(org_id, uid)
            );
            CREATE TABLE IF NOT EXISTS org_connectors (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                org_id TEXT NOT NULL,
                name TEXT NOT NULL,
                kind TEXT NOT NULL DEFAULT 'webhook',
                url TEXT NOT NULL,
                enabled INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS gcal_oauth_tokens (
                org_id TEXT PRIMARY KEY,
                refresh_enc TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )
        try:
            c.execute("ALTER TABLE organizations ADD COLUMN owner_key TEXT NOT NULL DEFAULT ''")
        except sqlite3.OperationalError:
            pass
        try:
            c.execute("ALTER TABLE scheduled_meetings ADD COLUMN gcal_event_id TEXT NOT NULL DEFAULT ''")
        except sqlite3.OperationalError:
            pass
        try:
            c.execute("ALTER TABLE known_faces ADD COLUMN voice_embedding TEXT NOT NULL DEFAULT ''")
        except sqlite3.OperationalError:
            pass


def _use_supabase() -> bool:
    s = get_settings()
    return bool(s["supabase_url"] and s["supabase_service_key"])


def _sb_headers() -> dict[str, str]:
    key = get_settings()["supabase_service_key"]
    return {"apikey": key, "Authorization": f"Bearer {key}", "Content-Type": "application/json"}


def _sb_url(table: str, params: dict[str, str] | None = None) -> str:
    base = f"{get_settings()['supabase_url']}/rest/v1/{table}"
    return f"{base}?{urllib.parse.urlencode(params)}" if params else base


def _sb_get(table: str, params: dict[str, str] | None = None) -> list[dict[str, Any]]:
    req = urllib.request.Request(_sb_url(table, params), headers=_sb_headers())
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read().decode("utf-8")) if r.status == 200 else []


def _sb_post(table: str, payload: dict[str, Any], prefer: str = "return=representation") -> Any:
    req = urllib.request.Request(
        _sb_url(table),
        data=json.dumps(payload).encode("utf-8"),
        headers={**_sb_headers(), "Prefer": prefer},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10) as r:
        body = r.read().decode("utf-8")
        return json.loads(body) if body else []


def ensure_org(org_id: str, name: str = "My Company", owner_key: str = "") -> dict[str, Any]:
    if _use_supabase():
        rows = _sb_get("organizations", {"id": f"eq.{org_id}"})
        if rows:
            return rows[0]
        return _sb_post("organizations", {"id": org_id, "name": name, "plan": "free", "owner_key": owner_key})[0]

    init_db()
    with _lock, _conn() as c:
        row = c.execute("SELECT * FROM organizations WHERE id = ?", (org_id,)).fetchone()
        if row:
            return dict(row)
        # 30 min free once per user: if this owner_key already claimed a free trial, new orgs start with 0 free mins ('paid_required')
        clean_owner = (owner_key or org_id).strip().lower()
        already_claimed = c.execute("SELECT 1 FROM free_trial_claims WHERE owner_key = ?", (clean_owner,)).fetchone()
        initial_plan = "trial_used" if (owner_key and already_claimed) else "free"
        if initial_plan == "free":
            c.execute(
                "INSERT OR IGNORE INTO free_trial_claims (owner_key, org_id, claimed_at) VALUES (?, ?, ?)",
                (clean_owner, org_id, _now()),
            )
        c.execute(
            "INSERT INTO organizations (id, name, plan, owner_key, created_at) VALUES (?, ?, ?, ?, ?)",
            (org_id, name, initial_plan, clean_owner, _now()),
        )
        return dict(c.execute("SELECT * FROM organizations WHERE id = ?", (org_id,)).fetchone())


def create_org(name: str, owner_key: str = "") -> dict[str, Any]:
    return ensure_org(str(uuid.uuid4()), name=name.strip() or "New Company", owner_key=owner_key)


def login_or_create_org(name: str, owner_key: str = "") -> dict[str, Any]:
    """Find an existing workspace for this user (by owner_key or name) so login restores their history."""
    clean_name = (name or "").strip() or "My Company"
    clean_owner = (owner_key or "").strip().lower()
    if _use_supabase():
        if clean_owner:
            rows = _sb_get("organizations", {"owner_key": f"eq.{clean_owner}"})
            if rows:
                return rows[0]
        rows = _sb_get("organizations", {"name": f"ilike.{clean_name}"})
        if rows:
            return rows[0]
        return ensure_org(str(uuid.uuid4()), name=clean_name, owner_key=clean_owner)

    init_db()
    with _lock, _conn() as c:
        if clean_owner:
            row = c.execute(
                "SELECT * FROM organizations WHERE lower(owner_key) = ? ORDER BY created_at DESC LIMIT 1",
                (clean_owner,),
            ).fetchone()
            if row:
                return dict(row)
        row = c.execute(
            "SELECT * FROM organizations WHERE lower(name) = lower(?) ORDER BY created_at DESC LIMIT 1",
            (clean_name,),
        ).fetchone()
        if row:
            return dict(row)
    return ensure_org(str(uuid.uuid4()), name=clean_name, owner_key=clean_owner)


def ensure_org_member(org_id: str, user_id: str, email: str = "", role: str = "owner") -> dict[str, Any]:
    """Ensure a user membership & role exists for an organization."""
    clean_uid = (user_id or "").strip().lower()
    clean_role = (role or "member").strip().lower()
    if clean_role not in ("owner", "admin", "member", "viewer"):
        clean_role = "member"
    init_db()
    with _lock, _conn() as c:
        row = c.execute(
            "SELECT * FROM org_members WHERE org_id = ? AND lower(user_id) = ?",
            (org_id, clean_uid),
        ).fetchone()
        if row:
            return dict(row)
        c.execute(
            "INSERT INTO org_members (org_id, user_id, email, role, created_at) VALUES (?, ?, ?, ?, ?)",
            (org_id, clean_uid, (email or "").strip().lower(), clean_role, _now()),
        )
        return dict(
            c.execute(
                "SELECT * FROM org_members WHERE org_id = ? AND lower(user_id) = ?",
                (org_id, clean_uid),
            ).fetchone()
        )


def get_org_member_role(org_id: str, user_id: str) -> str | None:
    """Return the user's RBAC role in org_id, or None if not a member."""
    clean_uid = (user_id or "").strip().lower()
    if not clean_uid:
        return None
    init_db()
    with _lock, _conn() as c:
        row = c.execute(
            "SELECT role FROM org_members WHERE org_id = ? AND lower(user_id) = ?",
            (org_id, clean_uid),
        ).fetchone()
        return row["role"] if row else None


def list_org_members(org_id: str) -> list[dict[str, Any]]:
    init_db()
    with _lock, _conn() as c:
        return [
            dict(r)
            for r in c.execute(
                "SELECT id, org_id, user_id, email, role, created_at FROM org_members WHERE org_id = ? ORDER BY id ASC",
                (org_id,),
            ).fetchall()
        ]


def get_tool_execution_by_key(org_id: str, idempotency_key: str) -> dict[str, Any] | None:
    if not idempotency_key:
        return None
    init_db()
    with _lock, _conn() as c:
        row = c.execute(
            "SELECT * FROM tool_executions WHERE org_id = ? AND idempotency_key = ? AND status = 'COMPLETED' ORDER BY id DESC LIMIT 1",
            (org_id, idempotency_key),
        ).fetchone()
        return dict(row) if row else None


def record_tool_execution(
    org_id: str,
    actor: str,
    tool_name: str,
    status: str,
    request_payload: dict[str, Any],
    response_payload: dict[str, Any],
    idempotency_key: str = "",
    error: str = "",
) -> dict[str, Any]:
    init_db()
    with _lock, _conn() as c:
        cur = c.execute(
            """INSERT INTO tool_executions
               (org_id, actor, tool_name, idempotency_key, status, request_json, response_json, error, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                org_id,
                actor or "system",
                tool_name,
                idempotency_key,
                status,
                json.dumps(request_payload, default=str)[:4000],
                json.dumps(response_payload, default=str)[:4000],
                (error or "")[:500],
                _now(),
            ),
        )
        return dict(c.execute("SELECT * FROM tool_executions WHERE id = ?", (cur.lastrowid,)).fetchone())


def list_tool_executions(org_id: str, limit: int = 50) -> list[dict[str, Any]]:
    init_db()
    with _lock, _conn() as c:
        return [
            dict(r)
            for r in c.execute(
                "SELECT * FROM tool_executions WHERE org_id = ? ORDER BY id DESC LIMIT ?",
                (org_id, limit),
            ).fetchall()
        ]


def list_orgs() -> list[dict[str, Any]]:
    if _use_supabase():
        return _sb_get("organizations", {"order": "created_at.desc"})
    init_db()
    with _lock, _conn() as c:
        return [dict(r) for r in c.execute("SELECT * FROM organizations ORDER BY created_at DESC").fetchall()]


def get_ai_config(org_id: str) -> dict[str, Any]:
    if _use_supabase():
        rows = _sb_get("org_ai_configs", {"org_id": f"eq.{org_id}"})
        row = rows[0] if rows else None
    else:
        init_db()
        with _lock, _conn() as c:
            r = c.execute("SELECT * FROM org_ai_configs WHERE org_id = ?", (org_id,)).fetchone()
            row = dict(r) if r else None
    if not row:
        return {"org_id": org_id, "provider": "gemini", "model": "gemini-3.5-flash-lite", "api_key": "", "base_url": ""}
    return {
        "org_id": org_id,
        "provider": row["provider"],
        "model": row["model"],
        "api_key": decrypt_secret(row.get("api_key_enc", "")),
        "base_url": row.get("base_url", ""),
    }


def save_ai_config(org_id: str, provider: str, model: str, api_key: str = "", base_url: str = "") -> dict[str, Any]:
    ensure_org(org_id)
    prev = get_ai_config(org_id)
    final_key = api_key.strip() if api_key.strip() else prev["api_key"]
    enc = encrypt_secret(final_key)
    payload = {
        "org_id": org_id,
        "provider": provider.strip().lower(),
        "model": model.strip(),
        "api_key_enc": enc,
        "base_url": base_url.strip(),
        "updated_at": _now(),
    }
    if _use_supabase():
        _sb_post("org_ai_configs", payload, prefer="resolution=merge-duplicates")
    else:
        init_db()
        with _lock, _conn() as c:
            c.execute(
                """INSERT INTO org_ai_configs (org_id, provider, model, api_key_enc, base_url, updated_at)
                   VALUES (:org_id, :provider, :model, :api_key_enc, :base_url, :updated_at)
                   ON CONFLICT(org_id) DO UPDATE SET
                     provider=excluded.provider, model=excluded.model,
                     api_key_enc=excluded.api_key_enc, base_url=excluded.base_url, updated_at=excluded.updated_at""",
                payload,
            )
    return get_ai_config(org_id)


def create_task(org_id: str, title: str, status: str = "completed", result: str = "") -> dict[str, Any]:
    ensure_org(org_id)
    if _use_supabase():
        return _sb_post("tasks", {"org_id": org_id, "title": title, "status": status, "result": result})[0]
    init_db()
    with _lock, _conn() as c:
        cur = c.execute(
            "INSERT INTO tasks (org_id, title, status, result, created_at) VALUES (?, ?, ?, ?, ?)",
            (org_id, title, status, result, _now()),
        )
        return dict(c.execute("SELECT * FROM tasks WHERE id = ?", (cur.lastrowid,)).fetchone())


def update_task(
    org_id: str,
    task_id: int,
    *,
    title: str | None = None,
    status: str | None = None,
    result: str | None = None,
) -> dict[str, Any] | None:
    fields: dict[str, Any] = {}
    if title is not None:
        fields["title"] = title
    if status is not None:
        fields["status"] = status
    if result is not None:
        fields["result"] = result
    if not fields:
        return None
    if _use_supabase():
        req = urllib.request.Request(
            _sb_url("tasks", {"id": f"eq.{task_id}", "org_id": f"eq.{org_id}"}),
            data=json.dumps(fields).encode("utf-8"),
            headers={**_sb_headers(), "Prefer": "return=representation"},
            method="PATCH",
        )
        with urllib.request.urlopen(req, timeout=10) as r:
            rows = json.loads(r.read().decode("utf-8"))
            return rows[0] if rows else None
    init_db()
    sets = ", ".join(f"{k} = ?" for k in fields)
    vals = [*fields.values(), task_id, org_id]
    with _lock, _conn() as c:
        c.execute(f"UPDATE tasks SET {sets} WHERE id = ? AND org_id = ?", vals)
        row = c.execute("SELECT * FROM tasks WHERE id = ? AND org_id = ?", (task_id, org_id)).fetchone()
        return dict(row) if row else None


def list_tasks(org_id: str, limit: int = 30) -> list[dict[str, Any]]:
    if _use_supabase():
        return _sb_get("tasks", {"org_id": f"eq.{org_id}", "order": "id.desc", "limit": str(limit)})
    init_db()
    with _lock, _conn() as c:
        return [
            dict(r)
            for r in c.execute("SELECT * FROM tasks WHERE org_id = ? ORDER BY id DESC LIMIT ?", (org_id, limit)).fetchall()
        ]


def add_meeting_message(org_id: str, meeting_id: str, speaker: str, content: str) -> None:
    ensure_org(org_id)
    if _use_supabase():
        _sb_post("meeting_messages", {"org_id": org_id, "meeting_id": meeting_id or None, "speaker": speaker, "content": content})
        return
    init_db()
    with _lock, _conn() as c:
        c.execute(
            "INSERT INTO meeting_messages (org_id, meeting_id, speaker, content, created_at) VALUES (?, ?, ?, ?, ?)",
            (org_id, meeting_id, speaker, content, _now()),
        )


def list_meeting_messages(org_id: str, limit: int = 50) -> list[dict[str, Any]]:
    if _use_supabase():
        rows = _sb_get("meeting_messages", {"org_id": f"eq.{org_id}", "order": "id.desc", "limit": str(limit)})
        return list(reversed(rows))
    init_db()
    with _lock, _conn() as c:
        rows = c.execute(
            "SELECT * FROM meeting_messages WHERE org_id = ? ORDER BY id DESC LIMIT ?",
            (org_id, limit),
        ).fetchall()
        return [dict(r) for r in reversed(rows)]


def search_meeting_messages(
    org_id: str, query: str = "", date_prefix: str = "", limit: int = 25
) -> list[dict[str, Any]]:
    """Search all historical meeting & chat messages for an org by date (YYYY-MM-DD) and/or topic."""
    q = (query or "").strip().lower()
    dp = (date_prefix or "").strip()
    if _use_supabase():
        params: dict[str, str] = {"org_id": f"eq.{org_id}", "order": "id.desc", "limit": "200"}
        rows = _sb_get("meeting_messages", params)
        out = []
        for r in reversed(rows):
            if dp and not str(r.get("created_at") or "").startswith(dp):
                continue
            if q and q not in str(r.get("content") or "").lower() and q not in str(r.get("speaker") or "").lower():
                continue
            out.append(r)
        return out[-limit:]

    init_db()
    sql = "SELECT * FROM meeting_messages WHERE org_id = ?"
    args: list[Any] = [org_id]
    if dp:
        sql += " AND created_at LIKE ?"
        args.append(f"{dp}%")
    if q:
        sql += " AND (lower(content) LIKE ? OR lower(speaker) LIKE ?)"
        args.extend([f"%{q}%", f"%{q}%"])
    sql += " ORDER BY id DESC LIMIT ?"
    args.append(limit)
    with _lock, _conn() as c:
        rows = c.execute(sql, tuple(args)).fetchall()
        return [dict(r) for r in reversed(rows)]


PLAN_VOICE_LIMITS = {
    "free": 30,          # 30 mins free ONCE per user (lifetime trial)
    "trial_used": 0,     # Extra workspaces by same user get 0 free mins
    "starter": 300,      # 300 voice mins / month
    "pro": 2000,         # 2,000 voice mins / month
    "enterprise": 10000, # 10,000 voice mins / month
}


def set_org_plan(org_id: str, plan: str) -> dict[str, Any]:
    clean_plan = plan.strip().lower()
    if clean_plan not in ("starter", "pro", "enterprise"):
        clean_plan = "starter"
    ensure_org(org_id)
    if _use_supabase():
        req = urllib.request.Request(
            _sb_url("organizations", {"id": f"eq.{org_id}"}),
            data=json.dumps({"plan": clean_plan}).encode("utf-8"),
            headers={**_sb_headers(), "Prefer": "return=representation"},
            method="PATCH",
        )
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read().decode("utf-8"))[0]
    init_db()
    with _lock, _conn() as c:
        c.execute("UPDATE organizations SET plan = ? WHERE id = ?", (clean_plan, org_id))
        return dict(c.execute("SELECT * FROM organizations WHERE id = ?", (org_id,)).fetchone())


def add_voice_seconds(org_id: str, seconds: int) -> None:
    if seconds <= 0:
        return
    ensure_org(org_id)
    ym = datetime.now().strftime("%Y-%m")
    if _use_supabase():
        _sb_post("voice_usage", {"org_id": org_id, "seconds": int(seconds), "month_ym": ym})
        return
    init_db()
    with _lock, _conn() as c:
        c.execute(
            "INSERT INTO voice_usage (org_id, seconds, month_ym, created_at) VALUES (?, ?, ?, ?)",
            (org_id, int(seconds), ym, _now()),
        )


def get_voice_usage(org_id: str) -> dict[str, Any]:
    org = ensure_org(org_id)
    plan = (org.get("plan") or "free").lower()
    limit_mins = PLAN_VOICE_LIMITS.get(plan, 30)
    ym = datetime.now().strftime("%Y-%m")
    is_lifetime = plan in ("free", "trial_used")
    if _use_supabase():
        q = {"org_id": f"eq.{org_id}", "select": "seconds"}
        if not is_lifetime:
            q["month_ym"] = f"eq.{ym}"
        rows = _sb_get("voice_usage", q)
        total_sec = sum(int(r.get("seconds") or 0) for r in rows)
    else:
        init_db()
        with _lock, _conn() as c:
            if is_lifetime:
                row = c.execute(
                    "SELECT COALESCE(SUM(seconds), 0) AS s FROM voice_usage WHERE org_id = ?",
                    (org_id,),
                ).fetchone()
            else:
                row = c.execute(
                    "SELECT COALESCE(SUM(seconds), 0) AS s FROM voice_usage WHERE org_id = ? AND month_ym = ?",
                    (org_id, ym),
                ).fetchone()
            total_sec = int(row["s"] if row else 0)
    used_mins = round(total_sec / 60.0, 2)
    return {
        "org_id": org_id,
        "plan": plan,
        "period": "lifetime (1x per user)" if is_lifetime else ym,
        "month": ym,
        "used_seconds": total_sec,
        "used_minutes": used_mins,
        "limit_minutes": limit_mins,
        "exceeded": used_mins >= limit_mins,
    }


def save_known_face(
    org_id: str,
    person_name: str,
    role: str = "Teammate",
    photo_b64: str = "",
    voice_hint: str = "",
    visual_notes: str = "",
) -> dict[str, Any]:
    ensure_org(org_id)
    clean_name = person_name.strip()
    payload = {
        "org_id": org_id,
        "person_name": clean_name,
        "role": (role or "Teammate").strip(),
        "photo_b64": photo_b64.strip(),
        "voice_hint": voice_hint.strip(),
        "visual_notes": visual_notes.strip(),
    }
    if _use_supabase():
        return _sb_post("known_faces", payload)[0]
    init_db()
    with _lock, _conn() as c:
        existing = c.execute(
            "SELECT id FROM known_faces WHERE org_id = ? AND lower(person_name) = lower(?)",
            (org_id, clean_name),
        ).fetchone()
        if existing:
            c.execute(
                """UPDATE known_faces
                   SET role = ?, photo_b64 = CASE WHEN ? != '' THEN ? ELSE photo_b64 END,
                       voice_hint = CASE WHEN ? != '' THEN ? ELSE voice_hint END,
                       visual_notes = CASE WHEN ? != '' THEN ? ELSE visual_notes END
                   WHERE id = ?""",
                (
                    payload["role"],
                    payload["photo_b64"], payload["photo_b64"],
                    payload["voice_hint"], payload["voice_hint"],
                    payload["visual_notes"], payload["visual_notes"],
                    existing["id"],
                ),
            )
            fid = existing["id"]
        else:
            cur = c.execute(
                """INSERT INTO known_faces (org_id, person_name, role, photo_b64, voice_hint, visual_notes, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    org_id, clean_name, payload["role"], payload["photo_b64"],
                    payload["voice_hint"], payload["visual_notes"], _now(),
                ),
            )
            fid = cur.lastrowid
        return dict(c.execute("SELECT * FROM known_faces WHERE id = ?", (fid,)).fetchone())


def list_known_faces(org_id: str) -> list[dict[str, Any]]:
    if _use_supabase():
        return _sb_get("known_faces", {"org_id": f"eq.{org_id}", "order": "id.asc"})
    init_db()
    with _lock, _conn() as c:
        return [dict(r) for r in c.execute("SELECT * FROM known_faces WHERE org_id = ? ORDER BY id ASC", (org_id,)).fetchall()]


def delete_known_face(org_id: str, face_id: int) -> bool:
    init_db()
    with _lock, _conn() as c:
        cur = c.execute("DELETE FROM known_faces WHERE org_id = ? AND id = ?", (org_id, face_id))
        return cur.rowcount > 0


def save_voice_embedding(org_id: str, person_name: str, embedding: list[float], role: str = "Meeting Speaker") -> None:
    """Persist or update a 192-d L2-normalized voiceprint embedding for a known speaker."""
    clean_name = (person_name or "").strip()
    if not clean_name or not embedding:
        return
    emb_json = json.dumps([round(float(x), 6) for x in embedding])
    init_db()
    with _lock, _conn() as c:
        existing = c.execute(
            "SELECT id FROM known_faces WHERE org_id = ? AND lower(person_name) = lower(?)",
            (org_id, clean_name),
        ).fetchone()
        if existing:
            c.execute(
                """UPDATE known_faces
                   SET voice_embedding = ?,
                       voice_hint = 'Voiceprint enrolled'
                   WHERE id = ?""",
                (emb_json, existing["id"]),
            )
        else:
            c.execute(
                """INSERT INTO known_faces (org_id, person_name, role, photo_b64, voice_hint, visual_notes, voice_embedding, created_at)
                   VALUES (?, ?, ?, '', 'Voiceprint enrolled', '', ?, ?)""",
                (org_id, clean_name, role, emb_json, _now()),
            )


def rename_known_face(org_id: str, old_name: str, new_name: str) -> bool:
    """Rename an existing enrolled speaker/face in place without creating duplicates."""
    clean_old = (old_name or "").strip()
    clean_new = (new_name or "").strip()
    if not clean_old or not clean_new:
        return False
    init_db()
    with _lock, _conn() as c:
        cur = c.execute(
            "UPDATE known_faces SET person_name = ? WHERE org_id = ? AND lower(person_name) = lower(?)",
            (clean_new, org_id, clean_old),
        )
        return cur.rowcount > 0


def list_voice_embeddings(org_id: str) -> list[dict[str, Any]]:
    """Return enrolled speaker voiceprint embeddings for this organization."""
    init_db()
    with _lock, _conn() as c:
        rows = c.execute(
            "SELECT person_name, voice_embedding FROM known_faces WHERE org_id = ? AND voice_embedding != '' ORDER BY id ASC",
            (org_id,),
        ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        try:
            vec = json.loads(r["voice_embedding"])
            if isinstance(vec, list) and vec:
                out.append({"person_name": r["person_name"], "embedding": [float(x) for x in vec]})
        except Exception:
            continue
    return out


def get_calendar_config(org_id: str) -> dict[str, Any]:
    init_db()
    with _lock, _conn() as c:
        row = c.execute("SELECT * FROM calendar_configs WHERE org_id = ?", (org_id,)).fetchone()
    if not row:
        return {"org_id": org_id, "ical_url": "", "auto_join": True, "lead_minutes": 1}
    d = dict(row)
    d["auto_join"] = bool(d.get("auto_join", 1))
    return d


def save_calendar_config(org_id: str, ical_url: str, auto_join: bool = True, lead_minutes: int = 1) -> dict[str, Any]:
    ensure_org(org_id)
    init_db()
    with _lock, _conn() as c:
        c.execute(
            """INSERT INTO calendar_configs (org_id, ical_url, auto_join, lead_minutes, updated_at)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(org_id) DO UPDATE SET
                 ical_url=excluded.ical_url, auto_join=excluded.auto_join,
                 lead_minutes=excluded.lead_minutes, updated_at=excluded.updated_at""",
            (org_id, ical_url.strip(), 1 if auto_join else 0, max(0, min(15, int(lead_minutes))), _now()),
        )
    return get_calendar_config(org_id)


def save_gcal_refresh_token(org_id: str, refresh_token: str) -> None:
    ensure_org(org_id)
    init_db()
    enc = encrypt_secret(refresh_token.strip())
    with _lock, _conn() as c:
        c.execute(
            """INSERT INTO gcal_oauth_tokens (org_id, refresh_enc, updated_at)
               VALUES (?, ?, ?)
               ON CONFLICT(org_id) DO UPDATE SET refresh_enc=excluded.refresh_enc, updated_at=excluded.updated_at""",
            (org_id, enc, _now()),
        )


def get_gcal_refresh_token(org_id: str) -> str:
    init_db()
    with _lock, _conn() as c:
        row = c.execute("SELECT refresh_enc FROM gcal_oauth_tokens WHERE org_id = ?", (org_id,)).fetchone()
    if not row or not row["refresh_enc"]:
        return ""
    return decrypt_secret(row["refresh_enc"])


def list_all_auto_join_calendars() -> list[dict[str, Any]]:
    init_db()
    with _lock, _conn() as c:
        return [
            dict(r)
            for r in c.execute("SELECT * FROM calendar_configs WHERE auto_join = 1 AND ical_url != ''").fetchall()
        ]


def upsert_scheduled_meeting(
    org_id: str, uid: str, title: str, meet_url: str, platform: str, start_at: str, end_at: str, gcal_event_id: str = ""
) -> None:
    ensure_org(org_id)
    init_db()
    with _lock, _conn() as c:
        c.execute(
            """INSERT INTO scheduled_meetings (org_id, uid, title, meet_url, platform, start_at, end_at, joined, gcal_event_id, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
               ON CONFLICT(org_id, uid) DO UPDATE SET
                 title=excluded.title, meet_url=excluded.meet_url, platform=excluded.platform,
                 start_at=excluded.start_at, end_at=excluded.end_at,
                 gcal_event_id=CASE WHEN excluded.gcal_event_id != '' THEN excluded.gcal_event_id ELSE scheduled_meetings.gcal_event_id END""",
            (org_id, uid, title, meet_url, platform, start_at, end_at, gcal_event_id, _now()),
        )


def list_scheduled_meetings(org_id: str, limit: int = 20, upcoming_only: bool = False) -> list[dict[str, Any]]:
    init_db()
    with _lock, _conn() as c:
        if upcoming_only:
            from datetime import datetime, timedelta

            cutoff = (datetime.now().astimezone() - timedelta(minutes=30)).isoformat(timespec="seconds")
            rows = [
                dict(r)
                for r in c.execute(
                    "SELECT * FROM scheduled_meetings WHERE org_id = ? AND start_at >= ? ORDER BY start_at ASC LIMIT ?",
                    (org_id, cutoff, limit * 2),
                ).fetchall()
            ]
            seen: set[tuple[str, str]] = set()
            deduped: list[dict[str, Any]] = []
            for r in rows:
                k = ((r.get("title") or "").strip().lower(), (r.get("start_at") or "").strip())
                if k in seen:
                    continue
                seen.add(k)
                deduped.append(r)
                if len(deduped) >= limit:
                    break
            return deduped
        return [
            dict(r)
            for r in c.execute(
                "SELECT * FROM scheduled_meetings WHERE org_id = ? ORDER BY start_at ASC LIMIT ?",
                (org_id, limit),
            ).fetchall()
        ]


def delete_scheduled_meeting(org_id: str, meeting_id: int) -> bool:
    init_db()
    with _lock, _conn() as c:
        cur = c.execute("DELETE FROM scheduled_meetings WHERE id = ? AND org_id = ?", (meeting_id, org_id))
        return cur.rowcount > 0


def mark_meeting_joined(meeting_id: int) -> None:
    init_db()
    with _lock, _conn() as c:
        c.execute("UPDATE scheduled_meetings SET joined = 1 WHERE id = ?", (meeting_id,))


def add_connector(org_id: str, name: str, kind: str, url: str) -> dict[str, Any]:
    ensure_org(org_id)
    init_db()
    with _lock, _conn() as c:
        cur = c.execute(
            "INSERT INTO org_connectors (org_id, name, kind, url, enabled, created_at) VALUES (?, ?, ?, ?, 1, ?)",
            (org_id, name.strip(), kind.strip(), url.strip(), _now()),
        )
        return dict(c.execute("SELECT * FROM org_connectors WHERE id = ?", (cur.lastrowid,)).fetchone())


def list_connectors(org_id: str) -> list[dict[str, Any]]:
    init_db()
    with _lock, _conn() as c:
        return [
            dict(r)
            for r in c.execute("SELECT * FROM org_connectors WHERE org_id = ? ORDER BY id DESC", (org_id,)).fetchall()
        ]


def delete_connector(org_id: str, cid: int) -> bool:
    init_db()
    with _lock, _conn() as c:
        cur = c.execute("DELETE FROM org_connectors WHERE org_id = ? AND id = ?", (org_id, cid))
        return cur.rowcount > 0
