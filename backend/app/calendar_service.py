"""Multi-tenant Google Calendar iCal (.ics) sync & auto-join poller for AVTARA."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re
import threading
import time
import urllib.request
from zoneinfo import ZoneInfo

from . import attendee_service, store

_MEET_RE = re.compile(
    r"https?://(?:meet\.google\.com/[a-zA-Z0-9\-]+|[\w.-]*zoom\.us/[^\s\\>]+|teams\.(?:microsoft|live)\.com/[^\s\\>]+)",
    re.I,
)
_poller_started = False


def _detect_platform(url: str) -> str:
    low = url.lower()
    if "zoom.us" in low:
        return "zoom"
    if "teams.microsoft" in low or "teams.live" in low:
        return "microsoft_teams"
    return "google_meet"


def _parse_ics_dt(raw: str, tzid: str = "") -> datetime | None:
    val = raw.strip()
    is_utc = val.endswith("Z")
    clean = val.rstrip("Z")
    for fmt in ("%Y%m%dT%H%M%S", "%Y%m%d"):
        try:
            dt = datetime.strptime(clean, fmt)
            if is_utc:
                return dt.replace(tzinfo=timezone.utc).astimezone()
            if tzid:
                try:
                    return dt.replace(tzinfo=ZoneInfo(tzid)).astimezone()
                except Exception:
                    pass
            return dt.astimezone()
        except ValueError:
            continue
    return None


def parse_ics_events(ics_text: str) -> list[dict]:
    unfolded = re.sub(r"\r?\n[ \t]", "", ics_text or "")
    events: list[dict] = []
    for block in re.findall(r"BEGIN:VEVENT(.*?)END:VEVENT", unfolded, re.S):
        uid = ""
        summary = "Scheduled Meeting"
        start_dt = None
        end_dt = None
        urls: list[str] = []
        for line in block.splitlines():
            line = line.strip()
            if line.startswith("UID:"):
                uid = line[4:].strip()
            elif line.startswith("SUMMARY:"):
                summary = line[8:].strip().replace("\\n", " ")
            elif line.startswith("DTSTART"):
                tz_m = re.search(r"TZID=([^:;]+)", line)
                val = line.split(":", 1)[-1]
                start_dt = _parse_ics_dt(val, tz_m.group(1) if tz_m else "")
            elif line.startswith("DTEND"):
                tz_m = re.search(r"TZID=([^:;]+)", line)
                val = line.split(":", 1)[-1]
                end_dt = _parse_ics_dt(val, tz_m.group(1) if tz_m else "")
            urls.extend(_MEET_RE.findall(line.replace("\\,", ",")))
        if start_dt and urls:
            meet_url = urls[0].rstrip(".,;)")
            events.append({
                "uid": uid or f"{summary}-{start_dt.isoformat()}",
                "title": summary,
                "meet_url": meet_url,
                "platform": _detect_platform(meet_url),
                "start_at": start_dt.isoformat(timespec="seconds"),
                "end_at": end_dt.isoformat(timespec="seconds") if end_dt else "",
            })
    return events


def sync_org_calendar(org_id: str) -> dict:
    cfg = store.get_calendar_config(org_id)
    url = (cfg.get("ical_url") or "").strip()
    if not url:
        return {"ok": False, "synced": 0, "error": "No iCal URL configured."}
    try:
        with urllib.request.urlopen(url, timeout=15) as r:
            ics = r.read().decode("utf-8", errors="replace")
        events = parse_ics_events(ics)
        for ev in events:
            g_id = ev["uid"].split("@", 1)[0] if ev["uid"].endswith("@google.com") else ""
            store.upsert_scheduled_meeting(
                org_id, ev["uid"], ev["title"], ev["meet_url"], ev["platform"], ev["start_at"], ev["end_at"], gcal_event_id=g_id
            )
        return {"ok": True, "synced": len(events)}
    except Exception as exc:
        return {"ok": False, "synced": 0, "error": str(exc)}


def build_gcal_oauth_url(org_id: str, redirect_uri: str) -> str:
    """Build the 1-click Google Calendar OAuth consent URL for a client workspace."""
    import os
    from urllib.parse import urlencode

    cid = os.getenv("GOOGLE_CLIENT_ID", "").strip()
    if not cid:
        raise ValueError("GOOGLE_CLIENT_ID is not configured on the server.")
    params = urlencode({
        "client_id": cid,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": "https://www.googleapis.com/auth/calendar.events",
        "access_type": "offline",
        "prompt": "consent",
        "state": org_id,
    })
    return f"https://accounts.google.com/o/oauth2/v2/auth?{params}"


def exchange_gcal_oauth_code(org_id: str, code: str, redirect_uri: str) -> dict:
    """Exchange OAuth code for refresh_token and store encrypted per org_id."""
    import json
    import os
    from urllib.parse import urlencode

    cid = os.getenv("GOOGLE_CLIENT_ID", "").strip()
    csec = os.getenv("GOOGLE_CLIENT_SECRET", "").strip()
    if not cid or not csec:
        raise ValueError("GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET not configured.")
    body = urlencode({
        "code": code,
        "client_id": cid,
        "client_secret": csec,
        "redirect_uri": redirect_uri,
        "grant_type": "authorization_code",
    }).encode("utf-8")
    req = urllib.request.Request(
        "https://oauth2.googleapis.com/token",
        data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as r:
        tok = json.loads(r.read().decode("utf-8"))
    if tok.get("refresh_token"):
        store.save_gcal_refresh_token(org_id, tok["refresh_token"])
    return {"ok": bool(tok.get("access_token") or tok.get("refresh_token"))}


def _get_org_gcal_access_token(org_id: str) -> str:
    """Refresh an org's stored Google Calendar OAuth refresh_token into a short-lived access token."""
    import json
    import os
    from urllib.parse import urlencode

    rt = store.get_gcal_refresh_token(org_id) if org_id else ""
    cid = os.getenv("GOOGLE_CLIENT_ID", "").strip()
    csec = os.getenv("GOOGLE_CLIENT_SECRET", "").strip()
    if not (rt and cid and csec):
        return ""
    body = urlencode({
        "refresh_token": rt,
        "client_id": cid,
        "client_secret": csec,
        "grant_type": "refresh_token",
    }).encode("utf-8")
    req = urllib.request.Request(
        "https://oauth2.googleapis.com/token",
        data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read().decode("utf-8")).get("access_token", "")
    except Exception:
        return ""


