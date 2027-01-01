async function agentFetch(path, options = {}) {
  const url = new URL(path, location.href);
  if (url.origin !== location.origin || !url.pathname.startsWith("/api/")) throw Error("Invalid agent URL");
  const headers = new Headers(options.headers);
  headers.set("X-Local-Agent-Session", document.querySelector('meta[name="agent-session"]').content);
  const response = await fetch(url, {...options, headers, mode:"same-origin", redirect:"error"});
  if (response.status === 403) showToast("Agent access denied. Reload the page if the server restarted.",6000);
  return response;
}
const STUDIO_DEFAULTS = {
  defaultModel: "qwen4-35b-a3b-abliterated-gsq-rco",
  defaultThinking: "low",
  defaultTemp: 0.35,
  scratchBase: "",
  quickWorkspaces: [
    { label: "local-agent", sub: "local-agent" },
    { label: "at-home-we-hope", sub: "at-home-we-hope" },
    { label: "scratch", sub: "" },
  ],
};

const LEGACY_STORAGE_KEY = "local_agent_studio_v1";
const UI_PREF_KEY = "polystrata_studio_ui_v2";

let serverMaxCtx = 262144;
let appConfig = {};
let chatList = [];
let activeRunsMap = {};
let currentChatId = null;
let currentChat = null;
// Absolute message indexes stay stable for editing, even across page boundaries.
// The unloaded prefix is sparse and must never be serialized as model input.
let historyMessages = [];
let page = null, selecting = 0;
const transcript = document.getElementById("chat");
const jumpLatest = document.getElementById("jump-latest");
const nearBottom = () => transcript.scrollHeight - transcript.scrollTop - transcript.clientHeight < 120;
function updateJump() { jumpLatest.hidden = nearBottom(); }
jumpLatest.onclick = () => scrollBottom(true);
transcript.addEventListener("scroll", () => {
  updateJump();
  if (transcript.scrollTop < 100 && !nearBottom()) loadOlder();
}, {passive:true});
new ResizeObserver(updateJump).observe(transcript);

function installPage(chat) {
  page = chat.page || null;
  historyMessages = new Array(page?.start || 0).concat(chat.messages || []);
  currentChat = chat;
}
function historyPayload(mode) {
  if (!page) return {messages:historyMessages, ...(mode === "run" ? {llm_messages:historyMessages.map(withSuggestion)} : {})};
  return {history_ref:{id:currentChatId, rev:page.rev}, messages:historyMessages.slice(page.size)};
}
async function readHistory(cid, params = {}) {
  const res = await agentFetch("/api/chats/" + encodeURIComponent(cid) + "?" + new URLSearchParams(params));
  const result = await res.json();
  if (!res.ok) throw Error(result.error || "Cannot load conversation");
  return result;
}
function detail(at, params) {
  return readHistory(currentChatId, {at, ...params, rev:page.rev, size:page.size});
}
function olderButton() {
  transcript.querySelector(".older")?.remove();
  if (!page?.start) return;
  const btn = document.createElement("button");
  btn.className = "older";
  btn.textContent = "↑ Load earlier messages";
  btn.onclick = loadOlder;
  transcript.prepend(btn);
}
async function loadOlder() {
  const state = page;
  if (!state?.start || state.busy) return;
  state.busy = true;
  try {
    const data = await readHistory(currentChatId, {turns:20,before:state.start,rev:state.rev,size:state.size});
    if (page !== state || transcript.scrollTop > 250) return;
    const end = state.start;
    const anchor = transcript.querySelector(".older")?.nextElementSibling;
    const top = anchor?.getBoundingClientRect().top;
    state.start = data.page.start;
    data.messages.forEach((m,i) => historyMessages[state.start+i] = m);
    renderHistory(null, "prepend", state.start, end);
    if (anchor) transcript.scrollTop += anchor.getBoundingClientRect().top - top;
    updateJump();
  } catch (e) { if (state === page) showToast(e.message); }
  finally { state.busy = false; }
}
async function finishTurn(cid, boundary, count, replaced) {
  const fresh = await readHistory(cid, {turns:20, after:replaced ? 0 : count});
  if (cid !== currentChatId || !boundary.isConnected) return;
  if (replaced || !count || fresh.page.start !== count) {
    installPage(fresh);
    renderHistory();
  } else {
    const pinned = nearBottom();
    const start = page?.start || 0;
    currentChat = fresh;
    page = {...fresh.page, start};
    historyMessages.length = count;
    for (const msg of fresh.messages) historyMessages.push(msg);
    while (boundary.nextSibling) boundary.nextSibling.remove();
    boundary.remove();
    renderHistory(null, "append", count);
    if (pinned) scrollBottom(true);
  }
  document.getElementById("active-title").textContent = fresh.title || "New Chat";
}
let currentWorkspace = "";
let currentTreePath = ".";
let activeRunId = null;
let activeStreamChatId = null;
let streamAbortCtrl = null;
let slotBusy = false;
let lastExactTokens = null;
let lastTokenMethod = "";
let lastCachedTokens = null;
let tokTimer = null;
let tokReqSeq = 0;
let saveChatTimer = null;
let bgPollTimer = null;
let pendingImages = [];
let groupMode = "date";
let editingMsgIdx = -1;
let deleteTargetChat = null;

// ===================== HELPERS =====================

function esc(s) {
  return String(s || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function jsArg(s) {
  return esc(JSON.stringify(String(s || "")));
}

function fmtTokens(n) {
  if (!Number.isFinite(n) || n <= 0) return "";
  if (n >= 1000) return (n / 1000).toFixed(n >= 100000 ? 0 : 1) + "k";
  return String(n);
}

function fmtBytes(b) {
  if (!Number.isFinite(b) || b <= 0) return "";
  if (b >= 1073741824) return (b / 1073741824).toFixed(2) + " GiB";
  if (b >= 1048576) return (b / 1048576).toFixed(0) + " MiB";
  if (b >= 1024) return (b / 1024).toFixed(1) + " KiB";
  return b + " B";
}

function fmtRelTime(tsSec) {
  if (!tsSec) return "";
  const diff = Math.max(0, Date.now() / 1000 - tsSec);
  if (diff < 60) return "now";
  if (diff < 3600) return Math.floor(diff / 60) + "m";
  if (diff < 86400) return Math.floor(diff / 3600) + "h";
  if (diff < 604800) return Math.floor(diff / 86400) + "d";
  const d = new Date(tsSec * 1000);
  return d.toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

let toastTimer = null;
function showToast(msg, ms = 2800) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove("show"), ms);
}

function loadUiPrefs() {
  try { return JSON.parse(localStorage.getItem(UI_PREF_KEY) || "{}"); } catch { return {}; }
}
function saveUiPrefs(patch) {
  try {
    const cur = loadUiPrefs();
    localStorage.setItem(UI_PREF_KEY, JSON.stringify({ ...cur, ...patch }));
  } catch {}
}

// ===================== MARKDOWN RENDERER (OFFLINE, XSS-SAFE) =====================

function renderInline(raw) {
  const codeSpans = [];
  let s = String(raw || "").replace(/`([^`\n]+)`/g, (_, c) => {
    const i = codeSpans.length;
    codeSpans.push(`<code>${esc(c)}</code>`);
    return `\u0001C${i}\u0001`;
  });
  s = esc(s);
  s = s.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
  s = s.replace(/(^|[\s(])(https?:\/\/[^\s<)]+)/g, '$1<a href="$2" target="_blank" rel="noopener noreferrer">$2</a>');
  s = s.replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>");
  s = s.replace(/~~([^~\n]+)~~/g, "<del>$1</del>");
  s = s.replace(/(^|[^*])\*([^*\n]+)\*(?!\*)/g, "$1<em>$2</em>");
  codeSpans.forEach((html, i) => { s = s.replace(`\u0001C${i}\u0001`, html); });
  return s;
}

function renderMarkdown(text) {
  if (!text) return "";
  const blocks = [];
  const src = String(text).replace(/\r\n/g, "\n").replace(/```([a-zA-Z0-9_+#.-]*)\n?([\s\S]*?)```/g, (_, lang, code) => {
    const idx = blocks.length;
    const clean = code.replace(/\n$/, "");
    blocks.push(
      `<div class="code-wrap"><div class="code-head"><span>${esc(lang || "code")}</span>` +
      `<button class="xs ghost" onclick="copyCode(this)">Copy</button></div>` +
      `<pre>${esc(clean)}</pre></div>`
    );
    return `\n\u0000BLK_${idx}\u0000\n`;
  });

  const lines = src.split("\n");
  const out = [];
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];
    const trimmed = line.trim();
    if (!trimmed) { i++; continue; }

    const blkM = /^\u0000BLK_(\d+)\u0000$/.exec(trimmed);
    if (blkM) { out.push(blocks[Number(blkM[1])]); i++; continue; }

    if (/^([-*_])\1{2,}$/.test(trimmed)) { out.push("<hr>"); i++; continue; }

    const hM = /^(#{1,4})\s+(.+)$/.exec(trimmed);
    if (hM) {
      const lvl = hM[1].length;
      out.push(`<h${lvl}>${renderInline(hM[2])}</h${lvl}>`);
      i++; continue;
    }

    if (trimmed.startsWith(">")) {
      const qLines = [];
      while (i < lines.length && lines[i].trim().startsWith(">")) {
        qLines.push(lines[i].trim().replace(/^>\s?/, ""));
        i++;
      }
      out.push(`<blockquote>${qLines.map(renderInline).join("<br>")}</blockquote>`);
      continue;
    }

    // Markdown table
    if (trimmed.includes("|") && i + 1 < lines.length && /^\s*\|?[\s:-]+\|[\s|:-]*$/.test(lines[i + 1])) {
      const parseRow = r => r.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map(c => c.trim());
      const headers = parseRow(line);
      i += 2;
      const rows = [];
      while (i < lines.length && lines[i].trim() && lines[i].includes("|")) {
        rows.push(parseRow(lines[i]));
        i++;
      }
      out.push(
        `<table><thead><tr>${headers.map(h => `<th>${renderInline(h)}</th>`).join("")}</tr></thead>` +
        `<tbody>${rows.map(r => `<tr>${headers.map((_, ci) => `<td>${renderInline(r[ci] || "")}</td>`).join("")}</tr>`).join("")}</tbody></table>`
      );
      continue;
    }

    // Unordered list
    if (/^\s*[-*+]\s+/.test(line)) {
      const items = [];
      while (i < lines.length && /^\s*[-*+]\s+/.test(lines[i])) {
        items.push(`<li>${renderInline(lines[i].replace(/^\s*[-*+]\s+/, ""))}</li>`);
        i++;
      }
      out.push(`<ul>${items.join("")}</ul>`);
      continue;
    }

    // Ordered list
    if (/^\s*\d+\.\s+/.test(line)) {
      const items = [];
      while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) {
        items.push(`<li>${renderInline(lines[i].replace(/^\s*\d+\.\s+/, ""))}</li>`);
        i++;
      }
      out.push(`<ol>${items.join("")}</ol>`);
      continue;
    }

    // Paragraph
    const pLines = [];
    while (i < lines.length) {
      const ln = lines[i];
      const t = ln.trim();
      if (!t || /^\u0000BLK_\d+\u0000$/.test(t) || /^(#{1,4})\s+/.test(t) || t.startsWith(">") || /^\s*[-*+]\s+/.test(ln) || /^\s*\d+\.\s+/.test(ln) || /^([-*_])\1{2,}$/.test(t)) break;
      pLines.push(renderInline(ln));
      i++;
    }
    if (pLines.length) out.push(`<p>${pLines.join("<br>")}</p>`);
  }

  let html = out.join("");
  blocks.forEach((b, idx) => { html = html.replace(`\u0000BLK_${idx}\u0000`, b); });
  return html;
}

function copyCode(btn) {
  const pre = btn.closest(".code-wrap").querySelector("pre");
  navigator.clipboard.writeText(pre.textContent || "");
  const prev = btn.textContent;
  btn.textContent = "Copied";
  setTimeout(() => btn.textContent = prev, 1100);
}

function copyText(text, btn) {
  navigator.clipboard.writeText(text || "");
  if (btn) {
    const prev = btn.textContent;
    btn.textContent = "Copied";
    setTimeout(() => btn.textContent = prev, 1000);
  }
}

