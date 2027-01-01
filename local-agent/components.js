// Shared renderers. Personal overrides belong in custom/extensions.js.
function decorateCard(element, kind, details) {
  element.dataset.agentCard = kind;
  window.LocalAgent.dispatch("card", {kind, element, ...details});
  return element;
}

const imageJobs = new WeakMap();
const imageObserver = new IntersectionObserver(entries => {
  for (const {target, isIntersecting} of entries) {
    if (!isIntersecting) continue;
    imageObserver.unobserve(target);
    imageJobs.get(target)?.();
  }
}, {root:document.getElementById("chat"), rootMargin:"300px"});

function lazyImage(img, im, idx) {
  imageJobs.set(img, async () => {
    if (!img.isConnected) return;
    try {
      const url = im.dataUrl || (await detail(idx,{image:im.imageIndex})).dataUrl;
      if (/^data:image\/(png|jpe?g|gif|webp|bmp|avif);base64,/i.test(url)) img.src = url;
      else img.alt = "Unsupported image";
    } catch (e) { img.alt = e.message; }
  });
  imageObserver.observe(img);
}

async function renderSteps(target, list, first, end) {
  if (target.dataset.loaded) return;
  target.dataset.loaded = "1";
  try {
    const rows = page ? (await detail(first,{end})).messages : list.slice(first,end);
    if (page && !target.isConnected) return;
    target.replaceChildren();
    const args = new Map();
    rows.forEach((m, j) => {
      if (m.role === "assistant") {
        for (const tc of m.tool_calls || []) {
          const raw = tc.function?.arguments;
          try { args.set(tc.id, typeof raw === "string" ? JSON.parse(raw) : raw); } catch {}
        }
        target.append(makeAssistantCard(m.content,m.think,m.stats,m.tool_calls,first+j,false,false));
      } else if (m.role === "tool") {
        const input = m.args && Object.keys(m.args).length ? m.args : args.get(m.tool_call_id);
        target.append(makeToolResultCard(m.name || "tool",m.content,m.ok !== false,m.denied,input,m.stats,m.images));
      }
    });
  } catch (e) {
    delete target.dataset.loaded;
    const retry = document.createElement("button");
    retry.textContent = "Retry loading steps";
    retry.onclick = () => renderSteps(target,list,first,end);
    target.replaceChildren(e.message,retry);
  }
}

