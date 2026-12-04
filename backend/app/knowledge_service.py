"""Company Policy & Knowledge Base service (RAG with citations) stored in org_learned_rules (category='policy_doc')."""
from __future__ import annotations

import json
import re
from typing import Any

from .org_intelligence import list_learned_lessons, record_learned_lesson


def save_policy_document(org_id: str, title: str, content: str, category_tag: str = "HR / SOP") -> dict[str, Any]:
    clean_title = (title or "Company Policy").strip()[:120]
    clean_body = (content or "").strip()[:24000]
    if not clean_body:
        raise ValueError("Policy document content is empty.")
    payload = {
        "title": clean_title,
        "tag": (category_tag or "HR / SOP").strip()[:40],
        "content": clean_body,
    }
    rec = record_learned_lesson(org_id, "policy_doc", json.dumps(payload))
    return {"ok": True, "id": rec.get("id"), **payload, "created_at": rec.get("created_at")}


def list_policy_documents(org_id: str, limit: int = 30) -> list[dict[str, Any]]:
    rows = list_learned_lessons(org_id, limit=60)
    docs: list[dict[str, Any]] = []
    for r in rows:
        if str(r.get("category") or "").lower() != "policy_doc":
            continue
        try:
            parsed = json.loads(str(r.get("rule_text") or "{}"))
            if isinstance(parsed, dict):
                docs.append({
                    "id": r.get("id"),
                    "title": parsed.get("title") or "Policy",
                    "tag": parsed.get("tag") or "SOP",
                    "content": parsed.get("content") or "",
                    "preview": str(parsed.get("content") or "")[:220],
                    "created_at": r.get("created_at"),
                })
        except Exception:
            continue
        if len(docs) >= limit:
            break
    return docs


def search_company_policies(org_id: str, query: str) -> dict[str, Any]:
    """Search uploaded company policies/SOPs and return matching cited excerpts."""
    docs = list_policy_documents(org_id, limit=40)
    if not docs:
        return {
            "ok": True,
            "matches": [],
            "message": "No company policy documents uploaded yet. Upload HR/IT/SOP docs in Settings -> Company Knowledge Base.",
        }
    q_words = [w for w in re.findall(r"[a-z0-9]{3,}", (query or "").lower()) if w not in ("the", "and", "for", "with", "what", "how", "policy")]
    scored: list[tuple[int, dict[str, Any], str]] = []
    for doc in docs:
        text = doc["content"]
        paragraphs = [p.strip() for p in re.split(r"\n{2,}|\r?\n", text) if len(p.strip()) >= 15] or [text[:600]]
        best_p = paragraphs[0]
        best_score = 0
        for p in paragraphs:
            low_p = (doc["title"] + " " + p).lower()
            sc = sum(2 if w in doc["title"].lower() else (1 if w in low_p else 0) for w in q_words) if q_words else 1
            if sc > best_score:
                best_score = sc
                best_p = p
        if best_score > 0 or not q_words:
            scored.append((best_score, doc, best_p[:600]))
    scored.sort(key=lambda x: x[0], reverse=True)
    matches = [
        {
            "citation": f"{doc['title']} ({doc['tag']})",
            "doc_id": doc["id"],
            "excerpt": excerpt,
        }
        for _, doc, excerpt in scored[:4]
    ]
    return {"ok": True, "query": query, "matches": matches}