function renderDiffText(text) {
  return String(text || "").split("\n").map(ln => {
    if (ln.startsWith("+") && !ln.startsWith("+++")) return `<span class="diff-add">${esc(ln)}</span>`;
    if (ln.startsWith("-") && !ln.startsWith("---")) return `<span class="diff-del">${esc(ln)}</span>`;
    if (ln.startsWith("@@")) return `<span class="diff-hunk">${esc(ln)}</span>`;
    return esc(ln) + "\n";
  }).join("");
}

// ===================== SUGGEST REPLY =====================

const replyToggle = document.getElementById("auto-reply-toggle");
const replyBar = document.getElementById("reply-bar");
const replyChip = document.getElementById("auto-reply-chip");
const replyNote = document.getElementById("auto-reply-note");
const replyInput = document.getElementById("user-input");
const replyRule = "After the complete final answer, add exactly one separate last line: [[NEXT: short reply here]]. Replace the placeholder with a plausible next message FROM THE USER in their language, 2 to 8 words. No explanation, label or alternatives inside the reply. " +
  "Suggest a useful follow-up question or next step. Never propose granting permission, running commands or destructive actions." +
  " This UI hint is hypothetical. Never assume the user said it or approved anything. Omit it on tool calls.";

function splitSuggestion(text, enabled, live = false) {
  text = String(text || "");
  if (!enabled) return { body: text, suffix: "" };
  const m = /(?:\r?\n)+[ \t]*\[\[NEXT:\s*([^\r\n]*?)\]\]\s*$/i.exec(text);
  if (m && text.slice(0, m.index).trim()) {
    return { body: text.slice(0, m.index), suffix: text.slice(m.index) };
  }
  const i = text.lastIndexOf("\n");
  const tail = text.slice(i + 1).trimStart().toUpperCase();
  if (i > 0 && tail && (tail.startsWith("[[NEXT:") || (live && "[[NEXT:".startsWith(tail)))) {
    return { body: text.slice(0, i).trimEnd(), suffix: "" };
  }
  return { body: text, suffix: "" };
}

function suggestionText(m) {
  if (!m || m.role !== "assistant" || m.tool_calls?.length || !m.content) return "";
  const match = /^\s*\[\[NEXT:[ \t]*([^\r\n[\]<>]{1,110})\]\]\s*$/i.exec(m.replySuffix || "");
  const draft = match ? match[1].trim().replace(/\s+/g, " ") : "";
  if (!draft || draft.split(" ").length > 12 || /^\/|^short reply here$/i.test(draft)) return "";
  return draft;
}

function withSuggestion(m) {
  if (!replyToggle.checked || !suggestionText(m)) return m;
  return { ...m, content: m.content + m.replySuffix };
}

function refreshSuggestion() {
  const on = replyToggle.checked;
  replyBar.style.display = on ? "flex" : "none";
  if (!on) return;
  const last = historyMessages[historyMessages.length - 1];
  const draft = !activeRunId ? suggestionText(last) : "";
  replyChip.hidden = !draft;
  replyChip.textContent = draft;
  replyChip.disabled = !!replyInput.value.length;
  replyNote.hidden = !!draft && !replyChip.disabled;
  replyNote.textContent = draft ? "Clear your input to use this suggestion." :
    (activeRunId ? "Waiting for reply..." : "Suggestions appear after new replies.");
}

function onSuggestToggleChanged() {
  saveUiPrefs({ suggestReply: replyToggle.checked });
  refreshSuggestion();
  scheduleTokenCount(100);
}

replyChip.addEventListener("click", () => {
  refreshSuggestion();
  if (replyChip.hidden || replyChip.disabled || replyInput.value) return;
  replyInput.value = replyChip.textContent;
  autoResizeInput();
  refreshSuggestion();
  replyInput.focus();
});

// ===================== RAIL / TAB LAYOUT =====================

function toggleLeftRail(forceOpen) {
  const el = document.getElementById("left-rail");
  const collapsed = forceOpen === true ? false : (forceOpen === false ? true : !el.classList.contains("collapsed"));
  el.classList.toggle("collapsed", collapsed);
  document.getElementById("open-left-btn").style.display = collapsed ? "inline-flex" : "none";
  saveUiPrefs({ leftCollapsed: collapsed });
}

function toggleRightRail(forceOpen) {
  const el = document.getElementById("right-rail");
  const collapsed = forceOpen === true ? false : (forceOpen === false ? true : !el.classList.contains("collapsed"));
  el.classList.toggle("collapsed", collapsed);
  saveUiPrefs({ rightCollapsed: collapsed });
}

function selectInspectorTab(tab) {
  ["files", "model", "agent"].forEach(t => {
    document.getElementById("tab-btn-" + t).classList.toggle("active", t === tab);
    document.getElementById("tab-" + t).classList.toggle("active", t === tab);
  });
  saveUiPrefs({ inspectorTab: tab });
}

function openInspectorTab(tab) {
  toggleRightRail(true);
  selectInspectorTab(tab);
}

function setGroupMode(mode) {
  groupMode = mode;
  document.getElementById("grp-date").classList.toggle("active", mode === "date");
  document.getElementById("grp-ws").classList.toggle("active", mode === "workspace");
  saveUiPrefs({ groupMode: mode });
  renderChatList();
}

function autoResizeInput() {
  const ta = document.getElementById("user-input");
  ta.style.height = "auto";
  ta.style.height = Math.min(210, Math.max(40, ta.scrollHeight)) + "px";
}

function updateInputPlaceholder() {
  const enterSends = document.getElementById("enter-to-send").checked;
  document.getElementById("user-input").placeholder = enterSends
    ? "Message Local Agent... (Enter to send, Shift+Enter for newline, Ctrl+V to paste image)"
    : "Message Local Agent... (Ctrl+Enter to send, Ctrl+V to paste image)";
}

function syncApprovalChip() {
  const mode = document.getElementById("approval-mode").value;
  const chip = document.getElementById("approval-chip");
  const map = {
    ask_write: "Ask edits & shell",
    auto_edit: "Auto edits",
    full_auto: "Auto-approve all",
  };
  chip.textContent = map[mode] || mode;
}

function syncCapabilityBadges() {
  const outside = document.getElementById("allow-outside").checked;
  const web = document.getElementById("web-enabled").checked;
  document.getElementById("outside-pill").style.display = outside ? "inline-flex" : "none";
  const webBtn = document.getElementById("web-pill-btn");
  webBtn.textContent = web ? "Web: On" : "Web: Off";
  webBtn.className = web ? "sm ok" : "sm";
  syncApprovalChip();
}

// ===================== CHAT HISTORY SIDEBAR =====================

async function fetchChatList() {
  try {
    const res = await agentFetch("/api/chats");
    if (!res.ok) return;
    const data = await res.json();
    chatList = data.chats || [];
    activeRunsMap = data.active_runs || {};
    renderChatList();
    updateBgRunBanner();
    manageBgPolling();
    return data;
  } catch {
    return null;
  }
}

function dateBucket(tsSec) {
  const now = new Date();
  const startToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime() / 1000;
  const startYesterday = startToday - 86400;
  const startWeek = startToday - 7 * 86400;
  if (tsSec >= startToday) return "Today";
  if (tsSec >= startYesterday) return "Yesterday";
  if (tsSec >= startWeek) return "Previous 7 Days";
  return "Older";
}

function renderChatList() {
  const box = document.getElementById("chat-list");
  const q = (document.getElementById("chat-search").value || "").trim().toLowerCase();
  const filtered = chatList.filter(c => {
    if (!q) return true;
    return (c.title || "").toLowerCase().includes(q)
      || (c.workspace_name || "").toLowerCase().includes(q)
      || (c.preview || "").toLowerCase().includes(q);
  });

  if (!filtered.length) {
    box.innerHTML = `<div class="hint" style="padding:16px 10px; text-align:center;">${q ? "No matching chats." : "No chats yet."}</div>`;
    return;
  }

  const groups = new Map();
  function pushGroup(key, item) {
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(item);
  }

  for (const c of filtered) {
    if (c.pinned) {
      pushGroup("Pinned", c);
    } else if (groupMode === "workspace") {
      pushGroup(c.workspace_name || "Workspace", c);
    } else {
      pushGroup(dateBucket(c.updated_at), c);
    }
  }

  const orderedKeys = groupMode === "date"
    ? ["Pinned", "Today", "Yesterday", "Previous 7 Days", "Older"].filter(k => groups.has(k))
    : Array.from(groups.keys()).sort((a, b) => a === "Pinned" ? -1 : b === "Pinned" ? 1 : a.localeCompare(b));

  let html = "";
  for (const gk of orderedKeys) {
    const items = groups.get(gk);
    html += `<div class="chat-group-label"><span>${esc(gk)}</span><span>${items.length}</span></div>`;
    for (const c of items) {
      const isActive = c.id === currentChatId;
      const run = activeRunsMap[c.id] || (c.active_run && c.active_run.status === "running" ? c.active_run : null);
      const runDot = run
        ? `<span class="dot ${run.pending_approval_id ? "warn" : "ok"} pulse" title="${run.pending_approval_id ? "Awaiting approval" : "Running"}"></span>`
        : "";
      let kvPill = "";
      if (c.kv && c.kv.saved && c.kv.valid) {
        const cls = c.kv.warm_in_slot ? "ci-kv warm" : (c.kv.prefix_match ? "ci-kv" : "ci-kv stale");
        const tip = c.kv.warm_in_slot
          ? `KV warm in slot (${fmtTokens(c.kv.tokens)})`
          : (c.kv.prefix_match ? `KV cached on disk (${fmtTokens(c.kv.tokens)})` : "KV outdated");
        kvPill = `<span class="${cls}" title="${esc(tip)}">KV</span>`;
      }
      const tokTxt = c.last_tokens > 0 ? `<span>${fmtTokens(c.last_tokens)}</span>` : "";
      html += `
        <div class="chat-item${isActive ? " active" : ""}" data-id="${esc(c.id)}" onclick="selectChat('${esc(c.id)}')" ondblclick="startSidebarRename('${esc(c.id)}', event)">
          <div class="ci-top">
            ${runDot}
            <span class="ci-title">${esc(c.title)}</span>
          </div>
          <div class="ci-meta">
            <span class="ci-ws" title="${esc(c.workspace)}">${esc(c.workspace_name || "workspace")}</span>
            ${kvPill}
            ${tokTxt}
            <span style="margin-left:auto;">${esc(fmtRelTime(c.updated_at))}</span>
          </div>
          <div class="ci-actions" onclick="event.stopPropagation()">
            <button title="${c.pinned ? "Unpin" : "Pin"}" onclick="togglePinChat('${esc(c.id)}', ${!c.pinned})">
              <svg class="ic ic-sm" viewBox="0 0 24 24"><path d="M12 17v5"/><path d="M9 10.76a2 2 0 0 1-1.11 1.79l-1.78.9A2 2 0 0 0 5 15.24V16a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-.76a2 2 0 0 0-1.11-1.79l-1.78-.9A2 2 0 0 1 15 10.76V7a1 1 0 0 1 1-1 2 2 0 0 0 0-4H8a2 2 0 0 0 0 4 1 1 0 0 1 1 1z"/></svg>
            </button>
            <button title="Rename" onclick="startSidebarRename('${esc(c.id)}', event)">
              <svg class="ic ic-sm" viewBox="0 0 24 24"><path d="M12 20h9"/><path d="M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4Z"/></svg>
            </button>
            <button class="del" title="Delete" onclick="openDeleteModal('${esc(c.id)}')">
              <svg class="ic ic-sm" viewBox="0 0 24 24"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6"/><path d="M14 11v6"/></svg>
            </button>
          </div>
        </div>`;
    }
  }
  box.innerHTML = html;
}

function startSidebarRename(cid, ev) {
  if (ev) ev.stopPropagation();
  const row = document.querySelector(`.chat-item[data-id="${cid}"]`);
  const c = chatList.find(x => x.id === cid);
  if (!row || !c) return;
  const top = row.querySelector(".ci-top");
  const titleSpan = row.querySelector(".ci-title");
  if (!titleSpan) return;
  const inp = document.createElement("input");
  inp.type = "text";
  inp.className = "ci-rename-input";
  inp.value = c.title || "";
  inp.onclick = e => e.stopPropagation();
  let committed = false;
  async function commit() {
    if (committed) return;
    committed = true;
    const val = inp.value.trim();
    if (val && val !== c.title) {
      await updateChatMeta(cid, { title: val });
    } else {
      renderChatList();
    }
  }
  inp.onkeydown = e => {
    if (e.key === "Enter") { e.preventDefault(); commit(); }
    if (e.key === "Escape") { committed = true; renderChatList(); }
  };
  inp.onblur = commit;
  top.replaceChild(inp, titleSpan);
  inp.focus();
  inp.select();
}

