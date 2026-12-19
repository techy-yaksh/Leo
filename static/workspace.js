/* ==========================================================================
   L.E.O. WORKSPACE — Neural Workbench client
   Vanilla JS, no dependencies. Offline-safe renderer (no CDN).
   ========================================================================== */

const $ = (id) => document.getElementById(id);

const messagesEl = $('messages');
const threadsEl = $('threads');
const inputEl = $('input');
const sendBtn = $('btn-send');
const micBtn = $('btn-mic');
const threadTitleEl = $('thread-title');
const searchEl = $('chat-search');
const jumpBtn = $('jump-latest');
const slashMenu = $('slash-menu');
const shortcutsModal = $('shortcuts-modal');
const shortcutsClose = $('shortcuts-close');
const cmdkModal = $('command-palette');
const cmdkInput = $('cmdk-input');
const cmdkResults = $('cmdk-results');
const studioPanel = $('studio-panel');
const studioSelect = $('studio-select');
const studioCode = $('studio-code');
const studioPre = $('studio-pre');
const studioPreview = $('studio-preview');
const studioCodeView = $('studio-code-view');
const studioPreviewView = $('studio-preview-view');
const studioEmpty = $('studio-empty');
const studioLang = $('studio-lang');
const studioMeta = $('studio-meta');
const studioTabCode = $('studio-tab-code');
const studioTabPreview = $('studio-tab-preview');
const minimapEl = $('thread-minimap');
const inputStats = $('input-stats');
const modelPill = $('model-pill');
const modelPopover = $('model-popover');
const wsToast = $('ws-toast');
const modeMenu = $('mode-chips');
const modePillBtn = $('mode-pill');

const CORE_SVG =
    '<svg class="leo-core-svg" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">' +
    '<circle class="core-ring core-ring-outer" cx="12" cy="12" r="9" stroke="currentColor" stroke-width="1.2" stroke-dasharray="38 18" stroke-linecap="round"/>' +
    '<circle class="core-ring core-ring-mid" cx="12" cy="12" r="6.2" stroke="currentColor" stroke-width="1" stroke-dasharray="10 6 4 6" stroke-linecap="round" opacity="0.8"/>' +
    '<circle class="core-ring core-ring-inner" cx="12" cy="12" r="3.8" stroke="currentColor" stroke-width="0.9" opacity="0.45"/>' +
    '<circle class="core-dot" cx="12" cy="12" r="2.1" fill="currentColor"/>' +
    '<path class="core-cross" d="M12 2.8v2.2M12 19v2.2M2.8 12H5M19 12h2.2" stroke="currentColor" stroke-width="0.9" stroke-linecap="round" opacity="0.55"/>' +
    '</svg>';
const BRAND_SVG = CORE_SVG;