function renderHistory(overrideMsgs = null, mode="reset", from=page?.start || 0, end=null) {
  refreshSuggestion();
  const list = overrideMsgs || historyMessages;
  const root = document.getElementById("chat");
  const chat = document.createDocumentFragment();
  if (mode === "reset") imageObserver.disconnect();
  if (!list.length) {
    const modelName = document.getElementById("model-select").value || STUDIO_DEFAULTS.defaultModel;
    const wsName = currentWorkspace.split(/[\\/]/).filter(Boolean).pop() || currentWorkspace || "workspace";
    root.innerHTML = `
      <div class="empty-hero">
        <div class="hero-icon">
          <svg class="ic" style="width:22px;height:22px;" viewBox="0 0 24 24"><polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2"/></svg>
        </div>
        <h2>PolyStrata Local Agent</h2>
        <p>Ask questions, inspect files, edit code with diff approvals, or run commands locally. Every turn auto-saves to disk.</p>
        <div class="row" style="flex-wrap:wrap; justify-content:center;">
          <span class="pill accent">${esc(modelName)}</span>
          <span class="pill">${esc(wsName)}</span>
        </div>
        <div class="starter-grid">
          <button class="starter-card" onclick="fillPrompt('Explore the active workspace with list_dir and summarize the project structure.')">
            <strong>Inspect workspace</strong>
            <span>Map out files and architecture in the active folder.</span>
          </button>
          <button class="starter-card" onclick="fillPrompt('Search the workspace for TODO or FIXME comments and summarize what needs attention.')">
            <strong>Find TODOs</strong>
            <span>Scan the codebase for open tasks and fixmes.</span>
          </button>
          <button class="starter-card" onclick="fillPrompt('Create a small Python script hello_test.py that prints system info, then run it with run_command to verify.')">
            <strong>Smoke-test tools</strong>
            <span>Verify file creation and shell command execution.</span>
          </button>
        </div>
      </div>`;
    updateJump(); return;
  }

  let first = -1, steps = 0, failures = 0;
  function flushSteps(completed, until) {
    if (first < 0) return;
    const begin = first;
    const target = document.createElement("div");
    target.className = "step-list";
    const load = () => renderSteps(target,list,begin,until);
    if (completed) {
      const group = document.createElement("details");
      group.className = "step-history";
      group.open = !collapseSteps.checked;
      const label = document.createElement("summary");
      const n = steps || until-begin;
      label.textContent = n + (n === 1 ? " step" : " steps") +
        (failures ? " · " + failures + " failed or denied" : "");
      group.append(label, target);
      group.ontoggle = () => { if (group.open) load(); };
      chat.appendChild(group);
    } else {
      target.classList.add("unfinished");
      chat.append(target);
      load();
    }
    first = -1;
    steps = failures = 0;
  }
  const lastIdx = list.length - 1;
  end ??= list.length;
  for (let idx=from; idx<end; idx++) {
    const m = list[idx];
    if (!m) continue;
    if (m.role === "user") {
      flushSteps(false,idx);
      for (const [archive,cp] of (m.checkpoints || []).entries()) {
        const panel = document.createElement("details");
        panel.className = "tool-card";
        const title = document.createElement("summary");
        title.className = "tool-head";
        title.textContent = "▸ Previous conversation · " + (cp.count ?? cp.messages.length) + " messages · " + fmtTokens(cp.tokens) + " tokens";
        panel.append(title);
        panel.addEventListener("toggle", async () => {
          if (!panel.open || panel.childElementCount > 1) return;
          if (panel.dataset.loading) return;
          panel.dataset.loading = "1";
          let archived;
          try { archived = cp.messages || (await detail(idx,{archive})).messages; }
          catch (e) { showToast(e.message); return; }
          finally { delete panel.dataset.loading; }
          for (const old of archived) {
            const row = document.createElement("details");
            row.className = "tool-body";
            const head = document.createElement("summary");
            head.textContent = old.role + " · " + String(old.content || old.name || "").slice(0,100);
            const body = document.createElement("div");
            body.style.cssText = "white-space:pre-wrap;overflow-wrap:anywhere";
            body.textContent = [old.think,old.content,old.tool_calls && JSON.stringify(old.tool_calls,null,2)].filter(Boolean).join("\n\n");
            row.append(head,body);
            panel.append(row);
          }
        });
        chat.append(panel);
      }
      chat.appendChild(makeUserCard(m.content, !!m.compacted, m.images || [], idx));
    } else if (m.role === "assistant") {
      const isFinalTurn = idx === lastIdx && (!m.tool_calls || !m.tool_calls.length);
      const canRewindAfter = (!m.tool_calls || !m.tool_calls.length) && idx < lastIdx;
      if (m.tool_calls?.length) {
        steps++;
        if (first < 0) first = idx;
      } else {
        flushSteps(!!String(m.content || "").trim(),idx);
        chat.appendChild(makeAssistantCard(m.content,m.think,m.stats,m.tool_calls,idx,isFinalTurn,canRewindAfter));
      }
    } else if (m.role === "tool") {
      if (m.ok === false || m.denied) failures++;
      if (first < 0) first = idx;
    }
  }
  flushSteps(false,end);
  if (mode === "prepend") root.prepend(chat);
  else if (mode === "append") root.append(chat);
  else root.replaceChildren(chat);
  if (mode !== "append") olderButton();
  if (mode === "reset") scrollBottom(true);
  else updateJump();
}