function startTopTitleEdit() {
  if (!currentChat) return;
  const lbl = document.getElementById("active-title");
  const inp = document.getElementById("active-title-input");
  inp.value = currentChat.title || "";
  lbl.style.display = "none";
  inp.style.display = "block";
  inp.focus();
  inp.select();
}

function onTopTitleKey(e) {
  if (e.key === "Enter") { e.preventDefault(); commitTopTitleEdit(); }
  if (e.key === "Escape") {
    document.getElementById("active-title-input").style.display = "none";
    document.getElementById("active-title").style.display = "block";
  }
}

async function commitTopTitleEdit() {
  const lbl = document.getElementById("active-title");
  const inp = document.getElementById("active-title-input");
  if (inp.style.display === "none") return;
  inp.style.display = "none";
  lbl.style.display = "block";
  const val = inp.value.trim();
  if (currentChatId && val && val !== currentChat.title) {
    await updateChatMeta(currentChatId, { title: val });
  }
}

async function togglePinChat(cid, pinned) {
  await updateChatMeta(cid, { pinned });
}

async function updateChatMeta(cid, patch) {
  try {
    const res = await agentFetch("/api/chats/" + encodeURIComponent(cid), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({...patch, brief:true}),
    });
    if (!res.ok) return null;
    const updated = await res.json();
    if (cid === currentChatId) {
      currentChat = updated;
      document.getElementById("active-title").textContent = updated.title || "New Chat";
      renderKvControls();
    }
    await fetchChatList();
    return updated;
  } catch {
    return null;
  }
}

function openDeleteModal(cid) {
  const c = chatList.find(x => x.id === cid);
  if (!c) return;
  deleteTargetChat = c;
  document.getElementById("del-chat-msg").innerHTML = `Delete <strong>${esc(c.title)}</strong>? This removes its saved conversation from disk.`;
  const kvRow = document.getElementById("del-kv-row");
  const kvCheck = document.getElementById("del-kv-check");
  const ownedBin = c.kv && c.kv.exists && String(c.kv.filename || "").toLowerCase().startsWith("chat_");
  if (ownedBin) {
    kvRow.style.display = "flex";
    kvCheck.checked = true;
    document.getElementById("del-kv-label").textContent = `Also delete ${c.kv.filename} (${fmtBytes(c.kv.bytes) || "KV file"})`;
  } else {
    kvRow.style.display = "none";
    kvCheck.checked = false;
  }
  document.getElementById("del-confirm-btn").onclick = confirmDeleteChat;
  document.getElementById("del-backdrop").classList.add("open");
}

function closeDeleteModal() {
  deleteTargetChat = null;
  document.getElementById("del-backdrop").classList.remove("open");
}

async function confirmDeleteChat() {
  if (!deleteTargetChat) return;
  const cid = deleteTargetChat.id;
  const delKv = document.getElementById("del-kv-check").checked;
  closeDeleteModal();
  const res = await agentFetch(`/api/chats/${encodeURIComponent(cid)}/delete`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ delete_kv: delKv }),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    showToast(data.error || "Failed to delete chat");
    return;
  }
  showToast(data.kv_deleted ? "Deleted chat and KV cache." : "Chat deleted.");
  await fetchChatList();
  if (cid === currentChatId) {
    if (chatList.length) {
      await selectChat(chatList[0].id);
    } else {
      await createNewChat();
    }
  }
}

async function createNewChat(opts = {}) {
  // If we're already on an empty New Chat with the same workspace, just focus input
  if (!opts.force && currentChat && (!historyMessages || historyMessages.length === 0) && !activeRunId) {
    document.getElementById("user-input").focus();
    return currentChat;
  }
  detachStreamOnly();
  const res = await agentFetch("/api/chats", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      workspace: opts.workspace || currentWorkspace || undefined,
      reasoning_mode: document.getElementById("reasoning-mode").value || STUDIO_DEFAULTS.defaultThinking,
      temperature: Number.isFinite(parseFloat(document.getElementById("temp").value))
        ? parseFloat(document.getElementById("temp").value) : STUDIO_DEFAULTS.defaultTemp,
    }),
  });
  const chat = await res.json();
  if (!res.ok) {
    showToast(chat.error || "Could not create chat");
    return null;
  }
  await fetchChatList();
  await applyLoadedChat(chat, false);
  document.getElementById("user-input").focus();
  return chat;
}

async function selectChat(cid, opts = {}) {
  if (!cid) return;
  if (cid === currentChatId && !opts.reload) return;
  detachStreamOnly();
  editingMsgIdx = -1;
  try {
    const ticket = ++selecting;
    const chat = await readHistory(cid, {turns:20});
    if (ticket !== selecting) return;
    await applyLoadedChat(chat, true);
  } catch (e) {
    showToast("Failed to load chat: " + e.message);
  }
}

async function applyLoadedChat(chat, activateOnServer = true) {
  if (!chat.page && chat.messages?.length) chat = await readHistory(chat.id, {turns:20});
  if (currentChatId !== chat.id) clearPdfs();
  currentChatId = chat.id;
  installPage(chat);
  lastCachedTokens = null;
  editingMsgIdx = -1;

  try { history.replaceState(null, "", "#chat=" + encodeURIComponent(chat.id)); } catch {}

  document.getElementById("active-title").textContent = chat.title || "New Chat";
  document.getElementById("reasoning-mode").value = chat.reasoning_mode || STUDIO_DEFAULTS.defaultThinking;
  document.getElementById("temp").value = chat.temperature ?? STUDIO_DEFAULTS.defaultTemp;
  document.getElementById("extra-sys").value = chat.extra_sys || "";
  document.getElementById("slot-file").value = chat.slot_file || (chat.id + ".bin");

  const prevWs = currentWorkspace;
  if (chat.workspace) {
    currentWorkspace = chat.workspace;
    document.getElementById("ws-input").value = currentWorkspace;
    updateWorkspacePill();
  }

  if (activateOnServer) {
    await agentFetch("/api/chats/" + encodeURIComponent(chat.id), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ activate: true, brief:true }),
    }).catch(() => {});
  }

  if (currentWorkspace !== prevWs || document.getElementById("file-tree").textContent === "Loading workspace...") {
    refreshFiles(".");
  }

  renderChatList();
  renderKvControls();
  updateBgRunBanner();

  if (chat.id !== currentChatId) return;
  const run = chat.active_run;
  if (run && run.status === "running") {
    const baseCount = Number.isFinite(run.base_message_count) ? run.base_message_count : historyMessages.length;
    renderHistory(historyMessages.slice(0, baseCount));
    attachToRun(run.run_id, chat.id);
  } else {
    setIdleControls();
    renderHistory();
    scheduleTokenCount(120);
  }
}

function updateBgRunBanner() {
  const banner = document.getElementById("bg-run-banner");
  const otherCid = Object.keys(activeRunsMap).find(cid => cid !== currentChatId);
  if (!otherCid) {
    banner.classList.remove("show");
    return;
  }
  const run = activeRunsMap[otherCid];
  const c = chatList.find(x => x.id === otherCid);
  const label = c ? c.title : otherCid;
  const stateTxt = run.pending_approval_id
    ? `Approval needed (${run.pending_approval_name}) in "${label}"`
    : `Running step ${run.step || 1}/${run.max_steps === 0 ? "∞" : (run.max_steps || "?")} in "${label}"`;
  document.getElementById("bg-run-text").textContent = stateTxt;
  document.getElementById("bg-run-jump-btn").onclick = () => selectChat(otherCid);
  banner.classList.add("show");
}

function manageBgPolling() {
  const anyOther = Object.keys(activeRunsMap).some(cid => cid !== currentChatId);
  if (anyOther && !bgPollTimer) {
    bgPollTimer = setInterval(fetchChatList, 3500);
  } else if (!anyOther && bgPollTimer) {
    clearInterval(bgPollTimer);
    bgPollTimer = null;
  }
}

// ===================== KV CACHE CONTROLS =====================

function renderKvControls() {
  const topBtn = document.getElementById("kv-top-btn");
  const topLbl = document.getElementById("kv-top-label");
  const pill = document.getElementById("kv-state-pill");
  const hint = document.getElementById("kv-detail-hint");
  const saveBtn = document.getElementById("kv-save-btn");
  const restoreBtn = document.getElementById("kv-restore-btn");

  const kv = currentChat?.kv || {};
  const hasMsgs = historyMessages.length > 0;
  saveBtn.disabled = slotBusy || !hasMsgs || !!activeRunId;

  if (kv.saved && kv.valid && kv.prefix_match) {
    const tokStr = fmtTokens(kv.tokens);
    const szStr = fmtBytes(kv.bytes);
    if (kv.warm_in_slot) {
      topBtn.className = "sm";
      topLbl.textContent = "KV Warm";
      topBtn.title = `KV is active in slot 0 (${kv.tokens.toLocaleString()} tok). Click to update snapshot.`;
      pill.className = "pill ok";
      pill.textContent = "Warm in slot";
    } else {
      topBtn.className = "sm primary";
      topLbl.textContent = `Restore KV (${tokStr})`;
      topBtn.title = `Restore ${kv.filename} (${kv.tokens.toLocaleString()} tokens) into PolyStrata slot 0`;
      pill.className = "pill accent";
      pill.textContent = `Saved (${tokStr})`;
    }
    restoreBtn.disabled = slotBusy || !!activeRunId;
    hint.textContent = `${kv.filename} • ${kv.tokens.toLocaleString()} tok${szStr ? " • " + szStr : ""}`;
  } else if (kv.saved && kv.exists && !kv.prefix_match) {
    topBtn.className = "sm";
    topLbl.textContent = "Save KV";
    pill.className = "pill warn";
    pill.textContent = "Outdated";
    restoreBtn.disabled = true;
    hint.textContent = "Chat history changed before the saved KV checkpoint. Click Save KV after your next reply.";
  } else {
    topBtn.className = "sm";
    topLbl.textContent = "Save KV";
    topBtn.title = "Save active PolyStrata KV cache for this chat";
    pill.className = "pill";
    pill.textContent = "Not saved";
    restoreBtn.disabled = true;
    hint.textContent = "Chats auto-save JSON to disk. Click Save KV to snapshot long-context prompt cache.";
  }
  topBtn.disabled = slotBusy || !!activeRunId || (!hasMsgs && !(kv.saved && kv.valid && kv.prefix_match));
}

function onTopKvClick() {
  const kv = currentChat?.kv || {};
  if (kv.saved && kv.valid && kv.prefix_match && !kv.warm_in_slot) {
    restoreChatKv();
  } else {
    saveChatKv();
  }
}

async function saveChatKv() {
  if (!currentChatId || slotBusy || activeRunId) return;
  if (!historyMessages.length) { showToast("Send a message first before saving KV."); return; }
  slotBusy = true;
  renderKvControls();
  const topLbl = document.getElementById("kv-top-label");
  topLbl.textContent = "Saving KV...";
  try {
    const filename = document.getElementById("slot-file").value.trim() || (currentChatId + ".bin");
    const res = await agentFetch(`/api/chats/${encodeURIComponent(currentChatId)}/kv/save`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        filename,
        api_base: document.getElementById("api-base").value.trim(),
        ...historyPayload(),
      }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || ("HTTP " + res.status));
    currentChat.kv = data.kv;
    currentChat.slot_file = data.kv.filename;
    document.getElementById("slot-file").value = data.kv.filename;
    showToast(data.note || "KV cache saved.");
    await fetchChatList();
  } catch (e) {
    showToast("Save KV failed: " + e.message, 4500);
  } finally {
    slotBusy = false;
    renderKvControls();
  }
}

