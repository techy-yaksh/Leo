/* ==========================================================================
   L.E.O. WORKSPACE — Obsidian Studio client
   Vanilla JS, no dependencies. Offline-safe Markdown renderer (no CDN).
   ========================================================================== */

const $ = (id) => document.getElementById(id);

const messagesEl = $('messages');
const threadsEl = $('threads');
const inputEl = $('input');
const sendBtn = $('btn-send');
const micBtn = $('btn-mic');
const threadTitleEl = $('thread-title');
const msgCountEl = $('msg-count');
const searchEl = $('chat-search');

const BRAND_SVG =
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true">' +
    '<circle cx="12" cy="12" r="9" stroke-dasharray="41 15.7" stroke-linecap="round"/>' +
    '<circle cx="12" cy="12" r="3" fill="currentColor" stroke="none"/></svg>';

const STARTERS = [
    {
        title: 'System Architecture & Code',
        desc: 'Design modules, APIs and clean implementations.',
        prompt: 'Design a clean architecture for a desktop AI assistant: modules, data flow and key trade-offs.',
        icon: '<rect x="3.5" y="4.5" width="17" height="15" rx="2.5"/><path d="M3.5 8.5h17"/><path d="M7 12.5h6M7 15.5h9"/>'
    },
    {
        title: 'Deep Concept Breakdown',
        desc: 'Explain a hard topic from first principles.',
        prompt: 'Explain how streaming LLM responses work end to end, from tokens to rendered UI, in plain language.',
        icon: '<path d="M12 3.5a8.5 8.5 0 1 0 8.5 8.5"/><path d="M12 7v5l3.5 2"/>'
    },
    {
        title: 'Debug & Refactor',
        desc: 'Find the fault and tighten the code.',
        prompt: 'Here is a buggy Python function I want to refactor. Ask me for the code, then walk through the fix step by step.',
        icon: '<path d="m9 9-4 4 4 4"/><path d="m15 9 4 4-4 4"/>'
    },
    {
        title: 'Structured Comparison',
        desc: 'Compare options in a crisp table.',
        prompt: 'Compare SQLite, PostgreSQL and DuckDB for a local desktop app in a table: strengths, limits and best fit.',
        icon: '<path d="M4 6h16M4 12h16M4 18h16"/><path d="M9 6v12M15 6v12"/>'
    }
];

let SESSIONS = [];
let ACTIVE = null;
let isStreaming = false;
let abortCtl = null;
let readAloud = false;

/* ==========================================================================
   MARKDOWN RENDERER (offline-safe)
   ========================================================================== */

function escapeHtml(s) {
    return String(s)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;');
}

