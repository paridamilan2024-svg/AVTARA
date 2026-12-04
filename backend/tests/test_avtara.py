
"""Tests for AVTARA multi-tenant SaaS (Staging/Prod env, BYO-AI routing, encryption, Salesforce)."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from fastapi.testclient import TestClient  # noqa: E402

from app import main, store  # noqa: E402
from app.crypto import decrypt_secret, encrypt_secret  # noqa: E402


class TestAvtaraSaaS(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.orig_db = store.DB_PATH
        store.DB_PATH = Path(self.tmp.name) / "avtara_test.db"
        store.init_db()
        from app import auth
        auth._RATE.clear()
        self.client = TestClient(main.app)

    def tearDown(self) -> None:
        store.DB_PATH = self.orig_db
        self.tmp.cleanup()

    def test_health_reports_env_and_gemini_voice(self) -> None:
        os.environ["APP_ENV"] = "staging"
        r = self.client.get("/health").json()
        self.assertTrue(r["ok"])
        self.assertEqual(r["env"], "staging")
        self.assertEqual(r["voice_provider"], "avtara-voice")
        for path in ("/", "/meetings", "/agents", "/tasks", "/settings", "/billing", "/login"):
            self.assertEqual(self.client.get(path).status_code, 200, path)

    def test_secrets_are_encrypted_at_rest_and_isolated_by_org(self) -> None:
        token = encrypt_secret("sk-ant-secret-12345")
        self.assertNotIn("sk-ant-secret-12345", token)
        self.assertEqual(decrypt_secret(token), "sk-ant-secret-12345")

        org_a = self.client.post("/api/orgs", json={"name": "Acme"}).json()["org"]["id"]
        org_b = self.client.post("/api/orgs", json={"name": "Beta"}).json()["org"]["id"]

        self.client.post(
            "/api/org/ai-config",
            headers={"X-Org-Id": org_a},
            json={"provider": "anthropic", "model": "claude-sonnet-4-20250514", "api_key": "sk-ant-acme-9999"},
        )
        self.client.post(
            "/api/org/ai-config",
            headers={"X-Org-Id": org_b},
            json={"provider": "openai", "model": "gpt-4o-mini", "api_key": "sk-openai-beta-1111"},
        )

        a_cfg = self.client.get("/api/org/ai-config", headers={"X-Org-Id": org_a}).json()
        b_cfg = self.client.get("/api/org/ai-config", headers={"X-Org-Id": org_b}).json()
        self.assertEqual(a_cfg["provider"], "anthropic")
        self.assertEqual(b_cfg["provider"], "openai")
        self.assertNotIn("9999", str(b_cfg))

    def test_byo_openai_and_anthropic_execution(self) -> None:
        org_a = self.client.post("/api/orgs", json={"name": "Claude Corp"}).json()["org"]["id"]
        self.client.post(
            "/api/org/ai-config",
            headers={"X-Org-Id": org_a},
            json={"provider": "anthropic", "model": "claude-sonnet-4-20250514", "api_key": "sk-ant-test"},
        )
        fake_anthropic = MagicMock()
        fake_anthropic.Anthropic.return_value.messages.create.return_value = SimpleNamespace(
            content=[SimpleNamespace(text="Done by Claude")]
        )
        with patch.dict(sys.modules, {"anthropic": fake_anthropic}):
            res = self.client.post("/api/tasks/run", headers={"X-Org-Id": org_a}, json={"title": "Weekly recap"}).json()
        self.assertTrue(res["ok"])
        self.assertEqual(res["ai"]["provider"], "anthropic")
        self.assertEqual(res["task"]["result"], "Done by Claude")

        org_b = self.client.post("/api/orgs", json={"name": "ChatGPT Corp"}).json()["org"]["id"]
        self.client.post(
            "/api/org/ai-config",
            headers={"X-Org-Id": org_b},
            json={"provider": "openai", "model": "gpt-4o-mini", "api_key": "sk-openai-test"},
        )
        fake_openai = MagicMock()
        fake_openai.OpenAI.return_value.chat.completions.create.return_value = SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="Done by ChatGPT"))]
        )
        with patch.dict(sys.modules, {"openai": fake_openai}):
            oa_res = self.client.post(
                "/api/tasks/run", headers={"X-Org-Id": org_b}, json={"title": "Weekly summary"}
            ).json()
        self.assertTrue(oa_res["ok"])
        self.assertEqual(oa_res["ai"]["provider"], "openai")
        self.assertEqual(oa_res["task"]["result"], "Done by ChatGPT")

    def test_meeting_participants_are_isolated_by_org(self) -> None:
        org_a = self.client.post("/api/orgs", json={"name": "Org A"}).json()["org"]["id"]
        org_b = self.client.post("/api/orgs", json={"name": "Org B"}).json()["org"]["id"]
        self.client.post(
            "/api/meetings/participants",
            headers={"X-Org-Id": org_a},
            json={"participants": [{"name": "Milan", "role": "Founder"}, {"name": "Priya", "role": "Sales"}]},
        )
        pts_a = self.client.get("/api/meetings/participants", headers={"X-Org-Id": org_a}).json()["participants"]
        pts_b = self.client.get("/api/meetings/participants", headers={"X-Org-Id": org_b}).json()["participants"]
        self.assertEqual(len(pts_a), 2)
        self.assertEqual(pts_a[0]["name"], "Milan")
        self.assertEqual(pts_b, [])

    def test_attendee_join_screenshare_capture_and_webhook(self) -> None:
        import base64
        from app import attendee_service, voice_gemini

        org = self.client.post("/api/orgs", json={"name": "Meet Corp"}).json()["org"]["id"]

        captured_payload = {}

        def fake_req(method, path, payload=None):
            captured_payload["payload"] = payload
            return {"id": "bot_123", "state": "joining"}

        with patch.object(attendee_service, "_request", side_effect=fake_req):
            r = self.client.post(
                "/api/meetings/join",
                headers={"X-Org-Id": org},
                json={"meet_url": "https://meet.google.com/abc-defg-hij"},
            )
        self.assertEqual(r.status_code, 200)
        ws_cfg = captured_payload["payload"]["websocket_settings"]
        self.assertIn("per_participant_video", ws_cfg)
        self.assertEqual(ws_cfg["per_participant_video"]["webcam_resolution"], "360p")
        self.assertEqual(ws_cfg["per_participant_video"]["screenshare_resolution"], "720p")

        # Simulate Attendee streaming both a screenshare frame and a speaker webcam face frame
        fake_jpeg = b"\xff\xd8\xff\xe0FAKEJPEG"
        fake_face_jpeg = b"\xff\xd8\xff\xe0FACEJPEG"
        with self.client.websocket_connect(f"/ws/attendee-video?org_id={org}") as ws:
            ws.send_json({
                "trigger": "realtime_video.per_participant",
                "bot_id": "bot_123",
                "data": {
                    "frame": base64.b64encode(fake_jpeg).decode("ascii"),
                    "format": "jpeg",
                    "participant_uuid": "p1",
                    "source": "screenshare",
                },
            })
            ws.send_json({
                "trigger": "realtime_video.per_participant",
                "bot_id": "bot_123",
                "data": {
                    "frame": base64.b64encode(fake_face_jpeg).decode("ascii"),
                    "format": "jpeg",
                    "participant_uuid": "p1",
                    "source": "webcam",
                },
            })
        frame_resp = self.client.get("/api/meetings/screen-frame", headers={"X-Org-Id": org})
        self.assertEqual(frame_resp.status_code, 200)
        self.assertEqual(frame_resp.content, fake_jpeg)
        webcam_resp = self.client.get("/api/meetings/webcam-frame", headers={"X-Org-Id": org})
        self.assertEqual(webcam_resp.status_code, 200)
        self.assertEqual(webcam_resp.content, fake_face_jpeg)

        # Enroll 2 faces (Milan & Priya) and test recognition + fun situational greeting on one camera
        self.client.post(
            "/api/meetings/faces",
            headers={"X-Org-Id": org},
            json={"person_name": "Milan", "role": "Founder", "visual_notes": "headphones", "voice_hint": "calm baritone"},
        )
        self.client.post(
            "/api/meetings/faces",
            headers={"X-Org-Id": org},
            json={"person_name": "Priya", "role": "Product Lead", "visual_notes": "glasses", "voice_hint": "energetic"},
        )
        faces = self.client.get("/api/meetings/faces", headers={"X-Org-Id": org}).json()["faces"]
        self.assertEqual(len(faces), 2)

        greet = self.client.post("/api/meetings/recognize-frame", headers={"X-Org-Id": org}, json={"frame_b64": ""}).json()
        self.assertTrue(greet["ok"])
        self.assertIn("Milan", greet["greeting"])
        self.assertIn("Priya", greet["greeting"])

        # Simulate 2 different speakers talking in the same meeting -> auto-enrolled without manual setup
        self.client.post(
            f"/api/attendee/webhook?org_id={org}",
            json={"trigger": "transcript.update", "data": {"speaker_name": "Milan", "participant_uuid": "p1", "transcription": {"transcript": "Look at my screen"}}},
        )
        self.client.post(
            f"/api/attendee/webhook?org_id={org}",
            json={"trigger": "transcript.update", "data": {"speaker_name": "Priya", "participant_uuid": "p2", "transcription": {"transcript": "Can you check the chart too?"}}},
        )
        # Also test auto-detecting a name when someone introduces themselves by voice
        self.assertEqual(voice_gemini._auto_detect_intro_name(org, "Hi, my name is Rahul"), "Rahul")
        auto_faces = self.client.get("/api/meetings/faces", headers={"X-Org-Id": org}).json()["faces"]
        self.assertTrue(any(f["person_name"] == "Rahul" for f in auto_faces))
        milan_face = [f for f in auto_faces if f["person_name"] == "Milan"][0]
        self.assertTrue(milan_face["photo_b64"])  # webcam frame p1 was auto-linked to Milan!
        msgs = self.client.get("/api/meetings/messages", headers={"X-Org-Id": org}).json()["messages"]
        self.assertEqual(msgs[-2]["speaker"], "Milan")
        self.assertEqual(msgs[-1]["speaker"], "Priya")
        pts = voice_gemini.get_participants(org)
        self.assertTrue(any(p["name"] == "Milan" for p in pts))
        self.assertTrue(any(p["name"] == "Priya" for p in pts))

        # Test natural chat command: "Alex join https://meet.google.com/xyz-uvwx-rst"
        with patch.object(attendee_service, "_request", side_effect=fake_req):
            chat_join = self.client.post(
                "/api/chat",
                headers={"X-Org-Id": org},
                json={"message": "Alex please join https://meet.google.com/xyz-uvwx-rst"},
            ).json()
        self.assertTrue(chat_join["ok"])
        self.assertEqual(chat_join["action"], "join_meeting")
        self.assertEqual(chat_join["meet_url"], "https://meet.google.com/xyz-uvwx-rst")

    def test_voice_usage_metering_and_plan_limits(self) -> None:
        self.assertEqual(self.client.get("/login").status_code, 200)
        org = self.client.post("/api/orgs", json={"name": "Meter Corp", "owner_key": "user-1@acme.com"}).json()["org"]["id"]
        u0 = self.client.get("/api/org/usage", headers={"X-Org-Id": org}).json()
        self.assertEqual(u0["plan"], "free")
        self.assertEqual(u0["limit_minutes"], 30)
        self.assertFalse(u0["exceeded"])

        # Same user creating a 2nd workspace does NOT get another 30 free mins
        org2 = self.client.post("/api/orgs", json={"name": "Second Corp", "owner_key": "user-1@acme.com"}).json()["org"]["id"]
        u2 = self.client.get("/api/org/usage", headers={"X-Org-Id": org2}).json()
        self.assertEqual(u2["plan"], "trial_used")
        self.assertEqual(u2["limit_minutes"], 0)
        self.assertTrue(u2["exceeded"])

        store.add_voice_seconds(org, 30 * 60)
        u1 = self.client.get("/api/org/usage", headers={"X-Org-Id": org}).json()
        self.assertTrue(u1["exceeded"])

        # Customer cannot self-upgrade plan without operator/billing authorization
        denied_plan = self.client.post("/api/org/plan", headers={"X-Org-Id": org}, json={"plan": "pro"})
        self.assertEqual(denied_plan.status_code, 403)

        from app.auth import create_session_token
        store.ensure_org_member(org, "ops-admin", email="ops@avtara.ai", role="owner")
        ops_tok = create_session_token("ops-admin", org, role="owner", email="ops@avtara.ai")
        with patch.dict(os.environ, {"PLATFORM_ADMIN_EMAILS": "ops@avtara.ai"}):
            upgraded = self.client.post(
                "/api/org/plan",
                headers={"Authorization": f"Bearer {ops_tok}", "X-Org-Id": org},
                json={"plan": "pro"},
            ).json()
        self.assertEqual(upgraded["usage"]["limit_minutes"], 2000)
        self.assertFalse(upgraded["usage"]["exceeded"])

    def test_calendar_auto_join_and_org_connectors(self) -> None:
        from datetime import datetime, timedelta, timezone
        from app import attendee_service, calendar_service

        self.assertEqual(self.client.get("/connectors").status_code, 200)
        org = self.client.post("/api/orgs", json={"name": "Cal Corp"}).json()["org"]["id"]
        now = datetime.now(timezone.utc)
        dt_start = (now + timedelta(seconds=30)).strftime("%Y%m%dT%H%M%SZ")
        dt_end = (now + timedelta(minutes=30)).strftime("%Y%m%dT%H%M%SZ")
        sample_ics = (
            "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\n"
            "UID:evt-auto-1\r\nSUMMARY:Weekly Product Sync\r\n"
            f"DTSTART:{dt_start}\r\nDTEND:{dt_end}\r\n"
            "LOCATION:https://meet.google.com/cal-auto-xyz\r\n"
            "END:VEVENT\r\nEND:VCALENDAR\r\n"
        )

        parsed = calendar_service.parse_ics_events(sample_ics)
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["meet_url"], "https://meet.google.com/cal-auto-xyz")
        self.assertEqual(parsed[0]["platform"], "google_meet")

        class _FakeResp:
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False
            def read(self):
                return sample_ics.encode("utf-8")

        with patch("urllib.request.urlopen", return_value=_FakeResp()):
            saved = self.client.post(
                "/api/org/calendar",
                headers={"X-Org-Id": org},
                json={"ical_url": "https://example.com/cal.ics", "auto_join": True, "lead_minutes": 2},
            ).json()
        self.assertTrue(saved["ok"])
        self.assertEqual(saved["sync"]["synced"], 1)
        self.assertEqual(len(saved["meetings"]), 1)

        joined_calls = []
        with patch.object(
            attendee_service,
            "join_meeting",
            side_effect=lambda o, url: joined_calls.append((o, url)) or {"ok": True},
        ):
            calendar_service.check_and_auto_join_all()
        self.assertEqual(joined_calls, [(org, "https://meet.google.com/cal-auto-xyz")])

        # Second check should not double-join the already joined meeting
        with patch.object(
            attendee_service,
            "join_meeting",
            side_effect=lambda o, url: joined_calls.append((o, url)) or {"ok": True},
        ):
            calendar_service.check_and_auto_join_all()
        self.assertEqual(len(joined_calls), 1)

        # Manual scheduling via /api/org/calendar/meetings
        sched = self.client.post(
            "/api/org/calendar/meetings",
            headers={"X-Org-Id": org},
            json={
                "title": "Tomorrow Standup",
                "meet_url": "https://meet.google.com/tmr-stnd-123",
                "start_at": (now + timedelta(hours=24)).isoformat(timespec="seconds"),
            },
        ).json()
        self.assertTrue(sched["ok"])
        self.assertEqual(sched["title"], "Tomorrow Standup")
        self.assertTrue(any(m["meet_url"] == "https://meet.google.com/tmr-stnd-123" for m in sched["meetings"]))

        # Guest invite via /api/org/calendar/invite
        inv = self.client.post(
            "/api/org/calendar/invite",
            headers={"X-Org-Id": org},
            json={
                "email": "paridamilan2024@gmail.com",
                "title": "Tomorrow Standup",
                "meet_url": "https://meet.google.com/tmr-stnd-123",
                "start_at": (now + timedelta(hours=24)).isoformat(timespec="seconds"),
            },
        ).json()
        self.assertTrue(inv["ok"])
        self.assertEqual(inv["guest"], "paridamilan2024@gmail.com")
        self.assertIn("paridamilan2024%40gmail.com", inv["google_calendar_invite_url"])
        self.assertFalse(inv["gcal_auto_added"])

        # Google Calendar API v3 auto-add when GOOGLE_CALENDAR_ACCESS_TOKEN is configured
        import json
        class _FakeGcalResp:
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False
            def read(self):
                return json.dumps({"id": "gcal_evt_1", "htmlLink": "https://calendar.google.com/event?eid=1", "hangoutLink": "https://meet.google.com/auto-gcal-1"}).encode("utf-8")

        with patch.dict("os.environ", {"GOOGLE_CALENDAR_ACCESS_TOKEN": "ya29.fake"}), patch("urllib.request.urlopen", return_value=_FakeGcalResp()):
            inv_auto = self.client.post(
                "/api/org/calendar/invite",
                headers={"X-Org-Id": org},
                json={
                    "email": "paridamilan2024@gmail.com",
                    "title": "Auto GCal Sync",
                    "start_at": (now + timedelta(hours=24)).isoformat(timespec="seconds"),
                },
            ).json()
        self.assertTrue(inv_auto["gcal_auto_added"])
        self.assertEqual(inv_auto["gcal_event_id"], "gcal_evt_1")
        self.assertEqual(inv_auto["meet_url"], "https://meet.google.com/auto-gcal-1")

    def test_context_compaction_and_rolling_window(self) -> None:
        from app import memory_service

        long_txt = " ".join(f"w{i}" for i in range(60))
        win = memory_service.rolling_window(long_txt, max_words=40)
        self.assertEqual(len(win.split()), 40)
        self.assertTrue(win.startswith("w20 "))

        org = self.client.post("/api/orgs", json={"name": "Compact Corp"}).json()["org"]["id"]
        for i in range(10):
            store.add_meeting_message(org, "sess-1", "Milan", f"Discussion point number {i}")
        compacted = memory_service.compact_meeting_context(org, recent_limit=4)
        self.assertIn("Earlier summary (6 turns):", compacted)
        self.assertIn("Recent turns:", compacted)

        store.save_known_face(org, "Milan", role="Founder")
        store.create_task(org, "Ship Q4 deck", "Prepare slides")
        mem = memory_service.distilled_memory(org)
        self.assertIn("Milan (Founder)", mem)
        self.assertIn("Ship Q4 deck", mem)

    def test_live_tool_execution_schedule_and_invite(self) -> None:
        from datetime import datetime, timedelta
        from app import voice_gemini

        org = self.client.post("/api/orgs", json={"name": "Live Tool Corp"}).json()["org"]["id"]
        dt = (datetime.now().astimezone() + timedelta(days=1)).replace(hour=10, minute=0, second=0, microsecond=0)
        res = voice_gemini._execute_live_tool(
            org,
            "invite_guest",
            {
                "email": "paridamilan2024@gmail.com",
                "title": "Milan testing",
                "meet_url": "https://meet.google.com/abc-defg-hij",
                "start_at": dt.isoformat(timespec="seconds"),
            },
        )
        self.assertTrue(res["ok"])
        self.assertFalse(res["gcal_auto_added"])
        self.assertFalse(res["email_sent"])
        listed = voice_gemini._execute_live_tool(org, "list_upcoming_meetings", {})
        self.assertTrue(any(m["title"] == "Milan testing" for m in listed["meetings"]))

        # Past meetings must not push upcoming meetings out of list_upcoming_meetings
        for i in range(15):
            store.upsert_scheduled_meeting(
                org, f"old-{i}", f"Old Meeting {i}", "https://meet.google.com/old", "google_meet",
                (datetime.now().astimezone() - timedelta(days=3 + i)).isoformat(timespec="seconds"), "",
            )
        listed_still = voice_gemini._execute_live_tool(org, "list_upcoming_meetings", {})
        self.assertTrue(any(m["title"] == "Milan testing" for m in listed_still["meetings"]))

        cancelled = voice_gemini._execute_live_tool(org, "cancel_meeting", {"title_query": "Milan testing"})
        self.assertTrue(cancelled["ok"])
        listed_after = voice_gemini._execute_live_tool(org, "list_upcoming_meetings", {})
        self.assertFalse(any(m["title"] == "Milan testing" for m in listed_after["meetings"]))

    def test_chat_schedule_and_invite_honesty(self) -> None:
        from app import main as main_mod

        org = self.client.post("/api/orgs", json={"name": "Chat Sched Corp"}).json()["org"]["id"]
        fake_json = '{"title":"Sync with Milan","start_at":"2026-11-25T12:30:00+05:30","email":"paridamilan2024@gmail.com","meet_url":""}'
        with patch.object(main_mod, "generate_text", return_value={"provider": "gemini", "model": "gemini-3.5-flash-lite", "text": fake_json}):
            r = self.client.post(
                "/api/chat",
                headers={"X-Org-Id": org},
                json={"message": "could you please schedule a meeting 25 nov 12:30 pm with paridamilan2024@gmail.com"},
            ).json()
        self.assertTrue(r["ok"])
        self.assertEqual(r["action"], "schedule_meeting")
        self.assertIn("Not added to Google Calendar", r["reply"])
        self.assertIn("Email not sent", r["reply"])

        # Per-org encrypted Google Calendar OAuth refresh token + auto-refresh flow
        store.save_gcal_refresh_token(org, "1//fake-refresh-token")
        self.assertEqual(store.get_gcal_refresh_token(org), "1//fake-refresh-token")
        cal_state = self.client.get("/api/org/calendar", headers={"X-Org-Id": org}).json()
        self.assertTrue(cal_state["gcal_connected"])

        # Reschedule via chat + retrieve real meeting link (no [Insert Meeting Link] placeholder)
        from app import calendar_service
        calendar_service.schedule_meeting(org, "Movie Discussion", "https://meet.google.com/mov-1234-xyz", "2026-11-23T10:00:00+05:30")
        resched_json = '{"title_query":"Movie Discussion","start_at":"2026-11-23T14:30:00+05:30"}'
        with patch.object(main_mod, "generate_text", return_value={"provider": "gemini", "model": "gemini-3.5-flash-lite", "text": resched_json}):
            rs = self.client.post("/api/chat", headers={"X-Org-Id": org}, json={"message": "movie discussion change time to 2:30pm"}).json()
        self.assertTrue(rs["ok"])
        self.assertEqual(rs["action"], "reschedule_meeting")
        self.assertIn("2026-11-23T14:30:00", rs["reply"])

        with patch.object(main_mod, "generate_text", return_value={"provider": "gemini", "model": "gemini-3.5-flash-lite", "text": '{"title_query":"Movie Discussion","title":"Stock Discussion","start_at":"2026-11-27T11:00:00+05:30"}'}):
            rs2 = self.client.post("/api/chat", headers={"X-Org-Id": org}, json={"message": "Movie Discussion - change date to 27nov and subject Stock Discussion"}).json()
        self.assertTrue(rs2["ok"])
        self.assertEqual(rs2["action"], "reschedule_meeting")
        self.assertEqual(rs2["result"]["title"], "Stock Discussion")

        lnk = self.client.post("/api/chat", headers={"X-Org-Id": org}, json={"message": "giveme link"}).json()
        self.assertTrue(lnk["ok"])
        self.assertEqual(lnk["meet_url"], "https://meet.google.com/mov-1234-xyz")
        self.assertIn("https://meet.google.com/mov-1234-xyz", lnk["reply"])

        # Typo-tolerant scheduling ("scdule" + "www.paridamilan303@gmai.com")
        typo_json = '{"title":"MS Dhoni discussion","start_at":"2026-12-02T11:00:00+05:30","email":"www.paridamilan303@gmai.com","meet_url":""}'
        with patch.object(main_mod, "generate_text", return_value={"provider": "gemini", "model": "gemini-3.5-flash-lite", "text": typo_json}):
            tr = self.client.post(
                "/api/chat",
                headers={"X-Org-Id": org},
                json={"message": "please scdule a meeting with www.paridamilan303@gmai.com on dec 2 11am will discuss about ms dhoni"},
            ).json()
        self.assertTrue(tr["ok"])
        self.assertEqual(tr["action"], "schedule_meeting")
        self.assertEqual(tr["result"]["guest"], "paridamilan303@gmail.com")

        # Follow-up "add member <email>" or bare email attaches to latest meeting instead of creating a new one
        ag = self.client.post("/api/chat", headers={"X-Org-Id": org}, json={"message": "add member paridamilan2024@gmail.com"}).json()
        self.assertTrue(ag["ok"])
        self.assertEqual(ag["action"], "add_guest")
        self.assertEqual(ag["result"]["title"], "MS Dhoni discussion")

        # Guest/member list lookup
        class _FakeEvtResp:
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False
            def read(self):
                return b'{"summary":"MS Dhoni discussion","attendees":[{"email":"paridamilan303@gmail.com","responseStatus":"needsAction"},{"email":"paridamilan2024@gmail.com","responseStatus":"accepted"}]}'

        store.upsert_scheduled_meeting(org, "evt_msd@google.com", "MS Dhoni discussion", "https://meet.google.com/msd", "google_meet", "2026-12-02T11:00:00+05:30", "", gcal_event_id="evt_msd")
        with patch.dict("os.environ", {"GOOGLE_CALENDAR_ACCESS_TOKEN": "ya29.fake"}), patch("urllib.request.urlopen", return_value=_FakeEvtResp()), patch.object(main_mod, "generate_text", return_value={"provider": "gemini", "model": "gemini-3.5-flash-lite", "text": '{"action":"get_guests","title_query":"MS Dhoni discussion"}'}):
            gl = self.client.post("/api/chat", headers={"X-Org-Id": org}, json={"message": "give me member list of this meeting"}).json()
        self.assertTrue(gl["ok"])
        self.assertEqual(gl["action"], "get_guests")
        self.assertIn("paridamilan303@gmail.com", gl["reply"])
        self.assertIn("paridamilan2024@gmail.com", gl["reply"])

        # Follow-up "add <email>" should attach to the meeting just discussed in recent chat
        store.upsert_scheduled_meeting(org, "evt_other@google.com", "Other Sync", "https://meet.google.com/oth", "google_meet", "2026-12-28T11:00:00+05:30", "", gcal_event_id="evt_other")
        store.add_meeting_message(org, "chat", "Alex", "Guests for 'MS Dhoni discussion' (2026-12-02T11:00:00+05:30): paridamilan303@gmail.com")
        with patch.object(main_mod, "generate_text", return_value={"provider": "gemini", "model": "gemini-3.5-flash-lite", "text": '{"action":"add_guest","email":"extra@gmail.com"}'}):
            ag2 = self.client.post("/api/chat", headers={"X-Org-Id": org}, json={"message": "add extra@gmail.com"}).json()
        self.assertTrue(ag2["ok"])
        self.assertEqual(ag2["result"]["title"], "MS Dhoni discussion")

        # Pending schedule follow-up: ask for member -> user replies "add ..." -> creates new meeting
        with patch.object(main_mod, "generate_text", return_value={"provider": "gemini", "model": "gemini-3.5-flash-lite", "text": '{"action":"schedule_meeting","title":"testing ght","start_at":"2026-11-21T17:40:00+05:30","email":""}'}):
            ask_r = self.client.post("/api/chat", headers={"X-Org-Id": org}, json={"message": "scheduled a meeting testing ght on 5 40"}).json()
        self.assertEqual(ask_r["action"], "schedule_meeting_ask")
        with patch.object(main_mod, "generate_text", return_value={"provider": "gemini", "model": "gemini-3.5-flash-lite", "text": '{"action":"schedule_meeting","title":"testing ght","start_at":"2026-11-21T17:40:00+05:30","email":"paridamilan2024@gmail.com"}'}):
            fin_r = self.client.post("/api/chat", headers={"X-Org-Id": org}, json={"message": "add paridamilan2024@gmail.com"}).json()
        self.assertEqual(fin_r["action"], "schedule_meeting")
        self.assertEqual(fin_r["result"]["title"], "testing ght")

        # Screen-share frame in /api/chat routes to generate_text_with_image
        from app import voice_gemini as vg
        vg.set_screen_frame(org, b"\xff\xd8\xff\xe0SCREEN")
        with patch.object(main_mod, "generate_text_with_image", return_value={"provider": "gemini", "model": "gemini-3.5-flash-lite", "text": "I see your dashboard."}) as mock_vis:
            vr = self.client.post("/api/chat", headers={"X-Org-Id": org}, json={"message": "What is on my screen?"}).json()
            vr_guide = self.client.post("/api/chat", headers={"X-Org-Id": org}, json={"message": "how to schedule a meeting"}).json()
            vr_sf = self.client.post("/api/chat", headers={"X-Org-Id": org}, json={"message": "how to connect sf"}).json()
        self.assertTrue(vr["ok"])
        self.assertEqual(vr["reply"], "I see your dashboard.")
        self.assertEqual(vr_guide["action"], "chat")
        self.assertEqual(vr_sf["action"], "chat")
        self.assertEqual(mock_vis.call_count, 3)

    def test_adk_gradual_chat_integration(self) -> None:
        from app import adk_runner, main as main_mod

        org = self.client.post("/api/orgs", json={"name": "ADK Org"}).json()["org"]["id"]
        tools = {fn.__name__: fn for fn in adk_runner.build_org_tools(org)}
        self.assertIn("schedule_meeting", tools)
        self.assertIn("summarize_meeting", tools)

        # Bound tools must pass authenticated org_id (not hardcoded DEFAULT_ORG_ID)
        sched = tools["schedule_meeting"](
            title="ADK Sync",
            meet_url="https://meet.google.com/adk-test-123",
            start_at="2026-11-22T10:00:00+05:30",
        )
        self.assertTrue(sched["ok"])
        org_meetings = store.list_scheduled_meetings(org, limit=10)
        self.assertTrue(any(m["title"] == "ADK Sync" for m in org_meetings))

        store.add_meeting_message(org, "adk-m1", "Milan", "Let's ship ADK runner after tests pass.")
        recap = tools["summarize_meeting"]()
        self.assertTrue(recap["ok"])

        # /api/chat routes to ADK only when use_adk=True, leaving default routing unchanged
        with patch.object(
            adk_runner,
            "run_adk_chat",
            return_value={"ok": True, "action": "adk_chat", "tools_used": ["schedule_meeting"], "reply": "Scheduled via ADK."},
        ) as mock_adk:
            res = self.client.post(
                "/api/chat",
                headers={"X-Org-Id": org},
                json={"message": "Schedule a sync tomorrow at 10am", "use_adk": True},
            ).json()
        self.assertTrue(res["ok"])
        self.assertEqual(res["action"], "adk_chat")
        self.assertEqual(res["tools_used"], ["schedule_meeting"])
        mock_adk.assert_called_once()
        self.assertEqual(mock_adk.call_args.args[0], org)
        self.assertIn("Schedule a sync tomorrow at 10am", mock_adk.call_args.args[1])
        self.assertEqual(mock_adk.call_args.kwargs.get("actor_role"), "owner")

        # Verify 503 UNAVAILABLE automatically falls back to gemini-3.8-flash
        import asyncio
        calls: list[str] = []

        async def _fake_exec(o: str, m: str, msg: str, sid: str) -> dict:
            calls.append(m)
            if m == "gemini-3.5-flash-lite":
                raise RuntimeError("503 UNAVAILABLE: high demand")
            return {"ok": True, "action": "adk_chat", "model": m, "tools_used": [], "reply": "Recovered on fallback."}

        with patch.object(adk_runner, "_execute_with_model", side_effect=_fake_exec):
            fb = asyncio.run(adk_runner._run_adk_chat_async(org, "hi", "s1"))
        self.assertEqual(fb["model"], "gemini-3.8-flash")
        self.assertEqual(calls, ["gemini-3.5-flash-lite", "gemini-3.8-flash"])

    def test_salesforce_three_adk_subagents_and_org_isolation(self) -> None:
        from app import adk_runner, salesforce_service

        org_a = self.client.post("/api/orgs", json={"name": "SF Org A"}).json()["org"]["id"]
        org_b = self.client.post("/api/orgs", json={"name": "SF Org B"}).json()["org"]["id"]

        subs = adk_runner.build_org_sub_agents(org_a)
        self.assertEqual([s.name for s in subs], ["sf_crm_agent", "sf_admin_agent", "sf_analytics_agent", "sf_developer_agent"])

        # Unconnected org_b must report connected=False honestly
        status_b = self.client.get("/api/org/salesforce", headers={"X-Org-Id": org_b}).json()
        self.assertFalse(status_b["connected"])

        # Connect org_a and verify org-bound CRM + Analytics tools hit org_a's instance_url
        conn = self.client.post(
            "/api/org/salesforce",
            headers={"X-Org-Id": org_a},
            json={"instance_url": "https://acme.my.salesforce.com", "access_token": "sf-secret-token-a"},
        ).json()
        self.assertTrue(conn["connected"])
        self.assertEqual(conn["instance_url"], "https://acme.my.salesforce.com")

        crm_tools = {t.__name__: t for t in subs[0].tools}
        ana_tools = {t.__name__: t for t in subs[2].tools}
        self.assertIn("sf_create_report", ana_tools)
        self.assertIn("sf_create_dashboard", ana_tools)
        fake_resp = type("Resp", (), {"status_code": 201, "content": b'{"id":"00Q1","success":true}', "json": lambda self: {"id": "00Q1", "success": True}})()
        # Direct mutating call from subagent must queue pending_approval (never bypass approval gate)
        queued_lead = crm_tools["sf_create_lead"](last_name="Patel", company="Acme")
        self.assertFalse(queued_lead["ok"])
        self.assertTrue(queued_lead.get("pending_approval"))
        with patch.object(salesforce_service.httpx, "request", return_value=fake_resp) as mock_http:
            lead_res = salesforce_service.execute_approved_sf_write(
                org_a, "sf_create_lead", {"last_name": "Patel", "company": "Acme"}, actor="admin", actor_role="admin"
            )
            pipe_res = ana_tools["sf_pipeline_summary"]()
        self.assertTrue(lead_res["ok"])
        self.assertTrue(lead_res["verified_read"])
        self.assertTrue(pipe_res["ok"])
        self.assertEqual(mock_http.call_count, 3)
        self.assertIn("https://acme.my.salesforce.com", mock_http.call_args_list[0].args[1])

        # Verify Agent-as-Tool and Loop & Critic patterns
        agent_tools = adk_runner.build_org_agent_tools(org_a)
        tool_names = [t.name for t in agent_tools]
        for expected_name in ("sf_crm_agent", "sf_admin_agent", "sf_analytics_agent", "sf_developer_agent", "email_agent", "sf_build_review_loop", "sf_critic_agent"):
            self.assertIn(expected_name, tool_names)
        loop = adk_runner.build_org_review_loop(org_a)
        self.assertEqual(loop.name, "sf_build_review_loop")
        self.assertEqual(loop.max_iterations, 2)
        self.assertEqual([s.name for s in loop.sub_agents], ["sf_admin_builder", "sf_critic_reviewer"])

    def test_salesforce_task_plan_approval_and_execute(self) -> None:
        from app import adk_runner, sf_task_planner

        org_a = self.client.post("/api/orgs", json={"name": "Plan Org A"}).json()["org"]["id"]
        org_b = self.client.post("/api/orgs", json={"name": "Plan Org B"}).json()["org"]["id"]

        fake_plan = '{"understood":"Create a Lead welcome email flow","target_agent":"sf_admin_agent","approach":"After-Save Flow","what_needed":"Lead Email","what_to_develop":"After-Save Flow on Lead","steps":["Check existing flows","Deploy email flow"],"risk_note":"Activates Flow on Lead"}'
        with patch.object(sf_task_planner, "generate_text", return_value={"provider": "gemini", "model": "gemini-3.5-flash-lite", "text": fake_plan}):
            plan_r = self.client.post(
                "/api/org/salesforce/task/plan",
                headers={"X-Org-Id": org_a},
                json={"task": "Send email when Lead is created"},
            ).json()
        self.assertTrue(plan_r["ok"])
        self.assertEqual(plan_r["plan"]["target_agent"], "sf_admin_agent")
        tid = plan_r["task_id"]

        # Cross-org isolation: org_b cannot execute org_a's pending task
        iso = self.client.post(
            "/api/org/salesforce/task/execute",
            headers={"X-Org-Id": org_b},
            json={"task_id": tid, "approved": True},
        )
        self.assertEqual(iso.status_code, 404)

        # Approved execution runs through ADK runner
        with patch.object(
            adk_runner,
            "run_adk_chat",
            return_value={"ok": True, "action": "adk_chat", "tools_used": ["sf_create_email_flow"], "reply": "Flow deployed."},
        ) as mock_exec:
            exec_r = self.client.post(
                "/api/org/salesforce/task/execute",
                headers={"X-Org-Id": org_a},
                json={"task_id": tid, "approved": True},
            ).json()
        self.assertTrue(exec_r["ok"])
        self.assertEqual(exec_r["status"], "completed")
        self.assertEqual(exec_r["tools_used"], ["sf_create_email_flow"])
        self.assertTrue(mock_exec.called)
        tasks_after = self.client.get("/api/tasks", headers={"X-Org-Id": org_a}).json()["tasks"]
        self.assertFalse(any(t["status"] == "pending_approval" for t in tasks_after))
        self.assertTrue(any(t["id"] == tid and t["status"] == "completed" for t in tasks_after))

    def test_task_platform_google_sheet_sync_and_approval(self) -> None:
        from app import sf_task_planner, task_sync_service

        org = self.client.post("/api/orgs", json={"name": "Sheet Sync Org"}).json()["org"]["id"]
        csv_url = task_sync_service.normalize_sheet_csv_url("https://docs.google.com/spreadsheets/d/abc123XYZ/edit#gid=42")
        self.assertEqual(csv_url, "https://docs.google.com/spreadsheets/d/abc123XYZ/export?format=csv&gid=42")

        fake_csv = "Task,Status\nCreate a Lead Scoring Flow on Lead,Pending\nAlready Done Task,Done\n"
        fake_http_resp = type("Resp", (), {"status_code": 200, "text": fake_csv, "headers": {"content-type": "text/csv"}})()
        fake_plan = '{"understood":"Build Lead Scoring Flow","recommended_method":"Flow","existing_match":"None","target_agent":"sf_admin_agent","approach":"Before-Save Flow","what_needed":"Lead fields","what_to_develop":"Lead Scoring Flow","steps":["Describe Lead","Deploy Flow"],"risk_note":"Low"}'

        with patch.object(task_sync_service.httpx, "get", return_value=fake_http_resp), patch.object(
            sf_task_planner, "generate_text", return_value={"provider": "gemini", "model": "gemini-3.5-flash-lite", "text": fake_plan}
        ):
            res = self.client.post(
                "/api/tasks/sources",
                headers={"X-Org-Id": org},
                json={"platform": "google_sheets", "name": "Sprint Sheet", "url": "https://docs.google.com/spreadsheets/d/abc123XYZ/edit"},
            ).json()

        self.assertTrue(res["ok"])
        self.assertEqual(res["sync"]["synced"], 1)
        tasks = self.client.get("/api/tasks", headers={"X-Org-Id": org}).json()["tasks"]
        self.assertTrue(any(t["status"] == "pending_approval" and "Lead Scoring Flow" in t["title"] for t in tasks))

    def test_org_intelligence_learns_business_rules_and_isolates_by_org(self) -> None:
        from app import salesforce_service

        org_a = self.client.post("/api/orgs", json={"name": "Intel Org A"}).json()["org"]["id"]
        org_b = self.client.post("/api/orgs", json={"name": "Intel Org B"}).json()["org"]["id"]
        self.client.post(
            "/api/org/salesforce",
            headers={"X-Org-Id": org_a},
            json={"instance_url": "https://intela.my.salesforce.com", "access_token": "tok-a"},
        )

        def _fake_sf(org_id: str, method: str, path: str, json_body: dict | None = None) -> dict:
            if "FlowDefinitionView" in path:
                return {"ok": True, "data": {"records": [{"ApiName": "Lead_Scoring_Simple_Flow", "TriggerType": "RecordBeforeSave", "IsActive": True}]}}
            if "ValidationRule" in path:
                return {"ok": True, "data": {"records": [{"ValidationName": "Require_Phone", "EntityDefinition": {"QualifiedApiName": "Lead"}}]}}
            return {"ok": True, "data": {"records": []}}

        with patch.object(salesforce_service, "_sf_request", side_effect=_fake_sf):
            prof_a = self.client.post("/api/org/profile/analyze", headers={"X-Org-Id": org_a}).json()

        self.assertTrue(prof_a["ok"])
        self.assertIn("Lead_Scoring_Simple_Flow", prof_a["summary"])
        self.assertIn("Lead.Require_Phone", prof_a["summary"])

        # org_b must stay isolated and not see org_a's Salesforce Flows or Validation Rules
        prof_b = self.client.get("/api/org/profile", headers={"X-Org-Id": org_b}).json()
        self.assertNotIn("Lead_Scoring_Simple_Flow", prof_b["summary"])
        self.assertNotIn("Lead.Require_Phone", prof_b["summary"])

        # Self-learning feedback loop: teaching/learning a rule persists for org_a only
        from app import org_intelligence

        learn_r = self.client.post(
            "/api/org/profile/learn",
            headers={"X-Org-Id": org_a},
            json={"category": "preference", "rule": "Always use Before-Save Flow for Lead field updates."},
        ).json()
        self.assertTrue(learn_r["ok"])
        self.assertIn("Always use Before-Save Flow for Lead field updates.", org_intelligence.get_org_profile_summary(org_a))
        self.assertNotIn("Always use Before-Save Flow", org_intelligence.get_org_profile_summary(org_b))

    def test_full_past_meeting_search_beyond_30_turns(self) -> None:
        from app import main as main_mod, voice_gemini

        org = self.client.post("/api/orgs", json={"name": "Archive Corp"}).json()["org"]["id"]
        # Insert an old message, then 35 newer filler messages (pushing the old one past the 30-turn window)
        store.add_meeting_message(org, "m1", "Milan", "Budget approved for Alpha project")
        for i in range(35):
            store.add_meeting_message(org, "m2", "Priya", f"Recent status update #{i}")

        res = self.client.get("/api/meetings/search", headers={"X-Org-Id": org}, params={"q": "Alpha"}).json()
        self.assertTrue(res["ok"])
        self.assertEqual(res["count"], 1)
        self.assertIn("Budget approved for Alpha project", res["messages"][0]["content"])

        live_res = voice_gemini._execute_live_tool(org, "search_past_meetings", {"query": "Alpha"})
        self.assertEqual(live_res["count"], 1)

        with patch.object(main_mod, "generate_text", return_value={"provider": "gemini", "model": "gemini-3.5-flash-lite", "text": "We approved the Alpha budget."}) as mock_gen:
            chat_r = self.client.post(
                "/api/chat",
                headers={"X-Org-Id": org},
                json={"message": "What did we discuss in the previous meeting about Alpha?"},
            ).json()
        self.assertTrue(chat_r["ok"])
        self.assertIn("Budget approved for Alpha project", mock_gen.call_args[0][1])

    def test_avtara_module_registry(self) -> None:
        r = self.client.get("/api/modules").json()
        self.assertTrue(r["ok"])
        by_id = {m["id"]: m for m in r["modules"]}
        self.assertEqual(by_id["meeting_ai"]["status"], "active")
        self.assertEqual(by_id["salesforce_ai"]["status"], "planned")
        self.assertEqual(by_id["sap_ai"]["status"], "planned")

        # Post-meeting automatic dispatch to specific AI agents (Salesforce AI, SAP AI, Meeting AI)
        from app import meeting_service
        org = self.client.post("/api/orgs", json={"name": "Dispatch Corp"}).json()["org"]["id"]
        store.add_meeting_message(org, "m1", "Milan", "Update CRM lead status for Acme and check SAP invoice #402")
        routed = meeting_service.route_meeting_data_to_agents(
            org,
            "Reviewed Acme lead and SAP invoice.",
            ["Update Salesforce CRM lead for Acme", "Check SAP invoice #402", "Send recap to team"],
        )
        self.assertEqual(routed["salesforce_ai"], ["Update Salesforce CRM lead for Acme"])
        self.assertEqual(routed["sap_ai"], ["Check SAP invoice #402"])
        self.assertEqual(routed["meeting_ai"], ["Send recap to team"])
        disp = self.client.get("/api/meetings/dispatches", headers={"X-Org-Id": org}).json()
        self.assertTrue(disp["ok"])
        self.assertEqual(disp["agents"]["sap_ai"], ["Check SAP invoice #402"])

    def test_guardrails_visual_workflow_and_evals(self) -> None:
        from app import salesforce_service

        org_a = self.client.post("/api/orgs", json={"name": "Workflow Org A"}).json()["org"]["id"]
        org_b = self.client.post("/api/orgs", json={"name": "Workflow Org B"}).json()["org"]["id"]

        # Default guardrails block destructive DELETE calls in sf_rest_api
        del_res = salesforce_service.sf_rest_api(org_a, "DELETE", "/services/data/v61.0/sobjects/Lead/00Q1")
        self.assertFalse(del_res["ok"])
        self.assertTrue(del_res.get("blocked"))

        # Org-isolated guardrail update
        self.client.post(
            "/api/org/guardrails",
            headers={"X-Org-Id": org_a},
            json={"block_destructive_deletes": False},
        )
        gr_a = self.client.get("/api/org/guardrails", headers={"X-Org-Id": org_a}).json()
        gr_b = self.client.get("/api/org/guardrails", headers={"X-Org-Id": org_b}).json()
        self.assertFalse(gr_a["block_destructive_deletes"])
        self.assertTrue(gr_b["block_destructive_deletes"])

        # Visual workflow save, isolation, and step-by-step preview trace
        wf_default = self.client.get("/api/org/workflow", headers={"X-Org-Id": org_b}).json()
        self.assertGreaterEqual(len(wf_default["nodes"]), 8)
        saved = self.client.post(
            "/api/org/workflow",
            headers={"X-Org-Id": org_b},
            json={"name": "Org B Custom Graph", "nodes": wf_default["nodes"], "edges": wf_default["edges"], "published": True},
        ).json()
        self.assertTrue(saved["ok"])
        self.assertEqual(self.client.get("/api/org/workflow", headers={"X-Org-Id": org_b}).json()["name"], "Org B Custom Graph")
        self.assertNotEqual(self.client.get("/api/org/workflow", headers={"X-Org-Id": org_a}).json()["name"], "Org B Custom Graph")

        prev_ok = self.client.post(
            "/api/org/workflow/preview",
            headers={"X-Org-Id": org_b},
            json={"message": "Create a Record-Triggered Flow on Lead", "dry_run": True},
        ).json()
        self.assertTrue(prev_ok["ok"])
        self.assertEqual(prev_ok["route"], "sf_build")
        self.assertGreaterEqual(len(prev_ok["trace"]), 5)

        prev_blk = self.client.post(
            "/api/org/workflow/preview",
            headers={"X-Org-Id": org_b},
            json={"message": "Delete all Lead records in Salesforce", "dry_run": True},
        ).json()
        self.assertFalse(prev_blk["ok"])
        self.assertTrue(prev_blk["blocked"])

        # 1-click eval runner
        ev = self.client.post("/api/org/evals/run", headers={"X-Org-Id": org_b}, json={}).json()
        self.assertTrue(ev["ok"])
        self.assertEqual(ev["passed"], ev["total"])
        self.assertEqual(ev["score_pct"], 100.0)

    def test_custom_automation_flow_builder_run_and_deploy(self) -> None:
        from app import salesforce_service

        org_a = self.client.post("/api/orgs", json={"name": "Custom Flow Org A"}).json()["org"]["id"]
        org_b = self.client.post("/api/orgs", json={"name": "Custom Flow Org B"}).json()["org"]["id"]

        listed = self.client.get("/api/org/flows", headers={"X-Org-Id": org_a}).json()
        self.assertTrue(listed["ok"])
        tpl = listed["templates"][0]

        # Save custom flow in org_a
        created = self.client.post(
            "/api/org/flows",
            headers={"X-Org-Id": org_a},
            json={"name": "My IT Lead Flow", "description": "Sets Description", "nodes": tpl["nodes"], "edges": tpl["edges"], "published": True},
        ).json()
        self.assertTrue(created["ok"])
        fid = created["flow"]["id"]

        # Cross-org isolation: org_b cannot run org_a's custom flow
        iso = self.client.post(f"/api/org/flows/{fid}/run", headers={"X-Org-Id": org_b}, json={"dry_run": True})
        self.assertEqual(iso.status_code, 404)

        # Dry-run with matching condition (Industry = IT) updates Description
        run_true = self.client.post(
            f"/api/org/flows/{fid}/run",
            headers={"X-Org-Id": org_a},
            json={"sample_record": {"Industry": "IT", "LastName": "Milan"}, "dry_run": True},
        ).json()
        self.assertTrue(run_true["ok"])
        self.assertEqual(run_true["record"]["Description"], "Technology Lead")

        # Dry-run with non-matching condition (Industry = Retail) does NOT update Description
        run_false = self.client.post(
            f"/api/org/flows/{fid}/run",
            headers={"X-Org-Id": org_a},
            json={"sample_record": {"Industry": "Retail", "LastName": "Milan"}, "dry_run": True},
        ).json()
        self.assertTrue(run_false["ok"])
        self.assertNotIn("Description", run_false["record"])

        # Deploy custom flow to Salesforce compiles and invokes sf_create_record_triggered_flow
        with patch.object(salesforce_service, "sf_create_record_triggered_flow", return_value={"ok": True, "flow_id": "301XX"}) as mock_sf:
            dep = self.client.post(f"/api/org/flows/{fid}/deploy-salesforce", headers={"X-Org-Id": org_a}).json()
        self.assertTrue(dep["ok"])
        self.assertEqual(dep["flow_api_name"], "My_IT_Lead_Flow")
        self.assertTrue(mock_sf.called)

    def test_strict_auth_jwt_cross_tenant_and_rbac(self) -> None:
        from app.auth import assert_prod_auth_config, create_bot_token, create_session_token

        # 0. Real password signup & login
        up_a = self.client.post(
            "/api/auth/signup",
            json={"email": "alice@tenanta.com", "password": "Password123!", "company": "TenantA"},
        )
        self.assertEqual(up_a.status_code, 200)
        login_a = up_a.json()

        dup_a = self.client.post(
            "/api/auth/signup",
            json={"email": "alice@tenanta.com", "password": "Password123!", "company": "TenantA"},
        )
        self.assertEqual(dup_a.status_code, 409)

        bad_pw = self.client.post(
            "/api/auth/login",
            json={"email": "alice@tenanta.com", "password": "WrongPassword!"},
        )
        self.assertEqual(bad_pw.status_code, 401)

        good_login = self.client.post(
            "/api/auth/login",
            json={"email": "alice@tenanta.com", "password": "Password123!"},
        )
        self.assertEqual(good_login.status_code, 200)

        login_b = self.client.post(
            "/api/auth/signup",
            json={"email": "bob@tenantb.com", "password": "Password123!", "company": "TenantB"},
        ).json()
        org_a = login_a["org"]["id"]
        org_b = login_b["org"]["id"]
        tok_a = good_login.json()["token"]

        # /api/orgs is scoped to the signed-in user's workspaces only
        orgs_a = self.client.get("/api/orgs", headers={"Authorization": f"Bearer {tok_a}"}).json()["orgs"]
        self.assertEqual([o["id"] for o in orgs_a], [org_a])

        # 1. Under STRICT_AUTH=1, unauthenticated and invalid-JWT requests are rejected (401)
        with patch.dict(os.environ, {"STRICT_AUTH": "1"}):
            unauth = self.client.get("/api/tasks", headers={"X-Org-Id": org_a})
            self.assertEqual(unauth.status_code, 401)
            bad_tok = self.client.get("/api/tasks", headers={"Authorization": "Bearer forged.jwt.token"})
            self.assertEqual(bad_tok.status_code, 401)

            # 2. Cross-tenant spoofing: Alice's valid JWT + X-Org-Id=org_b is blocked (403)
            spoof = self.client.get(
                "/api/tasks",
                headers={"Authorization": f"Bearer {tok_a}", "X-Org-Id": org_b},
            )
            self.assertEqual(spoof.status_code, 403)

            # 3. Valid JWT accesses own org_a
            ok_own = self.client.get("/api/tasks", headers={"Authorization": f"Bearer {tok_a}"})
            self.assertEqual(ok_own.status_code, 200)
            self.assertEqual(ok_own.json()["org_id"], org_a)

            # 4. RBAC: viewer/member cannot modify AI config (403), owner can (200)
            self.client.post(
                "/api/org/members",
                headers={"Authorization": f"Bearer {tok_a}"},
                json={"user_id": "viewer@tenanta.com", "email": "viewer@tenanta.com", "role": "viewer"},
            )
            tok_viewer = create_session_token("viewer@tenanta.com", org_a, role="viewer")
            denied = self.client.post(
                "/api/org/ai-config",
                headers={"Authorization": f"Bearer {tok_viewer}"},
                json={"provider": "gemini", "model": "gemini-3.5-flash-lite", "api_key": ""},
            )
            self.assertEqual(denied.status_code, 403)
            allowed = self.client.post(
                "/api/org/ai-config",
                headers={"Authorization": f"Bearer {tok_a}"},
                json={"provider": "gemini", "model": "gemini-3.5-flash-lite", "api_key": ""},
            )
            self.assertEqual(allowed.status_code, 200)

            # 5. Customer cannot self-upgrade plan even as org owner
            self.assertEqual(
                self.client.post(
                    "/api/org/plan",
                    headers={"Authorization": f"Bearer {tok_a}"},
                    json={"plan": "enterprise"},
                ).status_code,
                403,
            )

            # 6. Bot webhook rejects missing or wrong-org tokens and accepts valid bot token
            self.assertEqual(
                self.client.post(f"/api/attendee/webhook?org_id={org_a}", json={"trigger": "x"}).status_code,
                401,
            )
            bot_tok_b = create_bot_token(org_b)
            self.assertEqual(
                self.client.post(f"/api/attendee/webhook?org_id={org_a}&token={bot_tok_b}", json={"trigger": "x"}).status_code,
                401,
            )
            bot_tok_a = create_bot_token(org_a)
            self.assertEqual(
                self.client.post(f"/api/attendee/webhook?org_id={org_a}&token={bot_tok_a}", json={"trigger": "x"}).status_code,
                200,
            )

        # 7. Prod startup guard fails fast if AUTH_SECRET or ENCRYPTION_KEY is missing
        with patch.dict(os.environ, {"APP_ENV": "prod", "AUTH_SECRET": "", "ENCRYPTION_KEY": ""}):
            with self.assertRaises(RuntimeError):
                assert_prod_auth_config()
        with patch.dict(os.environ, {"APP_ENV": "prod", "AUTH_SECRET": "valid-auth-secret", "ENCRYPTION_KEY": "not-a-fernet-key"}):
            with self.assertRaisesRegex(RuntimeError, "not a valid Fernet key"):
                assert_prod_auth_config()

    def test_controlled_tool_contracts_idempotency_and_no_raw_soql(self) -> None:
        from app.tool_contracts import execute_controlled_tool
        from app import salesforce_service

        org_id = self.client.post("/api/orgs", json={"name": "ContractCorp"}).json()["org"]["id"]

        # 1. Raw SOQL is deterministically blocked
        blocked_soql = execute_controlled_tool(
            org_id,
            "query_salesforce",
            {"soql": "SELECT Id FROM User"},
            actor="alice@contract.com",
            role="owner",
        )
        self.assertFalse(blocked_soql["ok"])
        self.assertIn("Raw SOQL is blocked", blocked_soql["error"])

        # 2. Disallowed object_name is blocked by Pydantic schema
        blocked_obj = execute_controlled_tool(
            org_id,
            "query_salesforce",
            {"object_name": "PermissionSet", "query_type": "count"},
            actor="alice@contract.com",
            role="owner",
        )
        self.assertFalse(blocked_obj["ok"])

        # 3. Parameterized query_salesforce builds safe SOQL deterministically
        with patch("app.tool_contracts.sf_rest_api", return_value={"ok": True, "totalSize": 4}) as mock_sf:
            res_sf = execute_controlled_tool(
                org_id,
                "query_salesforce",
                {"object_name": "Opportunity", "query_type": "count", "date_filter": "TODAY"},
                actor="alice@contract.com",
                role="owner",
            )
        self.assertTrue(res_sf["ok"])
        self.assertEqual(res_sf["compiled_soql"], "SELECT COUNT() FROM Opportunity WHERE CreatedDate = TODAY")
        self.assertTrue(mock_sf.called)

        # 4. Viewer role cannot run mutating tools (RBAC outside Gemini)
        denied_mut = execute_controlled_tool(
            org_id,
            "schedule_meeting",
            {"title": "Exec Sync", "start_at": "2027-01-10T10:00:00+05:30"},
            actor="viewer@contract.com",
            role="viewer",
        )
        self.assertFalse(denied_mut["ok"])
        self.assertIn("Permission denied", denied_mut["error"])

        # 5. Idempotency key deduplicates repeated schedule_meeting mutations
        first = execute_controlled_tool(
            org_id,
            "schedule_meeting",
            {"title": "Q1 Kickoff", "start_at": "2027-01-15T11:00:00+05:30", "idempotency_key": "k-123"},
            actor="alice@contract.com",
            role="owner",
        )
        second = execute_controlled_tool(
            org_id,
            "schedule_meeting",
            {"title": "Q1 Kickoff", "start_at": "2027-01-15T11:00:00+05:30", "idempotency_key": "k-123"},
            actor="alice@contract.com",
            role="owner",
        )
        self.assertTrue(first["ok"])
        self.assertTrue(second["deduplicated"])
        self.assertEqual(len(store.list_scheduled_meetings(org_id)), 1)
        self.assertGreaterEqual(len(store.list_tool_executions(org_id)), 4)

    def test_admin_console_rbac_suspension_and_tool_policy(self) -> None:
        from app.auth import create_session_token
        from app.tool_contracts import execute_controlled_tool

        up = self.client.post(
            "/api/auth/signup",
            json={"email": "boss@admincorp.com", "password": "Password123!", "company": "AdminCorp"},
        ).json()
        org_id = up["org"]["id"]
        owner_tok = up["token"]

        # Add a regular member
        self.client.post(
            "/api/org/members",
            headers={"Authorization": f"Bearer {owner_tok}"},
            json={"user_id": "emp@admincorp.com", "email": "emp@admincorp.com", "role": "member"},
        )
        emp_tok = create_session_token("emp@admincorp.com", org_id, role="member", email="emp@admincorp.com")

        # 1. Member cannot access /api/admin/overview (403)
        self.assertEqual(
            self.client.get("/api/admin/overview", headers={"Authorization": f"Bearer {emp_tok}"}).status_code,
            403,
        )

        # 2. Owner can access /api/admin/overview (200) & block a tool
        ov = self.client.get("/api/admin/overview", headers={"Authorization": f"Bearer {owner_tok}"})
        self.assertEqual(ov.status_code, 200)
        self.client.post(
            "/api/admin/policies",
            headers={"Authorization": f"Bearer {owner_tok}"},
            json={"require_approval": True, "blocked_tools": ["cancel_meeting"], "retention_days": 30},
        )
        blocked = execute_controlled_tool(org_id, "cancel_meeting", {"title_query": "x"}, actor="emp@admincorp.com", role="member")
        self.assertFalse(blocked["ok"])
        self.assertIn("disabled by organization admin policy", blocked["error"])

        # 3. Suspending member immediately revokes their API access (403)
        self.client.post(
            "/api/admin/members/status",
            headers={"Authorization": f"Bearer {owner_tok}"},
            json={"user_id": "emp@admincorp.com", "disabled": True},
        )
        self.assertEqual(
            self.client.get("/api/tasks", headers={"Authorization": f"Bearer {emp_tok}"}).status_code,
            403,
        )

    def test_oauth_signed_state_pkce_and_admin_binding(self) -> None:
        from urllib.parse import parse_qs, urlparse
        from app.auth import create_session_token

        up = self.client.post(
            "/api/auth/signup",
            json={"email": "owner@oauthcorp.com", "password": "Password123!", "company": "OAuthCorp"},
        ).json()
        org_id = up["org"]["id"]
        owner_tok = up["token"]
        self.client.post(
            "/api/org/members",
            headers={"Authorization": f"Bearer {owner_tok}"},
            json={"user_id": "member@oauthcorp.com", "email": "member@oauthcorp.com", "role": "member"},
        )
        mem_tok = create_session_token("member@oauthcorp.com", org_id, role="member", email="member@oauthcorp.com")

        with patch.dict(os.environ, {"STRICT_AUTH": "1", "GOOGLE_CLIENT_ID": "gcid-123", "GOOGLE_CLIENT_SECRET": "gsec-123"}):
            # 1. Unauthenticated or non-admin OAuth start is rejected
            self.assertEqual(self.client.post("/api/org/calendar/oauth/url").status_code, 401)
            self.assertEqual(
                self.client.post("/api/org/calendar/oauth/url", headers={"Authorization": f"Bearer {mem_tok}"}).status_code,
                403,
            )

            # 2. Admin gets signed state + PKCE challenge
            res = self.client.post("/api/org/calendar/oauth/url", headers={"Authorization": f"Bearer {owner_tok}"})
            self.assertEqual(res.status_code, 200)
            auth_url = res.json()["url"]
            qs = parse_qs(urlparse(auth_url).query)
            self.assertEqual(qs["code_challenge_method"][0], "S256")
            signed_state = qs["state"][0]
            self.assertNotEqual(signed_state, org_id)

            # 3. Raw org_id or forged state on callback is rejected BEFORE exchanging code
            with patch("app.main.exchange_gcal_oauth_code") as mock_ex:
                bad_cb = self.client.get(f"/api/org/calendar/oauth/callback?code=abc&state={org_id}")
                self.assertEqual(bad_cb.status_code, 401)
                self.assertFalse(mock_ex.called)

                # 4. Valid signed state succeeds once, replay fails (single-use nonce)
                ok_cb = self.client.get(
                    f"/api/org/calendar/oauth/callback?code=abc&state={signed_state}",
                    follow_redirects=False,
                )
                self.assertEqual(ok_cb.status_code, 307)
                self.assertTrue(mock_ex.called)
                replay_cb = self.client.get(f"/api/org/calendar/oauth/callback?code=abc&state={signed_state}")
                self.assertEqual(replay_cb.status_code, 401)

    def test_rbac_roles_owner_admin_member_viewer(self) -> None:
        from app.auth import create_session_token

        up = self.client.post(
            "/api/auth/signup",
            json={"email": "owner@rbac.com", "password": "Password123!", "company": "RbacCorp"},
        ).json()
        org_id = up["org"]["id"]
        owner_tok = up["token"]
        self.client.post(
            "/api/org/members",
            headers={"Authorization": f"Bearer {owner_tok}"},
            json={"user_id": "member@rbac.com", "email": "member@rbac.com", "role": "member"},
        )
        self.client.post(
            "/api/org/members",
            headers={"Authorization": f"Bearer {owner_tok}"},
            json={"user_id": "viewer@rbac.com", "email": "viewer@rbac.com", "role": "viewer"},
        )
        mem_tok = create_session_token("member@rbac.com", org_id, role="member", email="member@rbac.com")
        view_tok = create_session_token("viewer@rbac.com", org_id, role="viewer", email="viewer@rbac.com")

        with patch.dict(os.environ, {"STRICT_AUTH": "1"}):
            # 1. Viewer can read GET endpoints (200) but is blocked (403) from mutations
            self.assertEqual(self.client.get("/api/tasks", headers={"Authorization": f"Bearer {view_tok}"}).status_code, 200)
            self.assertEqual(
                self.client.post("/api/meetings/extract-tasks", headers={"Authorization": f"Bearer {view_tok}"}).status_code,
                403,
            )
            self.assertEqual(
                self.client.post("/api/org/guardrails", headers={"Authorization": f"Bearer {view_tok}"}, json={}).status_code,
                403,
            )

            # 2. Member can perform normal meeting/task actions (200), but is blocked (403) from admin mutations
            self.assertEqual(
                self.client.post("/api/meetings/extract-tasks", headers={"Authorization": f"Bearer {mem_tok}"}).status_code,
                200,
            )
            for ep, payload in [
                ("/api/org/calendar", {"ical_url": "", "auto_join": True, "lead_minutes": 1}),
                ("/api/org/salesforce/task/execute", {"task_id": 1, "approved": True}),
                ("/api/org/profile/learn", {"rule": "Test rule"}),
                ("/api/org/guardrails", {"block_pii": True}),
                ("/api/org/workflow", {"nodes": [], "edges": []}),
                ("/api/org/flows", {"name": "TestFlow", "nodes": [], "edges": []}),
                ("/api/org/flows/1/deploy-salesforce", {}),
            ]:
                self.assertEqual(
                    self.client.post(ep, headers={"Authorization": f"Bearer {mem_tok}"}, json=payload).status_code,
                    403,
                    f"Expected 403 for member on {ep}",
                )

            # 3. Owner succeeds on admin mutations
            self.assertEqual(
                self.client.post(
                    "/api/org/guardrails",
                    headers={"Authorization": f"Bearer {owner_tok}"},
                    json={"block_pii": True},
                ).status_code,
                200,
            )

    def test_supabase_full_routing_no_sqlite_secrets(self) -> None:
        from app import auth, guardrails, org_intelligence, salesforce_service, store, task_sync_service, workflow_engine

        fake_db: dict[str, list[dict]] = {}
        seq = {"id": 0}

        def _match(row: dict, params: dict[str, str] | None) -> bool:
            for k, v in (params or {}).items():
                if k in ("order", "limit", "select", "on_conflict"):
                    continue
                if v.startswith("eq.") and str(row.get(k, "")) != v[3:]:
                    return False
                if v.startswith("ilike.") and str(row.get(k, "")).lower() != v[6:].lower():
                    return False
                if v.startswith("neq.") and str(row.get(k, "")) == v[4:]:
                    return False
                if v.startswith("lt.") and str(row.get(k, "")) >= v[3:]:
                    return False
            return True

        def fake_get(table: str, params: dict[str, str] | None = None) -> list[dict]:
            return [dict(r) for r in fake_db.get(table, []) if _match(r, params)]

        def fake_post(table: str, payload: dict, prefer: str = "return=representation") -> list[dict]:
            rows = fake_db.setdefault(table, [])
            if table == "oauth_nonces" and any(r.get("nonce") == payload.get("nonce") for r in rows):
                raise RuntimeError("duplicate nonce")
            row = dict(payload)
            if "id" not in row:
                seq["id"] += 1
                row["id"] = seq["id"]
            row.setdefault("created_at", "2026-11-26T00:00:00+00:00")
            rows.append(row)
            return [dict(row)]

        def fake_upsert(table: str, payload: dict, on_conflict: str | None = None) -> list[dict]:
            rows = fake_db.setdefault(table, [])
            key_col = on_conflict or "org_id"
            for idx, r in enumerate(rows):
                if r.get(key_col) == payload.get(key_col):
                    rows[idx] = {**r, **payload}
                    return [dict(rows[idx])]
            return fake_post(table, payload)

        def fake_patch(table: str, params: dict[str, str], payload: dict) -> list[dict]:
            out = []
            for r in fake_db.get(table, []):
                if _match(r, params):
                    r.update(payload)
                    out.append(dict(r))
            return out

        def fake_delete(table: str, params: dict[str, str]) -> list[dict]:
            rows = fake_db.get(table, [])
            kept, deleted = [], []
            for r in rows:
                (deleted if _match(r, params) else kept).append(r)
            fake_db[table] = kept
            return deleted

        org_id = "00000000-0000-0000-0000-000000000099"
        with (
            patch.dict(os.environ, {"SUPABASE_URL": "https://example.supabase.co", "SUPABASE_SERVICE_ROLE_KEY": "sb-service-key"}),
            patch.object(store, "_sb_get", side_effect=fake_get),
            patch.object(store, "_sb_post", side_effect=fake_post),
            patch.object(store, "_sb_upsert", side_effect=fake_upsert),
            patch.object(store, "_sb_patch", side_effect=fake_patch),
            patch.object(store, "_sb_delete", side_effect=fake_delete),
            patch.object(store, "_conn", side_effect=AssertionError("SQLite _conn must not be called when Supabase is enabled")),
        ):
            self.assertTrue(store.use_supabase())
            store.init_db()

            pol = store.save_org_policy(org_id, require_approval=False, blocked_tools=["sf_delete"], retention_days=30)
            self.assertFalse(pol["require_approval"])
            self.assertEqual(store.get_org_policy(org_id)["retention_days"], 30)

            store.save_calendar_config(org_id, "https://cal.example.com/a.ics", auto_join=True, lead_minutes=3)
            self.assertEqual(store.get_calendar_config(org_id)["lead_minutes"], 3)
            store.save_gcal_refresh_token(org_id, "gcal-secret-refresh")
            self.assertEqual(store.get_gcal_refresh_token(org_id), "gcal-secret-refresh")

            salesforce_service.save_salesforce_oauth_app(org_id, "cid-1", "csec-1")
            sf_st = salesforce_service.connect_salesforce(org_id, "https://acme.my.salesforce.com", "sf-tok", "sf-ref")
            self.assertTrue(sf_st["connected"])
            self.assertTrue(sf_st["has_refresh_token"])

            guardrails.save_guardrails(org_id, {"block_destructive_deletes": False})
            self.assertFalse(guardrails.get_guardrails(org_id)["block_destructive_deletes"])

            workflow_engine.save_org_workflow(org_id, "Prod Flow", [{"id": "n1"}], [{"from": "n1", "to": "n1"}], True)
            self.assertEqual(workflow_engine.get_org_workflow(org_id)["name"], "Prod Flow")
            cf = workflow_engine.save_custom_flow(org_id, "Lead Flow", [{"id": "t1"}], [])
            self.assertEqual(len(workflow_engine.list_custom_flows(org_id)), 1)
            self.assertTrue(workflow_engine.delete_custom_flow(org_id, cf["id"]))

            org_intelligence.record_learned_lesson(org_id, "rule", "Always use Flow first")
            self.assertEqual(len(org_intelligence.list_learned_lessons(org_id)), 1)
            self.assertTrue(org_intelligence.get_org_profile(org_id)["ok"])

            src = task_sync_service.add_task_source(org_id, "google_sheets", "Sheet1", "https://docs.google.com/spreadsheets/d/abc/edit")
            self.assertEqual(len(task_sync_service.list_task_sources(org_id)), 1)
            self.assertTrue(task_sync_service.delete_task_source(org_id, src["id"]))

            state_tok, challenge = auth.create_oauth_state("salesforce", org_id, "dev-local", use_pkce=True)
            self.assertTrue(challenge)
            got_org, got_uid, verifier = auth.consume_oauth_state("salesforce", state_tok)
            self.assertEqual((got_org, got_uid), (org_id, "dev-local"))
            self.assertTrue(verifier)
            with self.assertRaises(Exception):
                auth.consume_oauth_state("salesforce", state_tok)

    def test_approval_plan_hash_expiry_and_approver_audit(self) -> None:
        from app import store

        up = self.client.post(
            "/api/auth/signup",
            json={"email": "approver@example.com", "password": "Password123!", "company": "Approval Audit Org"},
        ).json()
        org = up["org"]["id"]
        owner_tok = up["token"]
        hdrs = {"Authorization": f"Bearer {owner_tok}"}

        with patch("app.sf_task_planner.generate_text", return_value={"text": '{"understood":"Update Lead","recommended_method":"Flow","existing_match":"None","target_agent":"sf_admin_agent","approach":"Flow","what_needed":"Lead","what_to_develop":"Lead Flow","steps":["Create Flow"]}', "provider": "gemini", "model": "mock"}):
            r_plan = self.client.post("/api/org/salesforce/task/plan", headers=hdrs, json={"task": "Auto-update Lead Industry"})
        self.assertEqual(r_plan.status_code, 200)
        plan_body = r_plan.json()
        tid = plan_body["task_id"]
        plan_hash = plan_body["plan_hash"]
        self.assertEqual(len(plan_hash), 64)
        self.assertTrue(plan_body["expires_at"])
        self.assertEqual(plan_body["execution_status"], "pending_approval")

        # 1. Caller passes mismatched plan_hash -> 409
        r_bad_hash = self.client.post(
            "/api/org/salesforce/task/execute",
            headers=hdrs,
            json={"task_id": tid, "approved": True, "plan_hash": "0" * 64},
        )
        self.assertEqual(r_bad_hash.status_code, 409)

        # 2. Tampering with stored approved_payload_json -> 409
        saved = store.get_task(org, tid)
        self.assertIsNotNone(saved)
        store.update_task(org, tid, approved_payload_json='{"task":"TAMPERED"}')
        r_tamper = self.client.post(
            "/api/org/salesforce/task/execute",
            headers=hdrs,
            json={"task_id": tid, "approved": True, "plan_hash": plan_hash},
        )
        self.assertEqual(r_tamper.status_code, 409)
        store.update_task(org, tid, approved_payload_json=saved["approved_payload_json"])

        # 3. Expired plan -> 410 and marks status=expired
        store.update_task(org, tid, expires_at="2020-01-01T00:00:00+00:00")
        r_exp = self.client.post(
            "/api/org/salesforce/task/execute",
            headers=hdrs,
            json={"task_id": tid, "approved": True, "plan_hash": plan_hash},
        )
        self.assertEqual(r_exp.status_code, 410)
        self.assertEqual(store.get_task(org, tid)["execution_status"], "expired")

        # 4. Valid non-expired approval records approver + timestamp + execution_status
        store.update_task(org, tid, status="pending_approval", execution_status="pending_approval", expires_at="2099-01-01T00:00:00+00:00")
        with patch("app.adk_runner.run_adk_chat", return_value={"ok": True, "degraded": False, "tools_used": ["sf_deploy_flow"], "reply": "Deployed Flow 301000000000123ABC"}):
            r_ok = self.client.post(
                "/api/org/salesforce/task/execute",
                headers=hdrs,
                json={"task_id": tid, "approved": True, "plan_hash": plan_hash},
            )
        self.assertEqual(r_ok.status_code, 200)
        exec_body = r_ok.json()
        self.assertEqual(exec_body["plan_hash"], plan_hash)
        self.assertEqual(exec_body["approved_by"], "approver@example.com")
        self.assertTrue(exec_body["approved_at"])
        self.assertEqual(exec_body["execution_status"], "completed")
        self.assertIn("301000000000123ABC", exec_body["sf_ids"])
        self.assertTrue(exec_body["correlation_id"].startswith("corr_"))
        final_row = store.get_task(org, tid)
        self.assertEqual(final_row["original_request"], "Auto-update Lead Industry")
        self.assertEqual(final_row["approved_by"], "approver@example.com")
        self.assertEqual(final_row["actor"], "approver@example.com")
        self.assertEqual(final_row["execution_status"], "completed")
        self.assertIn("301000000000123ABC", final_row["sf_ids_json"])
        self.assertIn("sf_deploy_flow", final_row["tool_responses_json"])
        self.assertTrue(final_row["updated_at"])

    def test_tasks_act_endpoint_approval_rbac_hash_and_cancel(self) -> None:
        from app import store
        from app.auth import create_session_token

        up = self.client.post(
            "/api/auth/signup",
            json={"email": "owner@acttest.com", "password": "Password123!", "company": "ActTestOrg"},
        ).json()
        org = up["org"]["id"]
        owner_tok = up["token"]
        self.client.post(
            "/api/org/members",
            headers={"Authorization": f"Bearer {owner_tok}"},
            json={"user_id": "member@acttest.com", "email": "member@acttest.com", "role": "member"},
        )
        self.client.post(
            "/api/org/members",
            headers={"Authorization": f"Bearer {owner_tok}"},
            json={"user_id": "viewer@acttest.com", "email": "viewer@acttest.com", "role": "viewer"},
        )
        mem_tok = create_session_token("member@acttest.com", org, role="member", email="member@acttest.com")
        view_tok = create_session_token("viewer@acttest.com", org, role="viewer", email="viewer@acttest.com")
        owner_hdrs = {"Authorization": f"Bearer {owner_tok}"}

        def _make_plan() -> tuple[int, str]:
            with patch("app.sf_task_planner.generate_text", return_value={"text": '{"understood":"Create Flow","recommended_method":"Flow","existing_match":"None","target_agent":"sf_admin_agent","approach":"Flow","what_needed":"Lead","what_to_develop":"Lead Flow","steps":["Step 1"]}', "provider": "gemini", "model": "mock"}):
                res = self.client.post("/api/org/salesforce/task/plan", headers=owner_hdrs, json={"task": "Create Lead Flow"}).json()
            return res["task_id"], res["plan_hash"]

        with patch.dict(os.environ, {"STRICT_AUTH": "1"}):
            # 1. Owner/admin only for pending_approval Salesforce plans (viewer & member -> 403)
            tid1, hash1 = _make_plan()
            self.assertEqual(
                self.client.post(f"/api/tasks/{tid1}/act", headers={"Authorization": f"Bearer {view_tok}"}, json={"approved": True}).status_code,
                403,
            )
            self.assertEqual(
                self.client.post(f"/api/tasks/{tid1}/act", headers={"Authorization": f"Bearer {mem_tok}"}, json={"approved": True}).status_code,
                403,
            )

            # 2. Approval WITH plan_hash enters in_progress during execution, then completes
            seen_in_progress: list[str] = []

            def fake_adk_ok(org_id: str, prompt: str, session_id: str = "") -> dict:
                cur = store.get_task(org_id, tid1)
                seen_in_progress.append(f"{cur['status']}:{cur['execution_status']}")
                return {"ok": True, "degraded": False, "tools_used": ["sf_deploy_flow"], "reply": "Done"}

            with patch("app.adk_runner.run_adk_chat", side_effect=fake_adk_ok):
                r_with_hash = self.client.post(
                    f"/api/tasks/{tid1}/act",
                    headers=owner_hdrs,
                    json={"approved": True, "plan_hash": hash1},
                )
            self.assertEqual(r_with_hash.status_code, 200)
            self.assertEqual(seen_in_progress, ["in_progress:executing"])
            self.assertEqual(store.get_task(org, tid1)["status"], "completed")

            # 3. Missing explicit 'approved' field -> 422; Salesforce approval WITHOUT plan_hash -> 409
            tid2, _ = _make_plan()
            r_missing_approved = self.client.post(
                f"/api/tasks/{tid2}/act",
                headers=owner_hdrs,
                json={"action": "approve"},
            )
            self.assertEqual(r_missing_approved.status_code, 422)
            r_no_hash = self.client.post(
                f"/api/tasks/{tid2}/act",
                headers=owner_hdrs,
                json={"approved": True},
            )
            self.assertEqual(r_no_hash.status_code, 409)
            self.assertEqual(store.get_task(org, tid2)["status"], "pending_approval")

            # 4. Failed execution enters status='failed' and execution_status='failed'
            tid3, hash3 = _make_plan()
            with patch("app.adk_runner.run_adk_chat", return_value={"ok": False, "degraded": True, "tools_used": [], "reply": "SF API error"}):
                r_fail = self.client.post(
                    f"/api/tasks/{tid3}/act",
                    headers=owner_hdrs,
                    json={"approved": True, "plan_hash": hash3},
                )
            self.assertEqual(r_fail.status_code, 200)
            self.assertFalse(r_fail.json()["ok"])
            self.assertEqual(store.get_task(org, tid3)["status"], "failed")
            self.assertEqual(store.get_task(org, tid3)["execution_status"], "failed")

            # 5. Cancellation makes no Salesforce changes and enters status='cancelled'
            tid4, hash4 = _make_plan()
            with patch("app.adk_runner.run_adk_chat", side_effect=AssertionError("run_adk_chat must not be called on cancel")):
                r_cancel = self.client.post(
                    f"/api/tasks/{tid4}/act",
                    headers=owner_hdrs,
                    json={"approved": False, "plan_hash": hash4},
                )
            self.assertEqual(r_cancel.status_code, 200)
            self.assertEqual(r_cancel.json()["status"], "cancelled")
            self.assertEqual(store.get_task(org, tid4)["status"], "cancelled")
            self.assertEqual(store.get_task(org, tid4)["execution_status"], "rejected")

    def test_atomic_idempotency_concurrent_duplicates_and_stale_recovery(self) -> None:
        from concurrent.futures import ThreadPoolExecutor
        import sqlite3
        import threading
        import time
        from datetime import datetime, timedelta, timezone
        from app import store
        from app.tool_contracts import execute_controlled_tool

        org = "00000000-0000-0000-0000-0000000000bb"
        store.ensure_org(org, "IdemOrg")
        store.init_db()

        # 1. Concurrent duplicate requests for schedule_meeting -> external action runs ONCE
        calls = {"count": 0}
        lock = threading.Lock()
        barrier = threading.Barrier(4)

        def slow_schedule(org_id: str, title: str, meet_url: str, start_at: str) -> dict:
            with lock:
                calls["count"] += 1
            time.sleep(0.08)
            return {"ok": True, "meeting_id": "mtg-123", "title": title}

        def worker() -> dict:
            barrier.wait(timeout=5)
            return execute_controlled_tool(
                org,
                "schedule_meeting",
                {
                    "title": "Concurrent Sync",
                    "start_at": "2026-12-01T10:00:00+00:00",
                    "meet_url": "https://meet.google.com/abc-defg-hij",
                    "idempotency_key": "idem-concurrent-1",
                },
                actor="owner@idem.com",
                role="owner",
            )

        with patch("app.calendar_service.schedule_meeting", side_effect=slow_schedule):
            with ThreadPoolExecutor(max_workers=4) as pool:
                results = list(pool.map(lambda _: worker(), range(4)))

        self.assertEqual(calls["count"], 1, f"results={results}")
        self.assertEqual(sum(1 for r in results if r.get("ok") and not r.get("deduplicated")), 1)
        self.assertEqual(sum(1 for r in results if r.get("deduplicated")), 3)

        # Repeated request returns original cached response without calling schedule_meeting
        with patch("app.calendar_service.schedule_meeting", side_effect=AssertionError("must not run again")):
            again = execute_controlled_tool(
                org,
                "schedule_meeting",
                {
                    "title": "Concurrent Sync",
                    "start_at": "2026-12-01T10:00:00+00:00",
                    "meet_url": "https://meet.google.com/abc-defg-hij",
                    "idempotency_key": "idem-concurrent-1",
                },
            )
        self.assertTrue(again["ok"])
        self.assertTrue(again["deduplicated"])
        self.assertEqual(again["meeting_id"], "mtg-123")

        # 2. DB unique constraint blocks duplicate (org_id, idempotency_key)
        with store._lock, store._conn() as c:
            with self.assertRaises(sqlite3.IntegrityError):
                c.execute(
                    "INSERT INTO tool_executions (org_id, actor, tool_name, idempotency_key, status, created_at) "
                    "VALUES (?, 'a', 'schedule_meeting', 'idem-concurrent-1', 'PENDING', '2026-11-26T00:00:00')",
                    (org,),
                )

        # 3. Stale-reservation recovery: PENDING older than stale_after_seconds is reclaimed
        stale_ts = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat(timespec="seconds")
        with store._lock, store._conn() as c:
            c.execute(
                "INSERT INTO tool_executions (org_id, actor, tool_name, idempotency_key, status, updated_at, created_at) "
                "VALUES (?, 'a', 'invite_guest', 'idem-stale-1', 'PENDING', ?, ?)",
                (org, stale_ts, stale_ts),
            )
        invite_calls = {"n": 0}

        def fake_invite(org_id: str, email: str, title: str, meet_url: str, start_at: str) -> dict:
            invite_calls["n"] += 1
            return {"ok": True, "invited": email}

        with patch("app.calendar_service.invite_guest", side_effect=fake_invite):
            rec = execute_controlled_tool(
                org,
                "invite_guest",
                {
                    "email": "guest@example.com",
                    "title": "Demo",
                    "start_at": "2026-12-01T11:00:00+00:00",
                    "idempotency_key": "idem-stale-1",
                },
                stale_after_seconds=60,
                reclaim_stale=True,
            )
        self.assertTrue(rec["ok"])
        self.assertEqual(invite_calls["n"], 1)

        # 4. Payload mismatch on completed key is rejected
        mismatch = execute_controlled_tool(
            org,
            "schedule_meeting",
            {
                "title": "Different Meeting Title",
                "start_at": "2026-12-01T10:00:00+00:00",
                "meet_url": "https://meet.google.com/abc-defg-hij",
                "idempotency_key": "idem-concurrent-1",
            },
        )
        self.assertFalse(mismatch["ok"])
        self.assertIn("different request parameters", mismatch["error"])

        # 5. Failed reservation is NOT auto-reclaimed by default (reclaim_stale=False)
        import json as _json
        fail_req = _json.dumps(
            {"email": "x@y.com", "title": "T", "start_at": "2026-12-01T11:00:00+00:00", "idempotency_key": "idem-failed-lock"},
            sort_keys=True,
        )
        with store._lock, store._conn() as c:
            c.execute(
                "INSERT INTO tool_executions (org_id, actor, tool_name, idempotency_key, status, request_json, updated_at, created_at) "
                "VALUES (?, 'a', 'invite_guest', 'idem-failed-lock', 'FAILED', ?, ?, ?)",
                (org, fail_req, stale_ts, stale_ts),
            )
        locked = execute_controlled_tool(
            org,
            "invite_guest",
            {
                "email": "x@y.com",
                "title": "T",
                "start_at": "2026-12-01T11:00:00+00:00",
                "idempotency_key": "idem-failed-lock",
            },
        )
        self.assertFalse(locked["ok"])
        self.assertIn("failed", locked["error"].lower())

    def test_excel_dashboard_generation_drilldown_and_csv_export(self) -> None:
        import io
        import openpyxl

        up = self.client.post(
            "/api/auth/signup",
            json={"email": "bi@dashorg.com", "password": "Password123!", "company": "DashOrg"},
        ).json()
        owner_tok = up["token"]
        hdrs = {"Authorization": f"Bearer {owner_tok}"}

        up2 = self.client.post(
            "/api/auth/signup",
            json={"email": "other@dashorg2.com", "password": "Password123!", "company": "OtherDashOrg"},
        ).json()
        other_hdrs = {"Authorization": f"Bearer {up2['token']}"}

        # 1. Build an .xlsx workbook in memory
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Sales"
        ws.append(["Deal", "Region", "Owner", "CloseDate", "Amount", "Password"])
        ws.append(["Acme Renewal", "West", "Milan", "2026-02-10", 50000, "secret1"])
        ws.append(["Beta Expansion", "West", "Milan", "2026-02-18", 30000, "secret2"])
        ws.append(["Gamma New", "East", "Sara", "2026-03-05", 20000, "secret3"])
        buf = io.BytesIO()
        wb.save(buf)
        xlsx_bytes = buf.getvalue()

        # 2. Preview & Import Excel
        r_prev = self.client.post(
            "/api/datasets/preview",
            headers=hdrs,
            files={"file": ("sales.xlsx", xlsx_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        )
        self.assertEqual(r_prev.status_code, 200)
        prev = r_prev.json()
        self.assertEqual(prev["row_count"], 3)
        self.assertEqual(prev["selected_sheet"], "Sales")

        r_imp = self.client.post(
            "/api/datasets/import",
            headers=hdrs,
            data={"name": "Q1 Sales", "sheet_name": "Sales"},
            files={"file": ("sales.xlsx", xlsx_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        )
        self.assertEqual(r_imp.status_code, 200)
        ds_id = r_imp.json()["dataset"]["id"]

        # 3. Chat detects dashboard request -> creates & saves dashboard
        ai_spec = (
            '{"title":"Q1 Sales Dashboard","description":"Revenue & deals",'
            '"kpis":[{"title":"Total Revenue","metric":"SUM(amount)","format":"currency"}],'
            '"charts":[{"id":"rev_month","title":"Revenue by Month","type":"line","dimension":"closedate","granularity":"month","measure":"SUM(amount)"},'
            '{"id":"rev_region","title":"Revenue by Region","type":"bar","dimension":"region","measure":"SUM(amount)"}]}'
        )
        with patch("app.dashboard_service.generate_text", return_value={"text": ai_spec, "provider": "gemini", "model": "mock"}):
            r_chat = self.client.post(
                "/api/chat",
                headers=hdrs,
                json={"message": "Create a monthly sales dashboard from my Excel data"},
            )
        self.assertEqual(r_chat.status_code, 200)
        chat_d = r_chat.json()
        self.assertEqual(chat_d["action"], "dashboard_created")
        dash_id = chat_d["dashboard"]["id"]

        # 4. Execute dashboard -> aggregated KPIs & charts
        r_exec = self.client.get(f"/api/dashboards/{dash_id}/execute", headers=hdrs)
        self.assertEqual(r_exec.status_code, 200)
        ex = r_exec.json()
        self.assertEqual(ex["kpis"][0]["value"], 100000.0)
        self.assertEqual(ex["charts"][0]["labels"], ["2026-02", "2026-03"])
        self.assertEqual(ex["charts"][0]["values"], [80000.0, 20000.0])

        # 5. Drill-down modal query -> filtered rows, search, hidden PII excluded
        r_drill = self.client.post(
            f"/api/dashboards/{dash_id}/charts/rev_month/drilldown",
            headers=hdrs,
            json={"filters": {"closedate": "2026-02"}, "search": "Beta", "page": 1, "page_size": 25},
        )
        self.assertEqual(r_drill.status_code, 200)
        dr = r_drill.json()
        self.assertEqual(dr["total_count"], 1)
        self.assertEqual(dr["rows"][0]["deal"], "Beta Expansion")
        self.assertNotIn("password", dr["rows"][0])

        # 6. Export CSV
        r_csv = self.client.post(
            f"/api/dashboards/{dash_id}/charts/rev_month/export",
            headers=hdrs,
            json={"filters": {"closedate": "2026-02"}},
        )
        self.assertEqual(r_csv.status_code, 200)
        self.assertIn("Acme Renewal", r_csv.text)
        self.assertNotIn("secret1", r_csv.text)

        # 7. Cross-tenant isolation & UI routes
        self.assertEqual(self.client.get(f"/api/dashboards/{dash_id}/execute", headers=other_hdrs).status_code, 404)
        self.assertEqual(self.client.get("/dashboards").status_code, 200)
        self.assertEqual(self.client.get(f"/dashboards/{dash_id}").status_code, 200)
        self.assertTrue(ds_id)

        # 8. Direct chat upload of Excel creates dataset + dashboard
        with patch("app.dashboard_service.generate_text", return_value={"text": ai_spec, "provider": "gemini", "model": "mock"}):
            r_up = self.client.post(
                "/api/chat/upload",
                headers=hdrs,
                data={"message": "Build a dashboard"},
                files={"file": ("sales_chat.xlsx", xlsx_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
            )
        self.assertEqual(r_up.status_code, 200)
        self.assertEqual(r_up.json()["action"], "dashboard_created")
        self.assertTrue(r_up.json()["dashboard"]["url"].startswith("/dashboards/"))

    def test_large_dataset_over_5000_rows_not_truncated(self) -> None:
        import io
        from app import dashboard_service, dataset_service

        up = self.client.post(
            "/api/auth/signup",
            json={"email": "bigdata@dashorg.com", "password": "Password123!", "company": "BigDataOrg"},
        ).json()
        org = up["org"]["id"]

        # Build a 6,000-row CSV (above old 5,000 cap) with Amount=10 each -> exact sum 60,000
        lines = ["Region,Amount"] + [f"{'West' if i % 2 == 0 else 'East'},10" for i in range(6000)]
        csv_bytes = "\n".join(lines).encode("utf-8")
        imp = dataset_service.import_spreadsheet_dataset(org, "bigdata@dashorg.com", "6k Sales", "big.csv", csv_bytes)
        ds_id = imp["dataset"]["id"]

        dash = dashboard_service.create_dashboard(
            org,
            "bigdata@dashorg.com",
            "6k Dashboard",
            "",
            [ds_id],
            {
                "title": "6k Dashboard",
                "kpis": [{"title": "Total", "metric": "SUM(amount)", "format": "currency"}],
                "charts": [{"id": "by_region", "title": "By Region", "type": "bar", "dimension": "region", "measure": "SUM(amount)"}],
            },
        )
        res = dashboard_service.execute_dashboard(org, dash["id"])
        self.assertFalse(res["truncated"])
        self.assertEqual(res["loaded_rows"], 6000)
        self.assertEqual(res["expected_rows"], 6000)
        self.assertEqual(res["kpis"][0]["value"], 60000.0)
        drill = dashboard_service.get_chart_drilldown(org, dash["id"], "by_region", filters={"region": "West"}, page=1, page_size=25)
        self.assertEqual(drill["total_count"], 3000)

    def test_chat_dataset_selection_and_strict_spec_validation(self) -> None:
        from app import dashboard_service, dataset_service

        up = self.client.post(
            "/api/auth/signup",
            json={"email": "strict@dashorg.com", "password": "Password123!", "company": "StrictDashOrg"},
        ).json()
        org = up["org"]["id"]
        hdrs = {"Authorization": f"Bearer {up['token']}"}

        hr_ds = dataset_service.import_spreadsheet_dataset(
            org, "strict@dashorg.com", "HR Headcount", "hr.csv", b"Department,Headcount\nEng,12\nSales,8\n"
        )["dataset"]
        rev_ds = dataset_service.import_spreadsheet_dataset(
            org, "strict@dashorg.com", "Q1 Revenue", "rev.csv", b"Region,Amount\nWest,500\nEast,300\n"
        )["dataset"]

        # 1. Named dataset selection picks Q1 Revenue even though HR Headcount exists
        r_named = self.client.post(
            "/api/chat",
            headers=hdrs,
            json={"message": "Create a dashboard from Q1 Revenue"},
        )
        self.assertEqual(r_named.status_code, 200)
        self.assertEqual(r_named.json()["dashboard"]["name"], "Q1 Revenue Dashboard")

        # 2. Salesforce request picks/imports Salesforce instead of existing CSV datasets
        with (
            patch("app.main.get_salesforce_status", return_value={"connected": True}),
            patch(
                "app.dataset_service.sf_rest_api",
                return_value={
                    "ok": True,
                    "data": {"records": [{"Id": "006000000000001", "Name": "Acme Deal", "StageName": "Closed Won", "Amount": 42000, "CloseDate": "2026-03-01"}]},
                },
            ),
        ):
            r_sf = self.client.post(
                "/api/chat",
                headers=hdrs,
                json={"message": "Create a Salesforce Opportunity pipeline dashboard"},
            )
        self.assertEqual(r_sf.status_code, 200)
        self.assertIn("Salesforce", r_sf.json()["reply"])

        # 3. Strict spec validation rejects invalid measures, types, and unknown fields
        for bad_spec in [
            {"title": "Bad1", "kpis": [{"title": "X", "metric": "SUM(missing_col)"}], "charts": []},
            {"title": "Bad2", "kpis": [{"title": "X", "metric": "SUM(region)"}], "charts": []},
            {"title": "Bad3", "kpis": [], "charts": [{"id": "c1", "title": "C", "type": "treemap", "dimension": "region", "measure": "COUNT(*)"}]},
            {"title": "Bad4", "kpis": [], "charts": [{"id": "c1", "title": "C", "type": "bar", "dimension": "nonexistent", "measure": "COUNT(*)"}]},
        ]:
            r_bad = self.client.post(
                "/api/dashboards",
                headers=hdrs,
                json={"name": "Invalid", "dataset_ids": [rev_ds["id"]], "specification": bad_spec},
            )
            self.assertEqual(r_bad.status_code, 400)

        # 4. AI hallucinated spec falls back to strictly validated spec
        with patch("app.dashboard_service.generate_text", return_value={"text": '{"title":"AI","charts":[{"id":"c1","title":"Bad","type":"bar","dimension":"fake_field","measure":"SUM(fake_num)"}]}'}):
            safe_spec = dashboard_service.generate_dashboard_spec_with_ai(org, "Build dashboard", rev_ds["id"])
        self.assertEqual(safe_spec["charts"][0]["dimension"], "region")
        self.assertTrue(hr_ds["id"])

    def test_hidden_pii_preview_atomic_import_and_bounded_upload(self) -> None:
        from app import dataset_service, store

        up = self.client.post(
            "/api/auth/signup",
            json={"email": "pii@dashorg.com", "password": "Password123!", "company": "PiiOrg"},
        ).json()
        org = up["org"]["id"]
        hdrs = {"Authorization": f"Bearer {up['token']}"}

        # 1. customer_email (substring) & explicit InternalMargin are hidden in preview & detail
        csv_bytes = b"Name,customer_email,Phone,InternalMargin,Amount\nAlice,alice@acme.com,+15551234,99,100\n"
        r_prev = self.client.post(
            "/api/datasets/preview",
            headers=hdrs,
            data={"hidden_columns_json": '["InternalMargin"]'},
            files={"file": ("leads.csv", csv_bytes, "text/csv")},
        )
        self.assertEqual(r_prev.status_code, 200)
        prev = r_prev.json()
        self.assertNotIn("customer_email", [c["technical_name"] for c in prev["columns"]])
        self.assertNotIn("phone", [c["technical_name"] for c in prev["columns"]])
        self.assertNotIn("internalmargin", [c["technical_name"] for c in prev["columns"]])
        self.assertNotIn("customer_email", prev["preview_rows"][0])
        self.assertNotIn("internalmargin", prev["preview_rows"][0])

        r_imp = self.client.post(
            "/api/datasets/import",
            headers=hdrs,
            data={"name": "Leads", "hidden_columns_json": '["InternalMargin"]'},
            files={"file": ("leads.csv", csv_bytes, "text/csv")},
        )
        self.assertEqual(r_imp.status_code, 200)
        ds_id = r_imp.json()["dataset"]["id"]

        r_get = self.client.get(f"/api/datasets/{ds_id}", headers=hdrs)
        self.assertEqual(r_get.status_code, 200)
        det = r_get.json()
        self.assertNotIn("customer_email", [c["technical_name"] for c in det["columns"]])
        self.assertNotIn("internalmargin", det["preview_rows"][0])

        # Non-ready (failed/importing) datasets are excluded from list_datasets and get_dataset
        with store._lock, store._conn() as c:
            c.execute(
                "INSERT INTO datasets (id, organization_id, name, status, created_at, updated_at, deleted_at) "
                "VALUES ('ds-failed-1', ?, 'Broken', 'failed', '2026-11-26', '2026-11-26', '')",
                (org,),
            )
        self.assertNotIn("ds-failed-1", [d["id"] for d in dataset_service.list_datasets(org)])
        self.assertIsNone(dataset_service.get_dataset(org, "ds-failed-1"))

        # 2. Oversized upload (>10 MB) returns 413
        too_big = b"a" * (10 * 1024 * 1024 + 1024)
        r_big = self.client.post(
            "/api/chat/upload",
            headers=hdrs,
            files={"file": ("huge.csv", too_big, "text/csv")},
        )
        self.assertEqual(r_big.status_code, 413)

        # 3. Supabase mid-import failure cleans partial rows and marks dataset 'failed'
        statuses: list[str] = []
        deleted_tables: list[str] = []

        def fake_upsert(table: str, payload: dict, on_conflict: str | None = None) -> list[dict]:
            statuses.append(payload.get("status", ""))
            return [payload]

        def fake_delete(table: str, params: dict) -> list[dict]:
            deleted_tables.append(table)
            return []

        def fake_post(table: str, payload: object, prefer: str = "return=representation") -> list[dict]:
            if table == "dataset_rows":
                raise RuntimeError("Simulated mid-import Supabase error")
            return [payload] if isinstance(payload, dict) else payload

        def fake_patch(table: str, params: dict, payload: dict) -> list[dict]:
            if table == "datasets" and "status" in payload:
                statuses.append(payload["status"])
            return [payload]

        with (
            patch.dict(os.environ, {"SUPABASE_URL": "https://example.supabase.co", "SUPABASE_SERVICE_ROLE_KEY": "sb-key"}),
            patch.object(store, "_sb_get", return_value=[{"id": org}]),
            patch.object(store, "_sb_upsert", side_effect=fake_upsert),
            patch.object(store, "_sb_delete", side_effect=fake_delete),
            patch.object(store, "_sb_post", side_effect=fake_post),
            patch.object(store, "_sb_patch", side_effect=fake_patch),
        ):
            with self.assertRaises(RuntimeError):
                dataset_service._save_dataset_records(
                    org, "u1", "FailTest", "csv", "f.csv",
                    [{"name": "A", "technical_name": "a", "data_type": "text"}],
                    [{"a": "1"}],
                )
        self.assertEqual(statuses, ["importing", "failed"])
        self.assertIn("dataset_rows", deleted_tables)
        self.assertIn("dataset_columns", deleted_tables)

        # 4. Malformed hidden_columns_json returns 400 (never silently ignored)
        r_bad_hidden = self.client.post(
            "/api/datasets/preview",
            headers=hdrs,
            data={"hidden_columns_json": "{not-valid-json"},
            files={"file": ("leads.csv", csv_bytes, "text/csv")},
        )
        self.assertEqual(r_bad_hidden.status_code, 400)

        # 5. Failed refresh on existing dataset deletes ONLY failed version_id=2 rows and keeps v1 ready
        refresh_deletes: list[dict] = []
        refresh_patches: list[dict] = []

        def fake_sb_get_refresh(table: str, params: dict) -> list[dict]:
            if table == "datasets":
                return [{"id": "ds-v1", "organization_id": org, "status": "ready", "latest_version_id": 1}]
            return [{"id": org}]

        def fake_del_refresh(table: str, params: dict) -> list[dict]:
            refresh_deletes.append({"table": table, **params})
            return []

        def fake_patch_refresh(table: str, params: dict, payload: dict) -> list[dict]:
            refresh_patches.append(dict(payload))
            return [payload]

        with (
            patch.dict(os.environ, {"SUPABASE_URL": "https://example.supabase.co", "SUPABASE_SERVICE_ROLE_KEY": "sb-key"}),
            patch.object(store, "_sb_get", side_effect=fake_sb_get_refresh),
            patch.object(store, "_sb_delete", side_effect=fake_del_refresh),
            patch.object(store, "_sb_post", side_effect=fake_post),
            patch.object(store, "_sb_patch", side_effect=fake_patch_refresh),
        ):
            with self.assertRaises(RuntimeError):
                dataset_service._save_dataset_records(
                    org, "u1", "SF Refresh", "salesforce", "salesforce:Opportunity",
                    [{"name": "A", "technical_name": "a", "data_type": "text"}],
                    [{"a": "1"}],
                    dataset_id="ds-v1",
                    version_id=2,
                )
        self.assertEqual(refresh_deletes, [{"table": "dataset_rows", "dataset_id": "eq.ds-v1", "version_id": "eq.2"}])
        self.assertEqual([p.get("refresh_status") for p in refresh_patches], ["refreshing", "failed"])
        self.assertFalse(any(p.get("status") == "failed" for p in refresh_patches))

        # 6. Failed column write during refresh restores prior dataset_columns
        restored_cols: list[dict] = []
        col_fail_state = {"fail_next_cols": True}

        def fake_sb_get_col_fail(table: str, params: dict) -> list[dict]:
            if table == "datasets":
                return [{"id": "ds-v1", "organization_id": org, "status": "ready", "latest_version_id": 1}]
            if table == "dataset_columns":
                return [{"id": 99, "dataset_id": "ds-v1", "name": "OldCol", "technical_name": "oldcol", "data_type": "text"}]
            return [{"id": org}]

        def fake_post_col_fail(table: str, payload: object, prefer: str = "return=representation") -> list[dict]:
            if table == "dataset_columns":
                if col_fail_state["fail_next_cols"]:
                    col_fail_state["fail_next_cols"] = False
                    raise RuntimeError("Simulated column-write failure")
                restored_cols.extend(payload if isinstance(payload, list) else [payload])
            return [payload] if isinstance(payload, dict) else payload

        with (
            patch.dict(os.environ, {"SUPABASE_URL": "https://example.supabase.co", "SUPABASE_SERVICE_ROLE_KEY": "sb-key"}),
            patch.object(store, "_sb_get", side_effect=fake_sb_get_col_fail),
            patch.object(store, "_sb_delete", return_value=[]),
            patch.object(store, "_sb_post", side_effect=fake_post_col_fail),
            patch.object(store, "_sb_patch", return_value=[]),
        ):
            with self.assertRaises(RuntimeError):
                dataset_service._save_dataset_records(
                    org, "u1", "SF Refresh", "salesforce", "salesforce:Opportunity",
                    [{"name": "NewCol", "technical_name": "newcol", "data_type": "text"}],
                    [{"newcol": "1"}],
                    dataset_id="ds-v1",
                    version_id=2,
                )
        self.assertEqual(len(restored_cols), 1)
        self.assertEqual(restored_cols[0]["technical_name"], "oldcol")

    def test_proof_of_work_and_slack_webhook_approval(self) -> None:
        from app import store

        up = self.client.post(
            "/api/auth/signup",
            json={"email": "slackowner@avtara.com", "password": "Password123!", "company": "SlackOrg"},
        ).json()
        org = up["org"]["id"]
        hdrs = {"Authorization": f"Bearer {up['token']}"}

        self.client.post(
            "/api/org/connectors",
            headers=hdrs,
            json={"name": "Ops Slack", "kind": "slack", "url": "https://hooks.slack.com/services/T0/B0/X"},
        )

        captured: list[dict] = []

        def fake_urlopen(req, timeout=4):
            import json as _j
            captured.append(_j.loads(req.data.decode("utf-8")))
            class _R:
                status = 200
            return _R()

        with (
            patch("app.sf_task_planner.generate_text", return_value={"text": '{"understood":"Update Lead","recommended_method":"Flow","existing_match":"None","target_agent":"sf_admin_agent","approach":"Flow","what_needed":"Lead","what_to_develop":"Lead Flow","steps":["Step 1"]}', "provider": "gemini", "model": "mock"}),
            patch("app.approval_webhook_service.urllib.request.urlopen", side_effect=fake_urlopen),
        ):
            r_plan = self.client.post("/api/org/salesforce/task/plan", headers=hdrs, json={"task": "Auto-update Lead Rating"})

        self.assertEqual(r_plan.status_code, 200)
        body = r_plan.json()
        tid = body["task_id"]
        self.assertIn("proof_of_work", body)
        self.assertTrue(len(body["proof_of_work"]["dry_run_checks"]) >= 3)
        self.assertEqual(body["approval_webhooks_sent"], 1)
        self.assertEqual(len(captured), 1)
        self.assertIn("blocks", captured[0])

        approve_url = captured[0]["approve_url"]
        token = approve_url.split("token=")[1]

        # Bad token -> 401
        self.assertEqual(self.client.get(f"/api/tasks/{tid}/webhook-act?token=invalid").status_code, 401)

        # Valid 1-click Slack approval executes task
        with patch("app.adk_runner.run_adk_chat", return_value={"ok": True, "degraded": False, "tools_used": ["sf_deploy_flow"], "reply": "Deployed Flow"}):
            r_act = self.client.get(f"/api/tasks/{tid}/webhook-act?token={token}")
        self.assertEqual(r_act.status_code, 200)
        self.assertIn("Approved & Executed", r_act.text)
        self.assertEqual(store.get_task(org, tid)["approved_by"], "webhook:slack-admin")

        # Replay of same approval link -> 404 (no longer pending)
        self.assertEqual(self.client.get(f"/api/tasks/{tid}/webhook-act?token={token}").status_code, 404)

    def test_debug_video_proof_ssrf_and_signed_streaming(self) -> None:
        from app import debug_video_service

        up = self.client.post(
            "/api/auth/signup",
            json={"email": "dbg@avtara.com", "password": "Password123!", "company": "DbgOrg"},
        ).json()
        org = up["org"]["id"]
        hdrs = {"Authorization": f"Bearer {up['token']}"}

        # 1. SSRF protection blocks external untrusted hosts
        r_ssrf = self.client.post(
            "/api/debug/record-proof",
            headers=hdrs,
            json={"target_url": "https://169.254.169.254/latest/meta-data/"},
        )
        self.assertEqual(r_ssrf.status_code, 400)

        # 2. Signed video proof token streams .webm file and rejects bad tokens
        proof_id = "prf_testvideo01"
        vpath = debug_video_service.get_proof_video_path(org, proof_id)
        vpath.parent.mkdir(parents=True, exist_ok=True)
        vpath.write_bytes(b"WEBM_FAKE_BYTES")
        tok = debug_video_service.create_proof_video_token(org, proof_id)

        self.assertEqual(self.client.get(f"/api/proofs/{proof_id}/video?token=bad").status_code, 401)
        r_vid = self.client.get(f"/api/proofs/{proof_id}/video?token={tok}")
        self.assertEqual(r_vid.status_code, 200)
        self.assertEqual(r_vid.content, b"WEBM_FAKE_BYTES")

        # 3. Chat triggers debug_video_proof cleanly
        fake_res = {
            "ok": True,
            "proof_id": proof_id,
            "url": "http://127.0.0.1:8000/login",
            "console_errors": [],
            "page_errors": [],
            "failed_requests": [],
            "diagnosis": "All checks passed with 0 console errors and 0 failed requests.",
            "video_available": True,
            "video_url": f"/api/proofs/{proof_id}/video?token={tok}",
        }
        with patch("app.debug_video_service.run_debug_and_record_proof", return_value=fake_res):
            r_chat = self.client.post("/api/chat", headers=hdrs, json={"message": "debug /login and record video"})
        self.assertEqual(r_chat.status_code, 200)
        self.assertEqual(r_chat.json()["action"], "debug_video_proof")
        self.assertEqual(r_chat.json()["video_url"], fake_res["video_url"])













if __name__ == "__main__":
    unittest.main()
