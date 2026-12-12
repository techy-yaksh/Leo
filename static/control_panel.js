/* ==========================================================================
   L.E.O. MOTHERSHIP CONTROL PANEL — client logic
   Vanilla JS, no dependencies. API fetch, validation, toast, sliders,
   toggles, fleet intents and /hud_events live sync.
   ========================================================================== */

const $ = (id) => document.getElementById(id);

const MODEL_OPTIONS = {
    GROQ_MODEL: ["openai/gpt-oss-120b", "openai/gpt-oss-20b", "llama-3.3-70b-versatile", "moonshotai/kimi-k2-instruct"],
    GEMINI_MODEL: ["gemini-3.8-flash", "gemini-2.5-flash", "gemini-2.5-pro"],
    STT_MODEL: ["whisper-large-v3-turbo", "whisper-large-v3"],
    PILL_MODEL: ["openai/gpt-oss-120b", "openai/gpt-oss-20b", "llama-3.3-70b-versatile", "moonshotai/kimi-k2-instruct"],
    WORKSPACE_MODEL: ["openrouter/free", "openai/gpt-oss-120b", "deepseek/deepseek-chat-v3.1", "qwen/qwen3-235b-a22b"],
    VISION_MODEL: ["gemini-3.8-flash", "gemini-2.5-flash", "meta-llama/llama-4-scout-17b-16e-instruct"]
};

const SECRET_IDS = { GROQ_API_KEY: "groq", GEMINI_API_KEY: "gemini" };

const PROVIDERS = ["groq", "gemini", "openrouter"];

const ROUTE_CARDS = [
    { id: "pill", keys: { P: "PILL_PROVIDER", M: "PILL_MODEL", F: "PILL_FALLBACK_PROVIDER" } },
    { id: "workspace", keys: { P: "WORKSPACE_PROVIDER", M: "WORKSPACE_MODEL", F: "WORKSPACE_FALLBACK_PROVIDER" } },
    { id: "vision", keys: { P: "VISION_PROVIDER", M: "VISION_MODEL" } }
];

let STATE = null;
let toastTimer = null;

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
   SECRETS (masked; raw values never leave the backend)
   ========================================================================== */

function renderSecret(key) {
    const short = SECRET_IDS[key];
    const st = (STATE.secrets || {})[key] || { is_set: false, hint: null };
    const badge = $("badge-" + short);
    const hint = $("hint-" + short);
    const input = $("in-" + short);
    badge.textContent = st.is_set ? "Configured" : "Missing";
    badge.className = "badge " + (st.is_set ? "ok" : "warn");
    hint.textContent = st.is_set ? (st.hint || "set") : "";
    input.value = "";
}

function wireSecret(key) {
    const short = SECRET_IDS[key];
    $("btn-" + short + "-update").addEventListener("click", async () => {
        const value = $("in-" + short).value.trim();
        if (!value) { toast("Paste a key first.", true); return; }
        try {
            const rep = await api("/api/control/settings", { [key]: value });
            toast(`${key} updated — live clients hot-reloaded.`);
            refreshFromServer(rep);
        } catch (e) { toast(String(e.message || e), true); }
    });
    $("btn-" + short + "-clear").addEventListener("click", async () => {
        try {
            const rep = await api("/api/control/settings", { [key]: "" });
            toast(`${key} cleared.`);
            refreshFromServer(rep);
        } catch (e) { toast(String(e.message || e), true); }
    });
}

/* ==========================================================================
   SURFACE ROUTING MATRIX
   ========================================================================== */

function renderRouting() {
    const rt = STATE.settings.routing || {};
    const providers = rt.providers || PROVIDERS;
    ROUTE_CARDS.forEach((card) => {
        const pSel = $("sel-" + card.id + "-provider");
        const mSel = $("sel-" + card.id + "-model");
        pSel.innerHTML = providers.map((p) => `<option value="${p}">${p}</option>`).join("");
        pSel.value = rt[card.keys.P] || "groq";
        fillModelSelect(mSel, card.keys.M, rt[card.keys.M] || "");
        const fSel = $("sel-" + card.id + "-fallback");
        if (fSel) {
            fSel.innerHTML = providers.map((p) => `<option value="${p}">${p}</option>`).join("");
            fSel.value = rt[card.keys.F] || "gemini";
        }
    });
}

