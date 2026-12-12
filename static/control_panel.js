/* ==========================================================================
   L.E.O. MOTHERSHIP CONTROL PANEL — client logic
   Vanilla JS, no dependencies. API fetch, validation, toast, sliders,
   toggles, fleet intents and /hud_events live sync.
   ========================================================================== */

const $ = (id) => document.getElementById(id);

const MODEL_OPTIONS = {
    GROQ_MODEL: ["openai/gpt-oss-120b", "openai/gpt-oss-20b", "llama-3.3-70b-versatile", "moonshotai/kimi-k2-instruct"],
    GEMINI_MODEL: ["gemini-3.8-flash", "gemini-2.5-flash", "gemini-2.5-pro"],
    STT_MODEL: ["whisper-large-v3-turbo", "whisper-large-v3"]
};

/* Surface API profile builder: provider presets for the Add API modal. */
const PROVIDER_PRESETS = {
    groq: {
        label: "Groq",
        baseUrl: "",
        models: ["openai/gpt-oss-120b", "openai/gpt-oss-20b", "llama-3.1-8b-instant",
                 "llama-3.3-70b-versatile", "moonshotai/kimi-k2-instruct"]
    },
    gemini: {
        label: "Gemini",
        baseUrl: "",
        models: ["gemini-3.8-flash", "gemini-2.5-flash", "gemini-2.5-pro"]
    },
    openrouter: {
        label: "OpenRouter",
        baseUrl: "https://openrouter.ai/api/v1",
        models: ["openrouter/free", "openai/gpt-oss-120b", "deepseek/deepseek-chat-v3.1",
                 "qwen/qwen3-235b-a22b", "google/gemini-2.5-flash"]
    },
    custom: {
        label: "Custom",
        baseUrl: "",
        models: ["gpt-4o-mini", "meta-llama/llama-4-scout-17b-16e-instruct"]
    }
};

const SURFACES = ["hud", "workspace", "vision"];
const SURFACE_LABELS = { hud: "HUD / Island Pill", workspace: "Workspace", vision: "Vision" };

const esc = (s) => String(s == null ? "" : s)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;").replace(/'/g, "&#39;");

let STATE = null;
let toastTimer = null;
let editProfileId = null;

/* ==========================================================================
   TOAST + API
   ========================================================================== */

function toast(msg, isErr) {
    const el = $("toast");
    el.textContent = msg;
    el.classList.toggle("err", !!isErr);
    el.classList.add("show");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.remove("show"), 3200);
}

async function api(path, body) {
    const opts = body === undefined
        ? undefined
        : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
    const res = await fetch(path, opts);
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
        throw new Error(data.error || (Array.isArray(data.errors) && data.errors.join(" ")) || `HTTP ${res.status}`);
    }
    return data;
}

function fleet(action, extra) {
    return api("/api/control/fleet", Object.assign({ action }, extra || {}));
}

/* ==========================================================================
   NAVIGATION
   ========================================================================== */

function activateView(viewKey) {
    document.querySelectorAll(".rail-item").forEach((b) => {
        b.classList.toggle("active", b.dataset.view === viewKey);
    });
    document.querySelectorAll(".view").forEach((v) => v.classList.remove("active"));
    const view = $("view-" + viewKey);
    if (view) view.classList.add("active");
    const activeBtn = document.querySelector('.rail-item[data-view="' + viewKey + '"]');
    const titleEl = view ? view.querySelector(".view-title") : null;
    if (titleEl) $("header-sub").textContent = titleEl.textContent;
    if (activeBtn) activeBtn.setAttribute("aria-current", "page");
}

document.querySelectorAll(".rail-item").forEach((btn) => {
    btn.addEventListener("click", () => activateView(btn.dataset.view));
});

/* ==========================================================================
   WINDOW CONTROLS
   ========================================================================== */

