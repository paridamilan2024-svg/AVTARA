"""Canonical Dataset Service & AbstractDataSource Implementations (Excel, CSV, Salesforce)."""
from __future__ import annotations

import json
import uuid
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from typing import Any

from . import store
from .excel_import_service import MAX_IMPORT_ROWS, infer_column_type, inspect_spreadsheet
from .salesforce_service import sf_rest_api


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class AbstractDataSource(ABC):
    @abstractmethod
    def list_datasets(self, org_id: str) -> list[dict[str, Any]]: ...

    @abstractmethod
    def get_schema(self, org_id: str, dataset_id: str) -> list[dict[str, Any]]: ...

    @abstractmethod
    def preview(self, org_id: str, dataset_id: str, limit: int = 20) -> list[dict[str, Any]]: ...

    @abstractmethod
    def execute_query(self, org_id: str, dataset_id: str) -> list[dict[str, Any]]: ...

    @abstractmethod
    def refresh(self, org_id: str, dataset_id: str) -> dict[str, Any]: ...


class CanonicalDatasetSource(AbstractDataSource):
    """Unified DB-backed source for uploaded Excel/CSV and cached Salesforce/Sheets datasets."""

    def list_datasets(self, org_id: str) -> list[dict[str, Any]]:
        return list_datasets(org_id)

    def get_schema(self, org_id: str, dataset_id: str) -> list[dict[str, Any]]:
        return get_dataset_schema(org_id, dataset_id)

    def preview(self, org_id: str, dataset_id: str, limit: int = 20) -> list[dict[str, Any]]:
        return get_dataset_preview_rows(org_id, dataset_id, limit=limit)

    def execute_query(self, org_id: str, dataset_id: str) -> list[dict[str, Any]]:
        return get_dataset_rows(org_id, dataset_id)

    def refresh(self, org_id: str, dataset_id: str) -> dict[str, Any]:
        ds = get_dataset(org_id, dataset_id)
        if not ds:
            raise KeyError("Dataset not found")
        if ds.get("source_type") == "salesforce":
            return refresh_salesforce_dataset(org_id, dataset_id)
        return ds


