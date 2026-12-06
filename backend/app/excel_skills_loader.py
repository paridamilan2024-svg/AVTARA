"""On-demand loader for curated Excel & Spreadsheet playbooks
(bundled locally from Protside/cursor-skills, GRID-is/spreadsheet-skills, and Mpayro/excel-skills).
100% independent at runtime — zero GitHub API calls, zero prompt bloat.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

EXCEL_SKILLS_DIR = Path(__file__).resolve().parent / "excel_skills"

_EXCEL_SKILL_CATALOG: list[tuple[str, str, tuple[str, ...]]] = [
    ("excel-workbook-master", "End-to-end Excel & Google Sheets workbook creation, structure, formulas, and QA", ("excel", "spreadsheet", "workbook", "sheet")),
    ("excel-formulas-reference", "Dynamic Excel formulas (XLOOKUP, SUMIFS, INDEX/MATCH, IFERROR, array formulas)", ("formula", "formulas", "xlookup", "vlookup", "sumifs", "index match")),
    ("excel-visual-style", "Executive spreadsheet styling, header hierarchy, column widths, readable tables", ("visual", "style", "styling", "executive", "theme", "layout")),
    ("excel-workbook-design", "Multi-sheet workbook architecture, Summary/KPI tabs, raw data vs reporting tabs", ("workbook design", "multi sheet", "dashboard sheet", "kpi tab", "summary tab")),
    ("excel-google-sheets", "Google Sheets compatibility, formula portability, and Sheets API conventions", ("google sheets", "gsheets", "sheets api")),
    ("excel-xlsx-generation", "Clean .xlsx workbook generation with openpyxl/structured sheets", ("xlsx", "generate excel", "create excel", "export excel", "openpyxl")),
    ("excel-cell-formatting", "Number formats (currency, percentages, dates), borders, fills, conditional styles", ("format", "formatting", "cell format", "currency", "percentage", "number format")),
    ("excel-formula-debugging", "Diagnosing and fixing #REF!, #NAME?, #VALUE!, #DIV/0!, #N/A, and circular refs", ("formula debugging", "debugging", "debug", "formula error", "#ref", "#name", "#value", "#div/0", "#n/a", "circular")),
    ("excel-what-if-modeling", "Financial, sales pipeline, and KPI what-if / sensitivity scenario modeling", ("what-if", "what if", "scenario", "sensitivity", "forecast", "financial model")),
    ("excel-pivot-tables", "Pivot table design, groupings, aggregations, and cross-tab summaries", ("pivot", "pivot table", "cross tab", "aggregate", "grouping")),
    ("excel-write-verify", "Safe spreadsheet patching and post-write verification without corrupting formulas", ("write verify", "patch excel", "edit excel", "update workbook", "verify excel")),
    ("excel-power-query", "Power Query (M language) data cleaning, joins, merges, and refresh pipelines", ("power query", "powerquery", "m language", "etl", "transform data", "refresh query")),
]


def list_excel_skills() -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for name, desc, _kws in _EXCEL_SKILL_CATALOG:
        if (EXCEL_SKILLS_DIR / f"{name}.md").exists():
            out.append({"name": name, "summary": desc})
    return out


def get_excel_skill(topic: str, max_chars: int = 3800) -> dict[str, Any]:
    """Return the single best-matching Excel/Spreadsheet playbook for `topic`."""
    q = (topic or "").strip().lower()
    if not q:
        return {"ok": True, "available_skills": list_excel_skills()}

    best_name = ""
    best_desc = ""
    best_score = 0
    for name, desc, kws in _EXCEL_SKILL_CATALOG:
        score = 0
        if q == name:
            score = 100
        elif name in q or q in name:
            score = 80
        else:
            for kw in kws:
                if kw in q:
                    score = max(score, 40 + len(kw))
                elif any(tok in kw for tok in q.split() if len(tok) >= 4):
                    score = max(score, 25)
        if score > best_score:
            best_score = score
            best_name = name
            best_desc = desc

    if not best_name or best_score < 25:
        return {
            "ok": False,
            "error": f"No exact Excel skill matched '{topic}'.",
            "available_skills": list_excel_skills(),
        }

    path = EXCEL_SKILLS_DIR / f"{best_name}.md"
    if not path.exists():
        return {"ok": False, "error": f"Skill file '{best_name}.md' not found."}

    raw = path.read_text(encoding="utf-8", errors="replace").strip()
    return {
        "ok": True,
        "skill": best_name,
        "summary": best_desc,
        "playbook": raw[:max_chars],
    }
