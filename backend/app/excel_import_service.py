"""Excel (.xlsx/.xls) & CSV Ingestion, Header Detection, Type Inference, and Normalization."""
from __future__ import annotations

import csv
import io
import re
from datetime import date, datetime
from typing import Any

MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MB
MAX_IMPORT_ROWS = 25000

_NUM_RE = re.compile(r"^-?\s*[$€£₹]?\s*\d{1,3}(?:,\d{3})*(?:\.\d+)?$|^-?\s*[$€£₹]?\s*\d+(?:\.\d+)?$")
_DATE_FMTS = ("%Y-%m-%d", "%Y/%m/%d", "%m/%d/%Y", "%d/%m/%Y", "%d-%m-%Y", "%Y-%m-%d %H:%M:%S")
_SENSITIVE_COL_RE = re.compile(
    r"(password|secret|token|ssn|aadhaar|pan_number|credit_card|cvv|"
    r"email|e_mail|phone|mobile|cell|tel|address|salary|compensation|dob|birth|"
    r"passport|license|tax_id|bank|iban|routing)",
    re.I,
)


def _slugify(name: str, fallback: str) -> str:
    clean = re.sub(r"[^a-zA-Z0-9]+", "_", (name or "").strip()).strip("_").lower()
    return clean[:60] or fallback


def _parse_number(val: Any) -> float | None:
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return float(val)
    s = str(val or "").strip()
    if not s:
        return None
    s_clean = re.sub(r"[$€£₹,\s]", "", s)
    try:
        return float(s_clean)
    except ValueError:
        return None


def _parse_date_iso(val: Any) -> str | None:
    if isinstance(val, datetime):
        return val.date().isoformat()
    if isinstance(val, date):
        return val.isoformat()
    s = str(val or "").strip()
    if not s:
        return None
    if len(s) >= 10 and s[4] == "-" and s[7] == "-":
        try:
            datetime.fromisoformat(s[:10])
            return s[:10]
        except ValueError:
            pass
    for fmt in _DATE_FMTS:
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def infer_column_type(values: list[Any]) -> str:
    non_empty = [v for v in values if v is not None and str(v).strip() != ""]
    if not non_empty:
        return "text"
    sample = non_empty[:100]
    if all(isinstance(v, bool) or str(v).strip().lower() in ("true", "false", "yes", "no") for v in sample):
        return "boolean"
    if all(_parse_number(v) is not None for v in sample):
        return "number"
    if all(_parse_date_iso(v) is not None for v in sample):
        return "date"
    return "text"


def normalize_cell(val: Any, data_type: str) -> tuple[Any, str | None]:
    if val is None or str(val).strip() == "":
        return None, None
    if data_type == "number":
        num = _parse_number(val)
        if num is None:
            return None, f"Invalid number '{val}'"
        return round(num, 4) if num % 1 else int(num), None
    if data_type == "date":
        iso = _parse_date_iso(val)
        if iso is None:
            return None, f"Invalid date '{val}'"
        return iso, None
    if data_type == "boolean":
        low = str(val).strip().lower()
        if low in ("true", "1", "yes"):
            return True, None
        if low in ("false", "0", "no"):
            return False, None
        return None, f"Invalid boolean '{val}'"
    return str(val).strip(), None


def _read_raw_grid(filename: str, content_bytes: bytes, sheet_name: str = "") -> tuple[list[str], str, list[list[Any]]]:
    if len(content_bytes) > MAX_UPLOAD_BYTES:
        raise ValueError(f"File exceeds maximum size of {MAX_UPLOAD_BYTES // (1024 * 1024)} MB.")
    low = (filename or "").lower()
    if low.endswith(".csv"):
        text = content_bytes.decode("utf-8-sig", errors="replace")
        rows = [list(r) for r in csv.reader(io.StringIO(text))]
        return ["Sheet1"], "Sheet1", rows
    if low.endswith(".xlsx") or low.endswith(".xlsm"):
        import openpyxl

        wb = openpyxl.load_workbook(io.BytesIO(content_bytes), read_only=True, data_only=True)
        try:
            sheets = list(wb.sheetnames)
            if not sheets:
                raise ValueError("Workbook has no worksheets.")
            chosen = sheet_name if sheet_name in sheets else sheets[0]
            ws = wb[chosen]
            rows = [list(r) for r in ws.iter_rows(values_only=True, max_row=MAX_IMPORT_ROWS + 10)]
            return sheets, chosen, rows
        finally:
            wb.close()
    raise ValueError("Unsupported file format. Please upload .xlsx or .csv.")