async function restoreChatKv() {
  if (!currentChatId || slotBusy || activeRunId) return;
  slotBusy = true;
  renderKvControls();
  const topLbl = document.getElementById("kv-top-label");
  topLbl.textContent = "Restoring...";
  try {
    const res = await agentFetch(`/api/chats/${encodeURIComponent(currentChatId)}/kv/restore`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        filename: document.getElementById("slot-file").value.trim(),
        api_base: document.getElementById("api-base").value.trim(),
      }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || ("HTTP " + res.status));
    currentChat.kv = data.kv;
    lastCachedTokens = data.tokens || null;
    showToast(data.note || "KV cache restored.");
    renderCtxBadge(lastExactTokens || data.tokens, true, lastTokenMethod, lastCachedTokens);
    await fetchChatList();
  } catch (e) {
    showToast("Restore KV failed: " + e.message, 4500);
  } finally {
    slotBusy = false;
    renderKvControls();
  }
}

async function refreshLegacySaves() {
  if (llamaMode()) return;
  try {
    const res = await agentFetch("/api/legacy_saves");
    const data = await res.json();
    const saves = data.saves || [];
    const card = document.getElementById("legacy-card");
    const list = document.getElementById("legacy-list");
    if (!saves.length) { card.style.display = "none"; return; }
    card.style.display = "flex";
    list.innerHTML = saves.map(s => `
      <div class="legacy-item">
        <div class="meta">
          <div class="name" title="${esc(s.json)}">${esc(s.json)}</div>
          <div class="hint">${s.messages} msgs${s.tokens ? " • " + fmtTokens(s.tokens) + " KV" : ""}</div>
        </div>
        <button class="xs primary" onclick="importLegacySave('${esc(s.json)}')">Import</button>
      </div>`).join("");
  } catch {}
}

async function importLegacySave(jsonName) {
  try {
    const res = await agentFetch("/api/chats/import", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ legacy_json: jsonName }),
    });
    const chat = await res.json();
    if (!res.ok) throw new Error(chat.error || "Import failed");
    await fetchChatList();
    await applyLoadedChat(chat, true);
    showToast(`Imported ${jsonName} into chat history.`);
  } catch (e) {
    showToast("Import failed: " + e.message, 4000);
  }
}

// ===================== WORKSPACE & BACKEND CONFIG =====================

function updateWorkspacePill() {
  const name = currentWorkspace.split(/[\\/]/).filter(Boolean).pop() || currentWorkspace || "...";
  document.getElementById("ws-chip-name").textContent = name;
  document.getElementById("ws-chip").title = currentWorkspace;
}

function setupQuickWorkspaces() {
  const row = document.getElementById("quick-ws-row");
  if (!STUDIO_DEFAULTS.quickWorkspaces || !STUDIO_DEFAULTS.quickWorkspaces.length) return;
  row.style.display = "flex";
  row.innerHTML = STUDIO_DEFAULTS.quickWorkspaces.map(w =>
    `<button class="xs" onclick="quickWs('${esc(w.sub)}')">${esc(w.label)}</button>`
  ).join("");
}

async function quickWs(sub) {
  const target = sub ? `${STUDIO_DEFAULTS.scratchBase}\\${sub}` : STUDIO_DEFAULTS.scratchBase;
  document.getElementById("ws-input").value = target;
  await applyWorkspace();
}

async function applyWorkspace() {
  const ws = document.getElementById("ws-input").value.trim();
  const res = await agentFetch("/api/config", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ workspace: ws }),
  });
  const data = await res.json();
  if (!res.ok) {
    showToast(data.error || "Invalid workspace folder", 4000);
    return;
  }
  currentWorkspace = data.workspace;
  document.getElementById("ws-input").value = currentWorkspace;
  updateWorkspacePill();
  if (currentChatId) {
    await updateChatMeta(currentChatId, { workspace: currentWorkspace });
  }
  refreshFiles(".");
  scheduleTokenCount(100);
  showToast("Workspace set to " + (currentWorkspace.split(/[\\/]/).filter(Boolean).pop() || currentWorkspace));
}

function onChatSettingChanged() {
  if (!currentChatId) return;
  const patch = {
    reasoning_mode: document.getElementById("reasoning-mode").value,
    temperature: Number.isFinite(parseFloat(document.getElementById("temp").value))
      ? parseFloat(document.getElementById("temp").value) : STUDIO_DEFAULTS.defaultTemp,
    slot_file: document.getElementById("slot-file").value.trim() || (currentChatId + ".bin"),
  };
  updateChatMeta(currentChatId, patch);
}

function onExtraSysInput() {
  clearTimeout(saveChatTimer);
  saveChatTimer = setTimeout(() => {
    if (currentChatId) {
      updateChatMeta(currentChatId, { extra_sys: document.getElementById("extra-sys").value });
    }
    scheduleTokenCount(200);
  }, 400);
}

async function onApprovalChanged() {
  syncApprovalChip();
  await saveBackendConfig();
}

async function onCapabilityToggle() {
  syncCapabilityBadges();
  await saveBackendConfig();
  scheduleTokenCount(100);
}

async function toggleWebFromBar() {
  const cb = document.getElementById("web-enabled");
  cb.checked = !cb.checked;
  await onCapabilityToggle();
}

async function onEnterPrefChanged() {
  updateInputPlaceholder();
  await saveBackendConfig();
}

function llamaMode() {
  return document.getElementById("backend-kind").value === "llama.cpp";
}
function applyBackendMode() {
  const hide = llamaMode();
  document.body.classList.toggle("llama-mode", hide);
  document.getElementById("slot-file").closest(".card").classList.toggle("poly-only", true);
  serverMaxCtx = hide ? 0 : (appConfig.max_ctx || 262144);
}
async function changeBackend() {
  if (activeRunId) return;
  applyBackendMode();
  await saveBackendConfig();
  await checkBackend();
  if (!llamaMode()) refreshLegacySaves();
}
function resetLimits(){
  for(const el of document.querySelectorAll('input[id^="limit-"]')) el.value=el.defaultValue;
}
async function applyLimits(btn){
  const limits={};
  for(const el of document.querySelectorAll('input[id^="limit-"]')){
    if(!el.reportValidity())return;
    limits[el.id.slice(6)]=el.valueAsNumber;
  }
  btn.disabled=true;
  try{
    const res=await agentFetch("/api/config",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({limits})});
    if(!res.ok)throw Error((await res.json()).error||"Save failed");
    const restart=limits.vision_tokens!==appConfig.limits?.vision_tokens;
    appConfig.limits=limits;
    scheduleTokenCount(100);
    showToast(restart?"Limits saved. Restart PolyStrata to apply vision tokens.":"Limits saved");
  }catch(e){showToast(e.message);}
  finally{btn.disabled=false;}
}
async function saveBackendConfig() {
  const body = {
    backend: document.getElementById("backend-kind").value,
    api_base: document.getElementById("api-base").value.trim(),
    model: document.getElementById("model-select").value,
    approval_mode: document.getElementById("approval-mode").value,
    allow_outside_paths: document.getElementById("allow-outside").checked,
    web_enabled: document.getElementById("web-enabled").checked,
    auto_compact: document.getElementById("auto-compact").checked,
    auto_compact_pct: Math.max(50, Math.min(98, parseInt(document.getElementById("auto-compact-pct").value, 10) || 85)),
    auto_restore_kv: document.getElementById("auto-restore-kv").checked,
    enter_to_send: document.getElementById("enter-to-send").checked,
    max_steps: parseInt(document.getElementById("max-steps").value || "20", 10),
  };
  await agentFetch("/api/config", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  }).catch(() => {});
}

async function checkBackend() {
  const dot = document.getElementById("backend-dot");
  const lbl = document.getElementById("backend-mini-label");
  const slotStatus = document.getElementById("slot-status");
  dot.className = "dot warn";
  lbl.textContent = "Connecting...";
  try {
    const res = await agentFetch("/api/backend/status");
    const data = await res.json();
    if (data.online) {
      dot.className = "dot ok";
      const sel = document.getElementById("model-select");
      const prev = sel.value || STUDIO_DEFAULTS.defaultModel;
      if (data.models && data.models.length) {
        sel.innerHTML = "";
        data.models.forEach(m => {
          const opt = document.createElement("option");
          opt.value = m;
          opt.textContent = m;
          sel.appendChild(opt);
        });
        if (data.models.includes(prev)) sel.value = prev;
      }
      lbl.textContent = sel.value || "Online";
      if (Array.isArray(data.slots) && data.slots[0]?.n_ctx > 0) {
        const s0 = data.slots[0];
        if (s0.n_ctx && s0.n_ctx > 0) serverMaxCtx = s0.n_ctx;
        slotStatus.textContent = `Online • Slot 0 (${Math.round((s0.n_ctx || 0) / 1024)}k context)`;
      } else {
        if (data.n_ctx > 0) serverMaxCtx = data.n_ctx;
        slotStatus.textContent = data.n_ctx > 0 ? "Online • " + fmtTokens(data.n_ctx) + " context" : "Online • context not reported";
      }
      scheduleTokenCount(80);
    } else {
      dot.className = "dot err";
      lbl.textContent = "Backend offline";
      slotStatus.textContent = "Check the server and its API URL.";
    }
  } catch {
    dot.className = "dot err";
    lbl.textContent = "Backend error";
  }
}

// ===================== FILE TREE & MODALS =====================

async function refreshFiles(relPath = ".") {
  currentTreePath = relPath || ".";
  document.getElementById("ft-cur-path").textContent = currentTreePath;
  document.getElementById("ft-up-btn").style.display = currentTreePath === "." ? "none" : "inline-flex";
  const box = document.getElementById("file-tree");
  try {
    const res = await agentFetch("/api/files?path=" + encodeURIComponent(currentTreePath));
    const data = await res.json();
    if (!res.ok) { box.textContent = data.error || "Error loading directory"; return; }
    if (!data.items.length) { box.innerHTML = `<div class="hint" style="padding:8px;">Empty folder</div>`; return; }
    box.innerHTML = data.items.map(it => {
      if (it.is_dir) {
        return `<div class="ft-row" onclick="refreshFiles(${jsArg(it.path)})"><span class="ft-name ft-dir">${esc(it.name)}/</span></div>`;
      }
      const kb = it.size >= 1024 ? (it.size / 1024).toFixed(1) + "K" : it.size + "B";
      return `<div class="ft-row">` +
        `<span class="ft-name ft-file" onclick="openFilePreview(${jsArg(it.path)})" title="Click to preview">${esc(it.name)}</span>` +
        `<span class="ft-actions"><span class="hint" style="font-size:10px;">${kb}</span>` +
        `<button class="xs" onclick="injectFileMention(${jsArg(it.path)})" title="Reference in prompt">+@</button></span></div>`;
    }).join("");
  } catch {
    box.textContent = "Failed to load file tree.";
  }
}

function goUpDir() {
  if (currentTreePath === ".") return;
  const parts = currentTreePath.split("/").filter(Boolean);
  parts.pop();
  refreshFiles(parts.length ? parts.join("/") : ".");
}

function injectFileMention(relPath) {
  const inp = document.getElementById("user-input");
  const add = `\`${relPath}\` `;
  inp.value = inp.value ? (inp.value.trimEnd() + " " + add) : `Inspect ${add}`;
  autoResizeInput();
  inp.focus();
}

async function openFilePreview(relPath) {
  document.getElementById("modal-title").textContent = relPath;
  document.getElementById("modal-pre").textContent = "Loading...";
  document.getElementById("modal-backdrop").classList.add("open");
  document.getElementById("modal-inject-btn").onclick = () => { injectFileMention(relPath); closeModal(); };
  try {
    const res = await agentFetch("/api/file?path=" + encodeURIComponent(relPath));
    const data = await res.json();
    document.getElementById("modal-pre").textContent = data.content || data.error || "(empty)";
  } catch {
    document.getElementById("modal-pre").textContent = "Error reading file.";
  }
}

function closeModal() { document.getElementById("modal-backdrop").classList.remove("open"); }
function openLightbox(src) {
  document.getElementById("img-lightbox-el").src = src;
  document.getElementById("img-backdrop").classList.add("open");
}
function closeLightbox() { document.getElementById("img-backdrop").classList.remove("open"); }

// ===================== IMAGES =====================

