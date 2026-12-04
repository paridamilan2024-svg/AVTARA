"""Server-Side Aggregation, Drill-Down Filtering, Pagination & Safe CSV Export (No Raw SQL)."""
from __future__ import annotations

import csv
import io
import re
from collections import defaultdict
from typing import Any

_MEASURE_RE = re.compile(r"^(SUM|AVG|COUNT|MIN|MAX)\(\s*([A-Za-z0-9_*]+)\s*\)$", re.I)
MAX_GROUP_CARDINALITY = 50


def _visible_columns(columns: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [c for c in columns if not bool(c.get("is_hidden"))]


def _resolve_col(columns: list[dict[str, Any]], name: str) -> str | None:
    clean = (name or "").strip().lower()
    if not clean:
        return None
    for c in _visible_columns(columns):
        if c["technical_name"].lower() == clean or c["name"].lower() == clean:
            return c["technical_name"]
    return None


def _parse_measure(measure_expr: str, columns: list[dict[str, Any]]) -> tuple[str, str | None]:
    raw = (measure_expr or "COUNT(*)").strip()
    m = _MEASURE_RE.match(raw)
    if not m:
        raise ValueError(f"Invalid measure syntax '{measure_expr}'. Use SUM(col), AVG(col), COUNT(*), COUNT(col), MIN(col), or MAX(col).")
    op = m.group(1).upper()
    fld = m.group(2).strip()
    if fld == "*":
        if op != "COUNT":
            raise ValueError(f"Wildcard '*' is only valid with COUNT(*), not {op}(*).")
        return "COUNT", None
    resolved = _resolve_col(columns, fld)
    if not resolved:
        raise ValueError(f"Unknown or restricted column '{fld}' in measure '{measure_expr}'.")
    col_meta = next((c for c in _visible_columns(columns) if c["technical_name"] == resolved), {})
    if op in ("SUM", "AVG", "MIN", "MAX") and col_meta.get("data_type") != "number":
        raise ValueError(f"Measure {op}({resolved}) requires a numeric column, got '{col_meta.get('data_type')}'.")
    return op, resolved


def _bucket_value(val: Any, granularity: str = "") -> str:
    if val is None or str(val).strip() == "":
        return "(Empty)"
    s = str(val).strip()
    gran = (granularity or "").lower()
    if gran == "month" and len(s) >= 7 and s[4] == "-":
        return s[:7]
    if gran == "year" and len(s) >= 4 and s[:4].isdigit():
        return s[:4]
    if gran == "day" and len(s) >= 10:
        return s[:10]
    return s


def apply_filters(
    rows: list[dict[str, Any]],
    columns: list[dict[str, Any]],
    filters: dict[str, Any] | None = None,
    granularity: str = "",
) -> list[dict[str, Any]]:
    if not filters:
        return rows
    out = rows
    for raw_field, expected in filters.items():
        if expected is None or str(expected).strip() == "":
            continue
        col = _resolve_col(columns, raw_field)
        if not col:
            continue
        exp_str = str(expected).strip()
        gran = granularity or ("month" if len(exp_str) == 7 and exp_str[4] == "-" else "")
        out = [r for r in out if _bucket_value(r.get(col), gran) == exp_str]
    return out


def _compute_agg(rows: list[dict[str, Any]], op: str, field: str | None) -> float:
    if op == "COUNT" and field is None:
        return float(len(rows))
    vals: list[float] = []
    for r in rows:
        v = r.get(field or "")
        if v is None or v == "":
            continue
        if op == "COUNT":
            vals.append(1.0)
        else:
            try:
                vals.append(float(v))
            except (TypeError, ValueError):
                continue
    if op == "COUNT":
        return float(len(vals))
    if not vals:
        return 0.0
    if op == "SUM":
        return round(sum(vals), 2)
    if op == "AVG":
        return round(sum(vals) / len(vals), 2)
    if op == "MIN":
        return round(min(vals), 2)
    if op == "MAX":
        return round(max(vals), 2)
    return 0.0


def execute_aggregation(
    rows: list[dict[str, Any]],
    columns: list[dict[str, Any]],
    spec: dict[str, Any],
    global_filters: dict[str, Any] | None = None,
) -> dict[str, Any]:
    filtered_rows = apply_filters(rows, columns, global_filters)

    kpis_out: list[dict[str, Any]] = []
    for kpi in (spec.get("kpis") or [])[:6]:
        op, fld = _parse_measure(str(kpi.get("metric") or "COUNT(*)"), columns)
        val = _compute_agg(filtered_rows, op, fld)
        kpis_out.append(
            {
                "title": kpi.get("title") or "Metric",
                "value": val,
                "format": kpi.get("format") or "number",
                "metric": kpi.get("metric") or "COUNT(*)",
            }
        )

    charts_out: list[dict[str, Any]] = []
    for idx, ch in enumerate(spec.get("charts") or []):
        cid = str(ch.get("id") or f"chart_{idx + 1}")
        ctype = str(ch.get("type") or "bar").lower()
        if ctype not in ("line", "bar", "pie", "stacked_bar", "table", "area"):
            ctype = "bar"
        dim_raw = str(ch.get("dimension") or "")
        dim_col = _resolve_col(columns, dim_raw)
        gran = str(ch.get("granularity") or "")
        op, meas_col = _parse_measure(str(ch.get("measure") or "COUNT(*)"), columns)
        series_col = _resolve_col(columns, str(ch.get("series_field") or ""))

        if ctype == "table":
            vis_cols = [c["technical_name"] for c in _visible_columns(columns)][:8]
            table_rows = [{k: r.get(k) for k in vis_cols} for r in filtered_rows[:50]]
            charts_out.append(
                {
                    "id": cid,
                    "title": ch.get("title") or "Records",
                    "type": "table",
                    "dimension": dim_col or "",
                    "columns": vis_cols,
                    "rows": table_rows,
                    "series": [],
                }
            )
            continue

        if not dim_col:
            charts_out.append({"id": cid, "title": ch.get("title") or "Chart", "type": ctype, "dimension": "", "labels": [], "values": [], "series": []})
            continue

        groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for r in filtered_rows:
            bucket = _bucket_value(r.get(dim_col), gran)
            groups[bucket].append(r)

        sorted_buckets = sorted(groups.keys()) if gran else sorted(groups.keys(), key=lambda b: _compute_agg(groups[b], op, meas_col), reverse=True)
        sorted_buckets = sorted_buckets[:MAX_GROUP_CARDINALITY]

        series_out: list[dict[str, Any]] = []
        if ctype == "stacked_bar" and series_col:
            sub_keys = sorted({str(r.get(series_col) or "(Empty)") for r in filtered_rows})[:12]
            for sk in sub_keys:
                vals = [
                    _compute_agg([r for r in groups[b] if str(r.get(series_col) or "(Empty)") == sk], op, meas_col)
                    for b in sorted_buckets
                ]
                series_out.append({"name": sk, "values": vals})

        values = [_compute_agg(groups[b], op, meas_col) for b in sorted_buckets]
        charts_out.append(
            {
                "id": cid,
                "title": ch.get("title") or "Chart",
                "type": ctype,
                "dimension": dim_col,
                "granularity": gran,
                "measure": str(ch.get("measure") or "COUNT(*)"),
                "labels": sorted_buckets,
                "values": values,
                "series": series_out,
            }
        )

    return {
        "total_rows": len(filtered_rows),
        "kpis": kpis_out,
        "charts": charts_out,
        "available_filters": [c["technical_name"] for c in _visible_columns(columns) if c.get("role") in ("dimension", "date")][:6],
    }


def paginate_drilldown(
    rows: list[dict[str, Any]],
    columns: list[dict[str, Any]],
    *,
    filters: dict[str, Any] | None = None,
    granularity: str = "",
    search: str = "",
    sort: str = "",
    direction: str = "desc",
    page: int = 1,
    page_size: int = 25,
) -> dict[str, Any]:
    vis_cols = _visible_columns(columns)
    vis_names = [c["technical_name"] for c in vis_cols]

    filtered = apply_filters(rows, columns, filters, granularity=granularity)
    q = (search or "").strip().lower()
    if q:
        filtered = [r for r in filtered if any(q in str(r.get(c, "")).lower() for c in vis_names)]

    sort_col = _resolve_col(columns, sort)
    if sort_col:
        rev = (direction or "desc").lower() != "asc"
        filtered = sorted(
            filtered,
            key=lambda r: (r.get(sort_col) is None, str(r.get(sort_col) or "") if not isinstance(r.get(sort_col), (int, float)) else float(r.get(sort_col))),
            reverse=rev,
        )

    total = len(filtered)
    p = max(1, int(page))
    ps = max(1, min(25000, int(page_size)))
    start = (p - 1) * ps
    page_rows = [{k: r.get(k) for k in vis_names} for r in filtered[start : start + ps]]

    return {
        "total_count": total,
        "page": p,
        "page_size": ps,
        "rows": page_rows,
        "columns": [{"name": c["name"], "technical_name": c["technical_name"], "data_type": c["data_type"]} for c in vis_cols],
        "applied_filters": filters or {},
    }


def export_drilldown_csv(rows: list[dict[str, Any]], columns: list[dict[str, Any]]) -> str:
    vis_cols = _visible_columns(columns)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([c["name"] for c in vis_cols])
    for r in rows[:25000]:
        out_row = []
        for c in vis_cols:
            v = "" if r.get(c["technical_name"]) is None else str(r.get(c["technical_name"]))
            if v.startswith(("=", "+", "-", "@")):
                v = "'" + v
            out_row.append(v)
        writer.writerow(out_row)
    return buf.getvalue()