def inspect_spreadsheet(
    filename: str,
    content_bytes: bytes,
    sheet_name: str = "",
    column_mapping: dict[str, str] | None = None,
    hidden_columns: list[str] | None = None,
) -> dict[str, Any]:
    """Read spreadsheet, detect headers/types, normalize rows, and return preview + row-level errors."""
    sheets, chosen_sheet, raw_rows = _read_raw_grid(filename, content_bytes, sheet_name=sheet_name)
    non_empty_rows = [r for r in raw_rows if any(c is not None and str(c).strip() != "" for c in r)]
    if not non_empty_rows:
        raise ValueError("Spreadsheet has no non-empty rows.")

    explicit_hidden = {str(x).strip().lower() for x in (hidden_columns or []) if str(x).strip()}
    header_row = non_empty_rows[0]
    data_rows = non_empty_rows[1:MAX_IMPORT_ROWS + 1]
    seen_tech: set[str] = set()
    dup_headers: list[str] = []
    columns: list[dict[str, Any]] = []

    for idx, raw_h in enumerate(header_row):
        display = str(raw_h or "").strip() or f"Column {idx + 1}"
        mapped_name = (column_mapping or {}).get(display, display).strip() or display
        tech = _slugify(mapped_name, f"col_{idx + 1}")
        if tech in seen_tech:
            dup_headers.append(mapped_name)
            tech = f"{tech}_{idx + 1}"
        seen_tech.add(tech)
        col_vals = [r[idx] if idx < len(r) else None for r in data_rows]
        dtype = infer_column_type(col_vals)
        role = "measure" if dtype == "number" else ("date" if dtype == "date" else "dimension")
        is_hidden = (
            bool(_SENSITIVE_COL_RE.search(mapped_name))
            or display.lower() in explicit_hidden
            or mapped_name.lower() in explicit_hidden
            or tech.lower() in explicit_hidden
        )
        columns.append(
            {
                "index": idx,
                "name": mapped_name,
                "technical_name": tech,
                "data_type": dtype,
                "nullable": any(v is None or str(v).strip() == "" for v in col_vals),
                "role": role,
                "format": "currency" if dtype == "number" and re.search(r"amount|revenue|price|cost|total|value", mapped_name, re.I) else "",
                "is_hidden": is_hidden,
            }
        )

    normalized_rows: list[dict[str, Any]] = []
    row_errors: list[dict[str, Any]] = []
    dup_rows = 0
    seen_row_sigs: set[str] = set()

    for r_idx, raw_r in enumerate(data_rows, start=1):
        rec: dict[str, Any] = {}
        for col in columns:
            c_idx = col["index"]
            raw_val = raw_r[c_idx] if c_idx < len(raw_r) else None
            norm_val, err = normalize_cell(raw_val, col["data_type"])
            if err and len(row_errors) < 50:
                row_errors.append({"row": r_idx + 1, "column": col["name"], "error": err})
            rec[col["technical_name"]] = norm_val
        sig = "|".join("" if v is None else str(v) for v in rec.values())
        if sig in seen_row_sigs:
            dup_rows += 1
        seen_row_sigs.add(sig)
        normalized_rows.append(rec)

    return {
        "sheets": sheets,
        "selected_sheet": chosen_sheet,
        "columns": columns,
        "row_count": len(normalized_rows),
        "duplicate_headers": dup_headers,
        "duplicate_rows": dup_rows,
        "errors": row_errors,
        "preview_rows": normalized_rows[:20],
        "rows": normalized_rows,
    }