function resizeImageFile(file, maxEdge = 1600) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(new Error("Failed to read image"));
    reader.onload = () => {
      const img = new Image();
      img.onerror = () => resolve({ name: file.name || "image.png", dataUrl: reader.result });
      img.onload = () => {
        const { width, height } = img;
        if (width <= maxEdge && height <= maxEdge) {
          resolve({ name: file.name || "image.png", dataUrl: reader.result });
          return;
        }
        const scale = maxEdge / Math.max(width, height);
        const canvas = document.createElement("canvas");
        canvas.width = Math.round(width * scale);
        canvas.height = Math.round(height * scale);
        canvas.getContext("2d").drawImage(img, 0, 0, canvas.width, canvas.height);
        const mime = file.type === "image/jpeg" ? "image/jpeg" : "image/png";
        resolve({ name: file.name || "image.png", dataUrl: canvas.toDataURL(mime, 0.9) });
      };
      img.src = reader.result;
    };
    reader.readAsDataURL(file);
  });
}

async function handleImageFiles(fileList) {
  if (!fileList || !fileList.length) return;
  for (const f of Array.from(fileList)) {
    if (!f.type || !f.type.startsWith("image/")) continue;
    try { pendingImages.push(await resizeImageFile(f, 1600)); } catch {}
  }
  renderImgTray();
}

function removePendingImage(idx) {
  pendingImages.splice(idx, 1);
  renderImgTray();
}

function renderImgTray() {
  const tray = document.getElementById("img-tray");
  tray.innerHTML = "";
  if (!pendingImages.length) { tray.classList.remove("has-imgs"); return; }
  tray.classList.add("has-imgs");
  pendingImages.forEach((im, idx) => {
    const chip = document.createElement("div");
    chip.className = "img-chip";
    chip.innerHTML = `<img src="${im.dataUrl}" alt="${esc(im.name)}"><span>${esc(im.name)}</span>` +
      `<button class="xs ghost" onclick="removePendingImage(${idx})" title="Remove">✕</button>`;
    tray.appendChild(chip);
  });
}

// ===================== TOKEN COUNTER & COMPACTION =====================

function renderCtxBadge(tokens, exact = true, method = "", cached = null) {
  const pill = document.getElementById("ctx-pill");
  const txt = document.getElementById("ctx-text");
  const bar = document.getElementById("ctx-bar");
  if (!Number.isFinite(tokens) || tokens <= 0) {
    txt.textContent = "—";
    pill.className = "";
    bar.style.width = "0%";
    pill.title = "Prompt context usage";
    return;
  }
  const maxCtx = serverMaxCtx || (llamaMode() ? 8192 : 262144);
  const pct = Math.min(100, (tokens / maxCtx) * 100);
  const pfx = exact ? "" : "~";
  const maxK = Math.round(maxCtx / 1024) + "k";
  const autoOn = document.getElementById("auto-compact")?.checked;
  const autoPct = Math.max(50, Math.min(98, parseInt(document.getElementById("auto-compact-pct")?.value, 10) || 85));

  txt.textContent = `${pfx}${fmtTokens(tokens)} / ${maxK}`;
  bar.style.width = pct.toFixed(1) + "%";
  pill.className = pct >= Math.min(85, autoPct) ? "err" : (pct >= 70 ? "warn" : "");

  const tip = [
    `${exact ? "Exact" : "Estimated"} prompt tokens: ${tokens.toLocaleString()} / ${maxCtx.toLocaleString()} (${pct.toFixed(1)}%)`
  ];
  if (autoOn) tip.push(`Auto-compact at ${autoPct}%`);
  if (method) tip.push(`Tokenizer: ${method}`);
  if (Number.isFinite(cached) && cached > 0) tip.push(`Last cached: ${cached.toLocaleString()} tok`);
  pill.title = tip.join(" • ");
}

function scheduleTokenCount(delayMs = 300) {
  clearTimeout(tokTimer);
  tokTimer = setTimeout(refreshTokenCount, delayMs);
}

async function refreshTokenCount(draft = null) {
  if(checkingPdf && !draft)return;
  const seq = ++tokReqSeq;
  const status=pdfTray.querySelector(".pdf-status");
  try {
    if (!draft && pendingPdfs.length)draft=pdfMessage(inputEl.value.trim());
    const messages=page ? historyMessages.slice(page.size).map(withSuggestion) : historyMessages.map(withSuggestion);
    if(draft)messages.push(draft);
    const res = await agentFetch("/api/count_tokens", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        api_base: document.getElementById("api-base").value.trim(),
        model: document.getElementById("model-select").value,
        extra_sys: document.getElementById("extra-sys").value + (replyToggle.checked ? "\n\n" + replyRule : ""),
        allow_outside_paths: document.getElementById("allow-outside").checked,
        web_enabled: document.getElementById("web-enabled").checked,
        reasoning_mode: document.getElementById("reasoning-mode").value,
        ...(page ? {history_ref:{id:currentChatId, rev:page.rev}, suggest_reply:replyToggle.checked} : {}),
        messages: messages.map(({checkpoints,...m})=>m.images?.length ? {...m,images:m.images.map(im=>({name:im.name}))}:m),
        include_tools: true,
      }),
    });
    if (!res.ok) throw Error("Token count unavailable.");
    const data = await res.json();
    if (seq !== tokReqSeq) return;
    if (data.max_ctx && data.max_ctx > 0 && !serverMaxCtx) serverMaxCtx = data.max_ctx;
    lastExactTokens = data.tokens;
    lastTokenMethod = data.method || "";
    renderCtxBadge(data.tokens, !!data.exact, lastTokenMethod, lastCachedTokens);
    if(draft && status && !pdfLoading)status.textContent=(data.exact?"":"≈ ")+data.tokens.toLocaleString()+" prompt tokens including history"+(draft.images?.length?" · images estimated":"");
    return data;
  } catch(e) {
    if(seq===tokReqSeq && pendingPdfs.length && status)status.textContent=e.message;
  }
}

function compactStatus(ev) {
  const part = ev.parts > 1 ? ' ' + ev.part + '/' + ev.parts : '';
  let detail = 'Counting tokens';
  if (ev.phase === 'reading') {
    detail = ev.total > 0 && ev.done != null
      ? 'Reading ' + Math.min(100, Math.floor(100 * ev.done / ev.total)) + '%'
      : 'Reading history';
  } else if (ev.phase === 'writing') {
    detail = 'Summary ' + ev.chars.toLocaleString() + ' chars';
  } else if (ev.phase === 'checking') detail = 'Checking summary';
  return 'Compacting' + part + ' · ' + detail;
}

async function readCompactResponse(res, badge) {
  if (!res.headers.get('content-type')?.includes('text/event-stream')) return res.json();
  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = '', result;
  while (true) {
    const {value, done} = await reader.read();
    if (done) break;
    buffer += value;
    const lines = buffer.split('\n');
    buffer = lines.pop();
    for (const line of lines) {
      if (!line.startsWith('data:')) continue;
      const event = JSON.parse(line.slice(5));
      if (event.error) throw new Error(event.error);
      if (event.type === 'compact_progress') badge.textContent = compactStatus(event);
      if (event.type === 'compact_result') result = event.result;
    }
  }
  if (!result) throw new Error('Compact stream interrupted. Reload to check the saved chat.');
  return result;
}

async function compactChat() {
  if (activeRunId || !currentChatId) return;
  if (historyMessages.length < 2) { showToast("Send at least one turn before compacting."); return; }
  if (!confirm(`Compact ${historyMessages.length} messages into a concise summary?`)) return;

  const sendBtn = document.getElementById("send-btn");
  const compactBtn = document.getElementById("compact-btn");
  const speedBadge = document.getElementById("speed-badge");
  sendBtn.disabled = true;
  compactBtn.disabled = true;
  speedBadge.textContent = "Compacting...";
  speedBadge.className = "pill warn";
  const compactId = currentChatId;
  activeRunId = "compact";

  try {
    const res = await agentFetch("/api/compact", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        stream: true, chat_id: currentChatId,
        api_base: document.getElementById("api-base").value.trim(),
        model: document.getElementById("model-select").value,
        extra_sys: document.getElementById("extra-sys").value,
        allow_outside_paths: document.getElementById("allow-outside").checked,
        web_enabled: document.getElementById("web-enabled").checked,
        max_ctx: serverMaxCtx || 0,
        ...historyPayload(),
      }),
    });
    const data = await readCompactResponse(res, speedBadge);
    if (!res.ok || !data.ok) throw new Error(data.error || ("HTTP " + res.status));
    const compacted = await readHistory(compactId, {turns:20});
    if (compactId !== currentChatId) return;
    installPage(compacted);
    renderKvControls();
    lastCachedTokens = null;
    renderHistory();
    lastExactTokens = data.tokens_after;
    lastTokenMethod = data.method || "";
    renderCtxBadge(data.tokens_after, !!data.exact, lastTokenMethod, null);
    const saved = Math.max(0, (data.tokens_before || 0) - (data.tokens_after || 0));
    speedBadge.textContent = `-${fmtTokens(saved)} tok (${data.elapsed_s}s)`;
    speedBadge.className = "pill ok";
    await fetchChatList();

  } catch (err) {
    showToast("Compact failed: " + err.message, 4500);
    speedBadge.textContent = "Compact error";
    speedBadge.className = "pill err";
  } finally {
    if (compactId !== currentChatId) return;
    activeRunId = null;
    refreshSuggestion();
    sendBtn.disabled = false;
    compactBtn.disabled = false;
    renderKvControls();
  }
}

// ===================== CHAT RENDERING & EDIT / RETRY =====================

function scrollBottom(force = false) {
  const chat = document.getElementById("chat");
  if (force || (chat.scrollHeight - chat.scrollTop - chat.clientHeight) < 120) {
    chat.scrollTop = chat.scrollHeight;
  }
  updateJump();
}

function fillPrompt(txt) {
  const inp = document.getElementById("user-input");
  inp.value = txt;
  autoResizeInput();
  inp.focus();
}

const collapseSteps = document.getElementById("collapse-steps");
try { collapseSteps.checked = localStorage.getItem("agent.collapseSteps") !== "false"; } catch {}
collapseSteps.addEventListener("change", () => {
  try { localStorage.setItem("agent.collapseSteps", String(collapseSteps.checked)); } catch {}
  document.querySelectorAll("#chat > details.step-history").forEach(group => {
    group.open = !collapseSteps.checked;
  });
});

function startEditUser(idx) {
  if (activeRunId) return;
  editingMsgIdx = idx;
  renderHistory();
  document.getElementById("inline-edit-ta")?.scrollIntoView({block:"center"});
}

function cancelEditUser() {
  editingMsgIdx = -1;
  renderHistory();
}

async function commitEditUser(idx) {
  if (activeRunId) return;
  const ta = document.getElementById("inline-edit-ta");
  if (!ta) return;
  const newText = ta.value.trim();
  const orig = historyMessages[idx];
  if (!orig) return;
  const imgs = Array.isArray(orig.images) ? orig.images : [];
  if (!newText && !imgs.length) { showToast("Prompt cannot be empty."); return; }

  const dropped = historyMessages.length - idx - 1;
  if (dropped > 0 && historyMessages.slice(idx + 1).some(m => m.role === "tool" && (m.name === "edit_file" || m.name === "write_file" || m.name === "run_command"))) {
    if (!confirm(`Regenerate from here and remove ${dropped} message(s) below?\n(Files already edited on disk are not rolled back.)`)) return;
  }

  editingMsgIdx = -1;
  if (!await persistCurrentMessages(idx + 1, newText)) return;
  await launchAgentRun();
}

async function retryLastReply() {
  if (activeRunId) return;
  let lastUserIdx = -1;
  for (let i = historyMessages.length - 1; i >= 0; i--) {
    if (historyMessages[i]?.role === "user") { lastUserIdx = i; break; }
  }
  if (lastUserIdx < 0) return;
  const tail = historyMessages.slice(lastUserIdx + 1);
  if (tail.some(m => m.role === "tool" && (m.name === "edit_file" || m.name === "write_file" || m.name === "run_command"))) {
    if (!confirm("Retry this turn? Earlier tool edits already written to disk are not rolled back.")) return;
  }
  if (!await persistCurrentMessages(lastUserIdx + 1)) return;
  await launchAgentRun();
}

