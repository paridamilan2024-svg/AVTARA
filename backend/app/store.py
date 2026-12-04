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
    if _use_supabase():
        return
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
                disabled INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                UNIQUE(org_id, user_id)
            );
            CREATE TABLE IF NOT EXISTS org_policies (
                org_id TEXT PRIMARY KEY,
                require_approval INTEGER NOT NULL DEFAULT 1,
                blocked_tools TEXT NOT NULL DEFAULT '[]',
                retention_days INTEGER NOT NULL DEFAULT 90,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY,
                email TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                created_at TEXT NOT NULL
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
                updated_at TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );
            CREATE UNIQUE INDEX IF NOT EXISTS tool_executions_org_idem_uniq
                ON tool_executions (org_id, idempotency_key)
                WHERE idempotency_key != '';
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
                original_request TEXT NOT NULL DEFAULT '',
                plan_json TEXT NOT NULL DEFAULT '',
                plan_hash TEXT NOT NULL DEFAULT '',
                approved_by TEXT NOT NULL DEFAULT '',
                approved_at TEXT NOT NULL DEFAULT '',
                expires_at TEXT NOT NULL DEFAULT '',
                execution_status TEXT NOT NULL DEFAULT '',
                approved_payload_json TEXT NOT NULL DEFAULT '',
                sf_ids_json TEXT NOT NULL DEFAULT '[]',
                error_info TEXT NOT NULL DEFAULT '',
                rollback_info TEXT NOT NULL DEFAULT '',
                correlation_id TEXT NOT NULL DEFAULT '',
                actor TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL DEFAULT '',
                tool_responses_json TEXT NOT NULL DEFAULT '{}',
                source TEXT NOT NULL DEFAULT 'chat',
                owner TEXT NOT NULL DEFAULT 'Alex (AI)',
                owner_type TEXT NOT NULL DEFAULT 'agent',
                priority TEXT NOT NULL DEFAULT 'medium',
                due_date TEXT NOT NULL DEFAULT '',
                next_step TEXT NOT NULL DEFAULT '',
                escalated_at TEXT NOT NULL DEFAULT '',
                receipts_json TEXT NOT NULL DEFAULT '[]',
                timeline_json TEXT NOT NULL DEFAULT '[]',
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
            CREATE TABLE IF NOT EXISTS oauth_nonces (
                nonce TEXT PRIMARY KEY,
                purpose TEXT NOT NULL DEFAULT 'oauth',
                expires_at TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS meeting_dispatches (
                org_id TEXT PRIMARY KEY,
                summary TEXT NOT NULL DEFAULT '',
                agents_json TEXT NOT NULL DEFAULT '{}',
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS datasets (
                id TEXT PRIMARY KEY,
                organization_id TEXT NOT NULL,
                name TEXT NOT NULL,
                source_type TEXT NOT NULL DEFAULT 'excel',
                source_reference TEXT NOT NULL DEFAULT '',
                owner_id TEXT NOT NULL DEFAULT '',
                row_count INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'ready',
                refresh_status TEXT NOT NULL DEFAULT 'idle',
                latest_version_id INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                deleted_at TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS dataset_columns (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                dataset_id TEXT NOT NULL,
                name TEXT NOT NULL,
                technical_name TEXT NOT NULL,
                data_type TEXT NOT NULL DEFAULT 'text',
                nullable INTEGER NOT NULL DEFAULT 1,
                role TEXT NOT NULL DEFAULT 'dimension',
                format TEXT NOT NULL DEFAULT '',
                is_hidden INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS dataset_rows (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                dataset_id TEXT NOT NULL,
                version_id INTEGER NOT NULL DEFAULT 1,
                row_index INTEGER NOT NULL,
                data_json TEXT NOT NULL DEFAULT '{}'
            );
            CREATE INDEX IF NOT EXISTS dataset_rows_ds_ver_idx ON dataset_rows (dataset_id, version_id, row_index);
            CREATE TABLE IF NOT EXISTS dashboards (
                id TEXT PRIMARY KEY,
                organization_id TEXT NOT NULL,
                name TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                specification_json TEXT NOT NULL DEFAULT '{}',
                dataset_ids_json TEXT NOT NULL DEFAULT '[]',
                owner_id TEXT NOT NULL DEFAULT '',
                visibility TEXT NOT NULL DEFAULT 'org',
                created_from TEXT NOT NULL DEFAULT 'ui',
                conversation_id TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'active',
                version INTEGER NOT NULL DEFAULT 1,
                is_published INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                deleted_at TEXT NOT NULL DEFAULT ''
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
        try:
            c.execute("ALTER TABLE org_members ADD COLUMN disabled INTEGER NOT NULL DEFAULT 0")
        except sqlite3.OperationalError:
            pass
        for col, default_val in (
            ("original_request", "''"),
            ("plan_json", "''"),
            ("plan_hash", "''"),
            ("approved_by", "''"),
            ("approved_at", "''"),
            ("expires_at", "''"),
            ("execution_status", "''"),
            ("approved_payload_json", "''"),
            ("sf_ids_json", "'[]'"),
            ("error_info", "''"),
            ("rollback_info", "''"),
            ("correlation_id", "''"),
            ("actor", "''"),
            ("updated_at", "''"),
            ("tool_responses_json", "'{}'"),
            ("source", "'chat'"),
            ("owner", "'Alex (AI)'"),
            ("owner_type", "'agent'"),
            ("priority", "'medium'"),
            ("due_date", "''"),
            ("next_step", "''"),
            ("escalated_at", "''"),
            ("receipts_json", "'[]'"),
            ("timeline_json", "'[]'"),
        ):
            try:
                c.execute(f"ALTER TABLE tasks ADD COLUMN {col} TEXT NOT NULL DEFAULT {default_val}")
            except sqlite3.OperationalError:
                pass
        try:
            c.execute("ALTER TABLE tool_executions ADD COLUMN updated_at TEXT NOT NULL DEFAULT ''")
        except sqlite3.OperationalError:
            pass
        try:
            c.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS tool_executions_org_idem_uniq "
                "ON tool_executions (org_id, idempotency_key) WHERE idempotency_key != ''"
            )
        except sqlite3.OperationalError:
            pass


def _use_supabase() -> bool:
    s = get_settings()
    return bool(s["supabase_url"] and s["supabase_service_key"])


use_supabase = _use_supabase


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


def _sb_post(table: str, payload: dict[str, Any] | list[dict[str, Any]], prefer: str = "return=representation") -> Any:
    req = urllib.request.Request(
        _sb_url(table),
        data=json.dumps(payload).encode("utf-8"),
        headers={**_sb_headers(), "Prefer": prefer},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10) as r:
        body = r.read().decode("utf-8")
        return json.loads(body) if body else []


def _sb_upsert(table: str, payload: dict[str, Any], on_conflict: str | None = None) -> list[dict[str, Any]]:
    params = {"on_conflict": on_conflict} if on_conflict else None
    req = urllib.request.Request(
        _sb_url(table, params),
        data=json.dumps(payload).encode("utf-8"),
        headers={**_sb_headers(), "Prefer": "resolution=merge-duplicates,return=representation"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10) as r:
        body = r.read().decode("utf-8")
        return json.loads(body) if body else []


def _sb_patch(table: str, params: dict[str, str], payload: dict[str, Any]) -> list[dict[str, Any]]:
    req = urllib.request.Request(
        _sb_url(table, params),
        data=json.dumps(payload).encode("utf-8"),
        headers={**_sb_headers(), "Prefer": "return=representation"},
        method="PATCH",
    )
    with urllib.request.urlopen(req, timeout=10) as r:
        body = r.read().decode("utf-8")
        return json.loads(body) if body else []


def _sb_delete(table: str, params: dict[str, str]) -> list[dict[str, Any]]:
    req = urllib.request.Request(
        _sb_url(table, params),
        headers={**_sb_headers(), "Prefer": "return=representation"},
        method="DELETE",
    )
    with urllib.request.urlopen(req, timeout=10) as r:
        body = r.read().decode("utf-8")
        return json.loads(body) if body else []


def _sb_rpc(fn_name: str, payload: dict[str, Any]) -> Any:
    url = f"{get_settings()['supabase_url']}/rest/v1/rpc/{fn_name}"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=_sb_headers(),
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10) as r:
        body = r.read().decode("utf-8")
        return json.loads(body) if body else []


def consume_oauth_nonce(nonce: str, purpose: str = "oauth", ttl_seconds: int = 600) -> bool:
    """Record a single-use OAuth nonce in shared DB; returns False if already consumed."""
    from datetime import timedelta, timezone

    clean = (nonce or "").strip()
    if not clean:
        return False
    now_dt = datetime.now(timezone.utc)
    now_iso = now_dt.isoformat(timespec="seconds")
    exp_iso = (now_dt + timedelta(seconds=max(60, int(ttl_seconds)))).isoformat(timespec="seconds")
    if _use_supabase():
        try:
            _sb_delete("oauth_nonces", {"expires_at": f"lt.{now_iso}"})
            _sb_post("oauth_nonces", {"nonce": clean, "purpose": purpose, "expires_at": exp_iso})
            return True
        except Exception:
            return False
    init_db()
    with _lock, _conn() as c:
        c.execute("DELETE FROM oauth_nonces WHERE expires_at < ?", (now_iso,))
        try:
            c.execute(
                "INSERT INTO oauth_nonces (nonce, purpose, expires_at, created_at) VALUES (?, ?, ?, ?)",
                (clean, purpose, exp_iso, now_iso),
            )
            return True
        except sqlite3.IntegrityError:
            return False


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


def ensure_org_member(org_id: str, user_id: str, email: str = "", role: str = "owner") -> dict[str, Any]:
    """Ensure a user membership & role exists for an organization."""
    clean_uid = (user_id or "").strip().lower()
    clean_role = (role or "member").strip().lower()
    if clean_role not in ("owner", "admin", "member", "viewer"):
        clean_role = "member"
    if _use_supabase():
        rows = _sb_get("org_members", {"org_id": f"eq.{org_id}", "user_id": f"eq.{clean_uid}"})
        if rows:
            return rows[0]
        return _sb_post(
            "org_members",
            {"org_id": org_id, "user_id": clean_uid, "email": (email or "").strip().lower(), "role": clean_role},
        )[0]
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
    if _use_supabase():
        try:
            rows = _sb_get("org_members", {"org_id": f"eq.{org_id}", "user_id": f"eq.{clean_uid}"})
        except Exception:
            return None
        return rows[0]["role"] if rows else None
    init_db()
    with _lock, _conn() as c:
        row = c.execute(
            "SELECT role, COALESCE(disabled, 0) AS disabled FROM org_members WHERE org_id = ? AND lower(user_id) = ?",
            (org_id, clean_uid),
        ).fetchone()
        if not row or int(row["disabled"] or 0) == 1:
            return None
        return row["role"]


def list_org_members(org_id: str) -> list[dict[str, Any]]:
    if _use_supabase():
        return _sb_get("org_members", {"org_id": f"eq.{org_id}", "order": "created_at.asc"})
    init_db()
    with _lock, _conn() as c:
        return [
            dict(r)
            for r in c.execute(
                "SELECT id, org_id, user_id, email, role, COALESCE(disabled, 0) AS disabled, created_at FROM org_members WHERE org_id = ? ORDER BY id ASC",
                (org_id,),
            ).fetchall()
        ]


def set_org_member_role(org_id: str, user_id: str, role: str) -> bool:
    clean_role = (role or "member").strip().lower()
    if clean_role not in ("owner", "admin", "member", "viewer"):
        clean_role = "member"
    clean_uid = (user_id or "").strip().lower()
    if _use_supabase():
        rows = _sb_patch("org_members", {"org_id": f"eq.{org_id}", "user_id": f"eq.{clean_uid}"}, {"role": clean_role})
        return len(rows) > 0
    init_db()
    with _lock, _conn() as c:
        cur = c.execute(
            "UPDATE org_members SET role = ? WHERE org_id = ? AND lower(user_id) = ?",
            (clean_role, org_id, clean_uid),
        )
        return cur.rowcount > 0


def set_org_member_disabled(org_id: str, user_id: str, disabled: bool) -> bool:
    clean_uid = (user_id or "").strip().lower()
    if _use_supabase():
        rows = _sb_patch("org_members", {"org_id": f"eq.{org_id}", "user_id": f"eq.{clean_uid}"}, {"disabled": bool(disabled)})
        return len(rows) > 0
    init_db()
    with _lock, _conn() as c:
        cur = c.execute(
            "UPDATE org_members SET disabled = ? WHERE org_id = ? AND lower(user_id) = ?",
            (1 if disabled else 0, org_id, clean_uid),
        )
        return cur.rowcount > 0


def get_org_policy(org_id: str) -> dict[str, Any]:
    if _use_supabase():
        rows = _sb_get("org_policies", {"org_id": f"eq.{org_id}", "limit": "1"})
        row = rows[0] if rows else None
    else:
        init_db()
        with _lock, _conn() as c:
            row = c.execute("SELECT * FROM org_policies WHERE org_id = ?", (org_id,)).fetchone()
    if not row:
        return {"org_id": org_id, "require_approval": True, "blocked_tools": [], "retention_days": 90}
    d = dict(row)
    try:
        bt = json.loads(d.get("blocked_tools") or "[]")
    except Exception:
        bt = []
    return {
        "org_id": org_id,
        "require_approval": bool(d.get("require_approval", 1)),
        "blocked_tools": bt if isinstance(bt, list) else [],
        "retention_days": int(d.get("retention_days") or 90),
    }


def save_org_policy(org_id: str, require_approval: bool = True, blocked_tools: list[str] | None = None, retention_days: int = 90) -> dict[str, Any]:
    bt = [str(x).strip() for x in (blocked_tools or []) if str(x).strip()]
    days = max(1, min(3650, int(retention_days)))
    if _use_supabase():
        ensure_org(org_id)
        _sb_upsert(
            "org_policies",
            {
                "org_id": org_id,
                "require_approval": bool(require_approval),
                "blocked_tools": json.dumps(bt),
                "retention_days": days,
                "updated_at": _now(),
            },
            on_conflict="org_id",
        )
        return get_org_policy(org_id)
    init_db()
    with _lock, _conn() as c:
        c.execute(
            """INSERT INTO org_policies (org_id, require_approval, blocked_tools, retention_days, updated_at)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(org_id) DO UPDATE SET
                 require_approval=excluded.require_approval,
                 blocked_tools=excluded.blocked_tools,
                 retention_days=excluded.retention_days,
                 updated_at=excluded.updated_at""",
            (org_id, 1 if require_approval else 0, json.dumps(bt), days, _now()),
        )
    return get_org_policy(org_id)


def purge_expired_records(org_id: str, retention_days: int) -> dict[str, int]:
    from datetime import timedelta
    cutoff = (datetime.now() - timedelta(days=max(1, int(retention_days)))).isoformat(timespec="seconds")
    if _use_supabase():
        d1 = _sb_delete("meeting_messages", {"org_id": f"eq.{org_id}", "created_at": f"lt.{cutoff}"})
        d2 = _sb_delete("tool_executions", {"org_id": f"eq.{org_id}", "created_at": f"lt.{cutoff}"})
        return {"deleted_messages": len(d1), "deleted_audit_logs": len(d2)}
    init_db()
    with _lock, _conn() as c:
        c1 = c.execute("DELETE FROM meeting_messages WHERE org_id = ? AND created_at < ?", (org_id, cutoff)).rowcount
        c2 = c.execute("DELETE FROM tool_executions WHERE org_id = ? AND created_at < ?", (org_id, cutoff)).rowcount
    return {"deleted_messages": c1, "deleted_audit_logs": c2}


def create_user(email: str, password_hash: str) -> dict[str, Any]:
    """Create a local password account. Raises ValueError if the email is already registered."""
    clean_email = (email or "").strip().lower()
    user_id = str(uuid.uuid4())
    if _use_supabase():
        if get_user_by_email(clean_email):
            raise ValueError("email already registered")
        try:
            rows = _sb_post("users", {"id": user_id, "email": clean_email, "password_hash": password_hash})
            return rows[0] if rows else {"id": user_id, "email": clean_email, "password_hash": password_hash}
        except urllib.error.HTTPError as exc:
            if exc.code == 409:
                raise ValueError("email already registered") from exc
            raise
    init_db()
    with _lock, _conn() as c:
        try:
            c.execute(
                "INSERT INTO users (id, email, password_hash, created_at) VALUES (?, ?, ?, ?)",
                (user_id, clean_email, password_hash, _now()),
            )
        except sqlite3.IntegrityError as exc:
            raise ValueError("email already registered") from exc
        return dict(c.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone())


def get_user_by_email(email: str) -> dict[str, Any] | None:
    clean_email = (email or "").strip().lower()
    if _use_supabase():
        rows = _sb_get("users", {"email": f"eq.{clean_email}", "limit": "1"})
        return rows[0] if rows else None
    init_db()
    with _lock, _conn() as c:
        row = c.execute("SELECT * FROM users WHERE email = ?", (clean_email,)).fetchone()
        return dict(row) if row else None


def list_user_orgs(user_id: str) -> list[dict[str, Any]]:
    """Organizations the user is a member of (oldest first), with the user's role in each."""
    clean_uid = (user_id or "").strip().lower()
    if not clean_uid:
        return []
    if _use_supabase():
        try:
            members = _sb_get("org_members", {"user_id": f"eq.{clean_uid}", "order": "created_at.asc"})
            if not members:
                return []
            ids = ",".join(m["org_id"] for m in members)
            orgs = {o["id"]: o for o in _sb_get("organizations", {"id": f"in.({ids})"})}
            return [{**orgs[m["org_id"]], "role": m["role"]} for m in members if m["org_id"] in orgs]
        except Exception:
            return []
    init_db()
    with _lock, _conn() as c:
        rows = c.execute(
            """SELECT o.*, m.role AS role FROM organizations o
               JOIN org_members m ON m.org_id = o.id
               WHERE lower(m.user_id) = ? ORDER BY m.id ASC""",
            (clean_uid,),
        ).fetchall()
        return [dict(r) for r in rows]


def get_tool_execution_by_key(org_id: str, idempotency_key: str) -> dict[str, Any] | None:
    if not idempotency_key:
        return None
    if _use_supabase():
        rows = _sb_get(
            "tool_executions",
            {
                "org_id": f"eq.{org_id}",
                "idempotency_key": f"eq.{idempotency_key}",
                "status": "eq.COMPLETED",
                "order": "id.desc",
                "limit": "1",
            },
        )
        return rows[0] if rows else None
    init_db()
    with _lock, _conn() as c:
        row = c.execute(
            "SELECT * FROM tool_executions WHERE org_id = ? AND idempotency_key = ? AND status = 'COMPLETED' ORDER BY id DESC LIMIT 1",
            (org_id, idempotency_key),
        ).fetchone()
        return dict(row) if row else None


def _is_stale_reservation(row: dict[str, Any], stale_after_seconds: int) -> bool:
    from datetime import timezone

    ts_raw = str(row.get("updated_at") or row.get("created_at") or "").strip()
    if not ts_raw:
        return True
    try:
        dt = datetime.fromisoformat(ts_raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        age = (datetime.now(timezone.utc) - dt).total_seconds()
        return age >= max(1, int(stale_after_seconds))
    except Exception:
        return True


def reserve_tool_execution(
    org_id: str,
    actor: str,
    tool_name: str,
    idempotency_key: str,
    request_payload: dict[str, Any],
    stale_after_seconds: int = 120,
    reclaim_stale: bool = False,
) -> tuple[str, dict[str, Any]]:
    """Atomically reserve an idempotency_key as PENDING before executing external side-effects.

    Returns:
      - ("RESERVED", row)
      - ("COMPLETED", existing_row) when request_payload matches
      - ("MISMATCH", existing_row) when idempotency_key was used with a different payload
      - ("IN_PROGRESS", existing_row)
      - ("FAILED_LOCKED", existing_row) when a prior attempt failed and reclaim_stale is False
    """
    from datetime import timezone

    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    req_json = json.dumps(request_payload, sort_keys=True, default=str)[:4000]
    clean_actor = actor or "system"

    if _use_supabase():
        ensure_org(org_id)
        try:
            rows = _sb_post(
                "tool_executions",
                {
                    "org_id": org_id,
                    "actor": clean_actor,
                    "tool_name": tool_name,
                    "idempotency_key": idempotency_key,
                    "status": "PENDING",
                    "request_json": req_json,
                    "response_json": "{}",
                    "error": "",
                    "updated_at": now_iso,
                },
            )
            return "RESERVED", rows[0]
        except urllib.error.HTTPError as exc:
            if exc.code != 409:
                raise
        existing_rows = _sb_get(
            "tool_executions",
            {"org_id": f"eq.{org_id}", "idempotency_key": f"eq.{idempotency_key}", "limit": "1"},
        )
        if not existing_rows:
            raise RuntimeError("Idempotency conflict but existing record not found")
        existing = existing_rows[0]
        st = str(existing.get("status") or "")
        if existing.get("request_json") not in (None, "", "{}") and existing.get("request_json") != req_json:
            return "MISMATCH", existing
        if st == "COMPLETED":
            return "COMPLETED", existing
        if reclaim_stale and (st == "FAILED" or (st == "PENDING" and _is_stale_reservation(existing, stale_after_seconds))):
            claimed = _sb_patch(
                "tool_executions",
                {"id": f"eq.{existing['id']}", "status": f"eq.{st}", "updated_at": f"eq.{existing.get('updated_at', '')}"},
                {"status": "PENDING", "actor": clean_actor, "request_json": req_json, "error": "", "updated_at": now_iso},
            )
            if claimed:
                return "RESERVED", claimed[0]
            refreshed = _sb_get("tool_executions", {"id": f"eq.{existing['id']}", "limit": "1"})
            if refreshed and refreshed[0].get("status") == "COMPLETED":
                return "COMPLETED", refreshed[0]
            return "IN_PROGRESS", (refreshed[0] if refreshed else existing)
        if st == "FAILED":
            return "FAILED_LOCKED", existing
        return "IN_PROGRESS", existing

    init_db()
    with _lock, _conn() as c:
        try:
            cur = c.execute(
                """INSERT INTO tool_executions
                   (org_id, actor, tool_name, idempotency_key, status, request_json, response_json, error, updated_at, created_at)
                   VALUES (?, ?, ?, ?, 'PENDING', ?, '{}', '', ?, ?)""",
                (org_id, clean_actor, tool_name, idempotency_key, req_json, now_iso, now_iso),
            )
            row = dict(c.execute("SELECT * FROM tool_executions WHERE id = ?", (cur.lastrowid,)).fetchone())
            return "RESERVED", row
        except sqlite3.IntegrityError:
            existing_row = c.execute(
                "SELECT * FROM tool_executions WHERE org_id = ? AND idempotency_key = ? LIMIT 1",
                (org_id, idempotency_key),
            ).fetchone()
            if not existing_row:
                raise
            existing = dict(existing_row)
            st = str(existing.get("status") or "")
            if existing.get("request_json") not in (None, "", "{}") and existing.get("request_json") != req_json:
                return "MISMATCH", existing
            if st == "COMPLETED":
                return "COMPLETED", existing
            if reclaim_stale and (st == "FAILED" or (st == "PENDING" and _is_stale_reservation(existing, stale_after_seconds))):
                upd = c.execute(
                    """UPDATE tool_executions
                       SET status = 'PENDING', actor = ?, request_json = ?, error = '', updated_at = ?
                       WHERE id = ? AND status = ? AND updated_at = ?""",
                    (clean_actor, req_json, now_iso, existing["id"], st, existing.get("updated_at", "")),
                )
                if upd.rowcount == 1:
                    row = dict(c.execute("SELECT * FROM tool_executions WHERE id = ?", (existing["id"],)).fetchone())
                    return "RESERVED", row
            if st == "FAILED":
                return "FAILED_LOCKED", existing
            return "IN_PROGRESS", existing


def finalize_tool_execution(
    org_id: str,
    row_id: int,
    status: str,
    response_payload: dict[str, Any],
    error: str = "",
) -> dict[str, Any] | None:
    from datetime import timezone

    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    resp_json = json.dumps(response_payload, default=str)[:4000]
    err_str = (error or "")[:500]
    if _use_supabase():
        rows = _sb_patch(
            "tool_executions",
            {"id": f"eq.{row_id}", "org_id": f"eq.{org_id}"},
            {"status": status, "response_json": resp_json, "error": err_str, "updated_at": now_iso},
        )
        return rows[0] if rows else None
    init_db()
    with _lock, _conn() as c:
        c.execute(
            """UPDATE tool_executions
               SET status = ?, response_json = ?, error = ?, updated_at = ?
               WHERE id = ? AND org_id = ?""",
            (status, resp_json, err_str, now_iso, row_id, org_id),
        )
        row = c.execute("SELECT * FROM tool_executions WHERE id = ? AND org_id = ?", (row_id, org_id)).fetchone()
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
    if _use_supabase():
        return _sb_post(
            "tool_executions",
            {
                "org_id": org_id,
                "actor": actor or "system",
                "tool_name": tool_name,
                "idempotency_key": idempotency_key,
                "status": status,
                "request_json": json.dumps(request_payload, default=str)[:4000],
                "response_json": json.dumps(response_payload, default=str)[:4000],
                "error": (error or "")[:500],
            },
        )[0]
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
    if _use_supabase():
        return _sb_get("tool_executions", {"org_id": f"eq.{org_id}", "order": "id.desc", "limit": str(limit)})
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


def create_task(
    org_id: str,
    title: str,
    status: str = "completed",
    result: str = "",
    *,
    original_request: str = "",
    plan_json: str = "",
    plan_hash: str = "",
    approved_by: str = "",
    approved_at: str = "",
    expires_at: str = "",
    execution_status: str = "",
    approved_payload_json: str = "",
    sf_ids_json: str = "[]",
    error_info: str = "",
    rollback_info: str = "",
    correlation_id: str = "",
    actor: str = "",
    updated_at: str = "",
    tool_responses_json: str = "{}",
    source: str = "chat",
    owner: str = "Alex (AI)",
    owner_type: str = "agent",
    priority: str = "medium",
    due_date: str = "",
    next_step: str = "",
    escalated_at: str = "",
    receipts_json: str = "[]",
    timeline_json: str = "",
) -> dict[str, Any]:
    ensure_org(org_id)
    ts = updated_at or _now()
    clean_source = (source or "chat").strip().lower() or "chat"
    clean_owner = (owner or "Alex (AI)").strip() or "Alex (AI)"
    clean_owner_type = (owner_type or ("human" if "@" in clean_owner else "agent")).strip().lower()
    if clean_owner_type not in ("human", "agent"):
        clean_owner_type = "human" if "@" in clean_owner else "agent"
    clean_priority = (priority or "medium").strip().lower()
    if clean_priority not in ("low", "medium", "high", "urgent"):
        clean_priority = "medium"
    if not timeline_json:
        init_tl = [
            {
                "stage": "request",
                "detail": (original_request or title)[:240],
                "actor": actor or clean_source,
                "at": ts,
            }
        ]
        if plan_json or status == "pending_approval":
            init_tl.append({"stage": "plan", "detail": "Execution plan created; awaiting approval.", "actor": "Alex (AI)", "at": ts})
        if status in ("done", "completed") and result:
            init_tl.append({"stage": "result", "detail": result[:240], "actor": clean_owner, "at": ts})
        timeline_json = json.dumps(init_tl)
    payload = {
        "org_id": org_id,
        "title": title,
        "status": status,
        "result": result,
        "original_request": original_request,
        "plan_json": plan_json,
        "plan_hash": plan_hash,
        "approved_by": approved_by,
        "approved_at": approved_at,
        "expires_at": expires_at,
        "execution_status": execution_status or status,
        "approved_payload_json": approved_payload_json,
        "sf_ids_json": sf_ids_json,
        "error_info": error_info,
        "rollback_info": rollback_info,
        "correlation_id": correlation_id,
        "actor": actor,
        "updated_at": ts,
        "tool_responses_json": tool_responses_json,
        "source": clean_source,
        "owner": clean_owner,
        "owner_type": clean_owner_type,
        "priority": clean_priority,
        "due_date": (due_date or "").strip(),
        "next_step": (next_step or "").strip(),
        "escalated_at": (escalated_at or "").strip(),
        "receipts_json": receipts_json or "[]",
        "timeline_json": timeline_json,
    }
    if _use_supabase():
        return _sb_post("tasks", payload)[0]
    init_db()
    with _lock, _conn() as c:
        cur = c.execute(
            """INSERT INTO tasks
               (org_id, title, status, result, original_request, plan_json, plan_hash, approved_by, approved_at,
                expires_at, execution_status, approved_payload_json, sf_ids_json, error_info, rollback_info,
                correlation_id, actor, updated_at, tool_responses_json,
                source, owner, owner_type, priority, due_date, next_step, escalated_at, receipts_json, timeline_json,
                created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                org_id,
                title,
                status,
                result,
                original_request,
                plan_json,
                plan_hash,
                approved_by,
                approved_at,
                expires_at,
                execution_status or status,
                approved_payload_json,
                sf_ids_json,
                error_info,
                rollback_info,
                correlation_id,
                actor,
                ts,
                tool_responses_json,
                clean_source,
                clean_owner,
                clean_owner_type,
                clean_priority,
                (due_date or "").strip(),
                (next_step or "").strip(),
                (escalated_at or "").strip(),
                receipts_json or "[]",
                timeline_json,
                _now(),
            ),
        )
        return dict(c.execute("SELECT * FROM tasks WHERE id = ?", (cur.lastrowid,)).fetchone())


def get_task(org_id: str, task_id: int) -> dict[str, Any] | None:
    if _use_supabase():
        rows = _sb_get("tasks", {"id": f"eq.{task_id}", "org_id": f"eq.{org_id}", "limit": "1"})
        return rows[0] if rows else None
    init_db()
    with _lock, _conn() as c:
        row = c.execute("SELECT * FROM tasks WHERE id = ? AND org_id = ?", (task_id, org_id)).fetchone()
        return dict(row) if row else None


def update_task(
    org_id: str,
    task_id: int,
    *,
    title: str | None = None,
    status: str | None = None,
    result: str | None = None,
    original_request: str | None = None,
    plan_json: str | None = None,
    plan_hash: str | None = None,
    approved_by: str | None = None,
    approved_at: str | None = None,
    expires_at: str | None = None,
    execution_status: str | None = None,
    approved_payload_json: str | None = None,
    sf_ids_json: str | None = None,
    error_info: str | None = None,
    rollback_info: str | None = None,
    correlation_id: str | None = None,
    actor: str | None = None,
    updated_at: str | None = None,
    tool_responses_json: str | None = None,
    source: str | None = None,
    owner: str | None = None,
    owner_type: str | None = None,
    priority: str | None = None,
    due_date: str | None = None,
    next_step: str | None = None,
    escalated_at: str | None = None,
    receipts_json: str | None = None,
    timeline_json: str | None = None,
) -> dict[str, Any] | None:
    fields: dict[str, Any] = {}
    for k, v in (
        ("title", title),
        ("status", status),
        ("result", result),
        ("original_request", original_request),
        ("plan_json", plan_json),
        ("plan_hash", plan_hash),
        ("approved_by", approved_by),
        ("approved_at", approved_at),
        ("expires_at", expires_at),
        ("execution_status", execution_status),
        ("approved_payload_json", approved_payload_json),
        ("sf_ids_json", sf_ids_json),
        ("error_info", error_info),
        ("rollback_info", rollback_info),
        ("correlation_id", correlation_id),
        ("actor", actor),
        ("updated_at", updated_at),
        ("tool_responses_json", tool_responses_json),
        ("source", source),
        ("owner", owner),
        ("owner_type", owner_type),
        ("priority", priority),
        ("due_date", due_date),
        ("next_step", next_step),
        ("escalated_at", escalated_at),
        ("receipts_json", receipts_json),
        ("timeline_json", timeline_json),
    ):
        if v is not None:
            fields[k] = v
    if not fields:
        return None
    fields.setdefault("updated_at", _now())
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


def append_task_timeline(
    org_id: str,
    task_id: int,
    stage: str,
    detail: str,
    *,
    actor: str = "",
    receipt: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Append a structured stage event (request/plan/approval/action/result/reassigned/escalated) and optional receipt."""
    task = get_task(org_id, task_id)
    if not task:
        return None
    ts = _now()
    try:
        tl = json.loads(task.get("timeline_json") or "[]")
        if not isinstance(tl, list):
            tl = []
    except Exception:
        tl = []
    tl.append({"stage": stage, "detail": (detail or "")[:300], "actor": actor or "system", "at": ts})

    receipts_str: str | None = None
    if receipt and isinstance(receipt, dict):
        try:
            recs = json.loads(task.get("receipts_json") or "[]")
            if not isinstance(recs, list):
                recs = []
        except Exception:
            recs = []
        recs.append({**receipt, "recorded_at": receipt.get("recorded_at") or ts})
        receipts_str = json.dumps(recs[-20:])

    return update_task(
        org_id,
        task_id,
        timeline_json=json.dumps(tl[-40:]),
        receipts_json=receipts_str,
    )


def escalate_stalled_tasks(org_id: str | None = None, stale_hours: int = 24) -> list[dict[str, Any]]:
    """Find overdue or stalled open/pending tasks, mark escalated_at, log timeline, and nudge human owners."""
    from datetime import datetime, timedelta, timezone

    now_dt = datetime.now(timezone.utc)
    now_iso = _now()
    org_ids = [org_id] if org_id else [o["id"] for o in list_orgs()]
    escalated: list[dict[str, Any]] = []

    for oid in org_ids:
        for t in list_tasks(oid, limit=100):
            st = (t.get("status") or "").strip().lower()
            if st in ("done", "completed", "cancelled", "rejected"):
                continue
            if (t.get("escalated_at") or "").strip():
                continue

            reason = ""
            due_raw = (t.get("due_date") or "").strip()
            if due_raw:
                try:
                    due_dt = datetime.fromisoformat(due_raw.replace("Z", "+00:00"))
                    if due_dt.tzinfo is None:
                        due_dt = due_dt.replace(tzinfo=timezone.utc)
                    if due_dt < now_dt:
                        reason = f"Past due date ({due_raw})"
                except Exception:
                    pass

            if not reason:
                ref_raw = (t.get("updated_at") or t.get("created_at") or "").strip()
                if ref_raw:
                    try:
                        ref_dt = datetime.fromisoformat(ref_raw.replace("Z", "+00:00"))
                        if ref_dt.tzinfo is None:
                            ref_dt = ref_dt.replace(tzinfo=timezone.utc)
                        if (now_dt - ref_dt) >= timedelta(hours=stale_hours):
                            reason = f"No activity for {stale_hours}h+"
                    except Exception:
                        pass

            if not reason:
                continue

            owner = (t.get("owner") or "Alex (AI)").strip()
            tid = int(t["id"])
            update_task(oid, tid, escalated_at=now_iso)
            append_task_timeline(
                oid,
                tid,
                "escalated",
                f"Stalled task escalated ({reason}) — nudged {owner}.",
                actor="avtara-cron",
            )
            nudged_email = False
            if "@" in owner:
                try:
                    from .email_agents import _try_send_smtp, ensure_default_agents

                    agents = ensure_default_agents(oid)
                    sender_ag = next((a for a in agents if a.get("extra_email")), None) or (
                        agents[0] if agents else {"org_id": oid, "extra_email": ""}
                    )
                    from_addr = (sender_ag.get("extra_email") or "alex.developer@avtara.ai").strip()
                    nudged_email = bool(
                        _try_send_smtp(
                            from_addr,
                            owner,
                            f"[AVTARA Reminder] Task #{tid} needs attention: {t.get('title', '')[:80]}",
                            f"Hi,\n\nTask #{tid} ('{t.get('title', '')}') is flagged for follow-up: {reason}.\n"
                            f"Current status: {t.get('status')}\nNext step: {t.get('next_step') or 'Review in AVTARA Tasks'}\n\n— AVTARA",
                            agent=sender_ag,
                        )
                    )
                except Exception:
                    pass
            escalated.append({"org_id": oid, "task_id": tid, "title": t.get("title"), "owner": owner, "reason": reason, "nudged_email": nudged_email})
    return escalated


def add_meeting_message(org_id: str, meeting_id: str, speaker: str, content: str) -> None:
    ensure_org(org_id)
    if _use_supabase():
        valid_mid = None
        if meeting_id:
            try:
                valid_mid = str(uuid.UUID(str(meeting_id)))
            except ValueError:
                valid_mid = None
        _sb_post("meeting_messages", {"org_id": org_id, "meeting_id": valid_mid, "speaker": speaker, "content": content})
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
    if _use_supabase():
        rows = _sb_delete("known_faces", {"org_id": f"eq.{org_id}", "id": f"eq.{face_id}"})
        return len(rows) > 0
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
    if _use_supabase():
        ensure_org(org_id)
        rows = _sb_get("known_faces", {"org_id": f"eq.{org_id}", "person_name": f"ilike.{clean_name}", "limit": "1"})
        if rows:
            _sb_patch(
                "known_faces",
                {"id": f"eq.{rows[0]['id']}"},
                {"voice_embedding": emb_json, "voice_hint": "Voiceprint enrolled"},
            )
        else:
            _sb_post(
                "known_faces",
                {
                    "org_id": org_id,
                    "person_name": clean_name,
                    "role": role,
                    "photo_b64": "",
                    "voice_hint": "Voiceprint enrolled",
                    "visual_notes": "",
                    "voice_embedding": emb_json,
                },
            )
        return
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
    if _use_supabase():
        rows = _sb_patch(
            "known_faces",
            {"org_id": f"eq.{org_id}", "person_name": f"ilike.{clean_old}"},
            {"person_name": clean_new},
        )
        return len(rows) > 0
    init_db()
    with _lock, _conn() as c:
        cur = c.execute(
            "UPDATE known_faces SET person_name = ? WHERE org_id = ? AND lower(person_name) = lower(?)",
            (clean_new, org_id, clean_old),
        )
        return cur.rowcount > 0


def list_voice_embeddings(org_id: str) -> list[dict[str, Any]]:
    """Return enrolled speaker voiceprint embeddings for this organization."""
    if _use_supabase():
        rows = _sb_get(
            "known_faces",
            {"org_id": f"eq.{org_id}", "voice_embedding": "neq.", "order": "id.asc", "select": "person_name,voice_embedding"},
        )
    else:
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
    if _use_supabase():
        rows = _sb_get("calendar_configs", {"org_id": f"eq.{org_id}", "limit": "1"})
        row = rows[0] if rows else None
    else:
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
    lead = max(0, min(15, int(lead_minutes)))
    if _use_supabase():
        _sb_upsert(
            "calendar_configs",
            {
                "org_id": org_id,
                "ical_url": ical_url.strip(),
                "auto_join": bool(auto_join),
                "lead_minutes": lead,
                "updated_at": _now(),
            },
            on_conflict="org_id",
        )
        return get_calendar_config(org_id)
    init_db()
    with _lock, _conn() as c:
        c.execute(
            """INSERT INTO calendar_configs (org_id, ical_url, auto_join, lead_minutes, updated_at)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(org_id) DO UPDATE SET
                 ical_url=excluded.ical_url, auto_join=excluded.auto_join,
                 lead_minutes=excluded.lead_minutes, updated_at=excluded.updated_at""",
            (org_id, ical_url.strip(), 1 if auto_join else 0, lead, _now()),
        )
    return get_calendar_config(org_id)


def save_gcal_refresh_token(org_id: str, refresh_token: str) -> None:
    ensure_org(org_id)
    enc = encrypt_secret(refresh_token.strip())
    if _use_supabase():
        _sb_upsert("gcal_oauth_tokens", {"org_id": org_id, "refresh_enc": enc, "updated_at": _now()}, on_conflict="org_id")
        return
    init_db()
    with _lock, _conn() as c:
        c.execute(
            """INSERT INTO gcal_oauth_tokens (org_id, refresh_enc, updated_at)
               VALUES (?, ?, ?)
               ON CONFLICT(org_id) DO UPDATE SET refresh_enc=excluded.refresh_enc, updated_at=excluded.updated_at""",
            (org_id, enc, _now()),
        )


def get_gcal_refresh_token(org_id: str) -> str:
    if _use_supabase():
        rows = _sb_get("gcal_oauth_tokens", {"org_id": f"eq.{org_id}", "limit": "1", "select": "refresh_enc"})
        row = rows[0] if rows else None
    else:
        init_db()
        with _lock, _conn() as c:
            row = c.execute("SELECT refresh_enc FROM gcal_oauth_tokens WHERE org_id = ?", (org_id,)).fetchone()
    if not row or not row["refresh_enc"]:
        return ""
    return decrypt_secret(row["refresh_enc"])


def list_all_auto_join_calendars() -> list[dict[str, Any]]:
    if _use_supabase():
        return _sb_get("calendar_configs", {"auto_join": "eq.true", "ical_url": "neq."})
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
    if _use_supabase():
        existing = _sb_get("scheduled_meetings", {"org_id": f"eq.{org_id}", "uid": f"eq.{uid}", "limit": "1"})
        if existing:
            patch_data: dict[str, Any] = {
                "title": title,
                "meet_url": meet_url,
                "platform": platform,
                "start_at": start_at,
                "end_at": end_at,
            }
            if gcal_event_id:
                patch_data["gcal_event_id"] = gcal_event_id
            _sb_patch("scheduled_meetings", {"id": f"eq.{existing[0]['id']}"}, patch_data)
        else:
            _sb_post(
                "scheduled_meetings",
                {
                    "org_id": org_id,
                    "uid": uid,
                    "title": title,
                    "meet_url": meet_url,
                    "platform": platform,
                    "start_at": start_at,
                    "end_at": end_at,
                    "joined": False,
                    "gcal_event_id": gcal_event_id,
                },
            )
        return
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
    if _use_supabase():
        if upcoming_only:
            from datetime import datetime, timedelta

            cutoff = (datetime.now().astimezone() - timedelta(minutes=30)).isoformat(timespec="seconds")
            rows = _sb_get(
                "scheduled_meetings",
                {"org_id": f"eq.{org_id}", "start_at": f"gte.{cutoff}", "order": "start_at.asc", "limit": str(limit * 2)},
            )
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
        return _sb_get("scheduled_meetings", {"org_id": f"eq.{org_id}", "order": "start_at.desc", "limit": str(limit)})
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
    if _use_supabase():
        rows = _sb_delete("scheduled_meetings", {"id": f"eq.{meeting_id}", "org_id": f"eq.{org_id}"})
        return len(rows) > 0
    init_db()
    with _lock, _conn() as c:
        cur = c.execute("DELETE FROM scheduled_meetings WHERE id = ? AND org_id = ?", (meeting_id, org_id))
        return cur.rowcount > 0


def mark_meeting_joined(meeting_id: int) -> None:
    if _use_supabase():
        _sb_patch("scheduled_meetings", {"id": f"eq.{meeting_id}"}, {"joined": True})
        return
    init_db()
    with _lock, _conn() as c:
        c.execute("UPDATE scheduled_meetings SET joined = 1 WHERE id = ?", (meeting_id,))


def add_connector(org_id: str, name: str, kind: str, url: str) -> dict[str, Any]:
    ensure_org(org_id)
    if _use_supabase():
        rows = _sb_post(
            "org_connectors",
            {"org_id": org_id, "name": name.strip(), "kind": kind.strip(), "url": url.strip(), "enabled": True},
        )
        return rows[0] if rows else {}
    init_db()
    with _lock, _conn() as c:
        cur = c.execute(
            "INSERT INTO org_connectors (org_id, name, kind, url, enabled, created_at) VALUES (?, ?, ?, ?, 1, ?)",
            (org_id, name.strip(), kind.strip(), url.strip(), _now()),
        )
        return dict(c.execute("SELECT * FROM org_connectors WHERE id = ?", (cur.lastrowid,)).fetchone())


def list_connectors(org_id: str) -> list[dict[str, Any]]:
    if _use_supabase():
        return _sb_get("org_connectors", {"org_id": f"eq.{org_id}", "order": "id.desc"})
    init_db()
    with _lock, _conn() as c:
        return [
            dict(r)
            for r in c.execute("SELECT * FROM org_connectors WHERE org_id = ? ORDER BY id DESC", (org_id,)).fetchall()
        ]


def delete_connector(org_id: str, cid: int) -> bool:
    if _use_supabase():
        rows = _sb_delete("org_connectors", {"org_id": f"eq.{org_id}", "id": f"eq.{cid}"})
        return len(rows) > 0
    init_db()
    with _lock, _conn() as c:
        cur = c.execute("DELETE FROM org_connectors WHERE org_id = ? AND id = ?", (org_id, cid))
        return cur.rowcount > 0