function inlineMd(s) {
    var codes = [];
    s = s.replace(/`([^`\n]+)`/g, function (_, c) {
        codes.push('<code class="inline-code">' + c + '</code>');
        return '\u0000' + (codes.length - 1) + '\u0000';
    });
    s = s.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
    s = s.replace(/(^|[^*])\*([^*\n]+)\*/g, '$1<em>$2</em>');
    s = s.replace(/\u0000(\d+)\u0000/g, function (_, i) { return codes[+i]; });
    return s;
}

function codeCard(lang, code) {
    var label = (lang || 'code').toUpperCase();
    var lineCount = code ? code.split('\n').length : 0;
    var lines = lineCount + (lineCount === 1 ? ' line' : ' lines');
    return '<div class="code-card">' +
        '<div class="code-head"><span class="code-lang">' + escapeHtml(label) + '</span>' +
        '<span class="code-meta">' + lines + '</span>' +
        '<button class="code-copy" type="button">Copy</button></div>' +
        '<pre class="code-pre"><code>' + escapeHtml(code) + '</code></pre></div>';
}

function renderTable(rows) {
    function cells(line) {
        return line.replace(/^\s*\|/, '').replace(/\|\s*$/, '')
            .split('|').map(function (c) { return c.trim(); });
    }
    var head = cells(rows[0]);
    var html = '<div class="md-table-wrap"><table class="md-table"><thead><tr>' +
        head.map(function (c) { return '<th>' + inlineMd(escapeHtml(c)) + '</th>'; }).join('') +
        '</tr></thead><tbody>';
    rows.slice(1).forEach(function (r) {
        html += '<tr>' + cells(r).map(function (c) {
            return '<td>' + inlineMd(escapeHtml(c)) + '</td>';
        }).join('') + '</tr>';
    });
    return html + '</tbody></table></div>';
}

function renderMarkdown(raw) {
    var lines = String(raw || '').replace(/\r\n/g, '\n').split('\n');
    var html = [];
    var para = [];
    var i = 0;

    function flushPara() {
        if (para.length) {
            html.push('<p>' + inlineMd(escapeHtml(para.join(' '))) + '</p>');
            para = [];
        }
    }

    while (i < lines.length) {
        var line = lines[i];

        var fence = line.match(/^\s*```\s*([A-Za-z0-9_+#.\-]*)\s*$/);
        if (fence) {
            flushPara();
            var lang = fence[1] || '';
            var codeLines = [];
            i++;
            while (i < lines.length && !/^\s*```\s*$/.test(lines[i])) {
                codeLines.push(lines[i]);
                i++;
            }
            if (i < lines.length) i++;
            html.push(codeCard(lang, codeLines.join('\n')));
            continue;
        }

        var h = line.match(/^(#{1,6})\s+(.*)$/);
        if (h) {
            flushPara();
            var lvl = Math.min(h[1].length + 1, 6);
            html.push('<h' + lvl + '>' + inlineMd(escapeHtml(h[2])) + '</h' + lvl + '>');
            i++;
            continue;
        }

        if (/\|/.test(line) && i + 1 < lines.length &&
            /^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)+\|?\s*$/.test(lines[i + 1])) {
            flushPara();
            var rows = [line];
            i += 2;
            while (i < lines.length && /\|/.test(lines[i]) && lines[i].trim()) {
                rows.push(lines[i]);
                i++;
            }
            html.push(renderTable(rows));
            continue;
        }

        if (/^\s*>\s?/.test(line)) {
            flushPara();
            var quote = [];
            while (i < lines.length && /^\s*>\s?/.test(lines[i])) {
                quote.push(lines[i].replace(/^\s*>\s?/, ''));
                i++;
            }
            html.push('<blockquote>' + inlineMd(escapeHtml(quote.join(' '))) + '</blockquote>');
            continue;
        }

        var item = line.match(/^\s*([-*]|\d+\.)\s+(.*)$/);
        if (item) {
            flushPara();
            var ordered = /^\d+\./.test(item[1]);
            var items = [];
            while (i < lines.length) {
                var m = lines[i].match(/^\s*([-*]|\d+\.)\s+(.*)$/);
                if (!m) break;
                items.push('<li>' + inlineMd(escapeHtml(m[2])) + '</li>');
                i++;
            }
            var tag = ordered ? 'ol' : 'ul';
            html.push('<' + tag + ' class="md-list">' + items.join('') + '</' + tag + '>');
            continue;
        }

        if (!line.trim()) {
            flushPara();
            i++;
            continue;
        }
        para.push(line.trim());
        i++;
    }
    flushPara();
    return html.join('');
}

/* ==========================================================================
   CLIPBOARD
   ========================================================================== */

function copyWithFeedback(text, btn) {
    function done() {
        var original = btn.dataset.label || btn.textContent;
        btn.dataset.label = original;
        btn.textContent = 'Copied ✓';
        setTimeout(function () { btn.textContent = original; }, 1500);
    }
    function fallbackCopy() {
        var ta = document.createElement('textarea');
        ta.value = text;
        ta.style.position = 'fixed';
        ta.style.opacity = '0';
        document.body.appendChild(ta);
        ta.select();
        try { document.execCommand('copy'); done(); } catch (err) {}
        document.body.removeChild(ta);
    }
    if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(done).catch(fallbackCopy);
    } else {
        fallbackCopy();
    }
}

document.addEventListener('click', function (e) {
    var target = e.target;
    if (!target || !target.closest) return;

    var codeBtn = target.closest('.code-copy');
    if (codeBtn) {
        var card = codeBtn.closest('.code-card');
        var codeEl = card ? card.querySelector('code') : null;
        if (codeEl) copyWithFeedback(codeEl.textContent, codeBtn);
        return;
    }

    var replyBtn = target.closest('.reply-copy');
    if (replyBtn) {
        var msg = replyBtn.closest('.msg');
        var md = msg ? msg.querySelector('.md') : null;
        var raw = (msg && typeof msg._raw === 'string') ? msg._raw : (md ? md.innerText : '');
        if (raw) copyWithFeedback(raw, replyBtn);
        return;
    }

    var regenBtn = target.closest('.reply-regen');
    if (regenBtn) {
        var targetMsg = regenBtn.closest('.msg');
        if (targetMsg) regenerate(targetMsg);
    }
});

/* ==========================================================================
   API HELPERS
   ========================================================================== */

async function api(path, opts) {
    const res = await fetch(path, opts);
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
    return data;
}

function postJson(path, body) {
    return api(path, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body || {})
    });
}

function fleet(action) {
    return postJson('/api/control/fleet', { action }).catch(() => {});
}

function fmtTime(ts) {
    if (!ts) return '';
    const d = new Date(ts * 1000);
    const now = new Date();
    const sameDay = d.toDateString() === now.toDateString();
    return sameDay
        ? d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
        : d.toLocaleDateString([], { month: 'short', day: 'numeric' });
}

/* ==========================================================================
   THREADS SIDEBAR (grouped by date)
   ========================================================================== */

const GROUP_ORDER = ['Today', 'Yesterday', 'Previous 7 Days', 'Older'];

function groupFor(ts) {
    const d = new Date(ts * 1000);
    const now = new Date();
    const startToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
    const t = d.getTime();
    if (t >= startToday) return 'Today';
    if (t >= startToday - 86400000) return 'Yesterday';
    if (t >= startToday - 7 * 86400000) return 'Previous 7 Days';
    return 'Older';
}

function activeTitle() {
    const s = SESSIONS.find((x) => x.id === ACTIVE);
    return (s && s.title) || 'New Thread';
}

function updateTitle() {
    if (threadTitleEl) threadTitleEl.textContent = activeTitle();
}

function updateCount() {
    if (!msgCountEl) return;
    const n = messagesEl.querySelectorAll('.msg').length;
    msgCountEl.textContent = String(n);
}

function makeThreadRow(s) {
    const row = document.createElement('div');
    row.className = 'thread' + (s.id === ACTIVE ? ' active' : '');
    row.dataset.id = s.id;

    const main = document.createElement('button');
    main.className = 'thread-main';
    const title = document.createElement('span');
    title.className = 't-title';
    title.textContent = s.title || 'New Thread';
    const time = document.createElement('span');
    time.className = 't-time';
    time.textContent = fmtTime(s.updated_at);
    main.appendChild(title);
    main.appendChild(time);
    main.addEventListener('click', () => openSession(s.id));

    const actions = document.createElement('div');
    actions.className = 'thread-actions';
    const ren = document.createElement('button');
    ren.className = 't-rename';
    ren.textContent = '✎';
    ren.title = 'Rename';
    ren.addEventListener('click', (e) => { e.stopPropagation(); startRename(row, s); });
    const del = document.createElement('button');
    del.className = 't-del';
    del.textContent = '×';
    del.title = 'Delete';
    del.addEventListener('click', (e) => { e.stopPropagation(); deleteSession(s.id); });
    actions.appendChild(ren);
    actions.appendChild(del);

    row.appendChild(main);
    row.appendChild(actions);
    return row;
}

function renderThreads() {
    const q = (searchEl.value || '').toLowerCase().trim();
    threadsEl.innerHTML = '';

    const visible = SESSIONS.filter((s) => !q || (s.title || '').toLowerCase().includes(q));
    const buckets = {};
    visible.forEach((s) => {
        const g = groupFor(s.updated_at || s.created_at || 0);
        (buckets[g] = buckets[g] || []).push(s);
    });

    GROUP_ORDER.forEach((group) => {
        const items = buckets[group];
        if (!items || !items.length) return;
        const label = document.createElement('div');
        label.className = 'group-label';
        label.textContent = group;
        threadsEl.appendChild(label);
        items.forEach((s) => threadsEl.appendChild(makeThreadRow(s)));
    });

    updateTitle();
}

function startRename(row, session) {
    const main = row.querySelector('.thread-main');
    const titleEl = main.querySelector('.t-title');
    const inp = document.createElement('input');
    inp.className = 't-rename-input';
    inp.value = session.title || '';
    main.replaceChild(inp, titleEl);
    inp.focus();
    inp.select();
    let done = false;
    const commit = async (save) => {
        if (done) return;
        done = true;
        if (save && inp.value.trim() && inp.value.trim() !== session.title) {
            try {
                await api('/api/chats/' + session.id, {
                    method: 'PATCH',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ title: inp.value.trim() })
                });
            } catch (e) { /* ignore */ }
        }
        await loadChats();
    };
    inp.addEventListener('keydown', (e) => {
        if (e.key === 'Enter') { e.preventDefault(); commit(true); }
        else if (e.key === 'Escape') { e.preventDefault(); commit(false); }
    });
    inp.addEventListener('blur', () => commit(true));
}

async function loadChats() {
    const d = await api('/api/chats');
    SESSIONS = d.sessions || [];
    ACTIVE = d.active_session_id;
    renderThreads();
}

async function openSession(id) {
    const d = await api('/api/chats/' + id);
    ACTIVE = d.active_session_id || id;
    renderThreads();
    renderMessages(d.messages || []);
    inputEl.focus();
}

async function newChat() {
    const d = await postJson('/api/chats', {});
    SESSIONS = d.sessions || [];
    ACTIVE = d.active_session_id;
    renderThreads();
    renderMessages([]);
    inputEl.focus();
}

async function deleteSession(id) {
    if (!window.confirm('Delete this chat thread? This cannot be undone.')) return;
    try {
        const d = await api('/api/chats/' + id, { method: 'DELETE' });
        SESSIONS = d.sessions || [];
        ACTIVE = d.active_session_id;
        renderThreads();
        await openSession(ACTIVE);
    } catch (e) { /* ignore */ }
}

/* ==========================================================================
   MESSAGES
   ========================================================================== */

function clearWelcome() {
    const w = messagesEl.querySelector('.welcome');
    if (w) w.remove();
}

function renderWelcome() {
    messagesEl.innerHTML = '';
    const w = document.createElement('div');
    w.className = 'welcome';

    const hero = document.createElement('div');
    hero.className = 'hero-emblem';
    hero.innerHTML = BRAND_SVG;
    w.appendChild(hero);

    const h1 = document.createElement('h1');
    h1.textContent = 'L.E.O. Workspace';
    w.appendChild(h1);

    const p = document.createElement('p');
    p.textContent = 'Your independent thinking space. Structured answers, code cards and clean exports — voice chatter from the Island Pill stays on the Pill.';
    w.appendChild(p);

    const grid = document.createElement('div');
    grid.className = 'starter-grid';
    STARTERS.forEach((item) => {
        const b = document.createElement('button');
        b.className = 'starter-card';
        b.innerHTML = '<span class="sc-icon"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" ' +
            'stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
            item.icon + '</svg></span>' +
            '<span class="sc-title">' + escapeHtml(item.title) + '</span>' +
            '<span class="sc-desc">' + escapeHtml(item.desc) + '</span>';
        b.addEventListener('click', () => send(item.prompt));
        grid.appendChild(b);
    });
    w.appendChild(grid);
    messagesEl.appendChild(w);
    updateCount();
}

function scrollToBottom(force) {
    const nearBottom = messagesEl.scrollHeight - messagesEl.scrollTop - messagesEl.clientHeight < 160;
    if (force || nearBottom) messagesEl.scrollTop = messagesEl.scrollHeight;
}

function addMessage(role, content) {
    clearWelcome();
    const wrap = document.createElement('div');
    wrap.className = 'msg ' + role;
    if (role === 'assistant') {
        wrap._raw = content || '';
        const head = document.createElement('div');
        head.className = 'assistant-head';
        head.innerHTML = '<span class="emblem" aria-hidden="true">' + BRAND_SVG + '</span>' +
            '<span class="who">L.E.O.</span>';
        const actions = document.createElement('div');
        actions.className = 'assistant-actions';
        const copyBtn = document.createElement('button');
        copyBtn.type = 'button';
        copyBtn.className = 'reply-copy';
        copyBtn.textContent = 'Copy';
        const regenBtn = document.createElement('button');
        regenBtn.type = 'button';
        regenBtn.className = 'reply-regen';
        regenBtn.textContent = 'Regenerate';
        actions.appendChild(copyBtn);
        actions.appendChild(regenBtn);
        head.appendChild(actions);

        const md = document.createElement('div');
        md.className = 'md';
        md.innerHTML = renderMarkdown(wrap._raw);
        wrap.appendChild(head);
        wrap.appendChild(md);
    } else {
        const bubble = document.createElement('div');
        bubble.className = 'bubble';
        bubble.textContent = content || '';
        wrap.appendChild(bubble);
    }
    messagesEl.appendChild(wrap);
    updateCount();
    scrollToBottom(true);
    return wrap;
}

function renderMessages(msgs) {
    messagesEl.innerHTML = '';
    if (!msgs || !msgs.length) {
        renderWelcome();
        return;
    }
    msgs.forEach((m) => addMessage(m.role === 'assistant' ? 'assistant' : 'user', m.content));
    scrollToBottom(true);
    updateCount();
}

function addToolChip(wrap, text) {
    const chip = document.createElement('div');
    chip.className = 'tool-chip';
    chip.textContent = text;
    wrap.appendChild(chip);
    scrollToBottom(false);
}

/* ==========================================================================
   STREAMING
   ========================================================================== */

function setStreamingUI(streaming) {
    isStreaming = streaming;
    sendBtn.textContent = streaming ? 'Stop' : 'Send';
    sendBtn.classList.toggle('is-stop', streaming);
}

async function streamReply(text) {
    const sessionId = ACTIVE;
    setStreamingUI(true);

    const wrap = addMessage('assistant', '');
    const md = wrap.querySelector('.md');
    let buf = '';
    let pending = false;
    const render = () => {
        pending = false;
        wrap._raw = buf;
        md.innerHTML = renderMarkdown(buf) + '<span class="cursor"></span>';
        scrollToBottom(false);
    };
    const schedule = () => {
        if (pending) return;
        pending = true;
        setTimeout(render, 60);
    };

    abortCtl = new AbortController();
    try {
        const res = await fetch('/stream_command', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                command: text,
                session_id: sessionId,
                source: 'workspace',
                expanded: true,
                speak: readAloud
            }),
            signal: abortCtl.signal
        });
        if (!res.ok || !res.body) throw new Error('HTTP ' + res.status);

        const reader = res.body.getReader();
        const dec = new TextDecoder('utf-8');
        let sb = '';
        while (true) {
            const { done, value } = await reader.read();
            if (done) break;
            sb += dec.decode(value, { stream: true });
            const lines = sb.split('\n');
            sb = lines.pop();
            for (const line of lines) {
                const t = line.trim();
                if (!t.startsWith('data:')) continue;
                const raw = t.slice(5).trim();
                if (!raw) continue;
                let ev;
                try { ev = JSON.parse(raw); } catch (e) { continue; }
                if (ev.type === 'token') {
                    buf += ev.data;
                    schedule();
                } else if (ev.type === 'tool_start') {
                    addToolChip(wrap, ev.data);
                } else if (ev.type === 'final') {
                    buf = ev.data || buf;
                    render();
                }
            }
        }
    } catch (err) {
        if (err && err.name === 'AbortError') {
            buf += (buf ? '\n\n' : '') + '_Stopped._';
        } else {
            buf += (buf ? '\n\n' : '') + '**Stream error:** ' + (err.message || err);
        }
    } finally {
        setStreamingUI(false);
        abortCtl = null;
        wrap._raw = buf;
        md.innerHTML = renderMarkdown(buf);
        scrollToBottom(false);
        loadChats().catch(() => {});
    }
}

async function send(text) {
    text = (text || '').trim();
    if (!text || isStreaming) return;
    addMessage('user', text);
    inputEl.value = '';
    autoGrow();
    await streamReply(text);
}

function previousUserText(msgEl) {
    let node = msgEl.previousElementSibling;
    while (node) {
        if (node.classList && node.classList.contains('msg') && node.classList.contains('user')) {
            const bubble = node.querySelector('.bubble');
            return bubble ? bubble.textContent : '';
        }
        node = node.previousElementSibling;
    }
    return '';
}

async function regenerate(msgEl) {
    if (isStreaming) return;
    const prompt = previousUserText(msgEl);
    if (!prompt) return;
    msgEl.remove();
    updateCount();
    await streamReply(prompt);
}

/* ==========================================================================
   EXPORT
   ========================================================================== */

async function exportThread() {
    if (!ACTIVE) return;
    try {
        const d = await api('/api/chats/' + ACTIVE);
        const title = (d.session && d.session.title) || 'L.E.O. Thread';
        let out = '# ' + title + '\n\n';
        (d.messages || []).forEach((m) => {
            out += (m.role === 'user' ? '## You\n\n' : '## L.E.O.\n\n') + m.content + '\n\n';
        });
        const blob = new Blob([out], { type: 'text/markdown;charset=utf-8' });
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = (title.replace(/[^\w\- ]+/g, '').trim().slice(0, 60).replace(/\s+/g, '_') || 'leo-thread') + '.md';
        document.body.appendChild(a);
        a.click();
        a.remove();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (e) { /* export is best-effort */ }
}

/* ==========================================================================
   COMPOSER + SIDEBAR + TITLEBAR
   ========================================================================== */

function autoGrow() {
    inputEl.style.height = 'auto';
    inputEl.style.height = Math.min(inputEl.scrollHeight, 220) + 'px';
}

inputEl.addEventListener('input', autoGrow);
inputEl.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !e.shiftKey) {
        e.preventDefault();
        send(inputEl.value);
    }
});
sendBtn.addEventListener('click', () => {
    if (isStreaming) {
        if (abortCtl) abortCtl.abort();
    } else {
        send(inputEl.value);
    }
});
$('btn-new').addEventListener('click', newChat);
$('btn-export').addEventListener('click', exportThread);
$('btn-control').addEventListener('click', () => fleet('open_control_panel'));
$('btn-control-top').addEventListener('click', () => fleet('open_control_panel'));
$('win-min').addEventListener('click', () => fleet('workspace_minimize'));
$('win-max').addEventListener('click', () => fleet('workspace_toggle_maximize'));
$('win-close').addEventListener('click', () => fleet('workspace_close'));
searchEl.addEventListener('input', renderThreads);
$('read-aloud').addEventListener('change', (e) => { readAloud = !!e.target.checked; });

const sidebarToggle = $('sidebar-toggle');
function applySidebarState(collapsed) {
    document.body.classList.toggle('sidebar-collapsed', collapsed);
    if (sidebarToggle) sidebarToggle.setAttribute('aria-expanded', String(!collapsed));
}
if (sidebarToggle) {
    sidebarToggle.addEventListener('click', () => {
        const collapsed = !document.body.classList.contains('sidebar-collapsed');
        applySidebarState(collapsed);
        try { localStorage.setItem('leo.workspace.sidebar', collapsed ? '0' : '1'); } catch (e) {}
    });
    try {
        if (localStorage.getItem('leo.workspace.sidebar') === '0') applySidebarState(true);
    } catch (e) {}
}

document.addEventListener('keydown', (e) => {
    const mod = e.ctrlKey || e.metaKey;
    if (!mod) return;
    const key = (e.key || '').toLowerCase();
    if (key === 'n') {
        e.preventDefault();
        newChat();
    } else if (key === 'k') {
        e.preventDefault();
        if (document.body.classList.contains('sidebar-collapsed')) applySidebarState(false);
        searchEl.focus();
        searchEl.select();
    }
});

/* Push-to-talk: hold the Mic button. The recognised turn arrives via
   /hud_events chat_message (source "pill"). */
let pttActive = false;
function pttStart() {
    if (pttActive) return;
    pttActive = true;
    micBtn.classList.add('active');
    postJson('/ptt_start', {}).catch(() => {});
}
function pttStop() {
    if (!pttActive) return;
    pttActive = false;
    micBtn.classList.remove('active');
    postJson('/ptt_stop', {}).catch(() => {});
}
micBtn.addEventListener('pointerdown', (e) => { e.preventDefault(); pttStart(); });
['pointerup', 'pointerleave', 'pointercancel'].forEach((t) => micBtn.addEventListener(t, pttStop));
window.addEventListener('blur', pttStop);

/* ==========================================================================
   LIVE SYNC VIA /hud_events
   ========================================================================== */

function connectEvents() {
    if (!window.EventSource) return;
    const es = new EventSource('/hud_events');
    es.onmessage = (ev) => {
        try {
            const e = JSON.parse(ev.data);
            if (e.type !== 'chat_message') return;
            const m = e.data || {};
            if (m.source === 'workspace') return; // already rendered locally
            if (m.session_id !== ACTIVE) { loadChats().catch(() => {}); return; }
            if (!isStreaming) {
                addMessage(m.role === 'assistant' ? 'assistant' : 'user', m.content);
            }
            loadChats().catch(() => {});
        } catch (err) { /* ignore malformed events */ }
    };
}

/* ==========================================================================
   BOOT
   ========================================================================== */

(async function boot() {
    try {
        await loadChats();
        if (ACTIVE) await openSession(ACTIVE);
        else renderWelcome();
    } catch (e) {
        renderWelcome();
    }
    connectEvents();
    autoGrow();
    inputEl.focus();
})();