function wireRouting() {
    ROUTE_CARDS.forEach((card) => {
        $("btn-" + card.id + "-route").addEventListener("click", async () => {
            const payload = {
                [card.keys.P]: $("sel-" + card.id + "-provider").value,
                [card.keys.M]: $("sel-" + card.id + "-model").value
            };
            const fSel = $("sel-" + card.id + "-fallback");
            if (fSel) payload[card.keys.F] = fSel.value;
            try {
                const rep = await api("/api/control/settings", payload);
                toast("Routing applied — live surfaces updated.");
                refreshFromServer(rep);
            } catch (e) { toast(String(e.message || e), true); }
        });
    });
}

/* ==========================================================================
   MULTI-KEY VAULT (masked chips; raw values never leave the backend)
   ========================================================================== */

function vaultGroupHTML(provider, chips) {
    const rows = (chips || []).map((c) => {
        const primary = c.index === 0
            ? '<span class="chip chip-primary">primary</span>'
            : `<button class="chip-btn" data-act="promote" data-provider="${provider}" data-index="${c.index}" title="Promote to primary">Promote</button>`;
        return `<div class="chip-row">` +
            `<span class="chip">#${c.index}</span>` +
            `<span class="chip chip-hint">${c.hint}</span>` + primary +
            `<button class="chip-btn danger" data-act="remove" data-provider="${provider}" data-index="${c.index}" title="Remove key">Remove</button>` +
            `</div>`;
    }).join("");
    return `<div class="vault-group">` +
        `<div class="row-label">${provider.toUpperCase()}</div>` +
        (rows || '<div class="hint">No keys configured.</div>') +
        `<div class="row row-input">` +
        `<input type="password" id="in-vault-${provider}" placeholder="paste ${provider} key…" autocomplete="off" spellcheck="false" />` +
        `<button class="primary" data-act="add" data-provider="${provider}">Add Key</button>` +
        `</div></div>`;
}

function renderVault() {
    const pools = STATE.key_pools || {};
    $("vault-groups").innerHTML = PROVIDERS.map((p) => vaultGroupHTML(p, pools[p])).join("");
    $("vault-groups").querySelectorAll("button[data-act]").forEach((btn) => {
        btn.addEventListener("click", async () => {
            const act = btn.dataset.act, provider = btn.dataset.provider;
            const body = { action: act, provider };
            if (act === "add") {
                body.api_key = ($("in-vault-" + provider).value || "").trim();
                if (!body.api_key) { toast("Paste a key first.", true); return; }
            } else {
                body.index = parseInt(btn.dataset.index, 10);
            }
            try {
                const r = await api("/api/control/keys", body);
                toast(r.ok === false ? "Vault op failed." :
                    (act === "add" ? "Key added — clients hot-reloaded."
                        : act === "remove" ? "Key removed."
                            : "Key promoted to primary."));
                refreshFromServer();
            } catch (e) { toast(String(e.message || e), true); }
        });
    });
}

/* ==========================================================================
   VOICE
   ========================================================================== */

function renderVoice() {
    const v = STATE.settings.voice;
    const sel = $("sel-voice");
    sel.innerHTML = (v.presets || []).map((p) => `<option value="${p}">${p}</option>`).join("");
    const current = v.TTS_VOICE || "";
    if (current && ![...sel.options].some((o) => o.value === current)) {
        sel.add(new Option(current, current));
    }
    if (![...sel.options].some((o) => o.value === "__custom__")) {
        sel.add(new Option("Custom…", "__custom__"));
    }
    sel.value = current;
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
    const sel = $("sel-voice");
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
    const sel = $("sel-voice");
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

function renderAll() {
    renderSecret("GROQ_API_KEY");
    renderSecret("GEMINI_API_KEY");
    renderVault();
    renderRouting();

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
        renderAll();
    } catch (e) {
        toast("State refresh failed: " + (e.message || e), true);
    }
}

/* ==========================================================================
   BOOT
   ========================================================================== */

(async function boot() {
    wireSecret("GROQ_API_KEY");
    wireSecret("GEMINI_API_KEY");
    wireRouting();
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