function makeUserCard(content, compacted = false, images = [], idx = -1) {
  const el = document.createElement("div");
  if (compacted || String(content || "").startsWith("[COMPACTED CONTEXT SUMMARY")) {
    el.className = "msg compacted-msg";
    const firstNl = String(content).indexOf("\n\n");
    const head = firstNl !== -1 ? content.slice(0, firstNl) : "Compacted Context Summary";
    const body = firstNl !== -1 ? content.slice(firstNl + 2) : content;
    const actions = idx >= 0 && !activeRunId && !historyMessages[idx]?.checkpoints
      ? `<div class="msg-actions"><button onclick="rewindToUser(${idx})">Rewind</button></div>`
      : "";
    el.innerHTML = `<div class="msg-head"><span class="msg-role">Compacted Context</span>${actions}</div>` +
      `<details class="think-box" open><summary>${esc(head)}</summary><div class="msg-body" style="margin-top:8px;">${renderMarkdown(body)}</div></details>`;
    return decorateCard(el, "user", { idx, content });
  }

  el.className = "msg user" + (editingMsgIdx === idx ? " editing" : "");
  let imgsHtml = "";
  const pdfAt = String(content||"").search(/(?:^|\n\n)\[(?:PDF|Office) 1: "/);
  const pdfHistory = pdfAt >= 0 && (content.includes("[End PDF 1]") || content.includes("[End Office 1]"));
  const originals = images || [];
  if (pdfHistory) images = originals.filter(im=>!im.pdfMarker);
  if (Array.isArray(images) && images.length) {
    imgsHtml = `<div class="msg-imgs">` + images.map(im =>
      `<img loading="lazy" alt="${esc(im.name || 'image')}" title="${esc(im.name || 'image')}" onclick="openLightbox(this.src)">`
    ).join("") + `</div>`;
  }

  if (editingMsgIdx === idx && idx >= 0) {
    el.innerHTML = `<div class="msg-head"><span class="msg-role">Editing prompt</span></div>${imgsHtml}` +
      `<div class="edit-box"><textarea id="inline-edit-ta"></textarea>` +
      `<div class="row" style="justify-content:flex-end;">` +
      `<button class="sm" onclick="cancelEditUser()">Cancel</button>` +
      `<button class="sm primary" onclick="commitEditUser(${idx})">Save &amp; Regenerate</button></div></div>`;
    const ta = el.querySelector("#inline-edit-ta");
    ta.value = content || "";
    ta.addEventListener("keydown", e => {
      if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); commitEditUser(idx); }
      if (e.key === "Escape") { e.preventDefault(); cancelEditUser(); }
    });
    setTimeout(() => { ta.focus(); ta.setSelectionRange(ta.value.length, ta.value.length); }, 0);
    return decorateCard(el, "user", { idx, content });
  }

  const actions = idx >= 0 && !activeRunId
    ? `<div class="msg-actions">` +
      `<button onclick="copyText(historyMessages[${idx}]?.content || '', this)">Copy</button>` +
      `<button onclick="startEditUser(${idx})">Edit</button>` +
      `<button onclick="rewindToUser(${idx})">Rewind</button>` +
      `</div>`
    : "";
  el.innerHTML = `<div class="msg-head"><span class="msg-role">You</span>${actions}</div>${imgsHtml}<div class="msg-body">${renderMarkdown(pdfHistory ? content.slice(0,pdfAt) : content)}</div>`;
  el.querySelectorAll(".msg-imgs img").forEach((img,j) => lazyImage(img,images[j],idx));
  if (pdfHistory) {
    const details=document.createElement("details");
    details.className="pdf-history";
    const title=document.createElement("summary");
    title.textContent=content.slice(pdfAt).trimStart().split("\n",1)[0];
    details.append(title);
    let rendered=false;
    details.ontoggle=()=>{
      if (!details.open || rendered) return;
      rendered=true;
      const pre=document.createElement("pre");
      let cursor=pdfAt;
      for(const im of originals){
        if(!im.pdfMarker)continue;
        const pos=content.indexOf(im.pdfMarker+"\n",cursor);
        if(pos<0)continue;
        const end=pos+im.pdfMarker.length+1;
        pre.append(content.slice(cursor,end));cursor=end;
        const thumb=new Image();thumb.loading="lazy";thumb.width=155;thumb.alt=im.name;lazyImage(thumb,im,idx);
        thumb.onclick=()=>openLightbox(thumb.src);pre.append(thumb,"\n");
      }
      pre.append(content.slice(cursor));
      details.append(pre);
    };
    el.append(details);
  }
  return decorateCard(el, "user", { idx, content });
}

function promptStats(stats) {
  const speed = stats.prefill_tps > 0 ? " • " + (stats.prefill_estimated ? "≈" : "") + stats.prefill_tps.toFixed(1) + " pp/s" : "";
  return speed + promptCounts(stats);
}
function promptCounts(stats) {
  const total = stats.prompt_tokens;
  if (!Number.isFinite(total)) return "";
  const cached = stats.cached_tokens;
  if (!Number.isFinite(cached) || cached < 0 || cached > total)
    return ` • ${total.toLocaleString()} prompt tok`;
  return ` • ${(total - cached).toLocaleString()} new / ${cached.toLocaleString()} cached`;
}