async function rewindToUser(idx) {
  if (activeRunId) return;
  const target = historyMessages[idx];
  if (!target || target.role !== "user") return;
  const dropped = historyMessages.length - idx;
  if (!confirm(`Rewind before this prompt? Removes ${dropped} message(s) and restores it to the input box.`)) return;
  const prevText = target.content || "";
  let prevImgs = target.images || [];
  const original = page;
  if (page && prevImgs.length) {
    try { prevImgs = (await detail(idx,{end:idx+1})).messages[0].images; }
    catch (e) { showToast(e.message); return; }
    if (original !== page) return;
  }
  if (!await persistCurrentMessages(idx)) return;
  if (!target.compacted && !String(prevText).startsWith("[COMPACTED CONTEXT SUMMARY")) {
    const inp = document.getElementById("user-input");
    inp.value = prevText;
    autoResizeInput();
    if (prevImgs.length) { pendingImages = prevImgs; renderImgTray(); }
    inp.focus();
  }
  scheduleTokenCount(80);
}

async function rewindAfterAssistant(idx) {
  if (activeRunId) return;
  const dropped = historyMessages.length - (idx + 1);
  if (dropped <= 0) return;
  if (!confirm(`Remove ${dropped} message(s) below this reply?`)) return;
  if (!await persistCurrentMessages(idx + 1)) return;
  scheduleTokenCount(80);
}

async function persistCurrentMessages(n, edited) {
  const cid = currentChatId;
  if (!cid) return false;
  imageObserver.disconnect();
  const patch = page ? {truncate:n, base:{id:cid,rev:page.rev}, edited} : {messages:historyMessages.slice(0,n)};
  if (!page && edited !== undefined) patch.messages[n-1] = {...patch.messages[n-1],content:edited};
  try {
    if (!await updateChatMeta(cid,patch)) throw Error("History changed or could not be saved. Reopen this chat.");
    const fresh = await readHistory(cid,{turns:20});
    if (currentChatId !== cid) return false;
    installPage(fresh);
    lastCachedTokens = null;
    renderKvControls();
    renderHistory();
    return true;
  } catch(e) { showToast(e.message); return false; }
}

// ===================== F5-SAFE STREAMING ENGINE =====================

function detachStreamOnly() {
  if (streamAbortCtrl) {
    try { streamAbortCtrl.abort(); } catch {}
    streamAbortCtrl = null;
  }
  activeRunId = null;
  activeStreamChatId = null;
}

function setRunningControls(statusText = "Prefilling...") {
  for (const id of ["backend-kind","api-base","model-select"]) document.getElementById(id).disabled = true;
  const action = document.getElementById("send-btn");
  action.disabled = false;
  action.textContent = "Stop";
  action.className = "danger";
  action.onclick = cancelRun;
  document.getElementById("compact-btn").disabled = true;
  const sb = document.getElementById("speed-badge");
  sb.textContent = statusText;
  sb.className = "pill warn";
  refreshSuggestion();
  renderKvControls();
}

function setIdleControls(statusText = "Idle", cls = "pill") {
  const action = document.getElementById("send-btn");
  action.disabled = false;
  for (const id of ["backend-kind","api-base","model-select"]) document.getElementById(id).disabled = false;
  action.textContent = "Send";
  action.className = "primary";
  action.onclick = sendMessage;
  document.getElementById("compact-btn").disabled = false;
  const sb = document.getElementById("speed-badge");
  sb.textContent = statusText;
  sb.className = cls;
  refreshSuggestion();
  renderKvControls();
}

async function resolveApproval(approvalId, approved, cardEl) {
  const bar = cardEl.querySelector(".approval-bar");
  if (bar) bar.innerHTML = `<span class="pill ${approved ? "ok" : "warn"}">${approved ? "Approved — running..." : "Denied"}</span>`;
  cardEl.classList.remove("pending");
  await agentFetch("/api/approve", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ approval_id: approvalId, approved }),
  }).catch(() => {});
}

async function cancelRun() {
  const rid = activeRunId;
  if (rid && rid !== "compact") {
    await agentFetch("/api/cancel", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ run_id: rid }),
    }).catch(() => {});
  }
}

async function sendMessage() {
  if (slotBusy || activeRunId || checkingPdf) return;
  if (pdfLoading) {showToast("Wait for document extraction to finish.");return;}
  const inp = document.getElementById("user-input");
  const text = inp.value.trim();
  if (!text && !pendingImages.length && !pendingPdfs.length) return;

  if (!currentChatId) {
    const created = await createNewChat({ force: true });
    if (!created) return;
  }

  if (text.toLowerCase() === "/compact" && !pendingImages.length && !pendingPdfs.length) {
    inp.value = "";
    autoResizeInput();
    await compactChat();
    return;
  }

  let draft=null;
  if(pendingPdfs.length){
    const target=currentChatId;
    checkingPdf=true;
    clearTimeout(tokTimer);
    pdfTray.inert=true;
    inp.readOnly=true;
    renderPdfs();
    try {
      draft=await preparePdf(text);
      if(!draft || currentChatId!==target || activeRunId)return;
      clearPdfs();
    } catch(e){showToast(e.message,8500);return;}
    finally {
      checkingPdf=false;
      pdfTray.inert=false;
      inp.readOnly=false;
      renderPdfs();
      if(pendingPdfs.length)scheduleTokenCount(200);
    }
  }
  const attached = draft ? (draft.images||[]) : pendingImages.slice();
  pendingImages = [];
  renderImgTray();
  inp.value = "";
  autoResizeInput();

  const userMsg = { role: "user", content: draft ? draft.content : text };
  if (attached.length) userMsg.images = attached;
  const retry = transcript.querySelector('button[onclick="retryLastReply()"]');
  if (retry) {
    const idx = historyMessages.length-1;
    retry.textContent = "Rewind here";
    retry.setAttribute("onclick","rewindAfterAssistant("+idx+")");
  }
  historyMessages.push(userMsg);
  refreshSuggestion();

  const chat = document.getElementById("chat");
  if (historyMessages.length === 1) chat.innerHTML = "";
  chat.appendChild(makeUserCard(userMsg.content, false, attached, historyMessages.length - 1));
  scrollBottom(true);

  await launchAgentRun();
}

async function launchAgentRun() {
  if (!currentChatId) return;
  const suggestOn = replyToggle.checked;
  const extraSysRaw = document.getElementById("extra-sys").value;
  const extraSysLlm = extraSysRaw + (suggestOn ? "\n\n" + replyRule : "");

  setRunningControls("Starting...");

  try {
    const res = await agentFetch("/api/agent/run", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        detach: true,
        chat_id: currentChatId,
        workspace: currentWorkspace,
        api_base: document.getElementById("api-base").value.trim(),
        model: document.getElementById("model-select").value,
        approval_mode: document.getElementById("approval-mode").value,
        allow_outside_paths: document.getElementById("allow-outside").checked,
        web_enabled: document.getElementById("web-enabled").checked,
        auto_compact: document.getElementById("auto-compact").checked,
        auto_compact_pct: Math.max(50, Math.min(98, parseInt(document.getElementById("auto-compact-pct").value, 10) || 85)),
        auto_restore_kv: document.getElementById("auto-restore-kv").checked,
        suggest_reply: suggestOn,
        max_ctx: serverMaxCtx || 0,
        max_steps: parseInt(document.getElementById("max-steps").value || "20", 10),
        reasoning_mode: document.getElementById("reasoning-mode").value,
        temperature: Number.isFinite(parseFloat(document.getElementById("temp").value))
          ? parseFloat(document.getElementById("temp").value) : STUDIO_DEFAULTS.defaultTemp,
        extra_sys: extraSysRaw,
        extra_sys_llm: extraSysLlm,
        ...historyPayload("run"),
      }),
    });
    const data = await res.json().catch(() => ({}));
    if (res.status === 409) {
      showToast(data.error || "Another chat is currently running.", 4500);
      await fetchChatList();
      setIdleControls("Busy in another chat", "pill warn");
      return;
    }
    if (!res.ok || !data.run_id) {
      throw new Error(data.error || ("HTTP " + res.status));
    }
    if (data.title && currentChat) {
      currentChat.title = data.title;
      document.getElementById("active-title").textContent = data.title;
    }
    fetchChatList();
    await attachToRun(data.run_id, currentChatId);
  } catch (err) {
    showToast("Run failed: " + err.message, 4500);
    setIdleControls("Error", "pill err");
  }
}

