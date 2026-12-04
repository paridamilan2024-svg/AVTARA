"""Dashboard Storage, Execution, Refresh, Drill-Down, and AI Spec Generation."""
from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone
from typing import Any

from . import store
from .aggregation_service import _parse_measure, _resolve_col, execute_aggregation, export_drilldown_csv, paginate_drilldown
from .dataset_service import get_dataset, get_dataset_rows, get_dataset_schema, refresh_salesforce_dataset
from .llm_router import generate_text

ALLOWED_CHART_TYPES = {"line", "bar", "pie", "stacked_bar", "table", "area"}
ALLOWED_GRANULARITIES = {"", "day", "month", "year"}
ALLOWED_KPI_FORMATS = {"number", "currency", "percent"}


def validate_spec(spec: dict[str, Any], columns: list[dict[str, Any]]) -> dict[str, Any]:
    """Strictly validate dashboard specification against dataset schema (no invalid fields/metrics/types)."""
    if not isinstance(spec, dict):
        raise ValueError("Dashboard specification must be a JSON object.")
    raw_kpis = spec.get("kpis") or []
    raw_charts = spec.get("charts") or []
    if not isinstance(raw_kpis, list) or not isinstance(raw_charts, list):
        raise ValueError("'kpis' and 'charts' must be lists.")
    if not raw_kpis and not raw_charts:
        raise ValueError("Dashboard specification must include at least one KPI or chart.")

    clean_kpis: list[dict[str, Any]] = []
    for kpi in raw_kpis[:6]:
        if not isinstance(kpi, dict):
            raise ValueError("Each KPI must be an object.")
        metric = str(kpi.get("metric") or "").strip()
        op, fld = _parse_measure(metric, columns)
        norm_metric = f"{op}({fld or '*'})"
        fmt = str(kpi.get("format") or "number").strip().lower()
        if fmt not in ALLOWED_KPI_FORMATS:
            fmt = "number"
        clean_kpis.append(
            {
                "title": str(kpi.get("title") or "Metric").strip()[:80] or "Metric",
                "metric": norm_metric,
                "format": fmt,
            }
        )

    clean_charts: list[dict[str, Any]] = []
    for idx, ch in enumerate(raw_charts[:12]):
        if not isinstance(ch, dict):
            raise ValueError("Each chart must be an object.")
        ctype = str(ch.get("type") or "").strip().lower()
        if ctype not in ALLOWED_CHART_TYPES:
            raise ValueError(f"Unsupported chart type '{ctype}'. Allowed: {sorted(ALLOWED_CHART_TYPES)}")
        cid = str(ch.get("id") or f"chart_{idx + 1}").strip()[:60] or f"chart_{idx + 1}"
        title = str(ch.get("title") or "Chart").strip()[:100] or "Chart"

        if ctype == "table":
            clean_charts.append({"id": cid, "title": title, "type": "table"})
            continue

        dim_raw = str(ch.get("dimension") or "").strip()
        dim_col = _resolve_col(columns, dim_raw)
        if not dim_col:
            raise ValueError(f"Chart '{title}' references unknown or restricted dimension '{dim_raw}'.")
        meas_raw = str(ch.get("measure") or "COUNT(*)").strip()
        op, meas_fld = _parse_measure(meas_raw, columns)
        gran = str(ch.get("granularity") or "").strip().lower()
        if gran not in ALLOWED_GRANULARITIES:
            raise ValueError(f"Invalid granularity '{gran}' in chart '{title}'.")

        chart_obj: dict[str, Any] = {
            "id": cid,
            "title": title,
            "type": ctype,
            "dimension": dim_col,
            "granularity": gran,
            "measure": f"{op}({meas_fld or '*'})",
        }
        if ctype == "stacked_bar" and ch.get("series_field"):
            sc = _resolve_col(columns, str(ch["series_field"]))
            if not sc:
                raise ValueError(f"Chart '{title}' references unknown series_field '{ch['series_field']}'.")
            chart_obj["series_field"] = sc
        clean_charts.append(chart_obj)

    return {
        "title": str(spec.get("title") or "Dashboard").strip()[:120] or "Dashboard",
        "description": str(spec.get("description") or "").strip()[:300],
        "kpis": clean_kpis,
        "charts": clean_charts,
    }


