"""
Mothership Control Panel backend tests:
- GET /api/control/state never leaks raw API key values (masked hints only).
- POST /api/control/settings validates, persists to .env, hot-reloads config
  + os.environ + live clients, and broadcasts settings_updated on /hud_events.
- GET /control serves the panel HTML.
- Fleet actions publish the correct /hud_events intents.
All .env writes go to a temp file (settings_service.ENV_PATH is overridden);
real config/os.environ values are snapshotted and restored.
"""

import json
import os
import tempfile
import unittest
from unittest import mock

import config
from services import agent_service, audio_service, server_service, settings_service
from services import speech_service, vision_service


class ControlPanelTests(unittest.TestCase):
    def setUp(self):
        # Temp .env so real secrets/keys are never touched.
        tmp = tempfile.TemporaryDirectory()
        self._tmp = tmp
        settings_service.ENV_PATH = os.path.join(tmp.name, ".env")
        with open(settings_service.ENV_PATH, "w", encoding="utf-8") as f:
            f.write("# temp control-panel env\n")

        # Snapshot config attrs + os.environ for every editable key.
        self._config_backup = {k: getattr(config, k, None) for k in settings_service.EDITABLE_KEYS}
        self._env_backup = {k: os.environ.get(k) for k in settings_service.EDITABLE_KEYS}

        self.client = server_service.app.test_client()

        patcher = mock.patch.object(settings_service, "publish_hud_event")
        self.pub_mock = patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        for key, value in self._config_backup.items():
            if value is None:
                if hasattr(config, key):
                    setattr(config, key, None)
            else:
                setattr(config, key, value)
        for key, value in self._env_backup.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        settings_service.ENV_PATH = config.ENV_PATH
        self._tmp.cleanup()

    # ==========================================================================
    # Secrets masking — zero raw characters may leak
    # ==========================================================================
    def test_01_mask_secret_shape(self):
        self.assertEqual(settings_service.mask_secret("gsk_1234567890abcdef"), "gsk_••••cdef")
        self.assertEqual(settings_service.mask_secret("AIzaSyAbCdEfGh1234"), "AIza••••1234")
        self.assertIsNone(settings_service.mask_secret(""))
        self.assertIsNone(settings_service.mask_secret(None))
        self.assertEqual(settings_service.mask_secret("short"), "••••")

    def test_02_state_masks_raw_keys(self):
        with mock.patch.object(settings_service, "mask_secret", return_value="XXXX••••XXXX"), \
             mock.patch.object(config, "GROQ_API_KEY", "gsk_SUPER_SECRET_VALUE_123"):
            resp = self.client.get("/api/control/state")
        self.assertEqual(resp.status_code, 200)
        body = resp.get_data(as_text=True)
        self.assertNotIn("gsk_SUPER_SECRET_VALUE_123", body)
        state = json.loads(body)
        self.assertIn("secrets", state)
        self.assertIn("GROQ_API_KEY", state["secrets"])
        for key in settings_service.SECRET_KEYS:
            self.assertIn("is_set", state["secrets"][key])
            self.assertIn("hint", state["secrets"][key])
        self.assertIn("settings", state)
        self.assertIn("telemetry", state)
        self.assertIn("fleet", state)

    def test_03_state_never_contains_raw_key_values(self):
        os.environ["GROQ_API_KEY"] = "gsk_unit_test_raw_value_999"
        config.GROQ_API_KEY = "gsk_unit_test_raw_value_999"
        try:
            resp = self.client.get("/api/control/state")
            body = resp.get_data(as_text=True)
            self.assertNotIn("gsk_unit_test_raw_value_999", body)
        finally:
            os.environ.pop("GROQ_API_KEY", None)

    # ==========================================================================
    # Settings apply: validation, persistence, hot reload, broadcast
    # ==========================================================================
    def test_04_post_settings_persists_and_hot_reloads(self):
        with mock.patch.object(audio_service, "refresh_starter_cues") as cues_mock:
            resp = self.client.post("/api/control/settings",
                                    json={"TTS_RATE": "+5%", "LEO_PERSONA_MODE": "neutral"})
        self.assertEqual(resp.status_code, 200)
        report = resp.get_json()
        self.assertTrue(report["ok"])
        self.assertEqual(sorted(report["applied"]), ["LEO_PERSONA_MODE", "TTS_RATE"])
        self.assertTrue(report["cues_refreshed"])
        cues_mock.assert_called_once()

        self.assertEqual(config.TTS_RATE, "+5%")
        self.assertEqual(os.environ["TTS_RATE"], "+5%")
        self.assertEqual(config.LEO_PERSONA_MODE, "neutral")

        with open(settings_service.ENV_PATH, "r", encoding="utf-8") as f:
            env_text = f.read()
        self.assertIn("TTS_RATE", env_text)
        self.assertIn("+5%", env_text)
        self.assertIn("LEO_PERSONA_MODE", env_text)
        self.assertIn("neutral", env_text)

        # settings_updated broadcast contains key NAMES only, never values.
        self.pub_mock.assert_called_once()
        args, kwargs = self.pub_mock.call_args
        self.assertEqual(args[0], "settings_updated")
        payload = args[1]
        self.assertEqual(sorted(payload["applied"]), ["LEO_PERSONA_MODE", "TTS_RATE"])
        self.assertNotIn("+5%", json.dumps(payload))

    def test_05_post_settings_voice_change_refreshes_cues(self):
        with mock.patch.object(audio_service, "refresh_starter_cues") as cues_mock:
            resp = self.client.post("/api/control/settings", json={"TTS_VOICE": "en-GB-ThomasNeural"})
        self.assertEqual(resp.status_code, 200)
        cues_mock.assert_called_once()
        self.assertEqual(config.TTS_VOICE, "en-GB-ThomasNeural")

    def test_06_post_settings_secret_hot_reloads_clients(self):
        key = "gsk_test_abcdef123456"
        with mock.patch.object(agent_service, "refresh_clients", return_value=True) as a, \
             mock.patch.object(speech_service, "refresh_clients", return_value=True) as s, \
             mock.patch.object(vision_service, "refresh_clients", return_value=True) as v:
            resp = self.client.post("/api/control/settings", json={"GROQ_API_KEY": key})
        self.assertEqual(resp.status_code, 200)
        report = resp.get_json()
        self.assertTrue(report["ok"])
        self.assertTrue(report["clients_reloaded"])
        a.assert_called_once()
        s.assert_called_once()
        v.assert_called_once()
        self.assertEqual(config.GROQ_API_KEY, key)
        self.assertEqual(os.environ["GROQ_API_KEY"], key)
        with open(settings_service.ENV_PATH, "r", encoding="utf-8") as f:
            self.assertIn("GROQ_API_KEY", f.read())
        # Broadcast payload must never carry the raw key.
        self.assertNotIn(key, json.dumps(self.pub_mock.call_args))

    def test_07_post_settings_clear_secret(self):
        resp = self.client.post("/api/control/settings", json={"GEMINI_API_KEY": ""})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(config.GEMINI_API_KEY, "")

    def test_08_post_settings_validation_rejects(self):
        bad_payloads = [
            {"TTS_RATE": "+99%"},           # out of range
            {"TTS_RATE": "fast"},           # malformed
            {"TTS_PITCH": "-99Hz"},         # out of range
            {"LEO_PERSONA_MODE": "pirate"}, # invalid enum
            {"TTS_VOICE": "bad voice name!"},  # invalid custom voice
            {"GROQ_MODEL": "has space"},    # invalid model id
            {"NOT_A_KEY": "x"},             # unknown key
        ]
        for payload in bad_payloads:
            resp = self.client.post("/api/control/settings", json=payload)
            self.assertEqual(resp.status_code, 400, f"payload should be rejected: {payload}")
            self.assertFalse(resp.get_json()["ok"])
            self.assertTrue(resp.get_json()["errors"])
        self.pub_mock.assert_not_called()

    def test_09_bool_keys(self):
        resp = self.client.post("/api/control/settings",
                                json={"STARTER_CUES_ENABLED": False,
                                      "VISION_ENABLED": False,
                                      "AUTO_SUMMARY_SPEECH": False,
                                      "WAKE_WORD_ENABLED": True})
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(config.STARTER_CUES_ENABLED)
        self.assertFalse(config.VISION_ENABLED)
        self.assertFalse(config.AUTO_SUMMARY_SPEECH)
        self.assertTrue(config.WAKE_WORD_ENABLED)
        report = resp.get_json()
        self.assertEqual(report["needs_restart"], ["WAKE_WORD_ENABLED"])

    # ==========================================================================
    # Pages & endpoints
    # ==========================================================================
    def test_10_control_page_served(self):
        resp = self.client.get("/control")
        self.assertEqual(resp.status_code, 200)
        body = resp.get_data(as_text=True)
        self.assertIn("Mothership Control Panel", body)
        self.assertIn("API Keys", body)
        self.assertIn("Voice", body)
        self.assertIn("Ships", body)
        self.assertIn("/static/control_panel.css", body)
        self.assertIn("/static/control_panel.js", body)

        css = self.client.get("/static/control_panel.css")
        self.assertEqual(css.status_code, 200)
        css_body = css.get_data(as_text=True)
        self.assertIn("--bg-canvas", css_body)
        self.assertIn("#13161c", css_body)

        js = self.client.get("/static/control_panel.js")
        self.assertEqual(js.status_code, 200)
        js_body = js.get_data(as_text=True)
        self.assertIn("/api/control/state", js_body)
        self.assertIn("/api/control/fleet", js_body)

    def test_11_test_voice_uses_audio_service(self):
        with mock.patch.object(audio_service, "speak") as speak_mock:
            resp = self.client.post("/api/control/test_voice", json={})
        self.assertEqual(resp.status_code, 200)
        speak_mock.assert_called_once()
        self.assertIn("Voice calibration", speak_mock.call_args[0][0])

    def test_12_fleet_open_control_panel_publishes_intent(self):
        resp = self.client.post("/api/control/fleet", json={"action": "open_control_panel"})
        self.assertEqual(resp.status_code, 200)
        args, _ = self.pub_mock.call_args
        self.assertEqual(args[0], "open_control_panel")

    def test_13_fleet_toggle_pill_explicit(self):
        resp = self.client.post("/api/control/fleet",
                                json={"action": "toggle_pill_visibility", "visible": False})
        self.assertEqual(resp.status_code, 200)
        args, _ = self.pub_mock.call_args
        self.assertEqual(args[0], "hud_visibility")
        self.assertEqual(args[1], {"action": "hide"})

    def test_14_fleet_unknown_action_rejected(self):
        resp = self.client.post("/api/control/fleet", json={"action": "self_destruct"})
        self.assertEqual(resp.status_code, 400)

    def test_15_fleet_open_chat_workspace_publishes_open_workspace(self):
        resp = self.client.post("/api/control/fleet", json={"action": "open_chat_workspace"})
        self.assertEqual(resp.status_code, 200)
        types = [c.args[0] for c in self.pub_mock.call_args_list]
        self.assertIn("open_workspace", types)
        self.assertNotIn("hud_toggle", types)

    def test_16_fleet_caption_actions(self):
        for action in ("workspace_minimize", "workspace_toggle_maximize", "workspace_close",
                       "control_panel_minimize", "control_panel_close"):
            self.pub_mock.reset_mock()
            resp = self.client.post("/api/control/fleet", json={"action": action})
            self.assertEqual(resp.status_code, 200)
            self.assertTrue(resp.get_json()["ok"])
            self.assertEqual(self.pub_mock.call_args.args[0], action)


if __name__ == "__main__":
    unittest.main(verbosity=2)