async function attachToRun(runId, chatId) {
  detachStreamOnly();
  activeRunId = runId;
  activeStreamChatId = chatId;
  streamAbortCtrl = new AbortController();
  const myAbort = streamAbortCtrl;

  setRunningControls("Prefilling...");
  const chat = document.getElementById("chat");
  const speedBadge = document.getElementById("speed-badge");
  const suggestOn = replyToggle.checked;

  const boundary = document.createComment("live turn");
  chat.append(boundary);
  const baseCount = historyMessages.length;
  const scripts = scriptStream();
  let curStepCard = null;
  let curThinkBuf = "";
  let curContentBuf = "";
  let liveToolCards = {};
  let approvalCards = {};
  let finalStatusText = null;
  let completionNotice = "Agent finished";
  let finalStatusClass = "pill ok";

  function ensureStepCard(step) {
    if (!curStepCard) {
      curStepCard = document.createElement("div");
      curStepCard.className = "msg assistant";
      curStepCard.innerHTML = `<div class="msg-head"><span class="msg-role">Assistant • Step ${step}</span><span class="step-stat hint">Generating...</span></div>` +
        `<details class="think-box" style="display:none;" open><summary>Thinking...</summary><pre></pre></details>` +
        `<div class="msg-body"></div>`;
      chat.appendChild(curStepCard);
      curThinkBuf = "";
      curContentBuf = "";
    }
    return curStepCard;
  }

  try {
    const res = await agentFetch(`/api/agent/stream?run_id=${encodeURIComponent(runId)}&after=0&brief=1`, {
      signal: myAbort.signal,
    });
    if (!res.ok) throw new Error("Stream HTTP " + res.status);

    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buf = "";

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      if (currentChatId !== chatId || myAbort.signal.aborted) break;
      buf += decoder.decode(value, { stream: true });
      const parts = buf.split("\n\n");
      buf = parts.pop() || "";

      let dirtyThink = false;
      let dirtyContent = false;
      let dirtyStep = 0;

      function flushDeltas() {
        if (!curStepCard) { dirtyThink = false; dirtyContent = false; return; }
        if (dirtyThink) {
          const tb = curStepCard.querySelector(".think-box");
          const pre = tb.querySelector("pre");
          const wasHidden = tb.style.display === "none";
          const stick = wasHidden || (pre.scrollHeight - pre.scrollTop - pre.clientHeight) < 72;
          tb.style.display = "block";
          pre.textContent = curThinkBuf;
          const words = curThinkBuf.trim() ? curThinkBuf.trim().split(/\s+/).length : 0;
          tb.querySelector("summary").textContent = `Thinking... • ${words} words`;
          if (stick) pre.scrollTop = pre.scrollHeight;
          curStepCard.querySelector(".step-stat").textContent = "Thinking...";
          speedBadge.textContent = `Step ${dirtyStep} • Thinking...`;
          dirtyThink = false;
        }
        if (dirtyContent) {
          curStepCard.querySelector(".msg-body").innerHTML = renderMarkdown(splitSuggestion(curContentBuf, suggestOn, true).body);
          curStepCard.querySelector(".step-stat").textContent = "Writing...";
          speedBadge.textContent = `Step ${dirtyStep} • Writing...`;
          dirtyContent = false;
        }
      }

      for (const part of parts) {
        const line = part.split("\n").find(l => l.startsWith("data:"));
        if (!line) continue;
        let ev;
        try { ev = JSON.parse(line.slice(5).trim()); } catch { continue; }

        if (ev.type === "think_delta") {
          ensureStepCard(ev.step);
          curThinkBuf += ev.delta;
          dirtyThink = true;
          dirtyStep = ev.step;
          continue;
        }
        if (ev.type === "content_delta") {
          ensureStepCard(ev.step);
          curContentBuf += ev.delta;
          dirtyContent = true;
          dirtyStep = ev.step;
          continue;
        }

        flushDeltas();
        if (ev.type === "script_delta") {
          const card = ensureStepCard(ev.step);
          const action = ev.name === "run_command" ? "Drafting command" : ev.name === "edit_file" ? "Drafting edit" : "Writing file";
          card.querySelector(".step-stat").textContent = action + "…";
          speedBadge.textContent = "Step " + ev.step + " • " + action + "…";
          scripts.append(card, ev);
          continue;
        }

        window.LocalAgent.dispatch("step", ev);
        const eventTime = answerTime({completed_at: ev.event_at});
        if (ev.type === "kv_restore_start") {
          speedBadge.textContent = `Restoring KV (${fmtTokens(ev.tokens)})...`;
          speedBadge.className = "pill accent";
          const div = document.createElement("div");
          div.className = "tool-card";
          div.innerHTML = `<div class="tool-head"><span class="tool-title">KV Restore${eventTime}<span class="tool-target">• ${esc(ev.filename)}</span></span><span class="pill accent">Restoring...</span></div>`;
          chat.appendChild(div);
          liveToolCards["__kv_restore"] = div;
          scrollBottom();
        } else if (ev.type === "kv_restore_done") {
          const div = document.createElement("div");
          div.className = "tool-card";
          div.innerHTML = `<div class="tool-head"><span class="tool-title">KV Restored${eventTime}<span class="tool-target">• ${esc(ev.filename)}</span></span><span class="pill ok">${(ev.tokens || 0).toLocaleString()} tok in ${ev.elapsed_s}s</span></div>`;
          const old = liveToolCards["__kv_restore"];
          if (old && old.parentNode) old.parentNode.replaceChild(div, old);
          else chat.appendChild(div);
          lastCachedTokens = ev.tokens || null;
          scrollBottom();
        } else if (ev.type === "compact_progress") {
          speedBadge.textContent = compactStatus(ev);
          const hint = liveToolCards["__autocompact_" + ev.step]?.querySelector(".hint");
          if (hint) hint.textContent = speedBadge.textContent;
        } else if (ev.type === "auto_compact_start") {
          speedBadge.textContent = `Auto-compacting (${ev.pct}%)...`;
          speedBadge.className = "pill warn";
          const div = document.createElement("div");
          div.className = "tool-card pending";
          div.innerHTML = `<div class="tool-head"><span class="tool-title">Auto-Compacting Context${eventTime}</span><span class="pill warn">${ev.tokens.toLocaleString()} (${ev.pct}%)</span></div>` +
            `<div class="tool-body"><span class="hint">Reached ${ev.threshold_pct}% threshold — summarizing prior history...</span></div>`;
          chat.appendChild(div);
          liveToolCards["__autocompact_" + ev.step] = div;
          scrollBottom();
        } else if (ev.type === "auto_compact_done") {
          const saved = Math.max(0, (ev.tokens_before || 0) - (ev.tokens_after || 0));
          const doneDiv = document.createElement("div");
          doneDiv.className = "tool-card";
          doneDiv.innerHTML = `<div class="tool-head"><span class="tool-title">Auto-Compacted Context${eventTime}</span><span class="pill ok">-${fmtTokens(saved)} tok (${ev.elapsed_s}s)</span></div>` +
            `<div class="tool-body"><details class="think-box"><summary>${ev.tokens_before.toLocaleString()} → ${ev.tokens_after.toLocaleString()} tok</summary><div class="msg-body" style="margin-top:8px;">${renderMarkdown(ev.summary || "")}</div></details></div>`;
          const oldCard = liveToolCards["__autocompact_" + ev.step];
          if (oldCard && oldCard.parentNode) oldCard.parentNode.replaceChild(doneDiv, oldCard);
          else chat.appendChild(doneDiv);
          lastCachedTokens = null;
          lastExactTokens = ev.tokens_after;
          renderCtxBadge(ev.tokens_after, !!ev.exact, ev.method || "", null);
          scrollBottom();
        } else if (ev.type === "note") {
          const noteDiv = document.createElement("div");
          noteDiv.className = "tool-card";
          noteDiv.innerHTML = `<div class="tool-head"><span class="tool-title">Note${eventTime}</span><span class="pill warn">Info</span></div><div class="tool-body"><span class="hint">${esc(ev.message || "")}</span></div>`;
          chat.appendChild(noteDiv);
          if (String(ev.message || "").includes("max_steps")) {
            finalStatusText = "Max steps reached";
          completionNotice = "Agent reached the step limit";
            finalStatusClass = "pill warn";
          }
          scrollBottom();
        } else if (ev.type === "live_context") {
          ++tokReqSeq;
          lastExactTokens = ev.tokens;
          renderCtxBadge(ev.tokens, true, "server_usage", lastCachedTokens);
        } else if (ev.type === "step_start") {
          ++tokReqSeq;
          curStepCard = null;
          speedBadge.textContent = `Step ${ev.step}/${ev.max_steps === 0 ? "∞" : ev.max_steps} • Prefilling...`;
          speedBadge.className = "pill warn";
        } else if (ev.type === "prefill") {
          const pct = Math.floor(100 * ev.done / ev.total);
          speedBadge.textContent = "Step " + ev.step + " • " + ev.pps.toFixed(1) + " pp/s • " + pct + "%";
          speedBadge.className = "pill warn";
          ensureStepCard(ev.step).querySelector(".step-stat").textContent =
            "Prefilling • " + ev.done.toLocaleString() + " / " + ev.total.toLocaleString() + " new tokens";
        } else if (ev.type === "step_llm_done") {
          const card = ensureStepCard(ev.step);
          if (ev.think) {
            const tb = card.querySelector(".think-box");
            tb.style.display = "block";
            tb.open = false;
            tb.querySelector("summary").textContent = `Thinking • ${ev.think.trim().split(/\s+/).length} words`;
            tb.querySelector("pre").textContent = ev.think;
          }
          if (ev.content) {
            card.querySelector(".msg-body").innerHTML = renderMarkdown(splitSuggestion(ev.content, suggestOn).body);
          } else if (ev.tool_calls && ev.tool_calls.length) {
            card.querySelector(".msg-body").innerHTML = `<span class="hint">Running ${ev.tool_calls.map(t => `<code>${esc(t.function.name)}</code>`).join(", ")}...</span>`;
          }
          if (ev.stats) {
            card.querySelector(".msg-role").insertAdjacentHTML("beforeend", answerTime(ev.stats));
            const pTxt = promptStats(ev.stats);
            card.querySelector(".step-stat").textContent = `${ev.stats.tps} tok/s • TTFT ${ev.stats.ttft_s}s${pTxt}`;
            finalStatusText = `${ev.stats.tps} tok/s`;
            finalStatusClass = "pill ok";
            speedBadge.textContent = finalStatusText;
            speedBadge.className = finalStatusClass;
            if (ev.stats.cached_tokens != null) lastCachedTokens = ev.stats.cached_tokens;
            if (ev.stats.total_tokens || ev.stats.prompt_tokens) {
              ++tokReqSeq;
              const tokShown = ev.stats.total_tokens || ev.stats.prompt_tokens;
              lastExactTokens = tokShown;
              renderCtxBadge(tokShown, true, "server_usage", lastCachedTokens);
            }
          }
          scripts.finish(card, ev.tool_calls);
          decorateCard(card, "assistant", {idx: -1, content: ev.content, stats: ev.stats, live: true});
          curStepCard = null;
          scrollBottom();
        } else if (ev.type === "approval_needed") {
          const info = describeToolCall(ev.name, ev.args);
          speedBadge.textContent = `Approval: ${info.verb}`;
          speedBadge.className = "pill warn";
          const tc = document.createElement("div");
          tc.className = "tool-card pending";
          const isDiff = ev.name === "edit_file" || ev.name === "write_file";
          tc.innerHTML = `<div class="tool-head"><span class="tool-title"><span class="tool-verb ${info.cls}">${esc(info.verb)}</span>${info.target ? `<span class="tool-target">${esc(info.target)}</span>` : ""}</span>${eventTime}<span class="pill warn">Approval needed</span></div>` +
            `<div class="tool-body"><pre class="tool-pre">${isDiff ? renderDiffText(ev.preview) : esc(ev.preview)}</pre></div>` +
            `<div class="approval-bar"><span class="hint">Review change before executing.</span>` +
            `<div class="row"><button class="sm ok btn-yes">Approve</button><button class="sm danger btn-no">Deny</button></div></div>`;
          tc.querySelector(".btn-yes").onclick = () => resolveApproval(ev.approval_id, true, tc);
          tc.querySelector(".btn-no").onclick = () => resolveApproval(ev.approval_id, false, tc);
          chat.appendChild(tc);
          liveToolCards[ev.tool_call_id] = tc;
          approvalCards[ev.approval_id] = tc;
          scrollBottom();
        } else if (ev.type === "approval_resolved") {
          const tc = approvalCards[ev.approval_id] || liveToolCards[ev.tool_call_id];
          if (tc) {
            const bar = tc.querySelector(".approval-bar");
            if (bar) bar.innerHTML = `<span class="pill ${ev.approved ? "ok" : "warn"}">${ev.approved ? "Approved — running..." : "Denied"}</span>`;
            tc.classList.remove("pending");
          }
        } else if (ev.type === "tool_start") {
          const info = describeToolCall(ev.name, ev.args);
          speedBadge.textContent = `${info.verb}${info.target ? ": " + info.target.slice(0, 26) : ""}...`;
          speedBadge.className = "pill accent";
          let tc = liveToolCards[ev.tool_call_id];
          if (tc) tc.remove();
          {
            const targetHtml = info.url
              ? `<span class="tool-target"><a href="${esc(info.url)}" target="_blank" rel="noopener noreferrer">${esc(info.target)}</a></span>`
              : (info.target ? `<span class="tool-target">${esc(info.target)}</span>` : "");
            const subHtml = info.sub ? `<span class="tool-sub">${esc(info.sub)}</span>` : "";
            tc = document.createElement("div");
            tc.className = "tool-card";
            tc.innerHTML = `<div class="tool-head"><span class="tool-title"><span class="tool-verb ${info.cls}">${esc(info.verb)}</span>${targetHtml}${subHtml}</span>${eventTime}<span class="pill accent">Running...</span></div>` +
              `<div class="tool-body"><pre class="tool-pre">${esc(JSON.stringify(ev.args, null, 2))}</pre></div>`;
            chat.appendChild(tc);
            liveToolCards[ev.tool_call_id] = tc;
          }
          scrollBottom();
        } else if (ev.type === "tool_result") {
          const fresh = makeToolResultCard(ev.name, ev.output, ev.ok, ev.denied, ev.args, ev.stats, ev.images);
          const old = liveToolCards[ev.tool_call_id];
          if (old && old.parentNode) old.parentNode.replaceChild(fresh, old);
          else chat.appendChild(fresh);
          if (ev.ok && (ev.name === "write_file" || ev.name === "edit_file" || ev.name === "run_command")) {
            refreshFiles(currentTreePath);
          }
          scrollBottom();
        } else if (ev.type === "cancelled") {
          finalStatusText = "Stopped";
          completionNotice = "Agent stopped";
          finalStatusClass = "pill warn";
        } else if (ev.type === "error") {
          const errDiv = document.createElement("div");
          errDiv.className = "tool-card err";
          errDiv.innerHTML = `<div class="tool-head"><span class="tool-title">Error${eventTime}</span><span class="pill err">Failed</span></div>` +
            `<div class="tool-body"><pre class="tool-pre">${esc(ev.message)}</pre></div>`;
          chat.appendChild(errDiv);
          finalStatusText = "Error";
          completionNotice = "Agent finished with an error";
          finalStatusClass = "pill err";
          scrollBottom();
        } else if (ev.type === "run_done") {
          showToast(completionNotice, 4500);
          // Reload canonical saved chat from disk so every message, title, and KV state is synced
          if (currentChatId === chatId) {
            activeRunId = null;
            streamAbortCtrl = null;
            try {
              await finishTurn(chatId, boundary, baseCount, ev.replaced);
            } catch (e) { showToast(e.message); }
            if (currentChatId !== chatId) return;
            setIdleControls(finalStatusText || "Done", finalStatusClass);
            scheduleTokenCount(120);
            fetchChatList();
          }
        }
      }
      if (dirtyThink || dirtyContent) {
        flushDeltas();
        scrollBottom();
      }
    }
  } catch (err) {
    if (err.name !== "AbortError" && currentChatId === chatId) {
      showToast("Stream disconnected: " + err.message, 3500);
      setIdleControls("Disconnected", "pill warn");
    }
  } finally {
    scripts.finish();
    if (activeRunId === runId && currentChatId === chatId && !myAbort.signal.aborted) {
      activeRunId = null;
      streamAbortCtrl = null;
      setIdleControls(finalStatusText || "Idle", finalStatusClass);
      fetchChatList();
    }
  }
}