function answerTime(stats) {
  const seconds = stats?.completed_at;
  if (!Number.isFinite(seconds) || seconds <= 0) return "";
  const d = new Date(seconds * 1000);
  if (!Number.isFinite(d.getTime())) return "";
  const clock = d.toTimeString().slice(0, 8);
  const day = [d.getDate(), d.getMonth() + 1, d.getFullYear()].map(v => String(v).padStart(2, "0")).join(":");
  return `<time class="answer-time" datetime="${d.toISOString()}" title="${esc(d.toLocaleString())}">[${clock} ${day}]</time>`;
}

function makeAssistantCard(content, think, stats, toolCalls, idx = -1, isFinalTurn = false, canRewindAfter = false) {
  const el = document.createElement("div");
  el.className = "msg assistant";
  const statStr = stats ? `${stats.tps} tok/s • TTFT ${stats.ttft_s}s` + promptStats(stats) : "";
  let thinkHtml = "";
  if (think) {
    const words = think.trim().split(/\s+/).length;
    thinkHtml = `<details class="think-box"><summary>Thinking • ${words} words</summary><pre>${esc(think)}</pre></details>`;
  }
  let tcNote = "";
  if (toolCalls && toolCalls.length) {
    const names = toolCalls.map(t => `<code>${esc(t.function?.name || "tool")}</code>`).join(", ");
    tcNote = `<div class="hint" style="margin-top:6px;">Tools: ${names}</div>`;
  }
  const acts = [];
  if (idx >= 0 && content) acts.push(`<button onclick="copyText(historyMessages[${idx}]?.content || '', this)">Copy</button>`);
  if (idx >= 0 && isFinalTurn && !activeRunId) acts.push(`<button onclick="retryLastReply()">Retry</button>`);
  if (idx >= 0 && canRewindAfter && !activeRunId) acts.push(`<button onclick="rewindAfterAssistant(${idx})">Rewind here</button>`);

  const footHtml = (statStr || acts.length)
    ? `<div class="msg-foot"><span>${esc(statStr)}</span><div class="msg-actions always">${acts.join("")}</div></div>`
    : "";

  el.innerHTML = `<div class="msg-head"><span class="msg-role">Assistant${answerTime(stats)}</span></div>` +
    thinkHtml +
    `<div class="msg-body">${content ? renderMarkdown(content) : (toolCalls?.length ? '<span class="hint">Tool request</span>' : '')}</div>` +
    tcNote + footHtml;
  addSavedScripts(el, toolCalls);
  return decorateCard(el, "assistant", { idx, content, stats });
}

