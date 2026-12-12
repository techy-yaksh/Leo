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
from pathlib import Path
from unittest import mock

import config
from services import agent_service, audio_service, server_service, settings_service
from services import speech_service, vision_service

_POOL_ENVS = ("GROQ_API_KEYS", "GEMINI_API_KEYS", "OPENROUTER_API_KEYS")


class ControlPanelTests(unittest.TestCase):
    def setUp(self):
        # Temp .env so real secrets/keys are never touched.
        tmp = tempfile.TemporaryDirectory()
        self._tmp = tmp
        settings_service.ENV_PATH = os.path.join(tmp.name, ".env")
        with open(settings_service.ENV_PATH, "w", encoding="utf-8") as f:
            f.write("# temp control-panel env\n")

        # Temp API profile store (exists-but-empty => no .env seeding).
        self._profiles_backup = settings_service.API_PROFILES_PATH
        profiles_path = Path(tmp.name) / "api_profiles.json"
        profiles_path.write_text(json.dumps({"hud": [], "workspace": [], "vision": []}),
                                 encoding="utf-8")
        settings_service.API_PROFILES_PATH = profiles_path
        settings_service._profiles_cache = None

        # Snapshot config attrs + os.environ for every editable key + pools.
        backup_keys = settings_service.EDITABLE_KEYS + _POOL_ENVS
        self._config_backup = {k: getattr(config, k, None) for k in backup_keys}
        self._env_backup = {k: os.environ.get(k) for k in backup_keys}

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
        settings_service.API_PROFILES_PATH = self._profiles_backup
        settings_service._profiles_cache = None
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
        # TTS voice dropdown is populated server-side (never blank on load).
        self.assertIn('<select id="tts-voice">', body)
        self.assertIn('<option value="en-GB-RyanNeural">', body)
        self.assertIn('<option value="en-IN-PrabhatNeural">', body)
        self.assertIn('<option value="en-US-JennyNeural">', body)
        # Surface-first API manager is present.
        self.assertIn("+ Add HUD API", body)
        self.assertIn("+ Add Workspace API", body)
        self.assertIn("+ Add Vision API", body)
        self.assertIn('id="api-modal"', body)

        css = self.client.get("/static/control_panel.css")
        self.assertEqual(css.status_code, 200)
        css_body = css.get_data(as_text=True)
        self.assertIn("--bg-canvas", css_body)
        self.assertIn("#13161c", css_body)
        self.assertIn("color-scheme: dark", css_body)
        self.assertIn("select, select option", css_body)

        js = self.client.get("/static/control_panel.js")
        self.assertEqual(js.status_code, 200)
        js_body = js.get_data(as_text=True)
        self.assertIn("/api/control/state", js_body)
        self.assertIn("/api/control/fleet", js_body)
        self.assertIn("/api/control/api_profiles", js_body)
        self.assertIn("applyStateToUI", js_body)
        # Per-card Edit action + custom base URL display + edit-mode modal.
        self.assertIn('data-act="edit"', js_body)
        self.assertIn("api-base-url", js_body)
        self.assertIn("Leave blank to keep existing key", js_body)
        self.assertIn('action: "update"', js_body)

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

    # ==========================================================================
    # Multi-key vault: /api/control/keys (add / remove / reorder)
    # ==========================================================================
    def _clear_pool_envs(self):
        for env in ("GROQ_API_KEYS", "GEMINI_API_KEYS", "OPENROUTER_API_KEYS",
                    "GROQ_API_KEY", "GEMINI_API_KEY"):
            os.environ.pop(env, None)

    def test_17_vault_add_remove_reorder(self):
        self._clear_pool_envs()
        try:
            # add (returns masked hints only)
            with mock.patch.object(agent_service, "refresh_clients", return_value=True), \
                 mock.patch.object(speech_service, "refresh_clients", return_value=True), \
                 mock.patch.object(vision_service, "refresh_clients", return_value=True):
                resp = self.client.post("/api/control/keys",
                                        json={"action": "add", "provider": "openrouter",
                                              "api_key": "sk-or-unit-1111"})
            self.assertEqual(resp.status_code, 200)
            body_text = resp.get_data(as_text=True)
            self.assertNotIn("sk-or-unit-1111", body_text)  # raw never echoed
            self.assertEqual(resp.get_json()["keys"], [{"index": 0, "hint": settings_service.mask_secret("sk-or-unit-1111")}])

            resp = self.client.post("/api/control/keys",
                                    json={"action": "add", "provider": "openrouter",
                                          "api_key": "sk-or-unit-2222"})
            self.assertEqual(resp.status_code, 200)

            # persisted to temp .env + os.environ + config
            with open(settings_service.ENV_PATH, "r", encoding="utf-8") as f:
                self.assertIn("OPENROUTER_API_KEYS", f.read())
            self.assertEqual(config.OPENROUTER_API_KEYS,
                             ["sk-or-unit-1111", "sk-or-unit-2222"])
            self.assertEqual(os.environ["OPENROUTER_API_KEYS"],
                             "sk-or-unit-1111,sk-or-unit-2222")

            # duplicate add rejected
            resp = self.client.post("/api/control/keys",
                                    json={"action": "add", "provider": "openrouter",
                                          "api_key": "sk-or-unit-1111"})
            self.assertEqual(resp.status_code, 400)

            # reorder: promote index 1 to primary
            resp = self.client.post("/api/control/keys",
                                    json={"action": "reorder", "provider": "openrouter", "index": 1})
            self.assertEqual(resp.status_code, 200)
            self.assertEqual([k["hint"] for k in resp.get_json()["keys"]], [
                settings_service.mask_secret("sk-or-unit-2222"),
                settings_service.mask_secret("sk-or-unit-1111"),
            ])
            self.assertEqual(config.OPENROUTER_API_KEYS[0], "sk-or-unit-2222")

            # remove
            resp = self.client.post("/api/control/keys",
                                    json={"action": "remove", "provider": "openrouter", "index": 1})
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(len(resp.get_json()["keys"]), 1)

            # remove out of range -> 400
            resp = self.client.post("/api/control/keys",
                                    json={"action": "remove", "provider": "openrouter", "index": 5})
            self.assertEqual(resp.status_code, 400)
        finally:
            self._clear_pool_envs()

    def test_18_state_key_pools_masked_only(self):
        os.environ["GROQ_API_KEYS"] = "gsk_pool_secret_aaa, gsk_pool_secret_bbb"
        os.environ["GROQ_API_KEY"] = ""
        with mock.patch.object(config, "GROQ_API_KEY", ""):
            try:
                resp = self.client.get("/api/control/state")
                body = resp.get_data(as_text=True)
                self.assertNotIn("gsk_pool_secret_aaa", body)
                self.assertNotIn("gsk_pool_secret_bbb", body)
                pools = json.loads(body)["key_pools"]
                self.assertEqual([c["hint"] for c in pools["groq"]],
                                 [settings_service.mask_secret("gsk_pool_secret_aaa"),
                                  settings_service.mask_secret("gsk_pool_secret_bbb")])
                self.assertIn("openrouter", pools)
            finally:
                os.environ.pop("GROQ_API_KEYS", None)

    def test_19_routing_settings_apply_and_validate(self):
        resp = self.client.post("/api/control/settings", json={
            "WORKSPACE_PROVIDER": "groq",
            "WORKSPACE_MODEL": "llama-3.3-70b-versatile",
        })
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(config.WORKSPACE_PROVIDER, "groq")
        self.assertEqual(config.WORKSPACE_MODEL, "llama-3.3-70b-versatile")
        self.assertEqual(os.environ["WORKSPACE_PROVIDER"], "groq")

        # state exposes the routing block
        state = self.client.get("/api/control/state").get_json()
        self.assertEqual(state["settings"]["routing"]["WORKSPACE_PROVIDER"], "groq")
        self.assertIn("providers", state["settings"]["routing"])

        # invalid provider / model rejected
        for payload in ({"PILL_PROVIDER": "azure"},
                        {"PILL_MODEL": "bad model"},
                        {"VISION_PROVIDER": "GPT"}):
            resp = self.client.post("/api/control/settings", json=payload)
            self.assertEqual(resp.status_code, 400, f"should reject: {payload}")

    def test_20_legacy_secret_promotes_pool_primary(self):
        self._clear_pool_envs()
        try:
            key = "gsk_promote_me_777"
            with mock.patch.object(agent_service, "refresh_clients", return_value=True), \
                 mock.patch.object(speech_service, "refresh_clients", return_value=True), \
                 mock.patch.object(vision_service, "refresh_clients", return_value=True):
                resp = self.client.post("/api/control/settings", json={"GROQ_API_KEY": key})
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(config.GROQ_API_KEYS[0], key)
            self.assertEqual(os.environ["GROQ_API_KEYS"], key)
        finally:
            self._clear_pool_envs()

    # ==========================================================================
    # Rotation + provider fallback (unit, via fakes)
    # ==========================================================================
    def test_21_call_with_rotation_key_rotation_then_fallback(self):
        from types import SimpleNamespace
        from services import agent_service as ag

        # Two Groq keys; the first client 429s, the second succeeds.
        ok_resp = SimpleNamespace(choices=[SimpleNamespace(
            message=SimpleNamespace(content="fallback ok", tool_calls=None))])
        ok_client = mock.Mock()
        ok_client.chat.completions.create.return_value = ok_resp
        rate_client = mock.Mock()
        rate_client.chat.completions.create.side_effect = RuntimeError("429 rate limited")
        fake_clients = {"k1": rate_client, "k2": ok_client}

        with mock.patch.object(ag.settings_service, "get_key_pool",
                               side_effect=lambda p: ["k1", "k2"] if p == "groq" else
                               (["g1"] if p == "gemini" else [])), \
             mock.patch.object(ag, "_client_for", side_effect=lambda p, k: fake_clients.get(k)), \
             mock.patch.object(config, "PILL_PROVIDER", "groq"), \
             mock.patch.object(config, "PILL_MODEL", "m1"), \
             mock.patch.object(config, "PILL_FALLBACK_PROVIDER", "gemini"):
            response, provider = ag.call_with_rotation(
                "pill", messages=[{"role": "user", "content": "hi"}], stream=False)
        self.assertEqual(provider, "groq")
        self.assertEqual(response.choices[0].message.content, "fallback ok")
        # k1 attempted once (429 -> rotate), then k2 answered.
        self.assertEqual(rate_client.chat.completions.create.call_count, 1)
        ok_client.chat.completions.create.assert_called_once()

    def test_22_call_with_rotation_provider_fallback(self):
        from types import SimpleNamespace
        from services import agent_service as ag

        # Groq keys all fail with 401; gemini fallback succeeds.
        gemini_resp = SimpleNamespace(choices=[SimpleNamespace(
            message=SimpleNamespace(content="gemini ok", tool_calls=None))])
        fail_client = mock.Mock()
        fail_client.chat.completions.create.side_effect = RuntimeError("401 unauthorized")

        with mock.patch.object(ag.settings_service, "get_key_pool",
                               side_effect=lambda p: ["k1"] if p == "groq" else
                               (["g1"] if p == "gemini" else [])), \
             mock.patch.object(ag, "_client_for", return_value=fail_client), \
             mock.patch.object(ag, "_gemini_completion", return_value=gemini_resp), \
             mock.patch.object(config, "PILL_PROVIDER", "groq"), \
             mock.patch.object(config, "PILL_MODEL", "m1"), \
             mock.patch.object(config, "PILL_FALLBACK_PROVIDER", "gemini"):
            response, provider = ag.call_with_rotation(
                "pill", messages=[{"role": "user", "content": "hi"}], stream=False)
        self.assertEqual(provider, "gemini")
        self.assertEqual(response.choices[0].message.content, "gemini ok")

    def test_23_workspace_surface_uses_workspace_routing(self):
        from services import agent_service as ag
        provider, model, fallback = ag._surface_routing("workspace")
        self.assertEqual(provider, config.WORKSPACE_PROVIDER)
        self.assertEqual(model, config.WORKSPACE_MODEL)
        self.assertEqual(fallback, config.WORKSPACE_FALLBACK_PROVIDER)
        provider, model, fallback = ag._surface_routing("pill")
        self.assertEqual(provider, config.PILL_PROVIDER)
        self.assertEqual(model, config.PILL_MODEL)

    # ==========================================================================
    # Surface API profiles: CRUD, isolation, masking
    # ==========================================================================
    def _add_profile(self, surface, provider, api_key, label="", model="", base_url=""):
        payload = {"action": "add", "surface": surface, "provider": provider,
                   "api_key": api_key, "label": label, "model": model, "base_url": base_url}
        with mock.patch.object(agent_service, "refresh_clients", return_value=True), \
             mock.patch.object(speech_service, "refresh_clients", return_value=True), \
             mock.patch.object(vision_service, "refresh_clients", return_value=True):
            return self.client.post("/api/control/api_profiles", json=payload)

    def _profiles_state(self):
        return self.client.get("/api/control/state").get_json()["api_profiles"]

    def test_24_api_profiles_surface_isolation_and_crud(self):
        resp = self._add_profile("hud", "groq", "gsk_hud_key_1111", label="Groq Voice #1",
                                 model="openai/gpt-oss-120b")
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        resp = self._add_profile("workspace", "openrouter", "sk-or-ws-2222", label="OpenRouter Free",
                                 model="openrouter/free")
        self.assertEqual(resp.status_code, 200)
        resp = self._add_profile("vision", "gemini", "AIzaVision3333", label="Gemini Vision",
                                 model="gemini-3.8-flash")
        self.assertEqual(resp.status_code, 200)

        prof = self._profiles_state()
        self.assertEqual(len(prof["hud"]), 1)
        self.assertEqual(len(prof["workspace"]), 1)
        self.assertEqual(len(prof["vision"]), 1)
        self.assertEqual(prof["hud"][0]["surface"], "hud")
        self.assertEqual(prof["workspace"][0]["provider"], "openrouter")
        self.assertEqual(prof["vision"][0]["provider"], "gemini")

        # add a second workspace entry, then promote it to #1
        self._add_profile("workspace", "groq", "gsk_ws_key_4444", label="Workspace Groq")
        prof = self._profiles_state()
        second_id = prof["workspace"][1]["id"]
        with mock.patch.object(agent_service, "refresh_clients", return_value=True), \
             mock.patch.object(speech_service, "refresh_clients", return_value=True), \
             mock.patch.object(vision_service, "refresh_clients", return_value=True):
            resp = self.client.post("/api/control/api_profiles",
                                    json={"action": "promote", "id": second_id})
        self.assertEqual(resp.status_code, 200)
        prof = self._profiles_state()
        self.assertEqual(prof["workspace"][0]["id"], second_id)

        # toggle hud -> disabled
        hud_id = prof["hud"][0]["id"]
        with mock.patch.object(agent_service, "refresh_clients", return_value=True), \
             mock.patch.object(speech_service, "refresh_clients", return_value=True), \
             mock.patch.object(vision_service, "refresh_clients", return_value=True):
            resp = self.client.post("/api/control/api_profiles",
                                    json={"action": "toggle", "id": hud_id})
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(self._profiles_state()["hud"][0]["enabled"])

        # remove vision entry
        vision_id = prof["vision"][0]["id"]
        with mock.patch.object(agent_service, "refresh_clients", return_value=True), \
             mock.patch.object(speech_service, "refresh_clients", return_value=True), \
             mock.patch.object(vision_service, "refresh_clients", return_value=True):
            resp = self.client.post("/api/control/api_profiles",
                                    json={"action": "remove", "id": vision_id})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(self._profiles_state()["vision"], [])

        # .env legacy keys stay synchronized (grouped by provider).
        with open(settings_service.ENV_PATH, "r", encoding="utf-8") as f:
            env_text = f.read()
        self.assertIn("GROQ_API_KEYS", env_text)
        self.assertIn("OPENROUTER_API_KEYS", env_text)
        self.assertIn("gsk_ws_key_4444", os.environ["GROQ_API_KEYS"])
        self.assertEqual(os.environ["OPENROUTER_API_KEYS"], "sk-or-ws-2222")

        # invalid payloads rejected
        bad = [
            {"action": "add", "surface": "mars", "provider": "groq", "api_key": "k"},
            {"action": "add", "surface": "hud", "provider": "azure", "api_key": "k"},
            {"action": "add", "surface": "hud", "provider": "custom", "api_key": "k",
             "model": "m", "base_url": ""},
            {"action": "promote", "id": "nope"},
        ]
        for payload in bad:
            resp = self.client.post("/api/control/api_profiles", json=payload)
            self.assertEqual(resp.status_code, 400, f"should reject: {payload}")

    def test_25_api_profiles_never_leak_raw_keys(self):
        raw = "gsk_verysecret_9999abcd"
        self._add_profile("hud", "groq", raw, label="Secret HUD")
        body = self.client.get("/api/control/state").get_data(as_text=True)
        self.assertNotIn(raw, body)
        entry = json.loads(body)["api_profiles"]["hud"][0]
        self.assertNotIn("api_key", entry)
        self.assertEqual(entry["key_hint"], settings_service.mask_secret(raw))
        # profile_action responses are masked too
        with mock.patch.object(agent_service, "refresh_clients", return_value=True), \
             mock.patch.object(speech_service, "refresh_clients", return_value=True), \
             mock.patch.object(vision_service, "refresh_clients", return_value=True):
            resp = self.client.post("/api/control/api_profiles",
                                    json={"action": "add", "surface": "workspace",
                                          "provider": "groq", "api_key": "gsk_wssecret_8888wxyz"})
        self.assertNotIn("gsk_wssecret_8888wxyz", resp.get_data(as_text=True))

    def test_26_agent_routes_surface_profiles_and_rotates_429(self):
        from types import SimpleNamespace
        from services import agent_service as ag

        self._add_profile("hud", "groq", "gsk_hud_rot_1", label="HUD #1")
        self._add_profile("hud", "groq", "gsk_hud_rot_2", label="HUD #2")
        self._add_profile("workspace", "groq", "gsk_ws_rot_1", label="WS #1")

        def _resp(text):
            return SimpleNamespace(choices=[SimpleNamespace(
                message=SimpleNamespace(content=text, tool_calls=None))])

        rate_client = mock.Mock()
        rate_client.chat.completions.create.side_effect = RuntimeError("429 rate limited")
        hud_client = mock.Mock()
        hud_client.chat.completions.create.return_value = _resp("hud ok")
        ws_client = mock.Mock()
        ws_client.chat.completions.create.return_value = _resp("ws ok")
        clients = {"gsk_hud_rot_1": rate_client, "gsk_hud_rot_2": hud_client,
                   "gsk_ws_rot_1": ws_client}

        with mock.patch.object(ag, "_client_for",
                               side_effect=lambda p, k, b=None: clients.get(k)):
            # Pill -> hud profiles only: #1 429s, #2 answers.
            resp, provider = ag.call_with_rotation(
                "pill", messages=[{"role": "user", "content": "hi"}])
            self.assertEqual(resp.choices[0].message.content, "hud ok")
            self.assertEqual(provider, "groq")
            self.assertEqual(rate_client.chat.completions.create.call_count, 1)
            ws_client.chat.completions.create.assert_not_called()

            # Workspace -> workspace profiles first (its own key answers).
            resp, provider = ag.call_with_rotation(
                "workspace", messages=[{"role": "user", "content": "hi"}])
            self.assertEqual(resp.choices[0].message.content, "ws ok")
            ws_client.chat.completions.create.assert_called_once()

            # Disable the workspace entry -> workspace falls back to hud entries.
            settings_service._profiles_cache["workspace"][0]["enabled"] = False
            settings_service._profiles_cache["hud"][1]["enabled"] = True
            resp, provider = ag.call_with_rotation(
                "workspace", messages=[{"role": "user", "content": "hi"}])
            self.assertEqual(resp.choices[0].message.content, "hud ok")

    def test_27_vision_prefers_vision_profiles_then_falls_back(self):
        from services import vision_service as vs

        self._add_profile("vision", "gemini", "AIzaVisionPrimary", label="Vision Primary",
                          model="gemini-3.8-flash")
        with mock.patch.object(vs, "_vision_via_gemini", return_value="vision ok") as g:
            out = vs._analyze_with_routing("describe", "b64data")
        self.assertEqual(out, "vision ok")
        self.assertEqual(g.call_args.args[0], "AIzaVisionPrimary")

        # Remove vision entry -> falls back to a hud gemini profile.
        prof = self._profiles_state()
        vid = prof["vision"][0]["id"]
        with mock.patch.object(agent_service, "refresh_clients", return_value=True), \
             mock.patch.object(speech_service, "refresh_clients", return_value=True), \
             mock.patch.object(vision_service, "refresh_clients", return_value=True):
            self.client.post("/api/control/api_profiles", json={"action": "remove", "id": vid})
        self._add_profile("hud", "gemini", "AIzaHudFallback", label="HUD Gemini",
                          model="gemini-2.5-flash")
        with mock.patch.object(vs, "_vision_via_gemini", return_value="fallback ok") as g2:
            out = vs._analyze_with_routing("describe", "b64data")
        self.assertEqual(out, "fallback ok")
        self.assertEqual(g2.call_args.args[0], "AIzaHudFallback")


if __name__ == "__main__":
    unittest.main(verbosity=2)
