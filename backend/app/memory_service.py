"""Token-saving context compaction, 40-word rolling window, and distilled org memory."""
from .store import (
    list_known_faces,
    list_meeting_messages,
    list_scheduled_meetings,
    list_tasks,
    search_meeting_messages,
)


def rolling_window(text: str, max_words: int = 40) -> str:
    """Keep only the most recent `max_words` words for fast intent/intro classification."""
    words = (text or "").split()
    if len(words) <= max_words:
        return " ".join(words)
    return " ".join(words[-max_words:])


def distilled_memory(org_id: str, max_faces: int = 12, max_tasks: int = 5) -> str:
    """Return compact, deduplicated team & task facts instead of raw cross-session history."""
    parts: list[str] = []
    faces = list_known_faces(org_id)[:max_faces]
    if faces:
        seen: set[str] = set()
        people: list[str] = []
        for f in faces:
            name = (f.get("person_name") or "").strip()
            if not name or name.lower() in seen:
                continue
            seen.add(name.lower())
            role = (f.get("role") or "").strip()
            people.append(f"{name} ({role})" if role else name)
        if people:
            parts.append("Team memory: " + ", ".join(people))

    tasks = [t for t in list_tasks(org_id) if (t.get("status") or "").lower() != "done"][:max_tasks]
    if tasks:
        parts.append("Open tasks: " + "; ".join((t.get("title") or "").strip() for t in tasks if t.get("title")))

    sched = list_scheduled_meetings(org_id, limit=10)
    if sched:
        parts.append("Scheduled meetings: " + "; ".join(f"{m['title']} ({m['start_at']})" for m in sched))

    return "\n".join(parts)


def compact_meeting_context(org_id: str, recent_limit: int = 6, max_summary_chars: int = 450) -> str:
    """Condense older turns into a rolling summary + keep only the last `recent_limit` raw turns."""
    msgs = list_meeting_messages(org_id, limit=30)
    if not msgs:
        return ""
    if len(msgs) <= recent_limit:
        return "\n".join(f"[{m.get('created_at', '')[:10]}] {m['speaker']}: {m['content']}" for m in msgs)

    older = msgs[:-recent_limit]
    recent = msgs[-recent_limit:]

    snippets: list[str] = []
    seen: set[str] = set()
    for m in older:
        line = f"[{m.get('created_at', '')[:10]}] {m['speaker']}: {(m['content'] or '').strip()[:90]}"
        key = line.lower()
        if key not in seen:
            seen.add(key)
            snippets.append(line)

    summary = " | ".join(snippets)
    if len(summary) > max_summary_chars:
        summary = summary[: max_summary_chars - 3].rstrip() + "..."

    recent_txt = "\n".join(f"[{m.get('created_at', '')[:10]}] {m['speaker']}: {m['content']}" for m in recent)
    return f"Earlier summary ({len(older)} turns): {summary}\nRecent turns:\n{recent_txt}"


def search_past_history(org_id: str, query: str = "", date_prefix: str = "", limit: int = 25) -> str:
    """Search all historical meeting & chat messages beyond the 30-turn rolling window."""
    rows = search_meeting_messages(org_id, query=query, date_prefix=date_prefix, limit=limit)
    if not rows:
        return ""
    return "\n".join(f"[{r.get('created_at', '')[:16].replace('T', ' ')}] {r['speaker']}: {r['content']}" for r in rows)