$("btn-open-workspace").addEventListener("click", () => {
    fleet("open_chat_workspace").then((r) => {
        if (r.ok !== false) toast(r.message || "Opening Workspace.");
    }).catch((e) => toast(String(e.message || e), true));
});
$("cp-min").addEventListener("click", () => { fleet("control_panel_minimize").catch(() => {}); });
$("cp-close").addEventListener("click", () => { fleet("control_panel_close").catch(() => {}); });

/* ==========================================================================
   MODEL SELECTS
   ========================================================================== */

function fillModelSelect(selId, key, current) {
    const sel = $(selId);
    const opts = (MODEL_OPTIONS[key] || []).slice();
    if (current && !opts.includes(current)) opts.push(current);
    sel.innerHTML = opts.map((m) => `<option value="${m}">${m}</option>`).join("");
    if (![...sel.options].some((o) => o.value === "__custom__")) {
        sel.add(new Option("Custom…", "__custom__"));
    }
    sel.value = current;
}

function wireModelCard(selId, inId, btnId, key) {
    const sel = $(selId), input = $(inId);
    sel.addEventListener("change", () => {
        input.style.display = sel.value === "__custom__" ? "" : "none";
    });
    $(btnId).addEventListener("click", async () => {
        const value = sel.value === "__custom__" ? input.value.trim() : sel.value;
        if (!value) { toast("Enter a custom model id first.", true); return; }
        try {
            const rep = await api("/api/control/settings", { [key]: value });
            toast(`Applied ${key}: ${value}`);
            refreshFromServer(rep);
        } catch (e) { toast(String(e.message || e), true); }
    });
}

/* ==========================================================================
   SURFACE API PROFILES (masked cards; raw keys never leave the backend)
   ========================================================================== */

function profileCardHTML(entry, index) {
    const rank = index === 0
        ? '<span class="api-rank primary">#1 Primary</span>'
        : `<span class="api-rank">#${index + 1} Fallback</span>`;
    const enabled = entry.enabled !== false;
    const baseUrl = entry.provider === "custom" && entry.base_url
        ? `<div class="api-base-url" title="custom base URL">${esc(entry.base_url)}</div>`
        : "";
    return `<div class="api-card${enabled ? "" : " disabled"}" data-id="${esc(entry.id)}" data-surface="${esc(entry.surface)}">` +
        `<div class="api-top">${rank}` +
        `<span class="pill provider-${esc(entry.provider)}">${esc(entry.provider)}</span>` +
        `<span class="api-model" title="model">${esc(entry.model || "default")}</span>` +
        `</div>` +
        `<div class="api-mid">` +
        `<span class="api-label">${esc(entry.label || "API")}</span>` +
        `<span class="api-key">${esc(entry.key_hint || "—")}</span>` +
        `</div>` +
        baseUrl +
        `<div class="api-actions">` +
        `<button data-act="test" title="Send a 1-token ping">Test</button>` +
        `<button data-act="edit" title="Edit label, model or base URL">Edit</button>` +
        (index === 0 ? "" : `<button data-act="promote" title="Move to #1 Primary">Set Primary</button>`) +
        `<button data-act="toggle" class="${enabled ? "on" : ""}" title="${enabled ? "Disable" : "Enable"}">${enabled ? "Enabled" : "Disabled"}</button>` +
        `<button class="danger" data-act="remove" title="Delete this API">Delete</button>` +
        `</div></div>`;
}

function renderProfiles() {
    const profiles = STATE.api_profiles || {};
    SURFACES.forEach((surface) => {
        const list = $("list-" + surface);
        if (!list) return;
        const entries = profiles[surface] || [];
        list.innerHTML = entries.length
            ? entries.map((e, i) => profileCardHTML(e, i)).join("")
            : `<div class="api-empty">No ${SURFACE_LABELS[surface]} APIs yet — click <strong>+ Add</strong> to configure one.</div>`;
    });
}

async function profileAction(body) {
    const r = await api("/api/control/api_profiles", body);
    if (r.ok === false) throw new Error(r.error || "API profile operation failed.");
    return r;
}