def select_dataset_for_chat(org_id: str, prompt: str, datasets: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Match a chat prompt to the requested dataset by source (Salesforce/Excel/CSV) or name tokens."""
    if not datasets:
        return None
    low = (prompt or "").lower()
    sf_mentions = any(w in low for w in ("salesforce", "opportunity", "opportunities", "lead", "leads", "account", "accounts", "crm"))
    if sf_mentions:
        sf_sets = [d for d in datasets if d.get("source_type") == "salesforce"]
        if not sf_sets:
            return None  # Allow caller to import/cache directly from Salesforce
        for obj in ("opportunity", "lead", "account"):
            if obj in low:
                matched = [d for d in sf_sets if obj in str(d.get("source_reference") or "").lower() or obj in str(d.get("name") or "").lower()]
                if matched:
                    return matched[0]
        return sf_sets[0]

    tokens = {t for t in re.findall(r"[a-z0-9]{3,}", low) if t not in {"create", "build", "make", "show", "generate", "dashboard", "report", "chart", "graph", "from", "with", "this", "data"}}
    best_ds = datasets[0]
    best_score = -1
    for d in datasets:
        hay = f"{d.get('name', '')} {d.get('source_type', '')} {d.get('source_reference', '')}".lower()
        score = sum(1 for tok in tokens if tok in hay)
        if score > best_score:
            best_score = score
            best_ds = d
    return best_ds


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _default_spec(title: str, columns: list[dict[str, Any]]) -> dict[str, Any]:
    vis = [c for c in columns if not bool(c.get("is_hidden"))]
    num_cols = [c for c in vis if c.get("data_type") == "number"]
    date_cols = [c for c in vis if c.get("data_type") == "date"]
    dim_cols = [c for c in vis if c.get("data_type") == "text" and c.get("technical_name") != "id"]

    measure = f"SUM({num_cols[0]['technical_name']})" if num_cols else "COUNT(*)"
    kpis = [{"title": f"Total {num_cols[0]['name']}" if num_cols else "Total Records", "metric": measure, "format": num_cols[0].get("format", "number") if num_cols else "number"}]
    if num_cols:
        kpis.append({"title": "Record Count", "metric": "COUNT(*)", "format": "number"})

    charts: list[dict[str, Any]] = []
    if date_cols:
        charts.append(
            {
                "id": "trend_by_month",
                "title": f"{num_cols[0]['name'] if num_cols else 'Count'} by Month",
                "type": "line",
                "dimension": date_cols[0]["technical_name"],
                "granularity": "month",
                "measure": measure,
            }
        )
    if dim_cols:
        charts.append(
            {
                "id": "breakdown_bar",
                "title": f"{num_cols[0]['name'] if num_cols else 'Count'} by {dim_cols[0]['name']}",
                "type": "bar",
                "dimension": dim_cols[0]["technical_name"],
                "measure": measure,
            }
        )
    if len(dim_cols) > 1:
        charts.append(
            {
                "id": "share_pie",
                "title": f"Share by {dim_cols[1]['name']}",
                "type": "pie",
                "dimension": dim_cols[1]["technical_name"],
                "measure": measure,
            }
        )
    elif dim_cols:
        charts.append(
            {
                "id": "share_pie",
                "title": f"Share by {dim_cols[0]['name']}",
                "type": "pie",
                "dimension": dim_cols[0]["technical_name"],
                "measure": "COUNT(*)",
            }
        )
    return {"title": title, "description": "Auto-generated interactive dashboard", "kpis": kpis, "charts": charts}


def generate_dashboard_spec_with_ai(org_id: str, prompt: str, dataset_id: str) -> dict[str, Any]:
    """Send ONLY column schema (never raw rows) to AI to produce a structured dashboard JSON spec."""
    ds = get_dataset(org_id, dataset_id)
    if not ds:
        raise KeyError("Dataset not found")
    cols = get_dataset_schema(org_id, dataset_id)
    vis = [c for c in cols if not bool(c.get("is_hidden"))]
    schema_summary = [
        {"name": c["name"], "technical_name": c["technical_name"], "data_type": c["data_type"], "role": c["role"]}
        for c in vis
    ]
    sys_prompt = (
        "You are an enterprise analytics architect. Return ONLY valid JSON for a dashboard specification.\n"
        "Allowed chart types: line, bar, pie, stacked_bar, table.\n"
        "Allowed measures: SUM(col), AVG(col), COUNT(*), COUNT(col), MIN(col), MAX(col).\n"
        "Use ONLY technical_name values from the provided schema. Never generate SQL or JavaScript."
    )
    user_prompt = (
        f"User request: {prompt}\n"
        f"Dataset: {ds['name']} ({ds['row_count']} rows)\n"
        f"Columns: {json.dumps(schema_summary)}\n\n"
        'Return JSON: {"title": "...", "description": "...", '
        '"kpis": [{"title": "...", "metric": "SUM(col)|COUNT(*)", "format": "currency|number"}], '
        '"charts": [{"id": "c1", "title": "...", "type": "line|bar|pie|stacked_bar|table", '
        '"dimension": "technical_name", "granularity": "month|day|year|", "measure": "SUM(col)|COUNT(*)"}]}'
    )
    try:
        llm = generate_text(org_id, user_prompt, system=sys_prompt, json_mode=True)
        raw = (llm.get("text") or "").strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip()
        spec = json.loads(raw)
        return validate_spec(spec, cols)
    except Exception:
        return validate_spec(_default_spec(f"{ds['name']} Dashboard", cols), cols)


def create_dashboard(
    org_id: str,
    owner_id: str,
    name: str,
    description: str,
    dataset_ids: list[str],
    specification: dict[str, Any],
    *,
    created_from: str = "ui",
    conversation_id: str = "",
) -> dict[str, Any]:
    store.ensure_org(org_id)
    if dataset_ids:
        cols = get_dataset_schema(org_id, dataset_ids[0])
        if not cols:
            raise ValueError("Target dataset not found or has no schema.")
        specification = validate_spec(specification, cols)
    dash_id = str(uuid.uuid4())
    now = _now()
    clean_name = (name or specification.get("title") or "Untitled Dashboard").strip()[:120]
    spec_json = json.dumps(specification)
    ds_json = json.dumps(dataset_ids)

    if store.use_supabase():
        store._sb_post(
            "dashboards",
            {
                "id": dash_id,
                "organization_id": org_id,
                "name": clean_name,
                "description": description or specification.get("description", ""),
                "specification_json": spec_json,
                "dataset_ids_json": ds_json,
                "owner_id": owner_id,
                "visibility": "org",
                "created_from": created_from,
                "conversation_id": conversation_id,
                "status": "active",
                "version": 1,
                "is_published": True,
                "created_at": now,
                "updated_at": now,
                "deleted_at": "",
            },
        )
    else:
        store.init_db()
        with store._lock, store._conn() as c:
            c.execute(
                """INSERT INTO dashboards
                   (id, organization_id, name, description, specification_json, dataset_ids_json, owner_id,
                    visibility, created_from, conversation_id, status, version, is_published, created_at, updated_at, deleted_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, 'org', ?, ?, 'active', 1, 1, ?, ?, '')""",
                (
                    dash_id,
                    org_id,
                    clean_name,
                    description or specification.get("description", ""),
                    spec_json,
                    ds_json,
                    owner_id,
                    created_from,
                    conversation_id,
                    now,
                    now,
                ),
            )
    return get_dashboard(org_id, dash_id) or {"id": dash_id, "name": clean_name}


def _hydrate_dashboard(row: dict[str, Any]) -> dict[str, Any]:
    d = dict(row)
    try:
        d["specification"] = json.loads(d.get("specification_json") or "{}")
    except Exception:
        d["specification"] = {}
    try:
        d["dataset_ids"] = json.loads(d.get("dataset_ids_json") or "[]")
    except Exception:
        d["dataset_ids"] = []
    return d


def list_dashboards(org_id: str) -> list[dict[str, Any]]:
    if store.use_supabase():
        rows = store._sb_get(
            "dashboards",
            {"organization_id": f"eq.{org_id}", "deleted_at": "eq.", "order": "updated_at.desc"},
        )
        return [_hydrate_dashboard(r) for r in rows]
    store.init_db()
    with store._lock, store._conn() as c:
        rows = c.execute(
            "SELECT * FROM dashboards WHERE organization_id = ? AND deleted_at = '' ORDER BY updated_at DESC",
            (org_id,),
        ).fetchall()
    return [_hydrate_dashboard(dict(r)) for r in rows]


def get_dashboard(org_id: str, dashboard_id: str) -> dict[str, Any] | None:
    if store.use_supabase():
        rows = store._sb_get(
            "dashboards",
            {"id": f"eq.{dashboard_id}", "organization_id": f"eq.{org_id}", "deleted_at": "eq.", "limit": "1"},
        )
        return _hydrate_dashboard(rows[0]) if rows else None
    store.init_db()
    with store._lock, store._conn() as c:
        row = c.execute(
            "SELECT * FROM dashboards WHERE id = ? AND organization_id = ? AND deleted_at = ''",
            (dashboard_id, org_id),
        ).fetchone()
    return _hydrate_dashboard(dict(row)) if row else None


def delete_dashboard(org_id: str, dashboard_id: str) -> bool:
    now = _now()
    if store.use_supabase():
        rows = store._sb_patch("dashboards", {"id": f"eq.{dashboard_id}", "organization_id": f"eq.{org_id}"}, {"deleted_at": now})
        return len(rows) > 0
    store.init_db()
    with store._lock, store._conn() as c:
        cur = c.execute(
            "UPDATE dashboards SET deleted_at = ? WHERE id = ? AND organization_id = ? AND deleted_at = ''",
            (now, dashboard_id, org_id),
        )
        return cur.rowcount > 0


def execute_dashboard(org_id: str, dashboard_id: str, global_filters: dict[str, Any] | None = None) -> dict[str, Any]:
    dash = get_dashboard(org_id, dashboard_id)
    if not dash:
        raise KeyError("Dashboard not found")
    ds_ids = dash.get("dataset_ids") or []
    if not ds_ids:
        raise KeyError("Dashboard has no dataset linked")
    ds_id = ds_ids[0]
    ds = get_dataset(org_id, ds_id)
    if not ds:
        raise KeyError("Linked dataset not found")
    cols = get_dataset_schema(org_id, ds_id)
    rows = get_dataset_rows(org_id, ds_id)
    expected_rows = int(ds.get("row_count") or len(rows))
    truncated = len(rows) < expected_rows
    agg = execute_aggregation(rows, cols, dash.get("specification") or {}, global_filters=global_filters)
    return {
        "ok": True,
        "dashboard": dash,
        "dataset": ds,
        "last_refreshed_at": ds.get("updated_at"),
        "loaded_rows": len(rows),
        "expected_rows": expected_rows,
        "truncated": truncated,
        **agg,
    }


def refresh_dashboard(org_id: str, dashboard_id: str) -> dict[str, Any]:
    dash = get_dashboard(org_id, dashboard_id)
    if not dash:
        raise KeyError("Dashboard not found")
    for ds_id in dash.get("dataset_ids") or []:
        ds = get_dataset(org_id, ds_id)
        if ds and ds.get("source_type") == "salesforce":
            refresh_salesforce_dataset(org_id, ds_id)
    now = _now()
    if store.use_supabase():
        store._sb_patch("dashboards", {"id": f"eq.{dashboard_id}", "organization_id": f"eq.{org_id}"}, {"updated_at": now})
    else:
        store.init_db()
        with store._lock, store._conn() as c:
            c.execute("UPDATE dashboards SET updated_at = ? WHERE id = ? AND organization_id = ?", (now, dashboard_id, org_id))
    return execute_dashboard(org_id, dashboard_id)


def get_chart_drilldown(
    org_id: str,
    dashboard_id: str,
    chart_id: str,
    *,
    filters: dict[str, Any] | None = None,
    search: str = "",
    sort: str = "",
    direction: str = "desc",
    page: int = 1,
    page_size: int = 25,
) -> dict[str, Any]:
    dash = get_dashboard(org_id, dashboard_id)
    if not dash:
        raise KeyError("Dashboard not found")
    ds_ids = dash.get("dataset_ids") or []
    if not ds_ids:
        raise KeyError("Dashboard has no dataset")
    ds_id = ds_ids[0]
    ds = get_dataset(org_id, ds_id)
    cols = get_dataset_schema(org_id, ds_id)
    rows = get_dataset_rows(org_id, ds_id)

    spec = dash.get("specification") or {}
    chart = next((c for c in (spec.get("charts") or []) if str(c.get("id")) == str(chart_id)), {})
    gran = str(chart.get("granularity") or "")

    res = paginate_drilldown(
        rows,
        cols,
        filters=filters,
        granularity=gran,
        search=search,
        sort=sort,
        direction=direction,
        page=page,
        page_size=page_size,
    )
    return {
        "ok": True,
        "dashboard_id": dashboard_id,
        "chart_id": chart_id,
        "chart_title": chart.get("title") or chart_id,
        "source_dataset": ds.get("name") if ds else ds_id,
        **res,
    }


def export_chart_drilldown_csv(
    org_id: str,
    dashboard_id: str,
    chart_id: str,
    *,
    filters: dict[str, Any] | None = None,
    search: str = "",
) -> str:
    detail = get_chart_drilldown(org_id, dashboard_id, chart_id, filters=filters, search=search, page=1, page_size=25000)
    ds_id = (get_dashboard(org_id, dashboard_id) or {}).get("dataset_ids", [""])[0]
    cols = get_dataset_schema(org_id, ds_id)
    return export_drilldown_csv(detail["rows"], cols)