function linkifyEscaped(raw) {
  return esc(raw).replace(/(https?:\/\/[^\s<>"')\]]+)/g, '<a href="$1" target="_blank" rel="noopener noreferrer">$1</a>');
}

function countDiffChanges(text) {
  let add = 0, del = 0;
  for (const ln of String(text || "").split("\n")) {
    if (ln.startsWith("+") && !ln.startsWith("+++")) add++;
    else if (ln.startsWith("-") && !ln.startsWith("---")) del++;
  }
  return { add, del };
}

function describeToolCall(name, args, output = "") {
  const a = (args && typeof args === "object") ? args : {};
  const outStr = String(output || "");
  if (name === "view_document") {
    return {verb:"Doc", cls:"read", target:a.path || "Document", sub:outStr.match(/(?:Paragraphs|Slides|Rows) [0-9–]+ of [0-9]+/)?.[0] || "", summaryLabel:"View document"};
  }
  if (name === "view_pdf") {
    return {verb:"PDF", cls:"read", target:a.path || "Document", sub:outStr.match(/pages [0-9–]+ of [0-9]+/)?.[0] || "", summaryLabel:"View PDF pages"};
  }
  if (name === "view_image") {
    return {verb:"View", cls:"read", target:Array.isArray(a.paths) ? a.paths.join(", ") : a.path || "Images",
            sub:"", summaryLabel:"View images"};
  }
  if (name === "read_file") {
    let file = a.path || "";
    let range = "";
    const m = /^File:\s+(.+?)\s+\(lines\s+(\d+)-(\d+)\s+of\s+(\d+)\)/.exec(outStr);
    if (m) {
      if (!file) file = m[1];
      range = `L${m[2]}–${m[3]} / ${m[4]}`;
    } else if (a.start_line || a.end_line) {
      range = `L${a.start_line || 1}${a.end_line ? "–" + a.end_line : ""}`;
    }
    return { verb: "Read", cls: "read", target: file || "(file)", sub: range, filePath: file, summaryLabel: range ? `View read lines (${range})` : "View file contents" };
  }
  if (name === "edit_file") {
    let file = a.path || "";
    if (!file) {
      const m = /^Edited\s+(.+?)\s+successfully\./.exec(outStr);
      if (m) file = m[1];
    }
    return { verb: "Edit", cls: "edit", target: file || "(file)", sub: "", filePath: file, summaryLabel: "View diff" };
  }
  if (name === "write_file") {
    let file = a.path || "";
    if (!file) {
      const m = /^Wrote\s+(.+?)\s+\(/.exec(outStr);
      if (m) file = m[1];
    }
    const sub = a.lines ? `${a.lines} lines` : "";
    return { verb: "Write", cls: "edit", target: file || "(file)", sub, filePath: file, summaryLabel: "View written diff" };
  }
  if (name === "list_dir") {
    const dir = a.path || ".";
    const sub = a.depth ? `depth ${a.depth}` : "";
    return { verb: "List", cls: "read", target: dir, sub, summaryLabel: "View directory listing" };
  }
  if (name === "search_files") {
    const q = a.query ? `"${a.query}"` : "";
    const parts = [];
    if (a.glob && a.glob !== "*") parts.push(a.glob);
    if (a.path && a.path !== ".") parts.push(`in ${a.path}`);
    const hm = /^Found\s+(\d+)\s+match/.exec(outStr);
    if (hm) parts.push(`${hm[1]} hit${hm[1] === "1" ? "" : "s"}`);
    return { verb: "Search", cls: "read", target: q || "(pattern)", sub: parts.join(" • "), summaryLabel: "View search matches" };
  }
  if (name === "run_command") {
    const cmd = String(a.command || "").trim();
    const em = /^Exit code:\s*(\d+)\s*\(([^)]+)\)/.exec(outStr);
    const sub = em ? `exit ${em[1]} • ${em[2]}` : "";
    return { verb: "Shell", cls: "shell", target: cmd ? cmd.slice(0, 80) : "Shell", sub, fullCmd: cmd, summaryLabel: "View command output" };
  }
  if (name === "web_search") {
    const q = a.query ? `"${a.query}"` : "";
    const sub = a.source && a.source !== "auto" ? a.source : "";
    return { verb: "Web Search", cls: "web", target: q || "(query)", sub, summaryLabel: "View search results" };
  }
  if (name === "fetch_url") {
    let url = String(a.url || "").trim();
    if (!url) {
      const um = /^URL:\s+(https?:\/\/\S+)/.exec(outStr);
      if (um) url = um[1];
    }
    let shortUrl = url;
    try {
      const u = new URL(url);
      shortUrl = u.hostname + (u.pathname !== "/" ? u.pathname : "") + (u.search ? u.search.slice(0, 72) : "");
    } catch {}
    return { verb: "Fetch URL", cls: "web", target: shortUrl || "(url)", sub: "", url, summaryLabel: "View fetched page text" };
  }
  return { verb: name || "Tool", cls: "", target: "", sub: "", summaryLabel: "View output" };
}

function summarizeToolTarget(name, args) {
  const d = describeToolCall(name, args);
  return [d.target, d.sub].filter(Boolean).join(" • ");
}

function makeToolResultCard(name, output, ok = true, denied = false, args = null, stats = null, images = []) {
  const el = document.createElement("div");
  el.className = "tool-card" + (ok ? "" : " err");
  const info = describeToolCall(name, args, output);
  const statusPill = denied
    ? `<span class="pill warn">Denied</span>`
    : (ok ? `<span class="pill ok">OK</span>` : `<span class="pill err">Error</span>`);
  const isDiff = name === "edit_file" || name === "write_file";
  const isWeb = name === "web_search" || name === "fetch_url";
  const diffCounts = isDiff ? countDiffChanges(output) : null;
  const diffStatHtml = (diffCounts && (diffCounts.add || diffCounts.del))
    ? `<span class="diff-stat"><span class="add">+${diffCounts.add}</span><span class="del">-${diffCounts.del}</span></span>`
    : "";

  const targetHtml = info.url
    ? `<span class="tool-target"><a href="${esc(info.url)}" target="_blank" rel="noopener noreferrer" title="${esc(info.url)}">${esc(info.target)}</a></span>`
    : (info.target ? `<span class="tool-target" title="${esc(info.target)}">${esc(info.target)}</span>` : "");
  const subHtml = info.sub ? `<span class="tool-sub">${esc(info.sub)}</span>` : "";
  const canOpenFile = Boolean(info.filePath && !/^[a-zA-Z]:[\\/]/.test(info.filePath) && !info.filePath.startsWith(".."));
  const openBtnHtml = canOpenFile
    ? `<button class="xs ghost" onclick="openFilePreview(${jsArg(info.filePath)})" title="Open current file in viewer">Open</button>`
    : "";

  // Detail metadata strip inside expanded view (full command, full URL, search query/glob, etc.)
  let metaBarHtml = "";
  if (info.fullCmd) {
    metaBarHtml = `<div class="tool-meta-bar"><span>$ ${esc(info.fullCmd)}</span></div>`;
  } else if (info.url) {
    metaBarHtml = `<div class="tool-meta-bar"><a href="${esc(info.url)}" target="_blank" rel="noopener noreferrer">${esc(info.url)}</a></div>`;
  } else if (name === "web_search" && args?.query) {
    metaBarHtml = `<div class="tool-meta-bar"><span>Query: ${esc(args.query)}${args.source && args.source !== "auto" ? " (" + esc(args.source) + ")" : ""}</span></div>`;
  } else if (name === "search_files" && args?.query) {
    metaBarHtml = `<div class="tool-meta-bar"><span>Pattern: ${esc(args.query)} • glob: ${esc(args.glob || "*")} • path: ${esc(args.path || ".")}</span></div>`;
  }

  const outText = String(output || "");
  const renderedPre = isDiff ? renderDiffText(outText) : (isWeb ? linkifyEscaped(outText) : esc(outText));
  const lineCount = outText ? outText.split("\n").length : 0;
  const autoOpen = !ok || (isDiff && lineCount <= 40);

  el.innerHTML =
    `<div class="tool-head">` +
      `<span class="tool-title"><span class="tool-verb ${info.cls}">${esc(info.verb)}</span>${targetHtml}${subHtml}</span>` +
      `<span class="row">${answerTime(stats)}${diffStatHtml}${openBtnHtml}${statusPill}</span>` +
    `</div>` +
    `<div class="tool-body">` +
      `<details ${autoOpen ? "open" : ""}>` +
        `<summary class="hint" style="cursor:pointer; display:flex; align-items:center; justify-content:space-between;">` +
          `<span>${esc(info.summaryLabel)} (${lineCount.toLocaleString()} lines • ${outText.length.toLocaleString()} chars)</span>` +
        `</summary>` +
        `<div style="margin-top:7px;">${metaBarHtml}` +
          `<div style="position:relative;">` +
            `<button class="xs btn-copy-tool" style="position:absolute; top:7px; right:12px; z-index:2; background:rgba(22,25,34,0.9); backdrop-filter:blur(4px);">Copy</button>` +
            `<pre class="tool-pre">${renderedPre}</pre>` +
          `</div>` +
        `</div>` +
      `</details>` +
    `</div>`;
  if ((name === "view_image" || name === "view_pdf" || name === "view_document") && images?.length) {
    const tray = document.createElement("div");
    tray.className = "msg-imgs";
    el.querySelector("summary").after(tray);
    for (const im of images) {
      const img = new Image();
      img.alt = img.title = im.name;
      img.onclick = () => openLightbox(img.src);
      tray.append(img);
      lazyImage(img, im);
    }
  }
  const copyBtn = el.querySelector(".btn-copy-tool");
  if (copyBtn) copyBtn.onclick = () => copyText(outText, copyBtn);
  return decorateCard(el, "tool", { name, ok, denied, stats });
}


// The draft is display-only. Execution always uses the server's completed call.
const scriptFields = new Map([
  ["write_file", "content"], ["edit_file", "new_text"], ["run_command", "command"]
]);

function scriptFieldsSoFar(raw) {
  if (typeof raw !== "string") return raw || {};
  try { return JSON.parse(raw) || {}; } catch {}
  // Read only top-level string values in these flat tool schemas. Ignore an
  // unfinished escape at the stream boundary until its remaining bytes arrive.
  const values = Object.create(null);
  const fields = /(?:^\s*\{|,)\s*"([a-z_]+)"\s*:\s*"/gy;
  let pos = 0;
  while (pos < raw.length) {
    fields.lastIndex = pos;
    const match = fields.exec(raw);
    if (!match) break;
    const start = fields.lastIndex;
    pos = start;
    while (pos < raw.length && raw[pos] !== '"') {
      if (raw[pos] === "\\") {
        const size = raw[pos + 1] === "u" ? 6 : 2;
        if (pos + size > raw.length) break;
        pos += size;
      } else pos++;
    }
    try { values[match[1]] = JSON.parse('"' + raw.slice(start, pos) + '"'); }
    catch { break; }
    if (raw[pos] !== '"') break;
    pos++;
    while (/\s/.test(raw[pos] || "")) pos++;
  }
  return values;
}

function scriptPreview(card, name, live) {
  const box = document.createElement("details");
  box.className = "script-preview";
  box.open = live;
  const title = document.createElement("summary");
  const pre = document.createElement("pre");
  const copy = document.createElement("button");
  copy.type = "button";
  copy.className = "xs ghost";
  copy.textContent = "Copy";
  box.append(title, pre, copy);
  card.appendChild(box);
  let text = "";
  copy.onclick = () => copyText(text, copy);
  box.ontoggle = () => { if (box.open) pre.textContent = text; };
  function update(raw, done) {
    const args = scriptFieldsSoFar(raw);
    const field = scriptFields.get(name);
    const path = typeof args.path === "string" ? args.path : "";
    const follow = pre.scrollHeight - pre.scrollTop - pre.clientHeight < 48;
    const label = name === "edit_file" ? "Replacement" : name === "run_command" ? "Command" : "File";
    text = typeof args[field] === "string" ? args[field] : "";
    title.textContent = [done ? label : "Draft · " + label, path, text.length.toLocaleString() + " chars"].filter(Boolean).join(" · ");
    copy.disabled = !text;
    if (box.open) {
      pre.textContent = text;
      if (follow) pre.scrollTop = pre.scrollHeight;
    }
  }
  return {box, update};
}

function addSavedScripts(card, calls) {
  for (const call of calls || []) {
    const fn = call.function;
    if (scriptFields.has(fn?.name)) scriptPreview(card, fn.name, false).update(fn.arguments, true);
  }
}

function scriptStream() {
  const drafts = new Map();
  function append(card, ev) {
    let draft = drafts.get(ev.index);
    if (!draft) {
      draft = {raw: "", view: null, timer: null};
      drafts.set(ev.index, draft);
    }
    draft.raw += ev.delta || "";
    if (!scriptFields.has(ev.name)) return;
    if (!draft.view) draft.view = scriptPreview(card, ev.name, true);
    if (draft.timer === null) {
      draft.timer = setTimeout(() => {
        draft.timer = null;
        if (!card.isConnected) return;
        draft.view.update(draft.raw, false);
        scrollBottom();
      }, 80);
    }
  }
  function finish(card, calls) {
    const entries = Array.from(drafts.entries()).sort((a,b) => a[0]-b[0]);
    for (const [, draft] of entries) clearTimeout(draft.timer);
    if (card) {
      (calls || []).filter(c => scriptFields.has(c.function?.name)).forEach((call,i) => {
        const fn = call.function;
        const draft = entries[i]?.[1];
        if (draft?.view) draft.view.update(fn.arguments, true);
        else if (scriptFields.has(fn?.name)) scriptPreview(card, fn.name, false).update(fn.arguments, true);
      });
    }
    drafts.clear();
  }
  return {append, finish};
}

