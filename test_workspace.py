"""
Workspace backend tests (full-screen chat + SQLite history):
- chat_store CRUD: create/list/rename/delete, auto-title, active fallback.
- /workspace page + /api/chats REST verbs.
- /stream_command source="workspace": structured (expanded), silent by
  default (SpeechSession never constructed), persists both turns, emits
  chat_message events tagged with the session + source.
- speak:true constructs a SpeechSession with summary_only=False.
- /process_command (Island Pill): persists + speaks by default.
All DB writes go to a temp file (chat_store.DB_PATH is overridden).
"""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from services import chat_store, server_service


class FakeSpeechSession:
    instances = []

    def __init__(self, t_ref=None, summary_only=False):
        self.t_ref = t_ref
        self.summary_only = summary_only
        self.fed = []
        self.is_finished = False
        FakeSpeechSession.instances.append(self)

    def feed(self, sentence):
        self.fed.append(sentence)

    def end(self):
        self.is_finished = True


def fake_stream(user_input, is_expanded=False, surface="pill"):
    fake_stream.surfaces.append(surface)
    yield {"type": "token", "data": "Hello "}
    yield {"type": "token", "data": "world."}

fake_stream.surfaces = []


class ChatStoreTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self._tmp = tmp
        self._old_path = chat_store.DB_PATH
        chat_store.close()
        chat_store.DB_PATH = Path(tmp.name) / "leo_chats.db"

    def tearDown(self):
        chat_store.close()
        chat_store.DB_PATH = self._old_path
        self._tmp.cleanup()

    def test_01_create_list_and_active(self):
        a = chat_store.create_session()
        b = chat_store.create_session("Second thread")
        self.assertEqual(chat_store.get_active_session_id(), b["id"])
        sessions = chat_store.list_sessions()
        self.assertEqual([s["id"] for s in sessions], [b["id"], a["id"]])
        self.assertEqual(sessions[0]["title"], "Second thread")
        self.assertEqual(sessions[0]["message_count"], 0)

    def test_02_auto_title_and_message_count(self):
        s = chat_store.create_session()
        chat_store.append_message(s["id"], "user", "How do I   organize\nmy desktop?")
        chat_store.append_message(s["id"], "assistant", "Here is a plan.")
        got = chat_store.get_session(s["id"])
        self.assertEqual(got["title"], "How do I organize")
        self.assertEqual(got["message_count"], 2)
        msgs = chat_store.get_messages(s["id"])
        self.assertEqual([m["role"] for m in msgs], ["user", "assistant"])

    def test_03_auto_title_truncates(self):
        s = chat_store.create_session()
        chat_store.append_message(s["id"], "user", "x" * 120)
        title = chat_store.get_session(s["id"])["title"]
        self.assertEqual(len(title), chat_store.AUTO_TITLE_MAX)
        self.assertTrue(title.endswith("…"))

    def test_04_rename(self):
        s = chat_store.create_session()
        self.assertTrue(chat_store.rename_session(s["id"], "Renamed"))
        self.assertEqual(chat_store.get_session(s["id"])["title"], "Renamed")
        self.assertFalse(chat_store.rename_session("missing", "x"))
        self.assertFalse(chat_store.rename_session(s["id"], "   "))

    def test_05_delete_falls_back(self):
        a = chat_store.create_session("A")
        b = chat_store.create_session("B")
        new_active = chat_store.delete_session(b["id"])
        self.assertEqual(new_active, a["id"])
        self.assertIsNone(chat_store.get_session(b["id"]))
        # Deleting the last thread creates a fresh one.
        new_active = chat_store.delete_session(a["id"])
        self.assertIsNotNone(chat_store.get_session(new_active))

    def test_06_get_or_create_active(self):
        s = chat_store.get_or_create_active_session()
        self.assertEqual(chat_store.get_active_session_id(), s["id"])
        again = chat_store.get_or_create_active_session()
        self.assertEqual(again["id"], s["id"])


class WorkspaceApiTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self._tmp = tmp
        self._old_path = chat_store.DB_PATH
        chat_store.close()
        chat_store.DB_PATH = Path(tmp.name) / "leo_chats.db"

        self.client = server_service.app.test_client()
        patcher = mock.patch.object(server_service, "publish_hud_event")
        self.pub_mock = patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        chat_store.close()
        chat_store.DB_PATH = self._old_path
        self._tmp.cleanup()

    def _chat_events(self):
        return [c for c in self.pub_mock.call_args_list if c.args[0] == "chat_message"]

    # ==========================================================================
    # Page + REST
    # ==========================================================================
    def test_07_workspace_page_and_assets_served(self):
        resp = self.client.get("/workspace")
        self.assertEqual(resp.status_code, 200)
        body = resp.get_data(as_text=True)
        self.assertIn("L.E.O.", body)
        self.assertIn("/static/workspace.css", body)
        self.assertIn("/static/workspace.js", body)

        css = self.client.get("/static/workspace.css")
        self.assertEqual(css.status_code, 200)
        css_body = css.get_data(as_text=True)
        self.assertIn("--bg-canvas", css_body)
        self.assertIn("--accent", css_body)

        js = self.client.get("/static/workspace.js")
        self.assertEqual(js.status_code, 200)
        js_body = js.get_data(as_text=True)
        self.assertIn("/api/chats", js_body)
        self.assertIn("/stream_command", js_body)

    def test_08_chats_rest_verbs(self):
        resp = self.client.get("/api/chats")
        self.assertEqual(resp.status_code, 200)
        first = resp.get_json()["active_session_id"]

        resp = self.client.post("/api/chats", json={"title": "Fresh"})
        self.assertEqual(resp.status_code, 201)
        created = resp.get_json()["session"]
        self.assertEqual(created["title"], "Fresh")

        resp = self.client.patch(f"/api/chats/{created['id']}", json={"title": "Renamed"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()["session"]["title"], "Renamed")

        resp = self.client.get(f"/api/chats/{created['id']}")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()["active_session_id"], created["id"])

        resp = self.client.delete(f"/api/chats/{created['id']}")
        self.assertEqual(resp.status_code, 200)
        self.assertNotEqual(resp.get_json()["active_session_id"], created["id"])

        self.assertEqual(self.client.get("/api/chats/nope").status_code, 404)
        self.assertEqual(self.client.patch("/api/chats/nope", json={"title": "x"}).status_code, 404)
        self.assertEqual(self.client.delete("/api/chats/nope").status_code, 404)

    # ==========================================================================
    # Streaming: silent-by-default, persistence, fan-out
    # ==========================================================================
    def test_09_stream_workspace_silent_by_default(self):
        FakeSpeechSession.instances = []
        session = chat_store.create_session()
        with mock.patch.object(server_service, "process_agent_command_stream", side_effect=fake_stream), \
             mock.patch.object(server_service, "SpeechSession", FakeSpeechSession):
            resp = self.client.post("/stream_command", json={
                "command": "Explain gravity",
                "session_id": session["id"],
                "source": "workspace",
            })
            body = resp.get_data(as_text=True)
        self.assertEqual(resp.status_code, 200)
        self.assertIn("Hello ", body)
        self.assertIn("world.", body)

        # Silent by default: no TTS session constructed for workspace turns.
        self.assertEqual(FakeSpeechSession.instances, [])

        msgs = chat_store.get_messages(session["id"])
        self.assertEqual([m["role"] for m in msgs], ["user", "assistant"])
        self.assertEqual(msgs[1]["content"], "Hello world.")

        events = self._chat_events()
        self.assertEqual(len(events), 2)
        payload = events[0].args[1]
        self.assertEqual(payload["source"], "workspace")
        self.assertEqual(payload["session_id"], session["id"])
        self.assertEqual(payload["role"], "user")

    def test_10_stream_workspace_speak_true_constructs_session(self):
        FakeSpeechSession.instances = []
        session = chat_store.create_session()
        with mock.patch.object(server_service, "process_agent_command_stream", side_effect=fake_stream), \
             mock.patch.object(server_service, "SpeechSession", FakeSpeechSession):
            resp = self.client.post("/stream_command", json={
                "command": "Explain gravity",
                "session_id": session["id"],
                "source": "workspace",
                "speak": True,
            })
            resp.get_data()
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(FakeSpeechSession.instances), 1)
        self.assertFalse(FakeSpeechSession.instances[0].summary_only)

    def test_11_stream_loads_prior_context_before_turn(self):
        session = chat_store.create_session()
        chat_store.append_message(session["id"], "user", "earlier question")
        chat_store.append_message(session["id"], "assistant", "earlier answer")
        with mock.patch.object(server_service, "process_agent_command_stream", side_effect=fake_stream), \
             mock.patch.object(server_service, "SpeechSession", FakeSpeechSession), \
             mock.patch.object(server_service.agent_service, "load_conversation_context") as load_mock:
            resp = self.client.post("/stream_command", json={
                "command": "follow up",
                "session_id": session["id"],
                "source": "workspace",
            })
            resp.get_data()
        load_mock.assert_called_once()
        passed = load_mock.call_args[0][0]
        self.assertEqual([m["content"] for m in passed], ["earlier question", "earlier answer"])

    # ==========================================================================
    # Island Pill turn: persists + speaks by default
    # ==========================================================================
    def test_12_process_command_pill_persists_and_speaks(self):
        session = chat_store.create_session()
        with mock.patch.object(server_service, "execute_intent", return_value="Understood.") as intent_mock:
            resp = self.client.post("/process_command", json={
                "command": "hello there",
                "session_id": session["id"],
            })
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()["response"], "Understood.")
        self.assertEqual(resp.get_json()["session_id"], session["id"])
        _, kwargs = intent_mock.call_args
        self.assertTrue(kwargs["speak_response"])
        self.assertIsNone(kwargs["expanded"])

        msgs = chat_store.get_messages(session["id"])
        self.assertEqual([m["content"] for m in msgs], ["hello there", "Understood."])
        events = self._chat_events()
        self.assertEqual([e.args[1]["source"] for e in events], ["pill", "pill"])

    def test_13_process_command_workspace_silent_and_expanded(self):
        session = chat_store.create_session()
        with mock.patch.object(server_service, "execute_intent", return_value="Done.") as intent_mock:
            resp = self.client.post("/process_command", json={
                "command": "do it",
                "session_id": session["id"],
                "source": "workspace",
            })
        self.assertEqual(resp.status_code, 200)
        _, kwargs = intent_mock.call_args
        self.assertFalse(kwargs["speak_response"])
        self.assertTrue(kwargs["expanded"])
        self.assertFalse(kwargs["mutate_state"])

    # ==========================================================================
    # Isolation: pill chatter stays on the pill; workspace never touches HUD state
    # ==========================================================================
    def test_14_pill_without_session_does_not_persist(self):
        with mock.patch.object(server_service, "execute_intent", return_value="Pong.") as intent_mock:
            resp = self.client.post("/process_command", json={"command": "ping"})
        self.assertEqual(resp.status_code, 200)
        self.assertIsNone(resp.get_json()["session_id"])
        self.assertTrue(intent_mock.call_args.kwargs["mutate_state"])
        self.assertEqual(chat_store.list_sessions(), [])
        self.assertEqual(self._chat_events(), [])

    def test_15_workspace_stream_does_not_touch_hud_state(self):
        FakeSpeechSession.instances = []
        fake_stream.surfaces = []
        session = chat_store.create_session()
        with mock.patch.object(server_service, "process_agent_command_stream", side_effect=fake_stream), \
             mock.patch.object(server_service, "SpeechSession", FakeSpeechSession), \
             mock.patch.object(server_service.state_machine, "transition_to") as trans_mock, \
             mock.patch.object(server_service.state_machine, "update_dialogue") as dialog_mock:
            resp = self.client.post("/stream_command", json={
                "command": "Explain gravity",
                "session_id": session["id"],
                "source": "workspace",
            })
            resp.get_data()
        self.assertEqual(resp.status_code, 200)
        trans_mock.assert_not_called()
        dialog_mock.assert_not_called()
        # Workspace turns route through the workspace surface (own provider).
        self.assertEqual(fake_stream.surfaces, ["workspace"])
        # Chat history still recorded for the workspace thread.
        self.assertEqual(len(chat_store.get_messages(session["id"])), 2)

    def test_16_workspace_process_does_not_touch_hud_state(self):
        session = chat_store.create_session()
        with mock.patch.object(server_service.state_machine, "transition_to") as trans_mock, \
             mock.patch.object(server_service.state_machine, "update_dialogue") as dialog_mock, \
             mock.patch.object(server_service, "process_agent_command", return_value="Answer."):
            resp = self.client.post("/process_command", json={
                "command": "hello workspace",
                "session_id": session["id"],
                "source": "workspace",
            })
        self.assertEqual(resp.status_code, 200)
        trans_mock.assert_not_called()
        dialog_mock.assert_not_called()


if __name__ == "__main__":
    unittest.main(verbosity=2)