function wireProfileLists() {
    SURFACES.forEach((surface) => {
        const list = $("list-" + surface);
        if (!list) return;
        list.addEventListener("click", async (ev) => {
            const btn = ev.target.closest("button[data-act]");
            if (!btn) return;
            const card = btn.closest(".api-card");
            const id = card.dataset.id;
            const act = btn.dataset.act;
            if (act === "edit") {
                const entry = ((STATE.api_profiles || {})[surface] || []).find((e) => e.id === id);
                if (entry) openApiModal(surface, entry);
                return;
            }
            if (act === "test") {
                const original = btn.textContent;
                btn.textContent = "Testing…";
                btn.disabled = true;
                try {
                    const r = await profileAction({ action: "test", id });
                    toast(r.ok ? `Ping OK — ${r.latency_ms}ms.` : `Test failed: ${r.error}`, !r.ok);
                } catch (e) { toast(String(e.message || e), true); }
                btn.textContent = original;
                btn.disabled = false;
                return;
            }
            try {
                await profileAction({ action: act, id });
                toast(act === "promote" ? "Promoted to #1 Primary."
                    : act === "toggle" ? "API toggled."
                        : act === "remove" ? "API removed."
                            : "API updated.");
                await refreshFromServer();
            } catch (e) { toast(String(e.message || e), true); }
        });
    });
}

/* ==========================================================================
   ADD API MODAL
   ========================================================================== */

function fillPresetChips(provider) {
    const preset = PROVIDER_PRESETS[provider] || PROVIDER_PRESETS.groq;
    const chips = $("f-model-chips");
    chips.innerHTML = preset.models.map((m) =>
        `<button type="button" class="preset-chip" data-model="${m}">${m}</button>`).join("");
    chips.querySelectorAll(".preset-chip").forEach((chip) => {
        chip.addEventListener("click", () => {
            $("f-model").value = chip.dataset.model;
            chips.querySelectorAll(".preset-chip").forEach((c) => c.classList.remove("active"));
            chip.classList.add("active");
        });
    });
    const base = $("f-base-url");
    if (!base.value.trim()) base.placeholder = preset.baseUrl || "https://...";
}

function openApiModal(surface, entry) {
    const editing = !!entry;
    editProfileId = editing ? entry.id : null;
    $("api-modal-title").textContent = editing ? "Edit API" : "Add API";
    $("f-surface").value = SURFACES.includes(surface) ? surface : "hud";
    $("f-surface").disabled = editing;  // surface is fixed for an existing entry
    $("f-label").value = editing ? (entry.label || "") : "";
    $("f-provider").value = editing ? (entry.provider || "groq") : "groq";
    $("f-provider").disabled = editing;  // provider is fixed for an existing entry
    $("f-base-url").value = editing ? (entry.base_url || "") : "";
    $("f-key").value = "";
    $("f-key").placeholder = editing ? "Leave blank to keep existing key" : "paste key…";
    $("f-model").value = editing ? (entry.model || "")
        : (PROVIDER_PRESETS[$("f-provider").value] || PROVIDER_PRESETS.groq).models[0];
    fillPresetChips($("f-provider").value);
    $("api-modal").classList.add("open");
    $("api-modal").setAttribute("aria-hidden", "false");
    $("f-label").focus();
}

function closeApiModal() {
    editProfileId = null;
    $("f-surface").disabled = false;
    $("f-provider").disabled = false;
    $("f-key").placeholder = "paste key…";
    $("api-modal").classList.remove("open");
    $("api-modal").setAttribute("aria-hidden", "true");
}

