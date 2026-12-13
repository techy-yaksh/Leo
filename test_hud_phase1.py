"""
Island HUD Phase 1 tests (deadlines / clipboard ring / privacy mode):
- Deterministic deadline parser (ISO, weekday, tomorrow, relative, tag, defaults).
- /api/deadlines CRUD + validation + ordering.
- deadline_soon / deadline_due notifications fire exactly once.
- Clipboard ring: dedupe, 12-item unpinned cap, pin survival, snippets,
  delete/clear, pause flag.
- Privacy mode blocks screen capture and clipboard capture, persists via
  app_state, and broadcasts a "privacy" event.
All DB writes go to a temp leo_hud.db (hud_store.DB_PATH is overridden).
"""

import queue
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

import config
from services import clipboard_service, deadline_service, hud_events, hud_store, server_service


class ParserTests(unittest.TestCase):
    NOW = datetime(2026, 12, 13, 10, 0)  # Sunday

    def parse(self, text):
        return deadline_service.parse_deadline(text, now=self.NOW)

    def test_01_iso_with_time(self):
        result = self.parse("Algo assignment 2026-12-18 17:00")
        self.assertEqual(result["title"], "Algo assignment")
        expected = datetime(2026, 12, 18, 17, 0).timestamp()
        self.assertAlmostEqual(result["due"], expected, delta=1)

    def test_02_tomorrow_with_time(self):
        result = self.parse("DBMS lab tomorrow 5pm")
        self.assertEqual(result["title"], "DBMS lab")
        self.assertAlmostEqual(
            result["due"], datetime(2026, 12, 14, 17, 0).timestamp(), delta=1
        )

    def test_03_weekday_next_occurrence(self):
        result = self.parse("OS quiz Fri 11am")
        self.assertEqual(result["title"], "OS quiz")
        self.assertAlmostEqual(
            result["due"], datetime(2026, 12, 18, 11, 0).timestamp(), delta=1
        )

    def test_04_weekday_already_passed_rolls_a_week(self):
        # Sunday 10:00 + "sun 9am" -> next Sunday 09:00 (7 days out).
        result = self.parse("Revision sun 9am")
        self.assertAlmostEqual(
            result["due"], datetime(2026, 12, 20, 9, 0).timestamp(), delta=1
        )

    def test_05_relative_hours(self):
        result = self.parse("CN report in 3 hours")
        self.assertAlmostEqual(
            result["due"], (self.NOW + timedelta(hours=3)).timestamp(), delta=1
        )

    def test_06_time_only_future_and_past(self):
        future = self.parse("quiz 11am")
        self.assertAlmostEqual(
            future["due"], datetime(2026, 12, 13, 11, 0).timestamp(), delta=1
        )
        past = self.parse("quiz 9am")
        self.assertAlmostEqual(
            past["due"], datetime(2026, 12, 14, 9, 0).timestamp(), delta=1
        )

    def test_07_date_without_time_defaults_to_end_of_day(self):
        result = self.parse("submit report tomorrow")
        self.assertAlmostEqual(
            result["due"], datetime(2026, 12, 14, 23, 59).timestamp(), delta=1
        )

    def test_08_tag_extracted(self):
        result = self.parse("Maths viva today 9:30am #Viva")
        self.assertEqual(result["title"], "Maths viva")
        self.assertEqual(result["tag"], "viva")
        self.assertAlmostEqual(
            result["due"], datetime(2026, 12, 13, 9, 30).timestamp(), delta=1
        )

    def test_09_noon_and_midnight(self):
        self.assertAlmostEqual(
            self.parse("lunch tomorrow noon")["due"],
            datetime(2026, 12, 14, 12, 0).timestamp(),
            delta=1,
        )
        self.assertAlmostEqual(
            self.parse("cutoff tomorrow midnight")["due"],
            datetime(2026, 12, 14, 0, 0).timestamp(),
            delta=1,
        )

    def test_10_invalid_and_empty_raise(self):
        with self.assertRaises(ValueError):
            self.parse("OS quiz")
        with self.assertRaises(ValueError):
            self.parse("   ")
        with self.assertRaises(ValueError):
            self.parse("bad date 2026-13-45 10:00")


class HudApiTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self._tmp = tmp
        hud_store.close()
        self._old_path = hud_store.DB_PATH
        hud_store.DB_PATH = Path(tmp.name) / "leo_hud.db"
        clipboard_service._last_seen = None
        self.client = server_service.app.test_client()
        self.events = hud_events.register_subscriber()
        self.addCleanup(hud_events.unregister_subscriber, self.events)

    def tearDown(self):
        hud_store.close()
        hud_store.DB_PATH = self._old_path
        clipboard_service._last_seen = None
        self._tmp.cleanup()

    def drain(self, wanted=None):
        found = []
        while True:
            try:
                evt = self.events.get_nowait()
            except queue.Empty:
                break
            if wanted is None or evt.get("type") == wanted:
                found.append(evt)
        return found

    def add_deadline(self, text):
        res = self.client.post("/api/deadlines", json={"text": text})
        self.assertEqual(res.status_code, 201, res.get_data(as_text=True))
        return res.get_json()["deadline"]

    # ------------------------------------------------------------------ deadlines

    def test_11_add_via_natural_language(self):
        item = self.add_deadline("DBMS lab tomorrow 5pm #lab")
        self.assertEqual(item["title"], "DBMS lab")
        self.assertEqual(item["tag"], "lab")
        self.assertFalse(item["completed"])
        self.assertGreater(item["due"], datetime.now().timestamp())

    def test_12_add_structured_payload(self):
        due = datetime.now().timestamp() + 7200
        res = self.client.post(
            "/api/deadlines", json={"title": "Viva prep", "tag": "viva", "due": due}
        )
        self.assertEqual(res.status_code, 201)
        self.assertAlmostEqual(res.get_json()["deadline"]["due"], due, delta=1)

    def test_13_invalid_text_rejected(self):
        res = self.client.post("/api/deadlines", json={"text": "no date here"})
        self.assertEqual(res.status_code, 400)
        self.assertFalse(res.get_json()["ok"])

    def test_14_list_orders_pending_by_due(self):
        far = self.client.post(
            "/api/deadlines",
            json={"title": "Far", "due": datetime.now().timestamp() + 86400},
        ).get_json()["deadline"]
        near = self.client.post(
            "/api/deadlines",
            json={"title": "Near", "due": datetime.now().timestamp() + 3600},
        ).get_json()["deadline"]
        self.client.post("/api/deadlines/" + far["id"] + "/complete")

        items = self.client.get("/api/deadlines").get_json()["deadlines"]
        pending = [i for i in items if not i["completed"]]
        self.assertEqual(pending[0]["id"], near["id"])
        self.assertEqual(items[-1]["id"], far["id"])

    def test_15_complete_and_delete(self):
        item = self.add_deadline("submit assignment in 2 days")
        res = self.client.post("/api/deadlines/" + item["id"] + "/complete")
        self.assertTrue(res.get_json()["deadline"]["completed"])
        res = self.client.post("/api/deadlines/does-not-exist/complete")
        self.assertEqual(res.status_code, 404)
        res = self.client.delete("/api/deadlines/" + item["id"])
        self.assertEqual(res.status_code, 200)
        self.assertEqual(self.client.delete("/api/deadlines/" + item["id"]).status_code, 404)

    def test_16_deadline_soon_fires_once(self):
        due = datetime.now().timestamp() + 1800
        item = deadline_service.add_deadline(title="Quiz", due=due)
        self.drain()
        self.assertEqual(deadline_service.check_due_deadlines(), 1)
        events = self.drain("deadline_soon")
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["data"]["id"], item["id"])
        self.assertGreaterEqual(events[0]["data"]["minutes_left"], 1)
        # Second pass must not re-fire.
        self.assertEqual(deadline_service.check_due_deadlines(), 0)

    def test_17_deadline_due_fires_once(self):
        due = datetime.now().timestamp() - 300
        item = deadline_service.add_deadline(title="Late lab", due=due)
        self.drain()
        self.assertEqual(deadline_service.check_due_deadlines(), 1)
        events = self.drain("deadline_due")
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["data"]["id"], item["id"])
        self.assertGreaterEqual(events[0]["data"]["overdue_minutes"], 0)
        self.assertEqual(deadline_service.check_due_deadlines(), 0)

    def test_18_completed_deadlines_do_not_notify(self):
        item = deadline_service.add_deadline(
            title="Done already", due=datetime.now().timestamp() - 60
        )
        deadline_service.complete_deadline(item["id"])
        self.drain()
        self.assertEqual(deadline_service.check_due_deadlines(), 0)

    # ------------------------------------------------------------------ clipboard

    def test_19_clipboard_dedupe(self):
        first = clipboard_service.record("hello world")
        self.assertIsNotNone(first)
        self.assertIsNone(clipboard_service.record("hello world"))
        self.assertIsNotNone(clipboard_service.record("second copy"))

    def test_20_unpinned_cap_and_pin_survival(self):
        for i in range(15):
            clipboard_service.record("entry %d" % i)
        items = clipboard_service.list_items()
        self.assertEqual(len([i for i in items if not i["pinned"]]), clipboard_service.MAX_UNPINNED)
        pinned = clipboard_service.list_items()[0]
        clipboard_service.set_pinned(pinned["id"], True)
        for i in range(15, 30):
            clipboard_service.record("entry %d" % i)
        pinned_now = [i for i in clipboard_service.list_items() if i["pinned"]]
        self.assertEqual(len(pinned_now), 1)
        self.assertEqual(pinned_now[0]["id"], pinned["id"])

    def test_21_snippet_delete_and_clear(self):
        snippet = clipboard_service.add_snippet("pip install flask")
        self.assertTrue(snippet["pinned"])
        clipboard_service.record("temp copy")
        removed = clipboard_service.clear_unpinned()
        self.assertGreaterEqual(removed, 1)
        remaining = clipboard_service.list_items()
        self.assertEqual(len(remaining), 1)
        self.assertTrue(remaining[0]["pinned"])
        self.assertTrue(clipboard_service.delete_item(snippet["id"]))
        self.assertEqual(clipboard_service.list_items(), [])

    def test_22_clipboard_api_shape_and_pause(self):
        clipboard_service.record("api copy")
        data = self.client.get("/api/clipboard").get_json()
        self.assertEqual(len(data["items"]), 1)
        self.assertFalse(data["paused"])
        res = self.client.post("/api/clipboard/pause", json={"paused": True})
        self.assertTrue(res.get_json()["paused"])
        self.assertTrue(clipboard_service.is_paused())
        self.client.post("/api/clipboard/pause", json={"paused": False})
        self.assertFalse(clipboard_service.is_paused())

    def test_23_snippet_endpoint_and_pin_endpoint(self):
        res = self.client.post("/api/clipboard/snippet", json={"content": "git status"})
        self.assertEqual(res.status_code, 201)
        item = res.get_json()["item"]
        res = self.client.post("/api/clipboard/pin", json={"id": item["id"], "pinned": False})
        self.assertFalse(res.get_json()["item"]["pinned"])
        self.assertEqual(
            self.client.post("/api/clipboard/pin", json={"id": "nope"}).status_code, 404
        )
        self.assertEqual(
            self.client.post("/api/clipboard/snippet", json={"content": "  "}).status_code, 400
        )

    # ------------------------------------------------------------------ privacy

    def test_24_privacy_blocks_capture_and_vision(self):
        res = self.client.post("/api/privacy", json={"enabled": True})
        self.assertTrue(res.get_json()["enabled"])
        self.assertTrue(self.client.get("/api/privacy").get_json()["enabled"])

        # Clipboard capture is suppressed while privacy is on.
        self.assertIsNone(clipboard_service.record("secret copy"))
        self.assertTrue(clipboard_service.is_paused())

        # Screen analysis is refused before any capture happens.
        vision = self.client.post("/trigger_vision", json={"prompt": "what is this?"})
        self.assertEqual(vision.status_code, 403)
        self.assertEqual(vision.get_json()["status"], "blocked")

        events = self.drain("privacy")
        self.assertEqual(len(events), 1)
        self.assertTrue(events[0]["data"]["enabled"])

        self.client.post("/api/privacy", json={"enabled": False})
        self.assertIsNotNone(clipboard_service.record("visible copy"))

    def test_25_privacy_persists_in_app_state(self):
        self.client.post("/api/privacy", json={"enabled": True})
        self.assertTrue(hud_store.get_flag("privacy"))
        self.client.post("/api/privacy", json={"enabled": False})
        self.assertFalse(hud_store.get_flag("privacy"))

    # ------------------------------------------------------------------ frontend

    def test_26_frontend_contains_island_hud_wiring(self):
        html = (config.BASE_DIR / "leo_frontend.html").read_text(encoding="utf-8")
        for marker in (
            'data-view="deadlines"',
            'id="view-deadlines"',
            'data-view="clipboard"',
            'id="view-clipboard"',
            'id="btn-privacy"',
            'id="pill-deadline-text"',
            'id="cb-privacy"',
            "/api/deadlines",
            "/api/clipboard",
            "/api/privacy",
        ):
            self.assertIn(marker, html)


if __name__ == "__main__":
    unittest.main(verbosity=2)