def _insert_google_calendar_event(
    title: str,
    start_dt: datetime,
    end_dt: datetime,
    meet_url: str = "",
    guests: list[str] | None = None,
    org_id: str = "",
) -> dict:
    """Insert an event directly into Google Calendar API v3 if OAuth or Service Account is configured."""
    import json
    import os

    token = _get_org_gcal_access_token(org_id) or os.getenv("GOOGLE_CALENDAR_ACCESS_TOKEN", "").strip()
    sa_path = os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip()
    cal_id = os.getenv("GOOGLE_CALENDAR_ID", "primary").strip() or "primary"

    if not token and sa_path and os.path.exists(sa_path):
        from google.oauth2 import service_account
        from google.auth.transport.requests import Request

        creds = service_account.Credentials.from_service_account_file(
            sa_path, scopes=["https://www.googleapis.com/auth/calendar.events"]
        )
        creds.refresh(Request())
        token = creds.token or ""

    if not token:
        return {"gcal_auto_added": False, "reason": "Set GOOGLE_CALENDAR_ACCESS_TOKEN or GOOGLE_SERVICE_ACCOUNT_JSON in .env.staging to auto-add to Google Calendar."}

    event: dict = {
        "summary": title,
        "start": {"dateTime": start_dt.isoformat()},
        "end": {"dateTime": end_dt.isoformat()},
    }
    if meet_url:
        event["location"] = meet_url
        event["description"] = f"Meeting link: {meet_url}"
    else:
        event["conferenceData"] = {
            "createRequest": {"requestId": f"avtara-{int(start_dt.timestamp())}"}
        }
    if guests:
        event["attendees"] = [{"email": g} for g in guests if g]

    api_url = f"https://www.googleapis.com/calendar/v3/calendars/{cal_id}/events?sendUpdates=all&conferenceDataVersion=1"
    req = urllib.request.Request(
        api_url,
        data=json.dumps(event).encode("utf-8"),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as r:
        created = json.loads(r.read().decode("utf-8"))
    return {
        "gcal_auto_added": True,
        "gcal_event_id": created.get("id", ""),
        "html_link": created.get("htmlLink", ""),
        "meet_url": created.get("hangoutLink", "") or meet_url,
        "attendees": [a.get("email") for a in created.get("attendees", []) if a.get("email")],
    }


def _patch_google_calendar_event(
    event_id: str, start_dt: datetime, end_dt: datetime, org_id: str = "", new_title: str = ""
) -> dict:
    """Update an existing Google Calendar event time and/or title in place via PATCH."""
    import json
    import os

    token = _get_org_gcal_access_token(org_id) or os.getenv("GOOGLE_CALENDAR_ACCESS_TOKEN", "").strip()
    cal_id = os.getenv("GOOGLE_CALENDAR_ID", "primary").strip() or "primary"
    if not token or not event_id:
        return {"gcal_auto_added": False}
    payload: dict = {"start": {"dateTime": start_dt.isoformat()}, "end": {"dateTime": end_dt.isoformat()}}
    if (new_title or "").strip():
        payload["summary"] = new_title.strip()
    api_url = f"https://www.googleapis.com/calendar/v3/calendars/{cal_id}/events/{event_id}?sendUpdates=all"
    req = urllib.request.Request(
        api_url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        method="PATCH",
    )
    with urllib.request.urlopen(req, timeout=15) as r:
        updated = json.loads(r.read().decode("utf-8"))
    return {"gcal_auto_added": True, "gcal_event_id": updated.get("id", event_id), "meet_url": updated.get("hangoutLink", "")}


def schedule_meeting(org_id: str, title: str, meet_url: str, start_at: str) -> dict:
    """Schedule a meeting in AVTARA (and auto-add to Google Calendar if configured) so Alex auto-joins."""
    dt = datetime.fromisoformat(start_at.strip())
    if dt.tzinfo is None:
        dt = dt.astimezone()
    start_iso = dt.isoformat(timespec="seconds")
    clean_title = title.strip() or "Scheduled Meeting"
    clean_url = meet_url.strip()

    gcal = _insert_google_calendar_event(clean_title, dt, dt + timedelta(minutes=30), clean_url, org_id=org_id)
    final_url = gcal.get("meet_url") or clean_url

    cfg = store.get_calendar_config(org_id)
    if not cfg.get("auto_join"):
        store.save_calendar_config(
            org_id,
            cfg.get("ical_url", ""),
            auto_join=True,
            lead_minutes=int(cfg.get("lead_minutes", 1)),
        )
    uid = f"{gcal['gcal_event_id']}@google.com" if gcal.get("gcal_event_id") else f"manual-{int(dt.timestamp())}-{abs(hash(final_url)) % 100000}"
    store.upsert_scheduled_meeting(
        org_id,
        uid,
        clean_title,
        final_url,
        _detect_platform(final_url),
        start_iso,
        "",
        gcal_event_id=gcal.get("gcal_event_id", ""),
    )
    return {
        "ok": True,
        "uid": uid,
        "title": clean_title,
        "meet_url": final_url,
        "platform": _detect_platform(final_url),
        "start_at": start_iso,
        "auto_join": True,
        **gcal,
    }


def reschedule_meeting(org_id: str, title_query: str, new_start_at: str = "", new_title: str = "") -> dict:
    """Update the start time and/or title of a scheduled meeting in AVTARA and Google Calendar."""
    meetings = store.list_scheduled_meetings(org_id, limit=20)
    if not meetings:
        return {"ok": False, "error": "No scheduled meetings found to update."}

    q = (title_query or "").strip().lower()
    target = None
    if q:
        matches = [m for m in reversed(meetings) if q in (m.get("title") or "").lower()]
        with_id = [m for m in matches if m.get("gcal_event_id") or (m.get("uid") or "").endswith("@google.com")]
        target = with_id[0] if with_id else (matches[0] if matches else None)
    if not target:
        target = max(meetings, key=lambda m: (bool(m.get("gcal_event_id")), m.get("id", 0)))

    raw_start = (new_start_at or "").strip() or target["start_at"]
    dt = datetime.fromisoformat(raw_start)
    if dt.tzinfo is None:
        dt = dt.astimezone()
    start_iso = dt.isoformat(timespec="seconds")
    final_title = (new_title or "").strip() or target["title"] or "Scheduled Meeting"

    event_id = target.get("gcal_event_id") or ""
    if not event_id and (target.get("uid") or "").endswith("@google.com"):
        event_id = target["uid"].split("@", 1)[0]

    if event_id:
        gcal = _patch_google_calendar_event(
            event_id, dt, dt + timedelta(minutes=30), org_id=org_id, new_title=final_title if new_title else ""
        )
    else:
        gcal = _insert_google_calendar_event(
            final_title,
            dt,
            dt + timedelta(minutes=30),
            target.get("meet_url") or "",
            org_id=org_id,
        )
    final_url = gcal.get("meet_url") or target.get("meet_url") or ""
    store.upsert_scheduled_meeting(
        org_id,
        target["uid"],
        final_title,
        final_url,
        target.get("platform") or _detect_platform(final_url),
        start_iso,
        "",
        gcal_event_id=gcal.get("gcal_event_id", event_id),
    )
    return {
        "ok": True,
        "uid": target["uid"],
        "title": final_title,
        "meet_url": final_url,
        "start_at": start_iso,
        **gcal,
    }


def add_guest_to_meeting(org_id: str, email: str, title_query: str = "") -> dict:
    """Add a guest email to an existing scheduled meeting (and PATCH Google Calendar in place)."""
    import json
    import os

    clean_email = email.strip().lstrip(".-_ ").removeprefix("www.")
    if clean_email.lower().endswith(("@gmai.com", "@gmail.cpm")):
        clean_email = clean_email.rsplit("@", 1)[0] + "@gmail.com"

    meetings = store.list_scheduled_meetings(org_id, limit=20)
    if not meetings:
        return {"ok": False, "error": "No scheduled meeting found to add this member to."}

    q = (title_query or "").strip().lower()
    target = None
    if q:
        matches = [m for m in reversed(meetings) if q in (m.get("title") or "").lower()]
        with_id = [m for m in matches if m.get("gcal_event_id") or (m.get("uid") or "").endswith("@google.com")]
        target = with_id[0] if with_id else (matches[0] if matches else None)
    if not target:
        target = max(meetings, key=lambda m: (bool(m.get("gcal_event_id")), m.get("id", 0)))

    event_id = target.get("gcal_event_id") or ""
    if not event_id and (target.get("uid") or "").endswith("@google.com"):
        event_id = target["uid"].split("@", 1)[0]
    if not event_id and target.get("meet_url"):
        for m in reversed(meetings):
            if m.get("meet_url") == target["meet_url"] and m.get("gcal_event_id"):
                event_id = m["gcal_event_id"]
                break
    token = _get_org_gcal_access_token(org_id) or os.getenv("GOOGLE_CALENDAR_ACCESS_TOKEN", "").strip()
    cal_id = os.getenv("GOOGLE_CALENDAR_ID", "primary").strip() or "primary"
    gcal_updated = False
    attendees = [clean_email]
    if token and event_id:
        base_url = f"https://www.googleapis.com/calendar/v3/calendars/{cal_id}/events/{event_id}"
        try:
            with urllib.request.urlopen(urllib.request.Request(base_url, headers={"Authorization": f"Bearer {token}"}), timeout=15) as r:
                existing = json.loads(r.read().decode("utf-8")).get("attendees", [])
        except Exception:
            existing = []
        emails = {a.get("email") for a in existing if a.get("email")}
        emails.add(clean_email)
        patch_req = urllib.request.Request(
            f"{base_url}?sendUpdates=all",
            data=json.dumps({"attendees": [{"email": e} for e in sorted(emails)]}).encode("utf-8"),
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            method="PATCH",
        )
        with urllib.request.urlopen(patch_req, timeout=15) as r:
            updated = json.loads(r.read().decode("utf-8"))
        attendees = [a.get("email") for a in updated.get("attendees", []) if a.get("email")] or sorted(emails)
        gcal_updated = True

    return {
        "ok": True,
        "title": target["title"],
        "start_at": target["start_at"],
        "meet_url": target.get("meet_url") or "",
        "guest": clean_email,
        "attendees": attendees,
        "gcal_auto_added": gcal_updated,
    }


def get_meeting_guests(org_id: str, title_query: str = "") -> dict:
    """Fetch the live guest/attendee list for a scheduled meeting from Google Calendar."""
    import json
    import os

    meetings = store.list_scheduled_meetings(org_id, limit=20)
    if not meetings:
        return {"ok": False, "error": "No scheduled meetings found."}

    q = (title_query or "").strip().lower()
    target = None
    if q:
        matches = [m for m in reversed(meetings) if q in (m.get("title") or "").lower()]
        with_id = [m for m in matches if m.get("gcal_event_id") or (m.get("uid") or "").endswith("@google.com")]
        target = with_id[0] if with_id else (matches[0] if matches else None)
    if not target:
        target = max(meetings, key=lambda m: (bool(m.get("gcal_event_id")), m.get("id", 0)))

    event_id = target.get("gcal_event_id") or ""
    if not event_id and (target.get("uid") or "").endswith("@google.com"):
        event_id = target["uid"].split("@", 1)[0]

    token = _get_org_gcal_access_token(org_id) or os.getenv("GOOGLE_CALENDAR_ACCESS_TOKEN", "").strip()
    cal_id = os.getenv("GOOGLE_CALENDAR_ID", "primary").strip() or "primary"
    if not (token and event_id):
        return {
            "ok": False,
            "title": target["title"],
            "start_at": target["start_at"],
            "error": "Google Calendar read/write OAuth is not connected or event ID is missing.",
        }

    base_url = f"https://www.googleapis.com/calendar/v3/calendars/{cal_id}/events/{event_id}"
    with urllib.request.urlopen(urllib.request.Request(base_url, headers={"Authorization": f"Bearer {token}"}), timeout=15) as r:
        evt = json.loads(r.read().decode("utf-8"))
    guests = [
        {"email": a.get("email", ""), "status": a.get("responseStatus", "needsAction")}
        for a in evt.get("attendees", [])
        if a.get("email")
    ]
    return {
        "ok": True,
        "title": evt.get("summary") or target["title"],
        "start_at": target["start_at"],
        "meet_url": evt.get("hangoutLink") or target.get("meet_url") or "",
        "guests": guests,
    }


def cancel_meeting(org_id: str, title_query: str = "", date_query: str = "") -> dict:
    """Cancel/delete a scheduled meeting in AVTARA and remove it from Google Calendar if connected."""
    import os
    from urllib.parse import quote

    meetings = store.list_scheduled_meetings(org_id, limit=50)
    if not meetings:
        return {"ok": False, "error": "No scheduled meetings found to cancel."}

    tq = (title_query or "").strip().lower()
    dq = (date_query or "").strip().lower()
    target = None
    for m in reversed(meetings):
        m_title = (m.get("title") or "").lower()
        m_start = (m.get("start_at") or "").lower()
        title_ok = (not tq) or (tq in m_title)
        date_ok = (not dq) or (dq in m_start) or (len(dq) >= 5 and dq[-5:] in m_start)
        if title_ok and date_ok:
            target = m
            break
    if not target and dq and not tq:
        return {"ok": False, "error": f"No scheduled meeting found matching date '{date_query}'."}
    if not target and tq:
        return {"ok": False, "error": f"No scheduled meeting found matching '{title_query}'."}
    if not target:
        target = meetings[-1]

    event_id = target.get("gcal_event_id") or (target.get("uid") or "").removesuffix("@google.com")
    gcal_deleted = False
    token = _get_org_gcal_access_token(org_id) or os.getenv("GOOGLE_CALENDAR_ACCESS_TOKEN", "").strip()
    cal_id = os.getenv("GOOGLE_CALENDAR_ID", "primary").strip() or "primary"
    if token and event_id and not str(event_id).startswith("manual-"):
        req = urllib.request.Request(
            f"https://www.googleapis.com/calendar/v3/calendars/{quote(cal_id, safe='')}/events/{quote(str(event_id), safe='')}",
            headers={"Authorization": f"Bearer {token}"},
            method="DELETE",
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                gcal_deleted = resp.status in (200, 204)
        except Exception:
            pass

    store.delete_scheduled_meeting(org_id, int(target["id"]))
    return {
        "ok": True,
        "deleted_id": target["id"],
        "title": target.get("title"),
        "start_at": target.get("start_at"),
        "gcal_deleted": gcal_deleted,
    }


def invite_guest(org_id: str, email: str, title: str, meet_url: str, start_at: str) -> dict:
    """Auto-add the meeting + guest to Google Calendar (if configured) and AVTARA's auto-join schedule."""
    import os
    import smtplib
    from email.message import EmailMessage
    from urllib.parse import urlencode

    dt = datetime.fromisoformat(start_at.strip())
    if dt.tzinfo is None:
        dt = dt.astimezone()
    dt_utc = dt.astimezone(timezone.utc)
    dt_end_utc = dt_utc + timedelta(minutes=30)
    clean_email = email.strip()
    clean_title = (title or "AVTARA Meeting").strip()
    clean_url = (meet_url or "").strip()

    # Reuse & PATCH existing meeting in place if one already exists with the same title
    for m in store.list_scheduled_meetings(org_id, limit=25):
        m_title = (m.get("title") or "").strip()
        same_title = bool(clean_title and m_title and m_title.lower() == clean_title.lower())
        if same_title:
            patched = add_guest_to_meeting(org_id, clean_email, title_query=m_title)
            if "google_calendar_invite_url" not in patched:
                gcal_params = urlencode({
                    "action": "TEMPLATE",
                    "text": m_title or clean_title,
                    "dates": f"{dt_utc.strftime('%Y%m%dT%H%M%SZ')}/{dt_end_utc.strftime('%Y%m%dT%H%M%SZ')}",
                    "details": f"Meeting link: {m.get('meet_url') or clean_url}\nAuto-joined by Alex (AVTARA).",
                    "add": clean_email,
                })
                patched["google_calendar_invite_url"] = f"https://calendar.google.com/calendar/render?{gcal_params}"
            return patched

    gcal = _insert_google_calendar_event(clean_title, dt, dt + timedelta(minutes=30), clean_url, guests=[clean_email], org_id=org_id)
    final_url = gcal.get("meet_url") or clean_url
    uid = f"{gcal['gcal_event_id']}@google.com" if gcal.get("gcal_event_id") else f"manual-{int(dt.timestamp())}-{abs(hash(final_url or clean_title)) % 100000}"
    cfg = store.get_calendar_config(org_id)
    if not cfg.get("auto_join"):
        store.save_calendar_config(org_id, cfg.get("ical_url", ""), auto_join=True, lead_minutes=int(cfg.get("lead_minutes", 1)))
    store.upsert_scheduled_meeting(org_id, uid, clean_title, final_url, _detect_platform(final_url), dt.isoformat(timespec="seconds"), "", gcal_event_id=gcal.get("gcal_event_id", ""))

    gcal_params = urlencode({
        "action": "TEMPLATE",
        "text": clean_title,
        "dates": f"{dt_utc.strftime('%Y%m%dT%H%M%SZ')}/{dt_end_utc.strftime('%Y%m%dT%H%M%SZ')}",
        "details": f"Join meeting: {final_url}" if final_url else "Scheduled via AVTARA",
        "location": final_url,
        "add": clean_email,
    })
    gcal_link = f"https://calendar.google.com/calendar/render?{gcal_params}"

    smtp_host = os.getenv("SMTP_HOST", "").strip()
    smtp_user = os.getenv("SMTP_USER", "").strip()
    smtp_pass = os.getenv("SMTP_PASS", "").strip()
    email_sent = False
    if smtp_host and smtp_user and smtp_pass:
        msg = EmailMessage()
        msg["Subject"] = f"Invitation: {clean_title}"
        msg["From"] = os.getenv("SMTP_FROM", smtp_user).strip()
        msg["To"] = clean_email
        msg.set_content(f"You are invited to {clean_title} at {dt.isoformat()}.\nMeeting link: {final_url}")
        ics = (
            "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nMETHOD:REQUEST\r\nBEGIN:VEVENT\r\n"
            f"UID:invite-{int(dt.timestamp())}@avtara\r\n"
            f"DTSTART:{dt_utc.strftime('%Y%m%dT%H%M%SZ')}\r\n"
            f"DTEND:{dt_end_utc.strftime('%Y%m%dT%H%M%SZ')}\r\n"
            f"SUMMARY:{clean_title}\r\nLOCATION:{final_url}\r\n"
            f"ATTENDEE;RSVP=TRUE:mailto:{clean_email}\r\n"
            "END:VEVENT\r\nEND:VCALENDAR\r\n"
        )
        msg.add_attachment(ics.encode("utf-8"), maintype="text", subtype="calendar", filename="invite.ics")
        with smtplib.SMTP(smtp_host, int(os.getenv("SMTP_PORT", "587")), timeout=15) as s:
            s.starttls()
            s.login(smtp_user, smtp_pass)
            s.send_message(msg)
        email_sent = True

    return {
        "ok": True,
        "guest": clean_email,
        "title": clean_title,
        "start_at": dt.isoformat(timespec="seconds"),
        "meet_url": final_url,
        "email_sent": email_sent,
        "google_calendar_invite_url": gcal_link,
        **gcal,
    }


def check_and_auto_join_all() -> None:
    now = datetime.now().astimezone()
    dispatched_urls: set[str] = set()
    for cfg in store.list_all_auto_join_calendars():
        org_id = cfg["org_id"]
        lead = timedelta(minutes=int(cfg.get("lead_minutes", 1)))
        for m in store.list_scheduled_meetings(org_id, limit=20):
            if m.get("joined"):
                dispatched_urls.add(m["meet_url"])
                continue
            if m["meet_url"] in dispatched_urls:
                store.mark_meeting_joined(m["id"])
                continue
            try:
                start_dt = datetime.fromisoformat(m["start_at"])
                if start_dt.tzinfo is None:
                    start_dt = start_dt.astimezone()
            except Exception:
                continue
            if (start_dt - lead) <= now <= (start_dt + timedelta(minutes=20)):
                try:
                    attendee_service.join_meeting(org_id, m["meet_url"])
                    store.mark_meeting_joined(m["id"])
                    dispatched_urls.add(m["meet_url"])
                except Exception as exc:
                    print(f"[AVTARA AUTO-JOIN ERROR] org={org_id} url={m.get('meet_url')}: {exc!r}", flush=True)


def start_poller() -> None:
    global _poller_started
    if _poller_started:
        return
    _poller_started = True

    def _loop() -> None:
        while True:
            try:
                for cfg in store.list_all_auto_join_calendars():
                    sync_org_calendar(cfg["org_id"])
                check_and_auto_join_all()
            except Exception:
                pass
            time.sleep(30)

    threading.Thread(target=_loop, daemon=True).start()