function wireApiModal() {
    document.querySelectorAll(".add-api-btn").forEach((btn) => {
        btn.addEventListener("click", () => openApiModal(btn.dataset.surface));
    });
    $("api-modal-close").addEventListener("click", closeApiModal);
    $("api-modal-cancel").addEventListener("click", closeApiModal);
    $("api-modal").addEventListener("click", (ev) => {
        if (ev.target === $("api-modal")) closeApiModal();
    });
    document.addEventListener("keydown", (ev) => {
        if (ev.key === "Escape" && $("api-modal").classList.contains("open")) closeApiModal();
    });
    $("f-provider").addEventListener("change", () => {
        const provider = $("f-provider").value;
        const preset = PROVIDER_PRESETS[provider];
        $("f-model").value = preset.models[0];
        $("f-base-url").value = "";
        $("f-base-url").placeholder = preset.baseUrl || "https://...";
        fillPresetChips(provider);
    });
    $("api-modal-save").addEventListener("click", async () => {
        const key = $("f-key").value.trim();
        if (editProfileId) {
            const body = {
                action: "update",
                id: editProfileId,
                label: $("f-label").value.trim(),
                base_url: $("f-base-url").value.trim(),
                model: $("f-model").value.trim()
            };
            if (key) body.api_key = key;  // only send when the user typed a new key
            try {
                await profileAction(body);
                toast("API updated — live clients hot-reloaded.");
                closeApiModal();
                await refreshFromServer();
            } catch (e) { toast(String(e.message || e), true); }
            return;
        }
        const body = {
            action: "add",
            surface: $("f-surface").value,
            provider: $("f-provider").value,
            label: $("f-label").value.trim(),
            base_url: $("f-base-url").value.trim(),
            model: $("f-model").value.trim(),
            api_key: key
        };
        if (!body.api_key) { toast("Paste an API key first.", true); return; }
        try {
            await profileAction(body);
            toast("API added — live clients hot-reloaded.");
            closeApiModal();
            await refreshFromServer();
        } catch (e) { toast(String(e.message || e), true); }
    });
}

/* ==========================================================================
   VOICE
   ========================================================================== */

function renderVoice() {
    const v = STATE.settings.voice;
    const sel = $("tts-voice");
    const current = v.TTS_VOICE || "";
    if (current && ![...sel.options].some((o) => o.value === current)) {
        sel.add(new Option(`${current} — custom`, current));
    }
    if (![...sel.options].some((o) => o.value === "__custom__")) {
        sel.add(new Option("Custom…", "__custom__"));
    }
    sel.value = current || "en-GB-RyanNeural";
    $("in-voice").style.display = sel.value === "__custom__" ? "" : "none";

    $("sl-rate").value = parseInt(v.TTS_RATE, 10) || 0;
    $("ro-rate").textContent = v.TTS_RATE;
    $("sl-pitch").value = parseInt(v.TTS_PITCH, 10) || 0;
    $("ro-pitch").textContent = v.TTS_PITCH;
    setToggle("tg-cues", v.STARTER_CUES_ENABLED);

    const pct = parseInt(v.TTS_RATE, 10) || 0;
    $("voice-hint").textContent =
        `Active: ${v.TTS_VOICE} at ${v.TTS_RATE} rate and ${v.TTS_PITCH} pitch — ` +
        (pct > 0 ? `a brisk ${pct}% faster delivery.` : pct < 0 ? `a slower, measured delivery.` : `neutral delivery speed.`);
}

function wireVoice() {
    const sel = $("tts-voice");
    sel.addEventListener("change", () => {
        $("in-voice").style.display = sel.value === "__custom__" ? "" : "none";
    });
    $("sl-rate").addEventListener("input", () => {
        const v = +$("sl-rate").value;
        $("ro-rate").textContent = (v >= 0 ? "+" : "") + v + "%";
    });
    $("sl-pitch").addEventListener("input", () => {
        const v = +$("sl-pitch").value;
        $("ro-pitch").textContent = (v >= 0 ? "+" : "") + v + "Hz";
    });
    $("btn-test-voice").addEventListener("click", async () => {
        const label = $("tv-label");
        label.textContent = "Speaking…";
        try {
            await applyVoice();
            await api("/api/control/test_voice", { text: $("in-test-text").value.trim() });
            setTimeout(() => { label.textContent = "Test Voice"; }, 2600);
        } catch (e) {
            label.textContent = "Test Voice";
            toast(String(e.message || e), true);
        }
    });
}