// ===================== EXPORT / IMPORT =====================

async function exportSession() {
  const cid = currentChatId;
  let messages = historyMessages;
  if (page) {
    try { messages = (await readHistory(cid)).messages; }
    catch (e) { showToast(e.message); return; }
    if (cid !== currentChatId) return;
  }
  const name = (currentChat?.title || "local_agent_chat").replace(/[^a-z0-9_-]+/gi, "_").slice(0, 48);
  const blob = new Blob([JSON.stringify({
    title: currentChat?.title || "Chat",
    workspace: currentWorkspace,
    reasoning_mode: document.getElementById("reasoning-mode").value,
    temperature: parseFloat(document.getElementById("temp").value),
    extra_sys: document.getElementById("extra-sys").value,
    messages,
  }, null, 2)], { type: "application/json" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = `${name}.json`;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 15000);
}

function importSessionFile(ev) {
  const f = ev.target.files[0];
  if (!f) return;
  const r = new FileReader();
  r.onload = async e => {
    try {
      const obj = JSON.parse(e.target.result);
      if (!Array.isArray(obj.messages)) throw new Error("JSON has no 'messages' array.");
      const res = await agentFetch("/api/chats/import", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(obj),
      });
      const chat = await res.json();
      if (!res.ok) throw new Error(chat.error || "Import failed");
      await fetchChatList();
      await applyLoadedChat(chat, true);
      showToast(`Imported "${chat.title}".`);
    } catch (err) {
      showToast("Import failed: " + err.message, 4000);
    }
  };
  r.readAsText(f);
  ev.target.value = "";
}

// ===================== INPUT EVENTS =====================

const inputEl = document.getElementById("user-input");
inputEl.addEventListener("input", () => {
  if(pendingPdfs.length)scheduleTokenCount(650);
  autoResizeInput();
  refreshSuggestion();
});
inputEl.addEventListener("keydown", e => {
  const enterSends = document.getElementById("enter-to-send").checked;
  if (e.key === "Enter") {
    if (e.ctrlKey || e.metaKey || (enterSends && !e.shiftKey)) {
      e.preventDefault();
      sendMessage();
    }
  }
});
inputEl.addEventListener("paste", e => {
  const items = e.clipboardData?.items;
  if (!items) return;
  const imgFiles = [];
  for (const item of items) {
    if (item.type && item.type.startsWith("image/")) {
      const f = item.getAsFile();
      if (f) imgFiles.push(f);
    }
  }
  if (imgFiles.length) { e.preventDefault(); handleImageFiles(imgFiles); }
});

const composerCard = document.getElementById("composer-card");
async function handleDroppedFiles(fileList) {
  if(checkingPdf || pdfLoading){showToast("Please finish the current document first.");return;}
  const files = Array.from(fileList || []);
  const chatAtDrop = currentChatId;
  const images = [];
  const textBlocks = [];
  const skipped = [];
  let remainingBytes = 128 * 1024;
  for (const file of files) {
    try {
      if (/\.(docx|xlsx|pptx)$/i.test(file.name)) {
        await loadOffice(file,chatAtDrop);
      } else if (file.type === "application/pdf" || /\.pdf$/i.test(file.name)) {
        await loadPdf(file,chatAtDrop);
      } else if (file.type.startsWith("image/") || /\.(png|jpe?g|webp|gif|bmp|avif)$/i.test(file.name)) {
        images.push(await resizeImageFile(file, 1600));
      } else {
        if (file.size > remainingBytes) throw new Error("text limit");
        const content = new TextDecoder("utf-8", {fatal:true}).decode(await file.arrayBuffer());
        if (/[\x00-\x08\x0E-\x1F]/.test(content)) throw new Error("binary file");
        remainingBytes -= file.size;
        textBlocks.push("Attached file " + JSON.stringify(file.name) + "\n" + content + "\nEnd of attached file");
      }
    } catch (e) {
      skipped.push(file.name + ": " + (e.name==="PasswordException" ? "Use an unlocked PDF" : e.message));
    }
  }
  if (currentChatId !== chatAtDrop) {
    showToast("Chat changed while reading attachments. Drop them again in the intended chat.");
    return;
  }
  if (textBlocks.length) {
    inputEl.value += (inputEl.value ? "\n\n" : "") + textBlocks.join("\n\n");
    inputEl.dispatchEvent(new Event("input", {bubbles:true}));
  }
  pendingImages.push(...images);
  renderImgTray();
  if (skipped.length) showToast("Skipped " + skipped.join(", ") + ".", 9000);
}
function isFileDrag(event) {
  return Array.from(event.dataTransfer?.types || []).includes("Files");
}
window.addEventListener("dragover", event => {
  if (!isFileDrag(event)) return;
  event.preventDefault();
  event.dataTransfer.dropEffect = "copy";
  composerCard.classList.add("drag-over");
});
window.addEventListener("dragleave", event => {
  if (!event.relatedTarget) composerCard.classList.remove("drag-over");
});
window.addEventListener("drop", event => {
  if (!isFileDrag(event) && !event.dataTransfer?.files?.length) return;
  event.preventDefault();
  composerCard.classList.remove("drag-over");
  handleDroppedFiles(event.dataTransfer.files);
});

document.addEventListener("keydown", e => {
  if (e.key === "Escape") {
    closeModal();
    closeLightbox();
    closeDeleteModal();
  }
});

// ===================== INIT & MIGRATION =====================

async function migrateBrowserLegacyIfNeeded() {
  try {
    if (localStorage.getItem(LEGACY_STORAGE_KEY + ":migrated") === "1") return null;
    const raw = localStorage.getItem(LEGACY_STORAGE_KEY);
    if (!raw) return null;
    const obj = JSON.parse(raw);
    if (!Array.isArray(obj.messages) || !obj.messages.length) return null;
    const res = await agentFetch("/api/chats/import", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(obj),
    });
    if (res.ok) {
      localStorage.setItem(LEGACY_STORAGE_KEY + ":migrated", "1");
      const chat = await res.json();
      showToast("Migrated your previous browser session to disk chat history.");
      return chat;
    }
  } catch {}
  return null;
}

async function initApp(initialConfig) {

  const prefs = loadUiPrefs();
  if (prefs.leftCollapsed) toggleLeftRail(false);
  if (prefs.rightCollapsed === true || (prefs.rightCollapsed === undefined && window.innerWidth < 1140)) {
    toggleRightRail(false);
  }
  if (prefs.inspectorTab) selectInspectorTab(prefs.inspectorTab);
  if (prefs.groupMode) {
    groupMode = prefs.groupMode;
    document.getElementById("grp-date").classList.toggle("active", groupMode === "date");
    document.getElementById("grp-ws").classList.toggle("active", groupMode === "workspace");
  }
  replyToggle.checked = !!prefs.suggestReply;

  // Populate initial default model option before ping completes
  const sel = document.getElementById("model-select");
  sel.innerHTML = `<option value="${esc(STUDIO_DEFAULTS.defaultModel)}">${esc(STUDIO_DEFAULTS.defaultModel)}</option>`;
  document.getElementById("reasoning-mode").value = STUDIO_DEFAULTS.defaultThinking;
  document.getElementById("temp").value = STUDIO_DEFAULTS.defaultTemp;

  try {
    const cfg = initialConfig;
    appConfig = cfg;
    for(const [k,v] of Object.entries(cfg.limits||{}))document.getElementById("limit-"+k).value=v;
    document.getElementById("backend-kind").value = cfg.backend || "polystrata";
    if (cfg.shell === "Linux Bash") {
      document.getElementById("ws-input").placeholder = "/home/user/project";
    } else if (cfg.scratch_base) {
      STUDIO_DEFAULTS.scratchBase = cfg.scratch_base;
      setupQuickWorkspaces();
    }
    applyBackendMode();
    currentWorkspace = cfg.workspace || "";
    document.getElementById("ws-input").value = currentWorkspace;
    document.getElementById("api-base").value = cfg.api_base || "http://127.0.0.1:8080/v1";
    document.getElementById("approval-mode").value = cfg.approval_mode || "ask_write";
    document.getElementById("allow-outside").checked = !!cfg.allow_outside_paths;
    document.getElementById("web-enabled").checked = !!cfg.web_enabled;
    document.getElementById("auto-compact").checked = cfg.auto_compact !== false;
    document.getElementById("auto-compact-pct").value = cfg.auto_compact_pct || 85;
    document.getElementById("auto-restore-kv").checked = cfg.auto_restore_kv !== false;
    document.getElementById("enter-to-send").checked = cfg.enter_to_send !== false;
    document.getElementById("max-steps").value = cfg.max_steps ?? 20;
    syncCapabilityBadges();
    updateInputPlaceholder();
    updateWorkspacePill();
  } catch {}

  if (new URLSearchParams(location.search).has("resume")) {
    try { history.replaceState(null, "", location.pathname + location.hash); } catch {}
  }

  let listData = await fetchChatList();
  let initialId = "";
  const hashM = /#chat=(chat_[a-zA-Z0-9_-]+)/.exec(location.hash || "");
  if (hashM) initialId = hashM[1];

  if (!chatList.length) {
    const migrated = await migrateBrowserLegacyIfNeeded();
    if (migrated) {
      await fetchChatList();
      initialId = migrated.id;
    }
  }

  // Prefer any chat currently running in the background if no hash was given
  if (!initialId && Object.keys(activeRunsMap).length) {
    initialId = Object.keys(activeRunsMap)[0];
  }
  if (!initialId && listData?.last_chat_id && chatList.some(c => c.id === listData.last_chat_id)) {
    initialId = listData.last_chat_id;
  }
  if (!initialId && chatList.length) {
    initialId = chatList[0].id;
  }

  if (initialId && chatList.some(c => c.id === initialId)) {
    await selectChat(initialId);
  } else {
    await createNewChat({ force: true });
  }

  await checkBackend();
  refreshLegacySaves();
}

// Supported custom UI API. Keep extension state out of the model's messages.
const uiListeners = new Map();
function uiWarning(message) {
  const box = document.getElementById("ui-warning");
  box.textContent = message;
  box.hidden = false;
}
function extensionError(error) {
  console.error("Local Agent customization", error);
  uiWarning("Custom UI error. Check custom/extensions.js or reload with /?stock=1 for the default interface.");
}
window.LocalAgent = Object.freeze({
  version: 1,
  on(name, callback) {
    if (typeof callback !== "function") throw new TypeError("Expected a callback");
    if (!uiListeners.has(name)) uiListeners.set(name, new Set());
    const set = uiListeners.get(name);
    set.add(callback);
    return () => set.delete(callback);
  },
  dispatch(name, detail) {
    for (const fn of uiListeners.get(name) || []) {
      try { Promise.resolve(fn(detail)).catch(extensionError); }
      catch (err) { extensionError(err); }
    }
  },
  addButton(label, callback) {
    const button = document.createElement("button");
    button.className = "sm custom-action";
    button.textContent = label;
    button.addEventListener("click", () => {
      try { Promise.resolve(callback()).catch(extensionError); }
      catch (err) { extensionError(err); }
    });
    document.querySelector("#topbar .tb-right").prepend(button);
    return button;
  },
  toast(text) { showToast(String(text)); }
});

async function bootStudio() {
  const response = await agentFetch("/api/config", {cache: "no-store"});
  if (!response.ok) throw new Error("Cannot read Local Agent settings");
  const cfg = await response.json();
  if (cfg.ui_api !== LocalAgent.version) {
    uiWarning("Local Agent UI and backend versions differ. Extract the full update and restart Local Agent.");
    return;
  }
  STUDIO_DEFAULTS.defaultTemp = cfg.default_temperature;
  STUDIO_DEFAULTS.defaultThinking = cfg.default_thinking;
  if (!new URLSearchParams(location.search).has("stock")) {
    try { await import("/custom/extensions.js"); }
    catch (err) { extensionError(err); }
  }
  await initApp(cfg);
  LocalAgent.dispatch("ready", {version: LocalAgent.version});
}
bootStudio().catch(error => {
  console.error(error);
  uiWarning("Local Agent could not start. Check the server and try /?stock=1 with the default UI.");
});
