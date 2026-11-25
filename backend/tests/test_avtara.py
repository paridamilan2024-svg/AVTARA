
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
        for path in ("/", "/meetings", "/agents", "/tasks", "/settings", "/billing", "/login",
                     "/static/avtara-shell.css", "/static/avtara-shell.js"):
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

        upgraded = self.client.post("/api/org/plan", headers={"X-Org-Id": org}, json={"plan": "pro"}).json()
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
        mock_adk.assert_called_once_with(org, "Schedule a sync tomorrow at 10am")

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
        with patch.object(salesforce_service.httpx, "request", return_value=fake_resp) as mock_http:
            lead_res = crm_tools["sf_create_lead"](last_name="Patel", company="Acme")
            pipe_res = ana_tools["sf_pipeline_summary"]()
        self.assertTrue(lead_res["ok"])
        self.assertTrue(pipe_res["ok"])
        self.assertEqual(mock_http.call_count, 2)
        self.assertIn("https://acme.my.salesforce.com", mock_http.call_args_list[0].args[1])

        # Verify Agent-as-Tool and Loop & Critic patterns
        agent_tools = adk_runner.build_org_agent_tools(org_a)
        tool_names = [t.name for t in agent_tools]
        self.assertEqual(
            tool_names,
            ["sf_crm_agent", "sf_admin_agent", "sf_analytics_agent", "sf_developer_agent", "sf_build_review_loop", "sf_critic_agent"],
        )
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
        from app.auth import create_session_token

        login_a = self.client.post(
            "/api/auth/login-org",
            json={"name": "TenantA", "owner_key": "alice@tenanta.com"},
        ).json()
        login_b = self.client.post(
            "/api/auth/login-org",
            json={"name": "TenantB", "owner_key": "bob@tenantb.com"},
        ).json()
        org_a = login_a["org"]["id"]
        org_b = login_b["org"]["id"]
        tok_a = login_a["token"]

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


if __name__ == "__main__":
    unittest.main()