async function applyVoice() {
    const sel = $("tts-voice");
    const voice = sel.value === "__custom__" ? $("in-voice").value.trim() : sel.value;
    const rate = +$("sl-rate").value, pitch = +$("sl-pitch").value;
    if (!voice) { toast("Enter a custom voice name first.", true); return; }
    const rep = await api("/api/control/settings", {
        TTS_VOICE: voice,
        TTS_RATE: (rate >= 0 ? "+" : "") + rate + "%",
        TTS_PITCH: (pitch >= 0 ? "+" : "") + pitch + "Hz",
        STARTER_CUES_ENABLED: $("tg-cues").classList.contains("on")
    });
    toast("Voice settings applied — cues re-cached in the background.");
    refreshFromServer(rep);
}

/* ==========================================================================
   TOGGLES
   ========================================================================== */

function setToggle(id, on) {
    $(id).classList.toggle("on", !!on);
    $(id).setAttribute("aria-checked", on ? "true" : "false");
}

function wireToggle(id, keys, doneMsg) {
    const el = $(id);
    const flip = async () => {
        const on = !el.classList.contains("on");
        el.classList.toggle("on", on);
        el.setAttribute("aria-checked", on ? "true" : "false");
        try {
            const rep = await api("/api/control/settings",
                Object.fromEntries(keys.map((k) => [k, on])));
            toast(doneMsg + (rep.needs_restart && rep.needs_restart.length ? " (applies on next launch)" : ""));
            refreshFromServer(rep);
        } catch (e) {
            el.classList.toggle("on", !on);
            el.setAttribute("aria-checked", !on ? "true" : "false");
            toast(String(e.message || e), true);
        }
    };
    el.addEventListener("click", flip);
    el.addEventListener("keydown", (e) => {
        if (e.key === " " || e.key === "Enter") { e.preventDefault(); flip(); }
    });
}

/* ==========================================================================
   OPERATIONS + TELEMETRY
   ========================================================================== */

function renderOps() {
    const s = STATE.settings;
    $("sel-persona").value = s.persona_models.LEO_PERSONA_MODE || "butler";
    setToggle("tg-wake", s.operations.WAKE_WORD_ENABLED);
    setToggle("tg-vision", s.operations.VISION_ENABLED);
    setToggle("tg-summary", s.operations.AUTO_SUMMARY_SPEECH);
    $("vision-note").textContent = s.operations.VISION_ENABLED ? "screen analysis enabled" : "screen analysis blocked";
    $("summary-note").textContent = s.operations.AUTO_SUMMARY_SPEECH ? "expanded HUD speaks summaries" : "expanded HUD reads in full";
    $("cue-note").textContent = s.voice.STARTER_CUES_ENABLED ? "pre-cached acknowledgments" : "cues disabled";
}

function renderTelemetry() {
    const t = STATE.telemetry;
    const cards = [
        ["CPU LOAD", Math.round(t.cpu) + "<small>%</small>"],
        ["MEMORY", Math.round(t.ram) + "<small>%</small>"],
        ["BATTERY", Math.round(t.battery) + "<small>%</small>" + (t.plugged ? " ⚡" : "")],
        ["STATE", (t.state || "standby").toUpperCase()],
        ["SSE CLIENTS", String(t.hud_clients)],
        ["HUD MODE", t.is_expanded ? "EXPANDED" : "PILL"]
    ];
    $("tele-grid").innerHTML = cards.map(([k, v]) =>
        `<div class="tele-card"><div class="k">${k}</div><div class="v">${v}</div></div>`).join("");
}

/* ==========================================================================
   FLEET
   ========================================================================== */

function renderFleet() {
    const f = STATE.fleet;
    const pill = f["island-pill"];
    $("fd-pill").classList.toggle("live", pill.hud_clients > 0);
    $("badge-pill").textContent = pill.hud_clients > 0 ? "connected" : "standby";
    $("badge-pill").className = "badge " + (pill.hud_clients > 0 ? "ok" : "warn");

    const sp = f["leo-spatial"];
    $("fd-spatial").classList.toggle("live", !!sp.available);
    $("badge-spatial").textContent = sp.available ? "on disk" : "not found";
    $("badge-spatial").className = "badge " + (sp.available ? "ok" : "warn");
    $("btn-spatial-launch").disabled = !sp.available;
}