const STARTERS = [
    { tag: 'ARCHITECTURE', title: 'Design a resilient local-first agent system', desc: 'Map modules, boundaries, failure modes, and a clean data flow for a desktop AI assistant.', prompt: 'Design a clean architecture for a local-first desktop AI assistant. Break it into modules, data flow, storage, and key trade-offs.', icon: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3.5" y="4.5" width="17" height="15" rx="2.5"/><path d="M3.5 8.5h17"/><path d="M7 12.5h6M7 15.5h9"/></svg>', featured: true },
    { tag: 'CODE LAB', title: 'Ship a production-ready implementation', desc: 'Get clean code with edge cases, structure, and usage notes.', prompt: 'Write production-ready Python code for a small task queue with retries, backoff, and clear usage examples.', icon: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m9 9-4 4 4 4"/><path d="m15 9 4 4-4 4"/><path d="M13 7 11 17"/></svg>', featured: false },
    { tag: 'DEBUGGER', title: 'Trace the fault to its root cause', desc: 'Reason through symptoms, isolate the break, and land a fix.', prompt: 'Help me debug a stubborn issue. Ask for the code or logs you need, then give a root-cause analysis and a concrete fix.', icon: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 3.5a8.5 8.5 0 1 0 8.5 8.5"/><path d="M12 7v5l3.5 2"/><path d="M20 20 17 17"/></svg>', featured: false },
    { tag: 'MATRIX', title: 'Compare options with decision clarity', desc: 'Turn ambiguity into a crisp table with trade-offs and best fit.', prompt: 'Compare SQLite, PostgreSQL, and DuckDB for a local desktop app in a structured table: strengths, limits, and best fit.', icon: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 6h16M4 12h16M4 18h16"/><path d="M9 6v12M15 6v12"/></svg>', featured: false }
];

const MODE_PREFIXES = {
    standard: '',
    architect: 'Respond as a software architect. Prioritize structure, trade-offs, interfaces, and clear module boundaries.\n\n',
    code: 'Respond with production-ready code, edge-case handling, and brief usage notes.\n\n',
    debug: 'Respond with a root-cause analysis. Explain why it happens, show the evidence, then give a concrete fix.\n\n',
    concise: 'Respond concisely with high signal and minimal fluff.\n\n'
};

const MODE_LABELS = { standard: 'Standard', architect: 'Architect', code: 'Code', debug: 'Debug', concise: 'Concise' };

let SESSIONS = [];
let ACTIVE = null;
let isStreaming = false;
let abortCtl = null;
let readAloud = false;
let userPinnedBottom = false;
let slashIndex = 0;
let activeMode = 'standard';
let pttActive = false;
let studioArtifacts = [];
let selectedArtifactId = null;
let studioTab = 'code';
let cmdkIndex = 0;
let cmdkItems = [];

const PIN_KEY = 'leo.workspace.pins';
const MODEL_KEY = 'leo.workspace.model';
const PROVIDER_LABELS = { groq: 'Groq', gemini: 'Gemini', openrouter: 'OpenRouter', custom: 'Custom' };
let modelProfiles = [];
let modelSelection = 'auto';
let modelPopoverIndex = 0;
let modelFallbackUntil = 0;
let modelLastActive = null;
let toastTimer = null;

function escapeHtml(s) { return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;'); }
function loadPins() { try { const raw = JSON.parse(localStorage.getItem(PIN_KEY) || '[]'); return Array.isArray(raw) ? raw.filter((x) => typeof x === 'string') : []; } catch (e) { return []; } }
function savePins(ids) { try { localStorage.setItem(PIN_KEY, JSON.stringify(ids)); } catch (e) {} }
function isPinned(id) { return loadPins().indexOf(id) !== -1; }
function togglePin(id) { const pins = loadPins(); const i = pins.indexOf(id); if (i === -1) pins.unshift(id); else pins.splice(i, 1); savePins(pins); renderThreads(); }
function setAppState(state) { document.body.dataset.state = state || 'idle'; }
function currentNonIdleState() { if (isStreaming) return 'streaming'; if (pttActive) return 'listening'; return 'idle'; }
function plainTextForSpeech(md) {
    let s = String(md || '');
    s = s.replace(/```[\s\S]*?```/g, function (block) { return block.replace(/```[^\n]*\n?/g, ' ').replace(/```/g, ' '); });
    s = s.replace(/`([^`]+)`/g, '$1').replace(/^#{1,6}\s+/gm, '').replace(/^\s*>\s?/gm, '').replace(/^\s*([-*]|\d+\.)\s+/gm, '');
    s = s.replace(/\|/g, ' ').replace(/\*\*([^*]+)\*\*/g, '$1').replace(/\*([^*\n]+)\*/g, '$1').replace(/__([^_]+)__/g, '$1').replace(/_([^_\n]+)_/g, '$1');
    s = s.replace(/\[([^\]]+)\]\(([^)]+)\)/g, '$1').replace(/\s+/g, ' ').trim();
    return s.slice(0, 200);
}
function updateInputStats() {
    if (!inputStats) return;
    const n = inputEl.value.length;
    const tokens = Math.ceil(n / 4);
    inputStats.textContent = n + ' chars · ~' + tokens + ' tokens';
    const host = inputEl.closest('.composer');
    if (host) host.classList.toggle('has-input', n > 0);
}
function greeting() { const h = new Date().getHours(); if (h < 12) return 'Good morning'; if (h < 18) return 'Good afternoon'; return 'Good evening'; }
function fmtTime(ts) { if (!ts) return ''; const d = new Date(ts * 1000); const now = new Date(); const sameDay = d.toDateString() === now.toDateString(); return sameDay ? d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : d.toLocaleDateString([], { month: 'short', day: 'numeric' }); }
function postJson(path, body) { return api(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) }); }
async function api(path, opts) { const res = await fetch(path, opts); const data = await res.json().catch(() => ({})); if (!res.ok) throw new Error(data.error || ('HTTP ' + res.status)); return data; }
function fleet(action) { return postJson('/api/control/fleet', { action }).catch(() => {}); }

/* ---------------- Model selector (Neural Workbench) ---------------- */
function loadModelSelection() {
    try {
        const saved = localStorage.getItem(MODEL_KEY);
        modelSelection = saved && typeof saved === 'string' ? saved : 'auto';
    } catch (e) { modelSelection = 'auto'; }
    if (modelSelection !== 'auto') {
        // Reset cleanly to Auto when the saved profile no longer exists/enabled.
        const stillThere = modelProfiles.some((p) => p.id === modelSelection);
        if (!stillThere) { modelSelection = 'auto'; saveModelSelection(); }
    }
}
function saveModelSelection() { try { localStorage.setItem(MODEL_KEY, modelSelection); } catch (e) {} }
function selectedProfile() { return modelProfiles.find((p) => p.id === modelSelection) || null; }

function modelPillLabel() {
    if (modelSelection === 'auto') {
        const top = modelProfiles[0];
        return top ? ('Auto · #1 ' + (top.label || top.model || 'model')) : 'Auto · no profiles';
    }
    const p = selectedProfile();
    return p ? (p.label || p.model || p.id) : 'Auto';
}

function renderModelPill() {
    if (!modelPill) return;
    const now = Date.now();
    const fallbackActive = now < modelFallbackUntil;
    const label = fallbackActive && modelLastActive ? modelLastActive : modelPillLabel();
    modelPill.classList.toggle('is-fallback', fallbackActive);
    modelPill.classList.toggle('is-empty', modelSelection === 'auto' && !modelProfiles.length);
    modelPill.querySelector('.label').textContent = label;
    modelPill.title = 'Model: ' + (modelSelection === 'auto' ? 'Auto (priority rotation)' : label);
}

async function refreshModelProfiles() {
    try {
        const d = await api('/api/profiles?surface=workspace');
        modelProfiles = Array.isArray(d.profiles) ? d.profiles : [];
    } catch (e) { modelProfiles = []; }
    loadModelSelection();
    renderModelPill();
    if (modelPopover && modelPopover.classList.contains('open')) renderModelPopover();
}

function renderModelPopover() {
    if (!modelPopover) return;
    modelPopover.innerHTML = '';
    const head = document.createElement('div');
    head.className = 'mp-head';
    head.textContent = 'Workspace model';
    modelPopover.appendChild(head);

    const list = document.createElement('div');
    list.className = 'mp-list';

    const items = [{ id: 'auto', title: 'Auto (Priority Rotation)', sub: '#1 → #2 → #3 as configured', provider: null, rank: null }]
        .concat(modelProfiles.map((p, i) => ({
            id: p.id,
            title: p.label || p.model || p.id,
            sub: p.model || '',
            provider: p.provider,
            rank: '#' + (i + 1)
        })));

    items.forEach((item, idx) => {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'mp-item' + (idx === modelPopoverIndex ? ' active' : '');
        btn.setAttribute('role', 'option');
        btn.dataset.idx = String(idx);
        const selected = modelSelection === item.id;
        const badges = [];
        if (item.provider) badges.push('<span class="mp-badge">' + escapeHtml(PROVIDER_LABELS[item.provider] || item.provider) + '</span>');
        if (item.rank) badges.push('<span class="mp-badge rank">' + escapeHtml(item.rank) + '</span>');
        btn.innerHTML =
            '<span class="mp-check">' + (selected ? '✓' : '') + '</span>' +
            '<span class="mp-title">' + escapeHtml(item.title) + (item.sub ? '<span class="cmdk-item-sub">' + escapeHtml(item.sub) + '</span>' : '') + '</span>' +
            '<span class="mp-badges">' + badges.join('') + '</span>';
        btn.addEventListener('mouseenter', () => { modelPopoverIndex = idx; updateModelPopoverActive(); });
        btn.addEventListener('click', () => applyModelSelection(item.id));
        list.appendChild(btn);
    });

    if (!modelProfiles.length) {
        const empty = document.createElement('div');
        empty.className = 'mp-empty';
        empty.textContent = 'No enabled Workspace profiles. Add one in the Control Panel.';
        const addBtn = document.createElement('button');
        addBtn.type = 'button';
        addBtn.textContent = 'Open Control Panel';
        addBtn.addEventListener('click', () => { closeModelPopover(); fleet('open_control_panel'); });
        empty.appendChild(addBtn);
        list.appendChild(empty);
    }
    modelPopover.appendChild(list);

    const foot = document.createElement('div');
    foot.className = 'mp-foot';
    const manage = document.createElement('button');
    manage.type = 'button';
    manage.innerHTML = '<span>Manage stacks in Control Panel</span><span>↗</span>';
    manage.addEventListener('click', () => { closeModelPopover(); fleet('open_control_panel'); });
    foot.appendChild(manage);
    modelPopover.appendChild(foot);
    updateModelPopoverActive();
}

function updateModelPopoverActive() {
    if (!modelPopover) return;
    Array.from(modelPopover.querySelectorAll('.mp-item')).forEach((el) => {
        el.classList.toggle('active', Number(el.dataset.idx) === modelPopoverIndex);
    });
    const active = modelPopover.querySelector('.mp-item.active');
    if (active) active.scrollIntoView({ block: 'nearest' });
}

function openModelPopover() {
    if (!modelPopover) return;
    refreshModelProfiles().then(() => {
        modelPopover.classList.add('open');
        modelPopover.setAttribute('aria-hidden', 'false');
        if (modelPill) modelPill.setAttribute('aria-expanded', 'true');
        modelPopoverIndex = Math.max(0, ['auto'].concat(modelProfiles.map((p) => p.id)).indexOf(modelSelection));
        renderModelPopover();
    }).catch(() => {});
}
function closeModelPopover() {
    if (!modelPopover) return;
    modelPopover.classList.remove('open');
    modelPopover.setAttribute('aria-hidden', 'true');
    if (modelPill) modelPill.setAttribute('aria-expanded', 'false');
}
function isModelPopoverOpen() { return !!(modelPopover && modelPopover.classList.contains('open')); }
function applyModelSelection(id) {
    modelSelection = id === 'auto' || modelProfiles.some((p) => p.id === id) ? id : 'auto';
    saveModelSelection();
    renderModelPill();
    closeModelPopover();
    showToast('Model selected', modelSelection === 'auto' ? 'Auto (priority rotation)' : (modelPillLabel()));
}

function showToast(title, body, warn) {
    if (!wsToast) return;
    if (toastTimer) { clearTimeout(toastTimer); toastTimer = null; }
    wsToast.classList.toggle('warn', !!warn);
    const t = wsToast.querySelector('.wt-title');
    const b = wsToast.querySelector('.wt-body');
    if (t) t.textContent = String(title || '');
    if (b) b.textContent = String(body || '');
    wsToast.classList.add('show');
    toastTimer = setTimeout(() => { wsToast.classList.remove('show'); toastTimer = null; }, 6000);
}

function handleModelMeta(meta) {
    if (!meta || typeof meta !== 'object') return;
    const attempted = meta.attempted_model || meta.attempted_profile_id || '';
    const active = meta.active_model || meta.active_profile_id || '';
    modelLastActive = active || null;
    if (meta.fallback) {
        modelFallbackUntil = Date.now() + 8000;
        const reason = meta.fallback_reason || 'rate limited';
        showToast('Rate-limited (429) on ' + attempted + ' — switched to ' + active, reason, true);
    }
    renderModelPill();
}

function activeModelLabel() {
    try { return modelPillLabel() || 'Auto'; } catch (e) { return 'Auto'; }
}

function wireModelSelector() {
    if (modelPill) {
        modelPill.addEventListener('click', (e) => {
            e.stopPropagation();
            if (isModelPopoverOpen()) closeModelPopover(); else openModelPopover();
        });
        modelPill.addEventListener('keydown', (e) => {
            if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
                e.preventDefault();
                if (!isModelPopoverOpen()) { openModelPopover(); return; }
                const count = 1 + modelProfiles.length;
                modelPopoverIndex = (modelPopoverIndex + (e.key === 'ArrowDown' ? 1 : -1) + count) % count;
                updateModelPopoverActive();
            } else if (e.key === 'Enter') {
                e.preventDefault();
                if (!isModelPopoverOpen()) { openModelPopover(); return; }
                const items = ['auto'].concat(modelProfiles.map((p) => p.id));
                const id = items[modelPopoverIndex];
                if (id) applyModelSelection(id);
            } else if (e.key === 'Escape') {
                if (isModelPopoverOpen()) { e.preventDefault(); closeModelPopover(); }
            }
        });
    }
    if (modelPopover) {
        modelPopover.addEventListener('keydown', (e) => {
            if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
                e.preventDefault();
                const count = 1 + modelProfiles.length;
                modelPopoverIndex = (modelPopoverIndex + (e.key === 'ArrowDown' ? 1 : -1) + count) % count;
                updateModelPopoverActive();
            } else if (e.key === 'Enter') {
                e.preventDefault();
                const items = ['auto'].concat(modelProfiles.map((p) => p.id));
                const id = items[modelPopoverIndex];
                if (id) applyModelSelection(id);
            } else if (e.key === 'Escape') {
                e.preventDefault();
                closeModelPopover();
                if (modelPill) modelPill.focus();
            }
        });
    }
    document.addEventListener('click', (e) => {
        if (isModelPopoverOpen() && modelPopover && !modelPopover.contains(e.target) && e.target !== modelPill && !(modelPill && modelPill.contains(e.target))) {
            closeModelPopover();
        }
    });
    window.addEventListener('focus', () => { refreshModelProfiles(); });
}

function activeTitle() { const s = SESSIONS.find((x) => x.id === ACTIVE); return (s && s.title) || 'New Thread'; }
function updateTitle() { if (threadTitleEl) threadTitleEl.textContent = activeTitle(); }

/* Markdown renderer (offline-safe) */
function inlineMd(s) {
    var codes = [];
    s = s.replace(/`([^`\n]+)`/g, function (_, c) { codes.push('<code class="inline-code">' + c + '</code>'); return '\u0000' + (codes.length - 1) + '\u0000'; });
    s = s.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
    s = s.replace(/(^|[^*])\*([^*\n]+)\*/g, '$1<em>$2</em>');
    s = s.replace(/\u0000(\d+)\u0000/g, function (_, i) { return codes[+i]; });
    return s;
}
function highlightCode(code, lang) {
    var raw = String(code || ''); var l = String(lang || '').toLowerCase(); if (!l) return escapeHtml(raw);
    function esc(s) { return escapeHtml(s); } function span(cls, s) { return '<span class="' + cls + '">' + esc(s) + '</span>'; }
    var patterns = []; function add(type, re) { patterns.push({ type: type, re: re }); }
    var commonString = /"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`/;
    var pyString = /"""[\s\S]*?"""|'''[\s\S]*?'''|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'/;
    var cLineComment = /\/\/[^\n]*/; var hashComment = /#[^\n]*/; var sqlComment = /--[^\n]*/; var blockComment = /\/\*[\s\S]*?\*\//;
    var number = /\b(?:0x[\da-fA-F]+|\d+\.?\d*(?:e[+-]?\d+)?)\b/;
    if (l === 'python' || l === 'py') { add('comment', hashComment); add('string', pyString); add('number', number); add('keyword', /\b(?:def|class|return|if|elif|else|for|while|try|except|finally|with|as|import|from|raise|pass|break|continue|yield|lambda|and|or|not|in|is|None|True|False|async|await|match|case|global|nonlocal)\b/); add('type', /\b(?:str|int|float|bool|list|dict|set|tuple|object|Exception|ValueError|TypeError|KeyError|RuntimeError)\b/); add('fn', /\b([A-Za-z_][A-Za-z0-9_]*)(?=\s*\()/); }
    else if (l === 'sql') { add('comment', sqlComment); add('string', /'(?:''|[^'])*'/); add('number', number); add('keyword', /\b(?:SELECT|FROM|WHERE|INSERT|INTO|VALUES|UPDATE|SET|DELETE|CREATE|TABLE|DROP|ALTER|JOIN|LEFT|RIGHT|INNER|OUTER|ON|GROUP|BY|ORDER|LIMIT|OFFSET|HAVING|AND|OR|NOT|NULL|AS|DISTINCT|CASE|WHEN|THEN|ELSE|END|PRIMARY|KEY|INDEX|EXISTS|IF|RETURNING|UNION|ALL)\b/i); add('type', /\b(?:INTEGER|TEXT|REAL|BLOB|BOOLEAN|VARCHAR|INT|BIGINT|TIMESTAMP|DATE|JSON)\b/i); add('fn', /\b([A-Za-z_][A-Za-z0-9_]*)(?=\s*\()/); }
    else if (l === 'cpp' || l === 'c++' || l === 'c' || l === 'cc' || l === 'cxx' || l === 'h' || l === 'hpp') { add('comment', blockComment); add('comment', cLineComment); add('string', /"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|<[^>\n]+>/); add('number', number); add('keyword', /\b(?:#include|#define|#ifdef|#ifndef|#endif|#pragma|return|if|else|for|while|do|switch|case|break|continue|class|struct|public|private|protected|virtual|override|const|static|new|delete|try|catch|throw|namespace|using|template|typename|auto|inline|constexpr|nullptr|true|false)\b/); add('type', /\b(?:void|int|float|double|char|bool|size_t|string|std|vector|map|unordered_map|set|unique_ptr|shared_ptr)\b/); add('fn', /\b([A-Za-z_][A-Za-z0-9_]*)(?=\s*\()/); }
    else if (l === 'js' || l === 'javascript' || l === 'ts' || l === 'typescript' || l === 'jsx' || l === 'tsx') { add('comment', blockComment); add('comment', cLineComment); add('string', commonString); add('number', number); add('keyword', /\b(?:const|let|var|function|return|if|else|for|while|do|switch|case|break|continue|try|catch|finally|throw|new|class|extends|import|from|export|default|async|await|yield|typeof|instanceof|in|of|true|false|null|undefined|this|super)\b/); add('type', /\b(?:string|number|boolean|any|void|never|unknown|Promise|Array|Record|Map|Set|Date|Error)\b/); add('fn', /\b([A-Za-z_$][A-Za-z0-9_$]*)(?=\s*\()/); }
    else if (l === 'bash' || l === 'sh' || l === 'shell' || l === 'zsh' || l === 'powershell' || l === 'ps1') { add('comment', hashComment); add('string', commonString); add('number', number); add('keyword', /\b(?:if|then|else|elif|fi|for|while|do|done|case|esac|function|return|export|local|in|select|set|echo|cd|ls|cat|grep|sed|awk|curl|python|node|git|npm|pip)\b/); add('fn', /\b([A-Za-z_][A-Za-z0-9_-]*)(?=\s*\()/); }
    else if (l === 'json') { add('string', /"(?:\\.|[^"\\])*"/); add('number', number); add('keyword', /\b(?:true|false|null)\b/); }
    else { add('comment', blockComment); add('comment', cLineComment); add('comment', hashComment); add('string', commonString); add('number', number); }
    var out = ''; var i = 0;
    while (i < raw.length) {
        var best = null; var bestIndex = raw.length; var bestMatch = null;
        for (var p = 0; p < patterns.length; p++) { var re = new RegExp(patterns[p].re.source, patterns[p].re.flags); var m = re.exec(raw.slice(i)); if (m) { var idx = i + m.index; if (idx < bestIndex) { best = patterns[p]; bestIndex = idx; bestMatch = m[0]; if (bestIndex === i) break; } } }
        if (bestMatch === null) { out += esc(raw.slice(i)); break; }
        if (bestIndex > i) out += esc(raw.slice(i, bestIndex));
        var token = bestMatch;
        if (best.type === 'fn') { var mfn = token.match(/^([A-Za-z_$][A-Za-z0-9_$-]*)/); if (mfn) { out += span('tok-fn', mfn[1]); out += esc(token.slice(mfn[1].length)); } else { out += span('tok-fn', token); } }
        else { out += span('tok-' + best.type, token); }
        i = bestIndex + token.length; if (token.length === 0) { out += esc(raw[i] || ''); i++; }
    }
    return out;
}
function codeCard(lang, code) {
    var label = (lang || 'code').toUpperCase(); var lineCount = code ? code.split('\n').length : 0; var lines = lineCount + (lineCount === 1 ? ' line' : ' lines');
    return '<div class="code-card" data-lang="' + escapeHtml(lang || '') + '">' +
        '<div class="code-head"><span class="code-lang">' + escapeHtml(label) + '</span><span class="code-meta">' + lines + '</span>' +
        '<div class="code-actions"><button class="code-open-studio" type="button">Open in Studio ↗</button><button class="code-wrap-toggle" type="button" aria-pressed="false">Wrap</button><button class="code-copy" type="button">Copy</button></div></div>' +
        '<pre class="code-pre"><code>' + highlightCode(code, lang) + '</code></pre></div>';
}
function tableToCSV(table) { const rows = Array.from(table.querySelectorAll('tr')); return rows.map((row) => Array.from(row.querySelectorAll('th,td')).map((cell) => { const text = (cell.textContent || '').replace(/\r?\n/g, ' ').trim(); return /[",\n]/.test(text) ? '"' + text.replace(/"/g, '""') + '"' : text; }).join(',')).join('\n'); }
function renderTable(rows) {
    function cells(line) { return line.replace(/^\s*\|/, '').replace(/\|\s*$/, '').split('|').map(function (c) { return c.trim(); }); }
    var head = cells(rows[0]);
    var html = '<div class="md-table-wrap"><div class="table-toolbar"><button type="button" class="table-copy">Copy CSV</button></div><table class="md-table"><thead><tr>' + head.map(function (c) { return '<th>' + inlineMd(escapeHtml(c)) + '</th>'; }).join('') + '</tr></thead><tbody>';
    rows.slice(1).forEach(function (r) { html += '<tr>' + cells(r).map(function (c) { return '<td>' + inlineMd(escapeHtml(c)) + '</td>'; }).join('') + '</tr>'; });
    return html + '</tbody></table></div>';
}
function renderMarkdown(raw) {
    var lines = String(raw || '').replace(/\r\n/g, '\n').split('\n'); var html = []; var para = []; var i = 0;
    function flushPara() { if (para.length) { html.push('<p>' + inlineMd(escapeHtml(para.join(' '))) + '</p>'); para = []; } }
    while (i < lines.length) {
        var line = lines[i];
        var fence = line.match(/^\s*```\s*([A-Za-z0-9_+#.\-]*)\s*$/);
        if (fence) { flushPara(); var lang = fence[1] || ''; var codeLines = []; i++; while (i < lines.length && !/^\s*```\s*$/.test(lines[i])) { codeLines.push(lines[i]); i++; } if (i < lines.length) i++; html.push(codeCard(lang, codeLines.join('\n'))); continue; }
        var h = line.match(/^(#{1,6})\s+(.*)$/);
        if (h) { flushPara(); var lvl = Math.min(h[1].length + 1, 6); html.push('<h' + lvl + '>' + inlineMd(escapeHtml(h[2])) + '</h' + lvl + '>'); i++; continue; }
        if (/\|/.test(line) && i + 1 < lines.length && /^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)+\|?\s*$/.test(lines[i + 1])) { flushPara(); var rows = [line]; i += 2; while (i < lines.length && /\|/.test(lines[i]) && lines[i].trim()) { rows.push(lines[i]); i++; } html.push(renderTable(rows)); continue; }
        if (/^\s*>\s?/.test(line)) { flushPara(); var quote = []; while (i < lines.length && /^\s*>\s?/.test(lines[i])) { quote.push(lines[i].replace(/^\s*>\s?/, '')); i++; } html.push('<blockquote>' + inlineMd(escapeHtml(quote.join(' '))) + '</blockquote>'); continue; }
        var item = line.match(/^\s*([-*]|\d+\.)\s+(.*)$/);
        if (item) { flushPara(); var ordered = /^\d+\./.test(item[1]); var items = []; while (i < lines.length) { var m = lines[i].match(/^\s*([-*]|\d+\.)\s+(.*)$/); if (!m) break; items.push('<li>' + inlineMd(escapeHtml(m[2])) + '</li>'); i++; } html.push('<' + (ordered ? 'ol' : 'ul') + ' class="md-list">' + items.join('') + '</' + (ordered ? 'ol' : 'ul') + '>'); continue; }
        if (!line.trim()) { flushPara(); i++; continue; }
        para.push(line.trim()); i++;
    }
    flushPara(); return html.join('');
}
function thinkingHTML() { return '<div class="thinking" aria-label="L.E.O. is thinking"><span class="thinking-dots" aria-hidden="true"><span></span><span></span><span></span></span><span class="thinking-shimmer">L.E.O. is thinking…</span></div>'; }

/* Clipboard / actions */
function copyWithFeedback(text, btn) {
    function done(label) { var original = btn.dataset.label || btn.textContent; btn.dataset.label = original; btn.textContent = label || 'Copied ✓'; setTimeout(function () { btn.textContent = original; }, 1500); }
    function fallbackCopy() { var ta = document.createElement('textarea'); ta.value = text; ta.style.position = 'fixed'; ta.style.opacity = '0'; document.body.appendChild(ta); ta.select(); try { document.execCommand('copy'); done('Copied ✓'); } catch (err) {} document.body.removeChild(ta); }
    if (navigator.clipboard && navigator.clipboard.writeText) { navigator.clipboard.writeText(text).then(function () { done('Copied ✓'); }).catch(fallbackCopy); } else { fallbackCopy(); }
}
async function speakReply(text, btn) {
    const plain = plainTextForSpeech(text); if (!plain) return;
    const original = btn.textContent; btn.textContent = 'Speaking…';
    try { await postJson('/api/control/test_voice', { text: plain }); btn.textContent = 'Sent'; setTimeout(function () { btn.textContent = original; }, 1200); }
    catch (e) { btn.textContent = 'Unavailable'; setTimeout(function () { btn.textContent = original; }, 1200); }
}

document.addEventListener('click', function (e) {
    var target = e.target; if (!target || !target.closest) return;
    var codeBtn = target.closest('.code-copy');
    if (codeBtn) { var card = codeBtn.closest('.code-card'); var codeEl = card ? card.querySelector('code') : null; if (codeEl) copyWithFeedback(codeEl.textContent, codeBtn); return; }
    var wrapBtn = target.closest('.code-wrap-toggle');
    if (wrapBtn) { var codeCardEl = wrapBtn.closest('.code-card'); var pre = codeCardEl ? codeCardEl.querySelector('.code-pre') : null; if (pre) { var wrapped = pre.classList.toggle('wrap'); wrapBtn.textContent = wrapped ? 'Scroll' : 'Wrap'; wrapBtn.setAttribute('aria-pressed', wrapped ? 'true' : 'false'); wrapBtn.classList.toggle('active', wrapped); } return; }
    var tableBtn = target.closest('.table-copy');
    if (tableBtn) { var twrap = tableBtn.closest('.md-table-wrap'); var table = twrap ? twrap.querySelector('table') : null; if (table) copyWithFeedback(tableToCSV(table), tableBtn); return; }
    var openStudioBtn = target.closest('.code-open-studio');
    if (openStudioBtn) { var c = openStudioBtn.closest('.code-card'); if (c) openStudioForCodeCard(c); return; }
    var replyBtn = target.closest('.reply-copy');
    if (replyBtn) { var msg = replyBtn.closest('.msg'); var md = msg ? msg.querySelector('.md') : null; var raw = (msg && typeof msg._raw === 'string') ? msg._raw : (md ? md.innerText : ''); if (raw) copyWithFeedback(raw, replyBtn); return; }
    var speakBtn = target.closest('.reply-speak');
    if (speakBtn) { var msgSpeak = speakBtn.closest('.msg'); var mdSpeak = msgSpeak ? msgSpeak.querySelector('.md') : null; var rawSpeak = (msgSpeak && typeof msgSpeak._raw === 'string') ? msgSpeak._raw : (mdSpeak ? mdSpeak.innerText : ''); if (rawSpeak) speakReply(rawSpeak, speakBtn); return; }
    var regenBtn = target.closest('.reply-regen');
    if (regenBtn) { var targetMsg = regenBtn.closest('.msg'); if (targetMsg) regenerate(targetMsg); return; }
    var studioMsgBtn = target.closest('.reply-studio');
    if (studioMsgBtn) {
        var sMsg = studioMsgBtn.closest('.msg');
        var sCards = sMsg ? Array.from(sMsg.querySelectorAll('.code-card')) : [];
        if (sCards.length) openStudioForCodeCard(sCards[sCards.length - 1]);
        else openStudio();
        return;
    }
    var userCopy = target.closest('.user-copy');
    if (userCopy) { var umsg = userCopy.closest('.msg'); var bubble = umsg ? umsg.querySelector('.bubble') : null; if (bubble) copyWithFeedback(bubble.textContent || '', userCopy); return; }
    var userEdit = target.closest('.user-edit');
    if (userEdit) { var umsg2 = userEdit.closest('.msg'); var bubble2 = umsg2 ? umsg2.querySelector('.bubble') : null; if (bubble2) { inputEl.value = bubble2.textContent || ''; autoGrow(); updateInputStats(); inputEl.focus(); inputEl.setSelectionRange(inputEl.value.length, inputEl.value.length); } return; }
});

/* Threads */
const GROUP_ORDER = ['Today', 'Yesterday', 'Previous 7 Days', 'Older'];
function groupFor(ts) { const d = new Date(ts * 1000); const now = new Date(); const startToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime(); const t = d.getTime(); if (t >= startToday) return 'Today'; if (t >= startToday - 86400000) return 'Yesterday'; if (t >= startToday - 7 * 86400000) return 'Previous 7 Days'; return 'Older'; }

function makeThreadRow(s) {
    const pinned = isPinned(s.id);
    const row = document.createElement('div'); row.className = 'thread' + (s.id === ACTIVE ? ' active' : '') + (pinned ? ' pinned' : ''); row.dataset.id = s.id;
    const main = document.createElement('button'); main.className = 'thread-main'; main.type = 'button';
    const title = document.createElement('span'); title.className = 't-title'; title.textContent = s.title || 'New Thread';
    const when = fmtTime(s.updated_at);
    if (when) main.title = 'Updated ' + when;
    main.appendChild(title); main.addEventListener('click', () => openSession(s.id));
    const actions = document.createElement('div'); actions.className = 'thread-actions';
    const pin = document.createElement('button'); pin.className = 't-pin' + (pinned ? ' active' : ''); pin.type = 'button'; pin.textContent = pinned ? '★' : '☆'; pin.title = pinned ? 'Unpin thread' : 'Pin thread'; pin.setAttribute('aria-label', pin.title);
    pin.addEventListener('click', (e) => { e.stopPropagation(); togglePin(s.id); });
    const ren = document.createElement('button'); ren.className = 't-rename'; ren.type = 'button'; ren.textContent = '✎'; ren.title = 'Rename'; ren.addEventListener('click', (e) => { e.stopPropagation(); startRename(row, s); });
    const del = document.createElement('button'); del.className = 't-del'; del.type = 'button'; del.textContent = '×'; del.title = 'Delete'; del.addEventListener('click', (e) => { e.stopPropagation(); deleteSession(s.id); });
    actions.appendChild(pin); actions.appendChild(ren); actions.appendChild(del);
    row.appendChild(main); row.appendChild(actions); return row;
}
function renderThreads() {
    const q = (searchEl.value || '').toLowerCase().trim(); threadsEl.innerHTML = '';
    const visible = SESSIONS.filter((s) => !q || (s.title || '').toLowerCase().includes(q));
    const pins = loadPins();
    const pinnedVisible = pins.map((id) => visible.find((s) => s.id === id)).filter(Boolean);
    const unpinned = visible.filter((s) => !pins.includes(s.id));
    const buckets = {}; unpinned.forEach((s) => { const g = groupFor(s.updated_at || s.created_at || 0); (buckets[g] = buckets[g] || []).push(s); });
    if (pinnedVisible.length) { const label = document.createElement('div'); label.className = 'group-label'; label.textContent = 'Pinned'; threadsEl.appendChild(label); pinnedVisible.forEach((s) => threadsEl.appendChild(makeThreadRow(s))); }
    GROUP_ORDER.forEach((group) => { const items = buckets[group]; if (!items || !items.length) return; const label = document.createElement('div'); label.className = 'group-label'; label.textContent = group; threadsEl.appendChild(label); items.forEach((s) => threadsEl.appendChild(makeThreadRow(s))); });
    if (!q && pins.some((id) => !SESSIONS.some((s) => s.id === id))) savePins(pins.filter((id) => SESSIONS.some((s) => s.id === id)));
    updateTitle();
}
function startRename(row, session) {
    const main = row.querySelector('.thread-main'); const titleEl = main.querySelector('.t-title');
    const inp = document.createElement('input'); inp.className = 't-rename-input'; inp.value = session.title || '';
    main.replaceChild(inp, titleEl); inp.focus(); inp.select();
    let done = false;
    const commit = async (save) => { if (done) return; done = true; if (save && inp.value.trim() && inp.value.trim() !== session.title) { try { await api('/api/chats/' + session.id, { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ title: inp.value.trim() }) }); } catch (e) {} } await loadChats(); };
    inp.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); commit(true); } else if (e.key === 'Escape') { e.preventDefault(); commit(false); } });
    inp.addEventListener('blur', () => commit(true));
}
async function loadChats() { const d = await api('/api/chats'); SESSIONS = d.sessions || []; ACTIVE = d.active_session_id; renderThreads(); }
async function openSession(id) { const d = await api('/api/chats/' + id); ACTIVE = d.active_session_id || id; userPinnedBottom = false; hideJump(); renderThreads(); renderMessages(d.messages || []); inputEl.focus(); }
async function newChat() { const d = await postJson('/api/chats', {}); SESSIONS = d.sessions || []; ACTIVE = d.active_session_id; userPinnedBottom = false; hideJump(); renderThreads(); renderMessages([]); inputEl.focus(); }
async function deleteSession(id) { if (!window.confirm('Delete this chat thread? This cannot be undone.')) return; try { const d = await api('/api/chats/' + id, { method: 'DELETE' }); SESSIONS = d.sessions || []; ACTIVE = d.active_session_id; savePins(loadPins().filter((p) => p !== id)); renderThreads(); await openSession(ACTIVE); } catch (e) {} }

/* Smart scroll */
function isNearBottom() { return (messagesEl.scrollHeight - messagesEl.scrollTop - messagesEl.clientHeight) < 90; }
function hideJump() { if (jumpBtn) { jumpBtn.classList.remove('visible'); jumpBtn.setAttribute('aria-hidden', 'true'); jumpBtn.tabIndex = -1; } }
function showJump() { if (jumpBtn) { jumpBtn.classList.add('visible'); jumpBtn.setAttribute('aria-hidden', 'false'); jumpBtn.tabIndex = 0; } }
function updateJump() { if (!jumpBtn) return; if (!userPinnedBottom && !isNearBottom() && messagesEl.querySelector('.msg')) showJump(); else hideJump(); }
function scrollToBottom(force) { if (force || !userPinnedBottom) { messagesEl.scrollTop = messagesEl.scrollHeight; hideJump(); } else { updateJump(); } }
messagesEl.addEventListener('scroll', () => { const near = isNearBottom(); if (near) { userPinnedBottom = false; hideJump(); } else { userPinnedBottom = true; showJump(); } });
if (jumpBtn) jumpBtn.addEventListener('click', () => { userPinnedBottom = false; scrollToBottom(true); messagesEl.focus({ preventScroll: true }); });

/* Minimap */
function renderMinimap() {
    if (!minimapEl) return;
    minimapEl.innerHTML = '';
    const msgs = Array.from(messagesEl.querySelectorAll('.msg'));
    minimapEl.classList.toggle('is-hidden', msgs.length < 4);
    msgs.forEach((msg, idx) => {
        const b = document.createElement('button');
        b.type = 'button';
        b.className = 'minimap-tick ' + (msg.classList.contains('user') ? 'user' : 'assistant');
        b.dataset.index = String(idx);
        const tip = document.createElement('span');
        tip.className = 'minimap-tooltip';
        const raw = msg.classList.contains('user') ? (msg.querySelector('.bubble') ? msg.querySelector('.bubble').textContent : '') : (typeof msg._raw === 'string' ? msg._raw : (msg.querySelector('.md') ? msg.querySelector('.md').innerText : ''));
        tip.textContent = (msg.classList.contains('user') ? 'You: ' : 'L.E.O.: ') + String(raw || '').trim().slice(0, 90);
        b.appendChild(tip);
        b.addEventListener('click', () => { msg.scrollIntoView({ block: 'center', behavior: 'smooth' }); });
        b.addEventListener('mouseenter', () => { b.classList.add('active'); });
        b.addEventListener('mouseleave', () => { b.classList.remove('active'); });
        minimapEl.appendChild(b);
    });
}

/* Artifact Studio */
function collectArtifacts() {
    studioArtifacts = [];
    const cards = Array.from(messagesEl.querySelectorAll('.msg.assistant .code-card'));
    cards.forEach((card, idx) => {
        const codeEl = card.querySelector('code');
        const lang = (card.getAttribute('data-lang') || (card.querySelector('.code-lang') ? card.querySelector('.code-lang').textContent : '') || 'code').toLowerCase();
        const code = codeEl ? codeEl.textContent : '';
        const id = 'art-' + idx;
        card.dataset.artifactId = id;
        const label = (lang || 'code').toUpperCase() + ' · ' + (code.split('\n').length) + ' lines';
        studioArtifacts.push({ id, lang, code, label });
    });
    if (selectedArtifactId && !studioArtifacts.some(a => a.id === selectedArtifactId)) {
        selectedArtifactId = studioArtifacts.length ? studioArtifacts[studioArtifacts.length - 1].id : null;
    }
    if (!selectedArtifactId && studioArtifacts.length) selectedArtifactId = studioArtifacts[studioArtifacts.length - 1].id;
    renderStudio();
}
function isPreviewable(lang) { const l = (lang || '').toLowerCase(); return l === 'html' || l === 'svg' || l === 'xml'; }
function openStudio(artifactId) {
    if (artifactId) selectedArtifactId = artifactId;
    collectArtifacts();
    if (!selectedArtifactId && studioArtifacts.length) selectedArtifactId = studioArtifacts[studioArtifacts.length - 1].id;
    if (studioPanel) { studioPanel.classList.add('open'); studioPanel.setAttribute('aria-hidden', 'false'); }
    const btn = $('btn-studio'); if (btn) btn.classList.add('active');
    renderStudio();
}
function closeStudio() { if (studioPanel) { studioPanel.classList.remove('open'); studioPanel.setAttribute('aria-hidden', 'true'); } const btn = $('btn-studio'); if (btn) btn.classList.remove('active'); }
function toggleStudio() { if (studioPanel && studioPanel.classList.contains('open')) closeStudio(); else openStudio(); }
function openStudioForCodeCard(card) {
    collectArtifacts();
    const id = card && card.dataset ? card.dataset.artifactId : null;
    openStudio(id || (studioArtifacts.length ? studioArtifacts[studioArtifacts.length - 1].id : null));
}
function renderStudio() {
    if (!studioSelect) return;
    studioSelect.innerHTML = '';
    if (!studioArtifacts.length) {
        if (studioEmpty) studioEmpty.hidden = false;
        if (studioCodeView) studioCodeView.hidden = true;
        if (studioPreviewView) studioPreviewView.hidden = true;
        if (studioLang) studioLang.textContent = '—';
        if (studioMeta) studioMeta.textContent = '0 lines · 0 chars';
        if (studioTabPreview) studioTabPreview.disabled = true;
        return;
    }
    studioArtifacts.forEach((a, idx) => {
        const opt = document.createElement('option');
        opt.value = a.id;
        opt.textContent = (idx + 1) + '. ' + a.label;
        studioSelect.appendChild(opt);
    });
    if (!studioArtifacts.some(a => a.id === selectedArtifactId)) selectedArtifactId = studioArtifacts[studioArtifacts.length - 1].id;
    studioSelect.value = selectedArtifactId;
    const art = studioArtifacts.find(a => a.id === selectedArtifactId) || studioArtifacts[studioArtifacts.length - 1];
    const previewable = isPreviewable(art.lang);
    if (studioTabPreview) studioTabPreview.disabled = !previewable;
    if (!previewable && studioTab === 'preview') studioTab = 'code';
    if (studioLang) studioLang.textContent = (art.lang || 'code').toUpperCase();
    if (studioMeta) studioMeta.textContent = art.code.split('\n').length + ' lines · ' + art.code.length + ' chars';
    if (studioEmpty) studioEmpty.hidden = true;

    // code view
    const lines = art.code.split('\n');
    const numbered = lines.map((line, i) => '<span class="studio-line"><span class="studio-ln">' + String(i + 1) + '</span><span class="studio-lc">' + highlightCode(line, art.lang) + '</span></span>').join('\n');
    if (studioCode) studioCode.innerHTML = numbered;
    if (studioPre) studioPre.classList.toggle('wrap', studioPre.classList.contains('wrap')); // preserve

    // preview view
    if (studioPreview) {
        if (previewable) {
            const src = art.lang.toLowerCase() === 'svg' && !/^\s*<(!doctype|html|svg)/i.test(art.code)
                ? '<!doctype html><html><head><meta charset="UTF-8"><style>html,body{margin:0;height:100%;display:grid;place-items:center;background:#0b0d11}svg{max-width:95vw;max-height:95vh}</style></head><body>' + art.code + '</body></html>'
                : art.code;
            studioPreview.srcdoc = src;
        } else {
            studioPreview.removeAttribute('srcdoc');
        }
    }

    const showPreview = studioTab === 'preview' && previewable;
    if (studioCodeView) studioCodeView.hidden = showPreview;
    if (studioPreviewView) studioPreviewView.hidden = !showPreview;
    if (studioTabCode) studioTabCode.classList.toggle('active', !showPreview);
    if (studioTabPreview) studioTabPreview.classList.toggle('active', showPreview);
}
function setStudioTab(tab) { studioTab = tab; renderStudio(); }
function studioDownloadCurrent() {
    const art = studioArtifacts.find(a => a.id === selectedArtifactId);
    if (!art) return;
    const extMap = { python: 'py', py: 'py', javascript: 'js', js: 'js', typescript: 'ts', ts: 'ts', html: 'html', svg: 'svg', css: 'css', json: 'json', sql: 'sql', bash: 'sh', sh: 'sh', cpp: 'cpp', c: 'c', markdown: 'md', md: 'md', xml: 'xml' };
    const ext = extMap[(art.lang || '').toLowerCase()] || 'txt';
    const name = 'artifact-' + (studioArtifacts.indexOf(art) + 1) + '.' + ext;
    const blob = new Blob([art.code], { type: 'text/plain;charset=utf-8' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = name;
    document.body.appendChild(a); a.click(); document.body.removeChild(a);
    setTimeout(() => URL.revokeObjectURL(a.href), 0);
}
function refreshArtifactsAndMinimap() { collectArtifacts(); renderMinimap(); }

/* Messages */
function appendUserMessage(text) {
    const msg = document.createElement('div'); msg.className = 'msg user';
    const bubble = document.createElement('div'); bubble.className = 'bubble'; bubble.textContent = text;
    const actions = document.createElement('div'); actions.className = 'user-actions';
    const copy = document.createElement('button'); copy.type = 'button'; copy.className = 'user-copy'; copy.textContent = 'Copy';
    const edit = document.createElement('button'); edit.type = 'button'; edit.className = 'user-edit'; edit.textContent = 'Edit & Reuse';
    actions.appendChild(copy); actions.appendChild(edit);
    msg.appendChild(bubble); msg.appendChild(actions);
    messagesEl.appendChild(msg);
    refreshArtifactsAndMinimap();
    return msg;
}
function appendAssistantShell() {
    const msg = document.createElement('div'); msg.className = 'msg assistant';
    const head = document.createElement('div'); head.className = 'assistant-head';
    const emblem = document.createElement('div'); emblem.className = 'emblem'; emblem.innerHTML = BRAND_SVG;
    const who = document.createElement('div'); who.className = 'who'; who.textContent = 'L.E.O.';
    head.appendChild(emblem); head.appendChild(who);
    const meta = document.createElement('div'); meta.className = 'tool-chip'; meta.style.display = 'none';
    const md = document.createElement('div'); md.className = 'md'; md.innerHTML = thinkingHTML();
    const foot = document.createElement('div'); foot.className = 'assistant-foot';
    const actions = document.createElement('div'); actions.className = 'assistant-actions';
    const copy = document.createElement('button'); copy.type = 'button'; copy.className = 'reply-copy'; copy.textContent = 'Copy';
    const regen = document.createElement('button'); regen.type = 'button'; regen.className = 'reply-regen'; regen.textContent = 'Regenerate';
    const speak = document.createElement('button'); speak.type = 'button'; speak.className = 'reply-speak'; speak.textContent = 'Speak';
    const studio = document.createElement('button'); studio.type = 'button'; studio.className = 'reply-studio'; studio.textContent = 'Studio';
    actions.appendChild(copy); actions.appendChild(regen); actions.appendChild(speak); actions.appendChild(studio);
    const modelTag = document.createElement('span'); modelTag.className = 'assistant-model';
    modelTag.textContent = activeModelLabel(); modelTag.title = 'Model attribution';
    foot.appendChild(actions); foot.appendChild(modelTag);
    msg.appendChild(head); msg.appendChild(meta); msg.appendChild(md); msg.appendChild(foot);
    messagesEl.appendChild(msg);
    refreshArtifactsAndMinimap();
    return { msg, md, meta };
}
function renderWelcome() {
    const w = document.createElement('div'); w.className = 'welcome';
    const hero = document.createElement('div'); hero.className = 'hero-emblem'; hero.innerHTML = BRAND_SVG;
    const kicker = document.createElement('div'); kicker.className = 'welcome-kicker'; kicker.textContent = 'Neural Workbench';
    const h1 = document.createElement('h1'); h1.textContent = greeting() + '. What are we building?';
    const p = document.createElement('p'); p.textContent = 'A local-first studio for thinking, code, and decisions. Ask for an implementation, a root-cause analysis, or a clean comparison — L.E.O. keeps the workbench ready.';
    const grid = document.createElement('div'); grid.className = 'bento-grid';
    STARTERS.forEach((s) => {
        const card = document.createElement('button');
        card.type = 'button';
        card.className = 'starter-card' + (s.featured ? ' featured' : '');
        card.dataset.prompt = s.prompt;
        card.innerHTML =
            '<span class="sc-icon">' + s.icon + '</span>' +
            '<span class="sc-body"><span class="sc-title">' + escapeHtml(s.title) + '</span><span class="sc-desc">' + escapeHtml(s.desc) + '</span></span>' +
            '<span class="sc-tag">' + escapeHtml(s.tag) + '</span>';
        card.addEventListener('pointermove', (e) => {
            const r = card.getBoundingClientRect();
            card.style.setProperty('--mx', ((e.clientX - r.left) / r.width * 100).toFixed(1) + '%');
            card.style.setProperty('--my', ((e.clientY - r.top) / r.height * 100).toFixed(1) + '%');
        });
        card.addEventListener('mouseleave', () => { card.style.removeProperty('--mx'); card.style.removeProperty('--my'); });
        card.addEventListener('click', () => {
            if (isStreaming) return;
            inputEl.value = s.prompt;
            autoGrow(); updateInputStats(); inputEl.focus();
        });
        grid.appendChild(card);
    });
    w.appendChild(hero); w.appendChild(kicker); w.appendChild(h1); w.appendChild(p); w.appendChild(grid);
    return w;
}
function renderMessages(msgs) {
    messagesEl.innerHTML = '';
    if (minimapEl) messagesEl.appendChild(minimapEl);
    if (!msgs || !msgs.length) {
        messagesEl.appendChild(renderWelcome());
    } else {
        msgs.forEach((m) => {
            if (m.role === 'user') {
                const msg = appendUserMessage(m.content || '');
                // appendUserMessage already refreshed; that's fine
                void msg;
            } else {
                const { msg, md } = appendAssistantShell();
                msg._raw = m.content || '';
                md.innerHTML = renderMarkdown(m.content || '');
            }
        });
    }
    refreshArtifactsAndMinimap();
    scrollToBottom(true);
    updateTitle();
}

/* Composer */
function autoGrow() {
    inputEl.style.height = 'auto';
    inputEl.style.height = Math.min(inputEl.scrollHeight, 220) + 'px';
}
function setStreamingUI(on) {
    isStreaming = on;
    sendBtn.classList.toggle('is-stop', on);
    sendBtn.title = on ? 'Stop' : 'Send';
    sendBtn.setAttribute('aria-label', on ? 'Stop generating' : 'Send message');
    if (!on) setAppState(pttActive ? 'listening' : 'idle');
}

/* Streaming */
function sseParse(buffer, onEvent) {
    // Parse SSE events separated by blank line. Supports multi-line data.
    let idx;
    while ((idx = buffer.indexOf('\n\n')) !== -1) {
        const chunk = buffer.slice(0, idx);
        buffer = buffer.slice(idx + 2);
        const lines = chunk.replace(/\r/g, '').split('\n');
        let event = 'message';
        const dataLines = [];
        for (const line of lines) {
            if (line.startsWith('event:')) event = line.slice(6).trim();
            else if (line.startsWith('data:')) dataLines.push(line.slice(5).trimStart());
        }
        if (dataLines.length || event) onEvent(event, dataLines.join('\n'));
    }
    return buffer;
}

async function streamReply(text, opts) {
    const options = opts || {};
    const regenerateMsg = options.regenerateOf || null;
    const trimmed = String(text || '').trim();
    if (!trimmed || isStreaming) return;

    // For regenerate, find preceding user message
    let prompt = trimmed;
    if (regenerateMsg) {
        // prompt already passed as the user text
    }

    // Remove welcome if present
    const welcome = messagesEl.querySelector('.welcome');
    if (welcome) welcome.remove();

    if (!regenerateMsg) {
        appendUserMessage(trimmed);
    }

    const { msg, md, meta } = appendAssistantShell();
    msg._raw = '';
    userPinnedBottom = false;
    hideJump();
    scrollToBottom(true);
    setStreamingUI(true);
    setAppState('thinking');

    abortCtl = new AbortController();
    let full = '';
    let sawToken = false;
    let gotDone = false;

    try {
        const res = await fetch('/stream_command', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                command: prompt,
                session_id: ACTIVE,
                source: 'workspace',
                expanded: false,
                speak: readAloud,
                profile_id: modelSelection === 'auto' ? null : modelSelection
            }),
            signal: abortCtl.signal
        });
        if (!res.ok || !res.body) throw new Error('HTTP ' + res.status);

        const reader = res.body.getReader();
        const decoder = new TextDecoder();
        let buffer = '';
        while (true) {
            const { value, done } = await reader.read();
            if (done) break;
            buffer += decoder.decode(value, { stream: true });
            buffer = sseParse(buffer, (event, data) => {
                let payload = {};
                try { payload = data ? JSON.parse(data) : {}; } catch (err) { payload = { raw: data }; }
                if (event === 'session') {
                    if (payload.session_id) { ACTIVE = payload.session_id; loadChats().catch(() => {}); }
                } else if (event === 'thinking') {
                    if (!sawToken) { setAppState('thinking'); md.innerHTML = thinkingHTML(); }
                } else if (event === 'action') {
                    if (meta) { meta.style.display = 'inline-flex'; meta.textContent = 'Using: ' + (payload.tool || 'tool'); }
                } else if (event === 'model') {
                    handleModelMeta(payload);
                } else if (event === 'token') {
                    if (!sawToken) { sawToken = true; setAppState('streaming'); full = ''; md.innerHTML = ''; }
                    full += (payload.text || '');
                    msg._raw = full;
                    md.innerHTML = renderMarkdown(full) + '<span class="cursor" aria-hidden="true"></span>';
                    scrollToBottom(false);
                } else if (event === 'replace') {
                    full = String(payload.text || '');
                    msg._raw = full;
                    md.innerHTML = renderMarkdown(full) + (isStreaming ? '<span class="cursor" aria-hidden="true"></span>' : '');
                    scrollToBottom(false);
                } else if (event === 'done') {
                    gotDone = true;
                    full = String(payload.full_text || full || '');
                    msg._raw = full;
                    md.innerHTML = renderMarkdown(full);
                    if (payload.session_id) ACTIVE = payload.session_id;
                } else if (event === 'error') {
                    gotDone = true;
                    const errText = 'Error: ' + (payload.message || 'Something went wrong.');
                    full = full ? (full + '\n\n' + errText) : errText;
                    msg._raw = full;
                    md.innerHTML = renderMarkdown(full);
                }
            });
        }
        // flush remaining buffer
        if (buffer.trim()) {
            sseParse(buffer + '\n\n', (event, data) => {
                if (event === 'done') {
                    let payload = {}; try { payload = JSON.parse(data); } catch (e) {}
                    gotDone = true; full = String(payload.full_text || full || ''); msg._raw = full; md.innerHTML = renderMarkdown(full);
                    if (payload.session_id) ACTIVE = payload.session_id;
                }
            });
        }
        if (!gotDone) {
            // stream ended without explicit done
            msg._raw = full;
            md.innerHTML = renderMarkdown(full || '(No response.)');
        }
    } catch (err) {
        if (err && err.name === 'AbortError') {
            if (!full) { msg._raw = '(Stopped.)'; md.innerHTML = '<p style="color:var(--text-muted);">(Stopped.)</p>'; }
            else { msg._raw = full; md.innerHTML = renderMarkdown(full); }
        } else {
            const errText = 'Error: ' + (err && err.message ? err.message : 'Request failed.');
            msg._raw = full ? (full + '\n\n' + errText) : errText;
            md.innerHTML = renderMarkdown(msg._raw);
        }
    } finally {
        abortCtl = null;
        setStreamingUI(false);
        setAppState(currentNonIdleState());
        refreshArtifactsAndMinimap();
        scrollToBottom(false);
        loadChats().catch(() => {});
    }
}

function sendCurrent() {
    if (isStreaming) {
        if (abortCtl) abortCtl.abort();
        return;
    }
    const raw = inputEl.value.trim();
    if (!raw) return;
    closeSlashMenu();
    const prefix = MODE_PREFIXES[activeMode] || '';
    const prompt = prefix ? (prefix + raw) : raw;
    inputEl.value = '';
    autoGrow();
    updateInputStats();
    streamReply(prompt, { displayText: raw });
}

function regenerate(targetMsg) {
    if (isStreaming) return;
    // find preceding user message text
    let prev = targetMsg ? targetMsg.previousElementSibling : null;
    while (prev && !prev.classList.contains('user')) prev = prev.previousElementSibling;
    if (!prev) {
        // try from end
        const users = Array.from(messagesEl.querySelectorAll('.msg.user'));
        if (!users.length) return;
        prev = users[users.length - 1];
    }
    const bubble = prev.querySelector('.bubble');
    const text = bubble ? (bubble.textContent || '').trim() : '';
    if (!text) return;
    // remove the target assistant message and stream again
    if (targetMsg && targetMsg.parentNode) targetMsg.parentNode.removeChild(targetMsg);
    refreshArtifactsAndMinimap();
    // send with mode prefix? The original was sent with prefix; but we don't store prefix. Use current mode prefix is reasonable.
    const prefix = MODE_PREFIXES[activeMode] || '';
    streamReply(prefix ? (prefix + text) : text, { regenerateOf: true, displayText: text });
}

/* Slash menu */
function slashItems() { return Array.from(slashMenu ? slashMenu.querySelectorAll('.slash-item') : []); }
function activeSlashItems() { const q = (inputEl.value || '').trim().toLowerCase(); return slashItems().filter((btn) => { const cmd = (btn.dataset.slash || '').toLowerCase(); const show = !q || q === '/' || cmd.indexOf(q) === 0; btn.style.display = show ? '' : 'none'; return show; }); }
function openSlashMenu() { if (!slashMenu) return; const items = activeSlashItems(); if (!items.length) { closeSlashMenu(); return; } slashMenu.classList.add('open'); slashMenu.setAttribute('aria-hidden', 'false'); setSlashIndex(0); }
function closeSlashMenu() { if (!slashMenu) return; slashMenu.classList.remove('open'); slashMenu.setAttribute('aria-hidden', 'true'); slashItems().forEach((b) => b.classList.remove('active')); }
function setSlashIndex(i) { const items = activeSlashItems(); if (!items.length) return; slashIndex = Math.max(0, Math.min(i, items.length - 1)); items.forEach((b, idx) => b.classList.toggle('active', idx === slashIndex)); }
function applySlash(btn) { if (!btn) return; const prompt = btn.dataset.prompt || ''; inputEl.value = prompt; autoGrow(); updateInputStats(); closeSlashMenu(); inputEl.focus(); inputEl.setSelectionRange(inputEl.value.length, inputEl.value.length); }
function maybeOpenSlash() { const v = inputEl.value || ''; if (/^\/[a-zA-Z-]*$/.test(v)) openSlashMenu(); else closeSlashMenu(); }
if (slashMenu) {
    slashMenu.addEventListener('mousedown', (e) => {
        const item = e.target.closest('.slash-item');
        if (item) { e.preventDefault(); applySlash(item); }
    });
}

/* Command palette */
function openShortcuts() { if (!shortcutsModal) return; shortcutsModal.classList.add('open'); shortcutsModal.setAttribute('aria-hidden', 'false'); }
function closeShortcuts() { if (!shortcutsModal) return; shortcutsModal.classList.remove('open'); shortcutsModal.setAttribute('aria-hidden', 'true'); }
function isShortcutsOpen() { return !!(shortcutsModal && shortcutsModal.classList.contains('open')); }

function paletteActions() {
    return [
        { group: 'Actions', title: 'New thread', sub: 'Start a fresh workspace thread', meta: 'Ctrl N', run: () => newChat() },
        { group: 'Actions', title: 'Toggle sidebar', sub: 'Show or hide the thread list', meta: 'Ctrl B', run: () => toggleSidebar() },
        { group: 'Actions', title: 'Toggle Artifact Studio', sub: 'Open/close the code & preview panel', meta: '', run: () => toggleStudio() },
        { group: 'Actions', title: 'Switch model…', sub: 'Auto or a Workspace API profile', meta: '', run: () => openModelPopover() },
        { group: 'Actions', title: 'Export thread as Markdown', sub: 'Download the current conversation', meta: '', run: () => exportMarkdown() },
        { group: 'Actions', title: 'Open Control Panel', sub: 'Jump to the Mothership dashboard', meta: '', run: () => fleet('open_control_panel') },
        { group: 'Actions', title: 'Show keyboard shortcuts', sub: 'Quick reference for workspace keys', meta: 'Ctrl /', run: () => openShortcuts() },
        { group: 'Actions', title: 'Focus thread filter', sub: 'Jump to the sidebar search box', meta: '', run: () => { if (searchEl) { searchEl.focus(); searchEl.select(); } } }
    ];
}
function paletteModes() {
    return [
        { group: 'Modes', title: 'Mode: Standard', sub: 'No prefix, default assistant behavior', meta: activeMode === 'standard' ? 'active' : '', run: () => setMode('standard') },
        { group: 'Modes', title: 'Mode: Architect', sub: 'Structure, trade-offs, module boundaries', meta: activeMode === 'architect' ? 'active' : '', run: () => setMode('architect') },
        { group: 'Modes', title: 'Mode: Code', sub: 'Production-ready code with usage notes', meta: activeMode === 'code' ? 'active' : '', run: () => setMode('code') },
        { group: 'Modes', title: 'Mode: Debug', sub: 'Root-cause analysis and concrete fix', meta: activeMode === 'debug' ? 'active' : '', run: () => setMode('debug') },
        { group: 'Modes', title: 'Mode: Concise', sub: 'High signal, minimal fluff', meta: activeMode === 'concise' ? 'active' : '', run: () => setMode('concise') }
    ];
}
function paletteThreads() {
    return SESSIONS.slice(0, 12).map((s) => ({ group: 'Threads', title: s.title || 'New Thread', sub: fmtTime(s.updated_at) || 'Open thread', meta: s.id === ACTIVE ? 'current' : '', run: () => openSession(s.id) }));
}
function fuzzyMatch(q, text) {
    q = (q || '').toLowerCase().trim();
    if (!q) return true;
    const t = (text || '').toLowerCase();
    if (t.indexOf(q) !== -1) return true;
    // simple subsequence
    let j = 0;
    for (let i = 0; i < t.length && j < q.length; i++) { if (t[i] === q[j]) j++; }
    return j === q.length;
}
function buildPaletteItems(query) {
    const modelEntries = [{ id: 'auto', title: 'Auto (Priority Rotation)', provider: null }]
        .concat(modelProfiles.map((p) => ({ id: p.id, title: p.label || p.model || p.id, provider: p.provider })));
    const modelItems = modelEntries.map((m) => ({
        group: 'Models',
        title: 'Model: ' + m.title,
        sub: m.id === 'auto' ? 'Use the Workspace stack priority order' : (PROVIDER_LABELS[m.provider] || m.provider || ''),
        meta: modelSelection === m.id ? 'active' : '',
        run: () => applyModelSelection(m.id)
    }));
    const all = paletteActions().concat(modelItems).concat(paletteModes()).concat(paletteThreads());
    const q = (query || '').trim();
    return all.filter((it) => fuzzyMatch(q, it.title + ' ' + it.sub + ' ' + it.group));
}
function renderPalette() {
    if (!cmdkResults) return;
    const q = cmdkInput ? cmdkInput.value : '';
    cmdkItems = buildPaletteItems(q);
    cmdkResults.innerHTML = '';
    if (!cmdkItems.length) {
        const empty = document.createElement('div'); empty.className = 'cmdk-empty'; empty.textContent = 'No matches.'; cmdkResults.appendChild(empty); return;
    }
    let lastGroup = '';
    cmdkItems.forEach((item, idx) => {
        if (item.group !== lastGroup) {
            lastGroup = item.group;
            const g = document.createElement('div'); g.className = 'cmdk-group'; g.textContent = item.group; cmdkResults.appendChild(g);
        }
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'cmdk-item' + (idx === cmdkIndex ? ' active' : '');
        btn.dataset.index = String(idx);
        btn.innerHTML = '<span class="cmdk-item-left"><span class="cmdk-item-title">' + escapeHtml(item.title) + '</span><span class="cmdk-item-sub">' + escapeHtml(item.sub || '') + '</span></span>' +
            (item.meta ? '<span class="cmdk-item-meta">' + escapeHtml(item.meta) + '</span>' : '<span></span>');
        btn.addEventListener('mouseenter', () => { cmdkIndex = idx; updatePaletteActive(); });
        btn.addEventListener('click', () => runPaletteIndex(idx));
        cmdkResults.appendChild(btn);
    });
}
function updatePaletteActive() {
    if (!cmdkResults) return;
    Array.from(cmdkResults.querySelectorAll('.cmdk-item')).forEach((el) => {
        el.classList.toggle('active', Number(el.dataset.index) === cmdkIndex);
    });
    const active = cmdkResults.querySelector('.cmdk-item.active');
    if (active) active.scrollIntoView({ block: 'nearest' });
}
function openPalette() {
    if (!cmdkModal) return;
    closeShortcuts();
    closeSlashMenu();
    cmdkModal.classList.add('open');
    cmdkModal.setAttribute('aria-hidden', 'false');
    if (cmdkInput) { cmdkInput.value = ''; cmdkInput.focus(); }
    cmdkIndex = 0;
    renderPalette();
}
function closePalette() {
    if (!cmdkModal) return;
    cmdkModal.classList.remove('open');
    cmdkModal.setAttribute('aria-hidden', 'true');
}
function isPaletteOpen() { return !!(cmdkModal && cmdkModal.classList.contains('open')); }
function runPaletteIndex(idx) {
    const item = cmdkItems[idx];
    if (!item) return;
    closePalette();
    try { item.run(); } catch (e) { console.error(e); }
}

if (cmdkInput) {
    cmdkInput.addEventListener('input', () => { cmdkIndex = 0; renderPalette(); });
    cmdkInput.addEventListener('keydown', (e) => {
        if (e.key === 'ArrowDown') { e.preventDefault(); cmdkIndex = Math.min(cmdkIndex + 1, Math.max(0, cmdkItems.length - 1)); updatePaletteActive(); }
        else if (e.key === 'ArrowUp') { e.preventDefault(); cmdkIndex = Math.max(cmdkIndex - 1, 0); updatePaletteActive(); }
        else if (e.key === 'Enter') { e.preventDefault(); runPaletteIndex(cmdkIndex); }
        else if (e.key === 'Escape') { e.preventDefault(); closePalette(); inputEl.focus(); }
    });
}
if (cmdkModal) {
    cmdkModal.addEventListener('click', (e) => { if (e.target === cmdkModal) closePalette(); });
}

/* Mode chips */
function setMode(mode) {
    activeMode = MODE_PREFIXES.hasOwnProperty(mode) ? mode : 'standard';
    Array.from(document.querySelectorAll('.mode-chip')).forEach((btn) => {
        const on = btn.dataset.mode === activeMode;
        btn.classList.toggle('active', on);
        btn.setAttribute('aria-checked', on ? 'true' : 'false');
    });
    const label = document.querySelector('.mode-pill .mode-label');
    if (label) label.textContent = MODE_LABELS[activeMode] || 'Standard';
}
function isModeMenuOpen() { return !!(modeMenu && modeMenu.classList.contains('open')); }
function openModeMenu() {
    if (!modeMenu) return;
    closeModelPopover();
    modeMenu.classList.add('open');
    modeMenu.setAttribute('aria-hidden', 'false');
    if (modePillBtn) modePillBtn.setAttribute('aria-expanded', 'true');
}
function closeModeMenu() {
    if (!modeMenu) return;
    modeMenu.classList.remove('open');
    modeMenu.setAttribute('aria-hidden', 'true');
    if (modePillBtn) modePillBtn.setAttribute('aria-expanded', 'false');
}
function toggleModeMenu() { if (isModeMenuOpen()) closeModeMenu(); else openModeMenu(); }
function wireModeChips() {
    Array.from(document.querySelectorAll('.mode-chip')).forEach((btn) => {
        btn.addEventListener('click', () => { setMode(btn.dataset.mode || 'standard'); closeModeMenu(); inputEl.focus(); });
    });
    if (modePillBtn) {
        modePillBtn.addEventListener('click', (e) => { e.stopPropagation(); toggleModeMenu(); });
    }
    document.addEventListener('click', (e) => {
        if (isModeMenuOpen() && modeMenu && !modeMenu.contains(e.target) && !(modePillBtn && modePillBtn.contains(e.target))) {
            closeModeMenu();
        }
    });
}

/* Sidebar / export / misc */
function toggleSidebar() {
    document.body.classList.toggle('sidebar-collapsed');
    const btn = $('sidebar-toggle');
    if (btn) btn.setAttribute('aria-expanded', document.body.classList.contains('sidebar-collapsed') ? 'false' : 'true');
}
function exportMarkdown() {
    const msgs = Array.from(messagesEl.querySelectorAll('.msg'));
    if (!msgs.length) return;
    const title = activeTitle() || 'thread';
    const lines = ['# ' + title, '', '_Exported from L.E.O. Workspace_', ''];
    msgs.forEach((msg) => {
        if (msg.classList.contains('user')) {
            const bubble = msg.querySelector('.bubble');
            lines.push('## You', '', (bubble ? bubble.textContent : '').trim(), '');
        } else {
            const raw = typeof msg._raw === 'string' ? msg._raw : (msg.querySelector('.md') ? msg.querySelector('.md').innerText : '');
            lines.push('## L.E.O.', '', String(raw || '').trim(), '');
        }
    });
    const blob = new Blob([lines.join('\n')], { type: 'text/markdown;charset=utf-8' });
    const a = document.createElement('a');
    const safe = title.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 48) || 'thread';
    a.href = URL.createObjectURL(blob);
    a.download = safe + '.md';
    document.body.appendChild(a); a.click(); document.body.removeChild(a);
    setTimeout(() => URL.revokeObjectURL(a.href), 0);
}

/* PTT */
async function pttStart(e) {
    if (e) e.preventDefault();
    if (pttActive || isStreaming) return;
    pttActive = true;
    micBtn.classList.add('active');
    micBtn.setAttribute('aria-pressed', 'true');
    setAppState('listening');
    try { await postJson('/ptt_start', {}); } catch (err) { /* keep UI state; stop will reconcile */ }
}
async function pttStop(e) {
    if (e) e.preventDefault();
    if (!pttActive) return;
    pttActive = false;
    micBtn.classList.remove('active');
    micBtn.setAttribute('aria-pressed', 'false');
    if (!isStreaming) setAppState('idle');
    try {
        const data = await postJson('/ptt_stop', {});
        const text = (data && data.text ? String(data.text) : '').trim();
        if (text) {
            inputEl.value = text;
            autoGrow();
            updateInputStats();
            sendCurrent();
        } else {
            inputEl.focus();
        }
    } catch (err) {
        inputEl.focus();
    }
}
function wirePTT() {
    if (!micBtn) return;
    micBtn.addEventListener('mousedown', pttStart);
    micBtn.addEventListener('mouseup', pttStop);
    micBtn.addEventListener('mouseleave', (e) => { if (pttActive) pttStop(e); });
    micBtn.addEventListener('touchstart', pttStart, { passive: false });
    micBtn.addEventListener('touchend', pttStop, { passive: false });
    micBtn.addEventListener('touchcancel', pttStop, { passive: false });
    window.addEventListener('blur', () => { if (pttActive) pttStop(); });
}

/* Studio wiring */
function wireStudio() {
    const btn = $('btn-studio');
    if (btn) btn.addEventListener('click', toggleStudio);
    const close = $('studio-close');
    if (close) close.addEventListener('click', closeStudio);
    if (studioTabCode) studioTabCode.addEventListener('click', () => setStudioTab('code'));
    if (studioTabPreview) studioTabPreview.addEventListener('click', () => { if (!studioTabPreview.disabled) setStudioTab('preview'); });
    if (studioSelect) studioSelect.addEventListener('change', () => { selectedArtifactId = studioSelect.value; renderStudio(); });
    const wrap = $('studio-wrap');
    if (wrap) wrap.addEventListener('click', () => {
        if (!studioPre) return;
        const wrapped = studioPre.classList.toggle('wrap');
        wrap.textContent = wrapped ? 'Scroll' : 'Wrap';
        wrap.classList.toggle('active', wrapped);
    });
    const copy = $('studio-copy');
    if (copy) copy.addEventListener('click', () => {
        const art = studioArtifacts.find(a => a.id === selectedArtifactId);
        if (art) copyWithFeedback(art.code, copy);
    });
    const dl = $('studio-download');
    if (dl) dl.addEventListener('click', studioDownloadCurrent);
}

/* HUD events sync */
function connectEvents() {
    try {
        const es = new EventSource('/hud_events');
        es.addEventListener('message', (e) => {
            let payload = null;
            try { payload = JSON.parse(e.data); } catch (err) { return; }
            if (!payload) return;
            if (payload.type === 'workspace_thread' || payload.type === 'thread_update') {
                if (!isStreaming) { loadChats().then(() => { if (ACTIVE) openSession(ACTIVE); }).catch(() => {}); }
                else { loadChats().catch(() => {}); }
            }
            if (payload.type === 'workspace_new_chat') {
                if (!isStreaming) newChat().catch(() => {});
            }
            if (payload.type === 'workspace_title' && payload.session_id && payload.title) {
                const s = SESSIONS.find(x => x.id === payload.session_id);
                if (s) { s.title = payload.title; renderThreads(); }
                else { loadChats().catch(() => {}); }
            }
            if (payload.type === 'settings_updated' && Array.isArray(payload.applied)) {
                // Control Panel stack edits: refresh the model selector live.
                if (payload.applied.some((a) => String(a).indexOf('api_profiles:') === 0)) refreshModelProfiles();
            }
        });
        es.onerror = () => { /* browser will retry; no-op */ };
    } catch (e) {
        // EventSource unsupported/unavailable; ignore
    }
}

/* Keyboard / wiring */
function isEditableTarget(target) {
    if (!target) return false;
    const tag = (target.tagName || '').toLowerCase();
    if (tag === 'input' || tag === 'textarea' || tag === 'select') return true;
    if (target.isContentEditable) return true;
    return false;
}

function wireKeyboard() {
    document.addEventListener('keydown', (e) => {
        const key = (e.key || '').toLowerCase();
        const mod = e.ctrlKey || e.metaKey;

        // Slash menu navigation when open
        if (slashMenu && slashMenu.classList.contains('open')) {
            if (key === 'arrowdown') { e.preventDefault(); setSlashIndex(slashIndex + 1); return; }
            if (key === 'arrowup') { e.preventDefault(); setSlashIndex(slashIndex - 1); return; }
            if (key === 'enter' || key === 'tab') {
                const items = activeSlashItems();
                if (items[slashIndex]) { e.preventDefault(); applySlash(items[slashIndex]); return; }
            }
            if (key === 'escape') { e.preventDefault(); closeSlashMenu(); return; }
        }

        if (key === 'escape') {
            if (isModeMenuOpen()) { e.preventDefault(); closeModeMenu(); return; }
            if (isPaletteOpen()) { e.preventDefault(); closePalette(); inputEl.focus(); return; }
            if (isShortcutsOpen()) { e.preventDefault(); closeShortcuts(); inputEl.focus(); return; }
            if (isStreaming && abortCtl) { e.preventDefault(); abortCtl.abort(); return; }
            closeSlashMenu();
            return;
        }

        if (mod && key === 'k') { e.preventDefault(); if (isPaletteOpen()) closePalette(); else openPalette(); return; }
        if (mod && key === 'n') { e.preventDefault(); if (!isStreaming) newChat(); return; }
        if (mod && key === 'b') { e.preventDefault(); toggleSidebar(); return; }
        if (mod && (key === '/' || e.code === 'Slash')) { e.preventDefault(); if (isShortcutsOpen()) closeShortcuts(); else openShortcuts(); return; }

        // Focus palette input if open (let it handle typing)
        if (isPaletteOpen()) return;

        // Enter to send (textarea)
        if (key === 'enter' && !e.shiftKey && document.activeElement === inputEl) {
            e.preventDefault();
            sendCurrent();
        }
    });
}

function wireComposer() {
    inputEl.addEventListener('input', () => { autoGrow(); updateInputStats(); maybeOpenSlash(); });
    inputEl.addEventListener('keydown', (e) => {
        // handled in global keydown for slash/enter, but keep safe
    });
    sendBtn.addEventListener('click', sendCurrent);

    const readToggle = $('read-aloud');
    if (readToggle) {
        const readLabel = readToggle.closest('.read-toggle');
        readToggle.addEventListener('change', () => {
            readAloud = !!readToggle.checked;
            if (readLabel) readLabel.classList.toggle('active', readAloud);
        });
    }
}

function wireTopbar() {
    const sb = $('sidebar-toggle'); if (sb) sb.addEventListener('click', toggleSidebar);
    const ne = $('btn-new'); if (ne) ne.addEventListener('click', () => { if (!isStreaming) newChat(); });
    const ex = $('btn-export'); if (ex) ex.addEventListener('click', exportMarkdown);
    const cp = $('btn-control'); if (cp) cp.addEventListener('click', () => fleet('open_control_panel'));
    const min = $('win-min'); if (min) min.addEventListener('click', () => fleet('workspace_minimize'));
    const max = $('win-max'); if (max) max.addEventListener('click', () => fleet('workspace_toggle_maximize'));
    const close = $('win-close'); if (close) close.addEventListener('click', () => fleet('workspace_close'));

    if (searchEl) searchEl.addEventListener('input', () => renderThreads());
    if (shortcutsClose) shortcutsClose.addEventListener('click', closeShortcuts);
    if (shortcutsModal) shortcutsModal.addEventListener('click', (e) => { if (e.target === shortcutsModal) closeShortcuts(); });
}

async function boot() {
    wireTopbar();
    wireComposer();
    wireModelSelector();
    wireModeChips();
    wirePTT();
    wireStudio();
    wireKeyboard();
    updateInputStats();
    setAppState('idle');
    autoGrow();
    await refreshModelProfiles();
    try {
        await loadChats();
        if (ACTIVE) await openSession(ACTIVE);
        else renderMessages([]);
    } catch (e) {
        console.error('Workspace boot failed', e);
        renderMessages([]);
    }
    connectEvents();
}

boot();