def _save_dataset_records(
    org_id: str,
    owner_id: str,
    name: str,
    source_type: str,
    source_reference: str,
    columns: list[dict[str, Any]],
    rows: list[dict[str, Any]],
    dataset_id: str | None = None,
    version_id: int = 1,
) -> dict[str, Any]:
    store.ensure_org(org_id)
    ds_id = dataset_id or str(uuid.uuid4())
    now = _now()

    if store.use_supabase():
        existing_ds = get_dataset(org_id, ds_id) if dataset_id else None
        old_columns = (
            store._sb_get("dataset_columns", {"dataset_id": f"eq.{ds_id}", "order": "id.asc"})
            if existing_ds
            else []
        )
        columns_deleted = False
        if existing_ds:
            store._sb_patch("datasets", {"id": f"eq.{ds_id}"}, {"refresh_status": "refreshing", "updated_at": now})
        else:
            store._sb_upsert(
                "datasets",
                {
                    "id": ds_id,
                    "organization_id": org_id,
                    "name": name,
                    "source_type": source_type,
                    "source_reference": source_reference,
                    "owner_id": owner_id,
                    "row_count": len(rows),
                    "status": "importing",
                    "refresh_status": "idle",
                    "latest_version_id": version_id,
                    "created_at": now,
                    "updated_at": now,
                    "deleted_at": "",
                },
                on_conflict="id",
            )
        try:
            for start in range(0, len(rows), 500):
                batch = [
                    {
                        "dataset_id": ds_id,
                        "version_id": version_id,
                        "row_index": start + offset,
                        "data_json": json.dumps(rec, default=str),
                    }
                    for offset, rec in enumerate(rows[start : start + 500])
                ]
                if batch:
                    store._sb_post("dataset_rows", batch)
            store._sb_delete("dataset_columns", {"dataset_id": f"eq.{ds_id}"})
            columns_deleted = True
            if columns:
                store._sb_post(
                    "dataset_columns",
                    [
                        {
                            "dataset_id": ds_id,
                            "name": col["name"],
                            "technical_name": col["technical_name"],
                            "data_type": col["data_type"],
                            "nullable": bool(col.get("nullable", True)),
                            "role": col.get("role", "dimension"),
                            "format": col.get("format", ""),
                            "is_hidden": bool(col.get("is_hidden", False)),
                        }
                        for col in columns
                    ],
                )
            store._sb_patch(
                "datasets",
                {"id": f"eq.{ds_id}"},
                {
                    "status": "ready",
                    "refresh_status": "idle",
                    "latest_version_id": version_id,
                    "row_count": len(rows),
                    "updated_at": _now(),
                },
            )
        except Exception:
            try:
                store._sb_delete("dataset_rows", {"dataset_id": f"eq.{ds_id}", "version_id": f"eq.{version_id}"})
            except Exception:
                pass
            if existing_ds:
                if columns_deleted and old_columns:
                    try:
                        store._sb_delete("dataset_columns", {"dataset_id": f"eq.{ds_id}"})
                        store._sb_post(
                            "dataset_columns",
                            [{k: v for k, v in oc.items() if k != "id"} for oc in old_columns],
                        )
                    except Exception:
                        pass
                try:
                    store._sb_patch("datasets", {"id": f"eq.{ds_id}"}, {"refresh_status": "failed", "updated_at": _now()})
                except Exception:
                    pass
            else:
                try:
                    store._sb_delete("dataset_columns", {"dataset_id": f"eq.{ds_id}"})
                except Exception:
                    pass
                try:
                    store._sb_patch("datasets", {"id": f"eq.{ds_id}"}, {"status": "failed", "updated_at": _now()})
                except Exception:
                    pass
            raise
    else:
        store.init_db()
        with store._lock, store._conn() as c:
            c.execute(
                """INSERT INTO datasets
                   (id, organization_id, name, source_type, source_reference, owner_id, row_count, status, refresh_status, latest_version_id, created_at, updated_at, deleted_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, 'ready', 'idle', ?, ?, ?, '')
                   ON CONFLICT(id) DO UPDATE SET
                     name=excluded.name, row_count=excluded.row_count, status='ready', latest_version_id=excluded.latest_version_id, updated_at=excluded.updated_at""",
                (ds_id, org_id, name, source_type, source_reference, owner_id, len(rows), version_id, now, now),
            )
            c.execute("DELETE FROM dataset_columns WHERE dataset_id = ?", (ds_id,))
            c.executemany(
                """INSERT INTO dataset_columns (dataset_id, name, technical_name, data_type, nullable, role, format, is_hidden)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                [
                    (
                        ds_id,
                        col["name"],
                        col["technical_name"],
                        col["data_type"],
                        1 if col.get("nullable", True) else 0,
                        col.get("role", "dimension"),
                        col.get("format", ""),
                        1 if col.get("is_hidden", False) else 0,
                    )
                    for col in columns
                ],
            )
            c.executemany(
                "INSERT INTO dataset_rows (dataset_id, version_id, row_index, data_json) VALUES (?, ?, ?, ?)",
                [(ds_id, version_id, idx, json.dumps(rec, default=str)) for idx, rec in enumerate(rows)],
            )

    return get_dataset(org_id, ds_id) or {"id": ds_id, "name": name}


def import_spreadsheet_dataset(
    org_id: str,
    owner_id: str,
    name: str,
    filename: str,
    content_bytes: bytes,
    sheet_name: str = "",
    column_mapping: dict[str, str] | None = None,
    hidden_columns: list[str] | None = None,
) -> dict[str, Any]:
    parsed = inspect_spreadsheet(
        filename,
        content_bytes,
        sheet_name=sheet_name,
        column_mapping=column_mapping,
        hidden_columns=hidden_columns,
    )
    source_type = "csv" if (filename or "").lower().endswith(".csv") else "excel"
    clean_name = (name or "").strip() or f"{filename} ({parsed['selected_sheet']})"
    ds = _save_dataset_records(
        org_id,
        owner_id,
        clean_name,
        source_type,
        f"{filename}#{parsed['selected_sheet']}",
        parsed["columns"],
        parsed["rows"],
    )
    return {
        "ok": True,
        "dataset": ds,
        "columns": parsed["columns"],
        "errors": parsed["errors"],
        "duplicate_rows": parsed["duplicate_rows"],
    }


_SF_DATASET_QUERIES = {
    "Opportunity": "SELECT Id, Name, StageName, Amount, CloseDate, LeadSource, IsClosed, IsWon FROM Opportunity ORDER BY CreatedDate DESC LIMIT 500",
    "Lead": "SELECT Id, Name, Company, Status, LeadSource, Industry, AnnualRevenue, CreatedDate FROM Lead ORDER BY CreatedDate DESC LIMIT 500",
    "Account": "SELECT Id, Name, Industry, Type, BillingState, AnnualRevenue, CreatedDate FROM Account ORDER BY CreatedDate DESC LIMIT 500",
}


def import_salesforce_dataset(
    org_id: str,
    owner_id: str,
    object_name: str = "Opportunity",
    name: str = "",
    dataset_id: str | None = None,
    version_id: int = 1,
) -> dict[str, Any]:
    obj = object_name if object_name in _SF_DATASET_QUERIES else "Opportunity"
    import urllib.parse

    soql = _SF_DATASET_QUERIES[obj]
    res = sf_rest_api(org_id, "GET", f"/services/data/v61.0/query/?q={urllib.parse.quote(soql)}")
    if not res.get("ok"):
        raise RuntimeError(res.get("error") or f"Failed to query Salesforce {obj}")
    records = (res.get("data") or {}).get("records") or []
    clean_rows: list[dict[str, Any]] = []
    field_names: list[str] = []
    for r in records:
        row_obj = {k: v for k, v in r.items() if k != "attributes" and not isinstance(v, dict)}
        for k in row_obj:
            if k not in field_names:
                field_names.append(k)
        clean_rows.append({k.lower(): v for k, v in row_obj.items()})

    columns: list[dict[str, Any]] = []
    for fname in field_names:
        tech = fname.lower()
        vals = [r.get(tech) for r in clean_rows]
        dtype = infer_column_type(vals)
        role = "measure" if dtype == "number" else ("date" if dtype == "date" or "date" in tech else "dimension")
        columns.append(
            {
                "name": fname,
                "technical_name": tech,
                "data_type": dtype,
                "nullable": True,
                "role": role,
                "format": "currency" if tech == "amount" or tech == "annualrevenue" else "",
                "is_hidden": False,
            }
        )

    ds_name = (name or "").strip() or f"Salesforce {obj}s"
    ds = _save_dataset_records(
        org_id,
        owner_id,
        ds_name,
        "salesforce",
        f"salesforce:{obj}",
        columns,
        clean_rows,
        dataset_id=dataset_id,
        version_id=version_id,
    )
    return {"ok": True, "dataset": ds, "columns": columns}


def refresh_salesforce_dataset(org_id: str, dataset_id: str) -> dict[str, Any]:
    ds = get_dataset(org_id, dataset_id)
    if not ds:
        raise KeyError("Dataset not found")
    ref = str(ds.get("source_reference") or "salesforce:Opportunity")
    obj = ref.split(":", 1)[1] if ":" in ref else "Opportunity"
    next_ver = int(ds.get("latest_version_id") or 1) + 1
    out = import_salesforce_dataset(
        org_id,
        str(ds.get("owner_id") or "system"),
        object_name=obj,
        name=ds["name"],
        dataset_id=dataset_id,
        version_id=next_ver,
    )
    return out["dataset"]


def list_datasets(org_id: str) -> list[dict[str, Any]]:
    if store.use_supabase():
        return store._sb_get(
            "datasets",
            {"organization_id": f"eq.{org_id}", "status": "eq.ready", "deleted_at": "eq.", "order": "created_at.desc"},
        )
    store.init_db()
    with store._lock, store._conn() as c:
        return [
            dict(r)
            for r in c.execute(
                "SELECT * FROM datasets WHERE organization_id = ? AND status = 'ready' AND deleted_at = '' ORDER BY created_at DESC",
                (org_id,),
            ).fetchall()
        ]


def get_dataset(org_id: str, dataset_id: str) -> dict[str, Any] | None:
    if store.use_supabase():
        rows = store._sb_get(
            "datasets",
            {"id": f"eq.{dataset_id}", "organization_id": f"eq.{org_id}", "status": "eq.ready", "deleted_at": "eq.", "limit": "1"},
        )
        return rows[0] if rows else None
    store.init_db()
    with store._lock, store._conn() as c:
        row = c.execute(
            "SELECT * FROM datasets WHERE id = ? AND organization_id = ? AND status = 'ready' AND deleted_at = ''",
            (dataset_id, org_id),
        ).fetchone()
        return dict(row) if row else None


def get_dataset_schema(org_id: str, dataset_id: str) -> list[dict[str, Any]]:
    ds = get_dataset(org_id, dataset_id)
    if not ds:
        return []
    if store.use_supabase():
        return store._sb_get("dataset_columns", {"dataset_id": f"eq.{dataset_id}", "order": "id.asc"})
    store.init_db()
    with store._lock, store._conn() as c:
        return [
            dict(r)
            for r in c.execute("SELECT * FROM dataset_columns WHERE dataset_id = ? ORDER BY id ASC", (dataset_id,)).fetchall()
        ]


def get_dataset_rows(
    org_id: str,
    dataset_id: str,
    version_id: int | None = None,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    ds = get_dataset(org_id, dataset_id)
    if not ds:
        return []
    ver = int(version_id or ds.get("latest_version_id") or 1)
    max_rows = max(1, int(limit)) if limit is not None else MAX_IMPORT_ROWS
    if store.use_supabase():
        raw_rows: list[dict[str, Any]] = []
        offset = 0
        while len(raw_rows) < max_rows:
            chunk_size = min(1000, max_rows - len(raw_rows))
            chunk = store._sb_get(
                "dataset_rows",
                {
                    "dataset_id": f"eq.{dataset_id}",
                    "version_id": f"eq.{ver}",
                    "order": "row_index.asc",
                    "limit": str(chunk_size),
                    "offset": str(offset),
                },
            )
            if not chunk:
                break
            raw_rows.extend(chunk)
            if len(chunk) < chunk_size:
                break
            offset += len(chunk)
    else:
        store.init_db()
        with store._lock, store._conn() as c:
            raw_rows = [
                dict(r)
                for r in c.execute(
                    "SELECT data_json FROM dataset_rows WHERE dataset_id = ? AND version_id = ? ORDER BY row_index ASC LIMIT ?",
                    (dataset_id, ver, max_rows),
                ).fetchall()
            ]
    out: list[dict[str, Any]] = []
    for r in raw_rows:
        try:
            d = json.loads(r.get("data_json") or "{}")
            if isinstance(d, dict):
                out.append(d)
        except Exception:
            continue
    return out


def get_dataset_preview_rows(org_id: str, dataset_id: str, limit: int = 20) -> list[dict[str, Any]]:
    """Return preview rows with hidden/sensitive columns stripped."""
    cols = get_dataset_schema(org_id, dataset_id)
    vis_names = [c["technical_name"] for c in cols if not bool(c.get("is_hidden"))]
    rows = get_dataset_rows(org_id, dataset_id, limit=limit)
    return [{k: r.get(k) for k in vis_names} for r in rows]


def delete_dataset(org_id: str, dataset_id: str) -> bool:
    now = _now()
    if store.use_supabase():
        rows = store._sb_patch("datasets", {"id": f"eq.{dataset_id}", "organization_id": f"eq.{org_id}"}, {"deleted_at": now})
        return len(rows) > 0
    store.init_db()
    with store._lock, store._conn() as c:
        cur = c.execute(
            "UPDATE datasets SET deleted_at = ? WHERE id = ? AND organization_id = ? AND deleted_at = ''",
            (now, dataset_id, org_id),
        )
        return cur.rowcount > 0
