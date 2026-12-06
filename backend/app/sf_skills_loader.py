"""On-demand loader for official Salesforce engineering playbooks (forcedotcom/sf-skills).
Loads ONLY the single matching skill when requested so normal turns incur zero prompt bloat.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

SKILLS_DIR = Path(__file__).resolve().parent / "sf_skills"

_SKILL_CATALOG: list[tuple[str, str, tuple[str, ...]]] = [
    ("automation-flow-generate", "Record-Triggered & Screen Flow architecture, fault paths, recursion guards", ("flow", "record triggered", "record-triggered", "automation", "trigger flow")),
    ("service-omni-queue-deploy", "Salesforce Support Queues, Queue members, and Omni-Channel routing config", ("queue", "case queue", "high priority queue", "omni queue", "support queue")),
    ("service-omni-routing-flow-deploy", "Omni-Channel & Case Routing Flows (round-robin, business hours, skill/queue routing)", ("routing", "round robin", "round-robin", "case assignment", "business hours", "omni routing")),
    ("platform-apex-generate", "Bulkified Apex classes & triggers, WITH USER_MODE, governor limits, recursion guard", ("apex", "trigger", "class", "handler", "batch", "queueable")),
    ("platform-apex-test-generate", "Apex unit tests, TestDataFactory, Assert class, >=85% coverage, bulk tests", ("apex test", "unit test", "test class", "test coverage")),
    ("platform-apex-test-run", "Running Apex test suites and verifying assertion results", ("run test", "execute test", "test run")),
    ("platform-apex-logs-debug", "Inspecting Apex debug logs, governor limits, and flow/trigger failures", ("debug", "debug log", "trace", "error log")),
    ("platform-custom-object-generate", "Custom Object (__c) metadata schema, naming, and deployment checklist", ("custom object", "object", "sobject")),
    ("platform-custom-field-generate", "Custom Field (__c) types, picklists, lookup/master-detail, FLS", ("custom field", "field", "picklist", "lookup")),
    ("platform-custom-metadata-type-generate", "Custom Metadata Types (__mdt) for configurable counters, routing rules, feature flags", ("custom metadata", "metadata type", "mdt", "counter")),
    ("platform-validation-rule-generate", "Validation Rule formulas, error location, and edge-case testing", ("validation", "validation rule", "formula")),
    ("platform-soql-query", "Safe SOQL queries, relationship fields (Owner.Name), aggregates, date literals", ("soql", "query", "select", "relationship")),
    ("platform-report-generate", "Salesforce Reports, Report Types, groupings, and dashboard summaries", ("report", "dashboard", "analytics")),
    ("platform-permission-set-generate", "Permission Sets, object/field CRUD/FLS least-privilege security", ("permission", "permission set", "fls", "security", "access")),
]


def list_salesforce_skills() -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for name, desc, _kws in _SKILL_CATALOG:
        if (SKILLS_DIR / f"{name}.md").exists():
            out.append({"name": name, "summary": desc})
    return out


def get_salesforce_skill(topic: str, max_chars: int = 3800) -> dict[str, Any]:
    """Return the single best-matching official Salesforce engineering playbook for `topic`."""
    q = (topic or "").strip().lower()
    if not q:
        return {"ok": True, "available_skills": list_salesforce_skills()}

    best_name = ""
    best_desc = ""
    best_score = 0
    for name, desc, kws in _SKILL_CATALOG:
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
            "error": f"No exact Salesforce skill matched '{topic}'.",
            "available_skills": list_salesforce_skills(),
        }

    path = SKILLS_DIR / f"{best_name}.md"
    if not path.exists():
        return {"ok": False, "error": f"Skill file '{best_name}.md' not found."}

    raw = path.read_text(encoding="utf-8", errors="replace").strip()
    snippet = raw[:max_chars]
    return {
        "ok": True,
        "skill": best_name,
        "summary": best_desc,
        "execution_note": (
            "Apply these official Salesforce engineering standards (bulkification, recursion guards, fault paths, "
            "explicit sObject/field verification) using AVTARA's live Salesforce REST/Tooling tools—do NOT run local CLI commands."
        ),
        "playbook": snippet,
    }