function wireFleet() {
    const send = async (action, okMsg, extra) => {
        try {
            const r = await fleet(action, extra);
            if (r.ok !== false) toast(okMsg || r.message || "Command issued.");
        } catch (e) { toast(String(e.message || e), true); }
    };
    $("btn-pill-show").addEventListener("click", () => send("toggle_pill_visibility", "Pill shown.", { visible: true }));
    $("btn-pill-hide").addEventListener("click", () => send("toggle_pill_visibility", "Pill hidden.", { visible: false }));
    $("btn-pill-center").addEventListener("click", () => send("center_pill", "Pill re-centred."));
    $("btn-spatial-launch").addEventListener("click", () => send("launch_spatial"));
    $("btn-chat-open").addEventListener("click", () => send("open_chat_workspace", "Workspace opening."));
}

/* ==========================================================================
   STATE REFRESH
   ========================================================================== */

function applyStateToUI() {
    renderProfiles();

    const pm = STATE.settings.persona_models;
    const map = {
        GROQ_MODEL: ["sel-groq-model", "in-groq-model"],
        GEMINI_MODEL: ["sel-gemini-model", "in-gemini-model"],
        STT_MODEL: ["sel-stt-model", "in-stt-model"]
    };
    Object.keys(map).forEach((key) => {
        const [selId] = map[key];
        fillModelSelect(selId, key, pm[key]);
    });

    renderVoice();
    renderOps();
    renderTelemetry();
    renderFleet();
}

async function refreshFromServer() {
    try {
        STATE = await api("/api/control/state");
        applyStateToUI();
    } catch (e) {
        toast("State refresh failed: " + (e.message || e), true);
    }
}

/* ==========================================================================
   BOOT
   ========================================================================== */

(async function boot() {
    wireProfileLists();
    wireApiModal();
    wireModelCard("sel-groq-model", "in-groq-model", "btn-groq-model", "GROQ_MODEL");
    wireModelCard("sel-gemini-model", "in-gemini-model", "btn-gemini-model", "GEMINI_MODEL");
    wireModelCard("sel-stt-model", "in-stt-model", "btn-stt-model", "STT_MODEL");
    wireVoice();
    wireToggle("tg-cues", ["STARTER_CUES_ENABLED"], "Starter cues updated.");
    wireToggle("tg-wake", ["WAKE_WORD_ENABLED"], "Wake word flag updated.");
    wireToggle("tg-vision", ["VISION_ENABLED"], "Vision flag updated.");
    wireToggle("tg-summary", ["AUTO_SUMMARY_SPEECH"], "Summary speech updated.");
    $("btn-persona").addEventListener("click", async () => {
        try {
            const rep = await api("/api/control/settings", { LEO_PERSONA_MODE: $("sel-persona").value });
            toast("Persona applied — " + $("sel-persona").value + ".");
            refreshFromServer(rep);
        } catch (e) { toast(String(e.message || e), true); }
    });
    wireFleet();
    await refreshFromServer();

    // Live updates: settings_updated from any client + telemetry poll.
    if (window.EventSource) {
        const es = new EventSource("/hud_events");
        es.onmessage = (ev) => {
            try {
                const e = JSON.parse(ev.data);
                if (e.type === "settings_updated") {
                    refreshFromServer();
                    toast("Settings updated" + (e.data && e.data.applied ? ": " + e.data.applied.join(", ") : "."));
                }
            } catch (pe) { /* ignore malformed events */ }
        };
    }
    setInterval(async () => {
        try {
            const s = await api("/api/control/state");
            STATE = s;
            renderTelemetry();
            renderFleet();
        } catch (e) { /* telemetry is best-effort */ }
    }, 8000);
})();
