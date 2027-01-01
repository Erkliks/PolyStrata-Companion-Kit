"""Local Agent Studio — Lightweight Agentic Coding Backend for PolyStrata / llama-server.

- Bound strictly to 127.0.0.1:8780 (dorm-safe, never exposed to LAN)
- Proxies /v1/models, /slots, /health to local LLM backend (default http://127.0.0.1:8080)
- Provides workspace file tools and an unsandboxed command runner: list_dir, read_file, search_files, edit_file, write_file, run_command
- Supports human-in-the-loop approval for mutating actions (write/edit/shell) with unified diff previews
- Handles both OpenAI native tool_calls streaming AND raw <tool_call>...</tool_call> fallback
"""

from __future__ import annotations

import secrets
import difflib
import fnmatch
import hashlib
import html as html_lib
import http.client
import http.server
import itertools
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import requests

HOST = "127.0.0.1"
PORT = int(os.environ.get("LOCAL_AGENT_PORT", "8780"))
BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))
LARGE = os.environ.get("COMPANION_LARGE") == "1"
UI_FILES = {
    "/pdf.js": "pdf.js",
    "/": "index.html", "/index.html": "index.html",
    "/core.js": "core.js", "/components.js": "components.js", "/style.css": "style.css",
    "/custom/theme.css": "custom/theme.css", "/custom/extensions.js": "custom/extensions.js",
}
CUSTOM_DEFAULTS = {
    "theme.css": "/* Personal CSS. Uncomment to try it. */\n/* :root { --accent: #61d6bb; } */\n",
    "extensions.js": """// Personal JavaScript module. See CUSTOMIZE.md.
// LocalAgent.on("ready", () => LocalAgent.addButton("Focus", () => {
//   document.getElementById("user-input").focus();
// }));
// LocalAgent.on("card", ({kind, element}) => {
//   if (kind === "tool") element.classList.add("my-tool");
// });
""",
}


def ensure_custom_ui():
    folder = BASE_DIR / "custom"
    if folder.is_symlink() or getattr(folder, "is_junction", lambda: False)():
        return
    try:
        folder.mkdir(exist_ok=True)
        for name, starter in CUSTOM_DEFAULTS.items():
            try:
                with (folder / name).open("x", encoding="utf-8") as f:
                    f.write(starter)
            except FileExistsError:
                pass
    except OSError as exc:
        print(f"Custom UI files could not be initialized: {exc}")

WINDOWS = os.name == "nt"
SHELL_LABEL = "Windows PowerShell 5.1" if WINDOWS else "Linux Bash"
CONFIG_PATH = BASE_DIR / ("agent_portable.json" if os.environ.get("LOCAL_AGENT_PORTABLE") else "agent_config.json")
CHATS_DIR = Path(os.environ.get("LOCAL_AGENT_CHATS_DIR") or (BASE_DIR / "chats"))

SESSION_KEY = secrets.token_urlsafe(32)
DEFAULT_WORKSPACE = str(Path.home().resolve() / "PolyStrata Projects" / "Default")

def project_default():
    folder = Path(DEFAULT_WORKSPACE)
    folder.mkdir(parents=True, exist_ok=True)
    if folder.resolve() != folder:
        raise RuntimeError("The default project path is redirected. Choose a regular directory.")
    return str(folder)

DEFAULT_API_BASE = "http://127.0.0.1:8080/v1"

IGNORE_DIRS = {
    ".git", "node_modules", "__pycache__", ".venv", "venv", ".mypy_cache",
    ".pytest_cache", "dist", "build", ".next", ".cache", "slot_cache", "pin_cache",
}

MAX_OUTPUT_CHARS = 12000
MAX_READ_LINES = 400
MAX_SEARCH_HITS = 60

# Global workspace, approval, chat & run state
STATE_LOCK = threading.Lock()
CHAT_LOCK = threading.Lock()
PENDING_APPROVALS: dict[str, dict] = {}
ACTIVE_RUNS: dict[str, threading.Event] = {}
RUNS: dict[str, "AgentRun"] = {}
CHAT_ACTIVE_RUN: dict[str, str] = {}
LAST_SLOT_CHAT_ID: str | None = None


def load_config() -> dict:
    cfg = {
        "workspace": DEFAULT_WORKSPACE,
        "api_base": DEFAULT_API_BASE,
        "backend": "polystrata" if WINDOWS else "llama.cpp",
        "model": "qwen4-35b-a3b",
        "approval_mode": "ask_write",  # ask_write | auto_edit | full_auto
        "allow_outside_paths": False,
        "web_enabled": False,
        "auto_compact": True,
        "auto_compact_pct": 85,
        "auto_restore_kv": True,
        "enter_to_send": True,
        "last_chat_id": "",
        "max_steps": 20,
        "max_ctx": int(os.environ.get("COMPANION_CONTEXT","262144")),
    }
    if CONFIG_PATH.exists():
        try:
            saved = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                cfg.update(saved)
        except Exception:
            pass
    if os.getenv("LOCAL_AGENT_BACKEND") in ("polystrata", "llama.cpp"):
        cfg["backend"] = os.environ["LOCAL_AGENT_BACKEND"]
    if os.getenv("LOCAL_AGENT_API"):
        cfg["api_base"] = os.environ["LOCAL_AGENT_API"].rstrip("/")
    if (not os.path.isdir(cfg["workspace"]) or
            Path(cfg["workspace"]).resolve() == BASE_DIR.parent or
            cfg["workspace"] == DEFAULT_WORKSPACE):
        cfg["workspace"] = project_default()
    return cfg


def save_config(cfg: dict) -> None:
    tmp = CONFIG_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    os.replace(tmp, CONFIG_PATH)


CONFIG = load_config()
from agent_saves import limits, store_limits
CONFIG["max_ctx"] = int(os.environ.get("COMPANION_CONTEXT",CONFIG["max_ctx"]))


# =========================================================================
# Disk-Backed Chat History Store & F5-Safe Detachable Run Manager
# =========================================================================

CHAT_ID_RX = re.compile(r"^chat_[a-zA-Z0-9_-]{4,64}$")


def _atomic_write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, suffix=".tmp") as tf:
        tmp = Path(tf.name)
        try:
            tf.write(json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8"))
            tf.flush()
            os.fsync(tf.fileno())
        except Exception:
            tf.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _valid_chat_id(cid: str) -> str:
    if not isinstance(cid, str) or not CHAT_ID_RX.fullmatch(cid):
        raise ValueError("Invalid chat id.")
    return cid


def _chat_path(cid: str) -> Path:
    cid = _valid_chat_id(cid)
    CHATS_DIR.mkdir(parents=True, exist_ok=True)
    p = CHATS_DIR / f"{cid}.json"
    if p.is_symlink() or p.resolve().parent != CHATS_DIR.resolve():
        raise ValueError("Invalid chat path.")
    return p


def history_prefix_hash(messages: list, count: int | None = None) -> str:
    """Deterministic hash of a message prefix (ignoring UI-only stats/think) for KV prefix matching."""
    subset = messages if count is None else messages[:count]
    h = hashlib.sha256()
    for m in subset:
        if not isinstance(m, dict):
            continue
        role = str(m.get("role") or "")
        content = str(m.get("content") or "")
        if m.get("replySuffix"):
            content += str(m.get("replySuffix"))
        imgs = [str(im.get("name") or "img") for im in (m.get("images") or []) if isinstance(im, dict)]
        if role == "tool" and imgs:
            for im in m["images"]:
                h.update(im.get("dataUrl", "").encode())
        rec = {
            "r": role,
            "c": content,
            "tc": m.get("tool_calls") or None,
            "id": m.get("tool_call_id") or None,
            "im": imgs or None,
        }
        h.update(json.dumps(rec, ensure_ascii=False, sort_keys=True).encode("utf-8"))
        h.update(b"\x00")
    return h.hexdigest()[:24]


def auto_title_from_messages(messages: list) -> str:
    for m in messages:
        if not isinstance(m, dict) or m.get("role") != "user":
            continue
        if m.get("compacted"):
            continue
        txt = str(m.get("content") or "").strip()
        if not txt and m.get("images"):
            names = [str(im.get("name") or "image") for im in m["images"]]
            txt = "Image: " + ", ".join(names[:2])
        if not txt:
            continue
        txt = re.sub(r"```[\s\S]*?```", " [code] ", txt)
        txt = re.sub(r"[`*_#>]+", "", txt)
        first_line = next((ln.strip() for ln in txt.splitlines() if ln.strip()), "")
        first_line = re.sub(r"\s+", " ", first_line).strip()
        if not first_line:
            continue
        if len(first_line) > 52:
            cut = first_line[:52].rsplit(" ", 1)[0]
            first_line = (cut if len(cut) >= 24 else first_line[:52]).rstrip(" .,;:") + "…"
        return first_line
    return "New Chat"


def _default_reasoning_mode() -> str:
    return "high" if LARGE else "low"


def _default_temperature() -> float:
    return 1.0 if LARGE else 0.35


def _normalize_chat(raw: dict, fallback_id: str | None = None) -> dict:
    now = time.time()
    cid = raw.get("id") if isinstance(raw.get("id"), str) and CHAT_ID_RX.fullmatch(raw["id"]) else (
        fallback_id or f"chat_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
    )
    msgs = raw.get("messages") if isinstance(raw.get("messages"), list) else []
    ws = raw.get("workspace")
    if not isinstance(ws, str) or not ws.strip():
        ws = CONFIG["workspace"]
    title_auto = raw.get("title_auto")
    title = str(raw.get("title") or "").strip()
    if not title:
        title = auto_title_from_messages(msgs)
        title_auto = True
    elif title_auto is None:
        title_auto = title == "New Chat"
    slot_file = str(raw.get("slot_file") or raw.get("slotFile") or f"{cid}.bin").strip()
    if not slot_file.lower().endswith(".bin"):
        slot_file = f"{cid}.bin"
    kv = raw.get("kv") if isinstance(raw.get("kv"), dict) else {}
    return {
        "id": cid,
        "title": title,
        "title_auto": bool(title_auto),
        "pinned": bool(raw.get("pinned", False)),
        "created_at": float(raw.get("created_at") or now),
        "updated_at": float(raw.get("updated_at") or now),
        "workspace": ws,
        "reasoning_mode": str(raw.get("reasoning_mode") or raw.get("reasoningMode") or _default_reasoning_mode()),
        "temperature": float(raw.get("temperature") if raw.get("temperature") is not None else (raw.get("temp") if raw.get("temp") is not None else _default_temperature())),
        "extra_sys": str(raw.get("extra_sys") if raw.get("extra_sys") is not None else (raw.get("extraSys") or "")),
        "slot_file": slot_file,
        "kv": kv,
        "last_tokens": int(raw.get("last_tokens") or 0),
        "messages": msgs,
    }


def enrich_kv_status(chat: dict) -> dict:
    import agent_saves
    kv_raw = chat.get("kv") if isinstance(chat.get("kv"), dict) else {}
    info = agent_saves.inspect_chat_kv(kv_raw)
    msgs = chat.get("messages") or []
    saved_cnt = int(kv_raw.get("msg_count") or 0)
    saved_hash = str(kv_raw.get("history_hash") or "")
    prefix_match = False
    if info.get("valid"):
        if saved_hash and saved_cnt > 0:
            prefix_match = len(msgs) >= saved_cnt and history_prefix_hash(msgs, saved_cnt) == saved_hash
        else:
            # Imported legacy pair without prefix hash: treat valid if non-empty
            prefix_match = len(msgs) > 0
    with STATE_LOCK:
        warm = (LAST_SLOT_CHAT_ID == chat["id"])
    return {
        "saved": bool(info.get("saved")),
        "exists": bool(info.get("exists")),
        "valid": bool(info.get("valid")),
        "prefix_match": bool(prefix_match),
        "warm_in_slot": bool(warm),
        "filename": info.get("filename") or chat.get("slot_file") or f"{chat['id']}.bin",
        "tokens": int(kv_raw.get("tokens") or 0),
        "context": int(kv_raw.get("context") or 0),
        "bytes": int(info.get("disk_bytes") or kv_raw.get("bytes") or 0),
        "saved_at": str(kv_raw.get("saved_at") or ""),
        "msg_count": saved_cnt,
    }


def _active_run_summary(cid: str) -> dict | None:
    with STATE_LOCK:
        rid = CHAT_ACTIVE_RUN.get(cid)
        run = RUNS.get(rid) if rid else None
    if not run:
        return None
    return run.summary()


def chat_summary(chat: dict) -> dict:
    msgs = chat.get("messages") or []
    preview = ""
    for m in reversed(msgs):
        if isinstance(m, dict) and m.get("role") in ("user", "assistant") and m.get("content"):
            txt = re.sub(r"\s+", " ", str(m["content"])).strip()
            if txt:
                preview = txt[:90] + ("…" if len(txt) > 90 else "")
                break
    ws = str(chat.get("workspace") or "")
    ws_name = Path(ws).name if ws else ""
    return {
        "id": chat["id"],
        "title": chat["title"],
        "title_auto": bool(chat.get("title_auto", True)),
        "pinned": bool(chat.get("pinned", False)),
        "created_at": chat["created_at"],
        "updated_at": chat["updated_at"],
        "workspace": ws,
        "workspace_name": ws_name or ws,
        "reasoning_mode": chat.get("reasoning_mode", _default_reasoning_mode()),
        "message_count": len(msgs),
        "preview": preview,
        "last_tokens": int(chat.get("last_tokens") or 0),
        "kv": enrich_kv_status(chat),
        "active_run": _active_run_summary(chat["id"]),
    }


def load_chat_unlocked(cid: str) -> dict:
    p = _chat_path(cid)
    if not p.is_file():
        raise FileNotFoundError(f"Chat '{cid}' not found.")
    raw = json.loads(p.read_text(encoding="utf-8-sig"))
    return _normalize_chat(raw, fallback_id=cid)


def load_chat(cid: str) -> dict:
    with CHAT_LOCK:
        return load_chat_unlocked(cid)


def save_chat_unlocked(chat: dict) -> dict:
    norm = _normalize_chat(chat, fallback_id=chat.get("id"))
    if norm["title_auto"] and norm["messages"]:
        auto = auto_title_from_messages(norm["messages"])
        if auto and auto != "New Chat":
            norm["title"] = auto
    p = _chat_path(norm["id"])
    _atomic_write_json(p, norm)
    return norm


def save_chat(chat: dict) -> dict:
    with CHAT_LOCK:
        return save_chat_unlocked(chat)


def create_chat(
    workspace: str | None = None,
    title: str = "New Chat",
    reasoning_mode: str | None = None,
    temperature: float | None = None,
    extra_sys: str = "",
    messages: list | None = None,
    slot_file: str | None = None,
    kv: dict | None = None,
    pinned: bool = False,
) -> dict:
    now = time.time()
    cid = f"chat_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
    msgs = list(messages or [])
    auto_flag = (not title) or title == "New Chat"
    ws = workspace if (workspace and os.path.isdir(workspace)) else CONFIG["workspace"]
    chat = _normalize_chat({
        "id": cid,
        "title": auto_title_from_messages(msgs) if (auto_flag and msgs) else (title or "New Chat"),
        "title_auto": auto_flag,
        "pinned": bool(pinned),
        "created_at": now,
        "updated_at": now,
        "workspace": ws,
        "reasoning_mode": reasoning_mode or _default_reasoning_mode(),
        "temperature": _default_temperature() if temperature is None else float(temperature),
        "extra_sys": extra_sys or "",
        "slot_file": slot_file or f"{cid}.bin",
        "kv": kv or {},
        "last_tokens": 0,
        "messages": msgs,
    }, fallback_id=cid)
    return save_chat(chat)


def _stamp(path):
    stat = path.stat()
    return [stat.st_mtime_ns, stat.st_size, stat.st_ino]


# Only one parsed transcript stays resident. Readers must treat it as immutable.
_snapshot = None


def _revision(messages):
    digest = hashlib.sha256()
    for message in messages:
        digest.update(json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode())
    return digest.hexdigest()


def _snapshot_locked(cid):
    global _snapshot
    path = _chat_path(cid)
    key = path, _stamp(path)
    if not _snapshot or _snapshot[0] != key:
        chat = load_chat_unlocked(cid)
        _snapshot = key, chat, _revision(chat["messages"])
    return _snapshot[1:]


def _project(m):
    if m.get("role") == "tool" or m.get("tool_calls"):
        item = {k:m[k] for k in ("role","name","ok","denied") if k in m}
        if m.get("tool_calls"):
            item["tool_calls"] = [{}]
        return item
    item = dict(m)
    if m.get("images"):
        item["images"] = [dict(name=im.get("name"), pdfMarker=im.get("pdfMarker"), imageIndex=j)
                          for j, im in enumerate(m["images"])]
    if m.get("checkpoints"):
        item["checkpoints"] = [dict(count=len(cp.get("messages") or []), tokens=cp.get("tokens"))
                               for cp in m["checkpoints"]]
    return item


def chat_view(cid, query):
    with CHAT_LOCK:
        chat, rev = _snapshot_locked(cid)
    msgs = chat["messages"]
    total = len(msgs)
    # Older pages and lazy resources remain valid after new turns are appended.
    if "rev" in query and query["rev"] != rev:
        n = int(query["size"])
        if not 0 <= n < total or query["rev"] != _revision(msgs[:n]):
            raise ValueError("History changed. Reopen this chat.")
    if "at" in query:
        i = int(query["at"])
        if not 0 <= i < total:
            raise ValueError("Invalid history position.")
        if "archive" in query:
            archived = msgs[i]["checkpoints"][int(query["archive"])]["messages"]
            return {"messages": [{k:m[k] for k in ("role","name","content","think","tool_calls") if k in m}
                                 for m in archived]}
        if "image" in query:
            return {"dataUrl": msgs[i]["images"][int(query["image"])]["dataUrl"]}
        end = int(query["end"])
        if not i < end <= total:
            raise ValueError("Invalid step range.")
        return {"messages": msgs[i:end]}
    end = int(query.get("before", total))
    if not 0 <= end <= total:
        raise ValueError("Invalid page boundary.")
    # A completed stream normally needs just the new assistant/tool suffix.
    tail = int(query.get("after", 0))
    start = tail if 0 < tail <= end else end
    turns = 0
    while start and start != tail:
        start -= 1
        if msgs[start].get("role") == "user":
            turns += 1
            if turns == 20:
                break
    out = dict(chat, messages=[_project(msgs[i]) for i in range(start, end)],
               page=dict(start=start, size=total, rev=rev))
    out["kv"] = enrich_kv_status(chat)
    out["active_run"] = _active_run_summary(cid)
    return out


def _check_ref(ref, cid, rev):
    if ref["id"] != cid or ref["rev"] != rev:
        raise ValueError("History changed. Reopen this chat before continuing.")


def _expand_history(req, path):
    ref = req.get("history_ref")
    if not ref:
        return req
    cid = ref["id"]
    if path not in ("/api/count_tokens", "/api/compact", "/api/agent/run", f"/api/chats/{cid}/kv/save"):
        raise ValueError("Unexpected history reference.")
    with CHAT_LOCK:
        chat, rev = _snapshot_locked(cid)
        _check_ref(ref, req.get("chat_id",cid), rev)
        history = chat["messages"] + (req.get("messages") or [])
    req["messages"] = history
    if path in ("/api/count_tokens", "/api/agent/run"):
        llm = []
        for m in history:
            item = {k:v for k,v in m.items() if k != "checkpoints"}
            if req.get("suggest_reply") and m.get("role") == "assistant" and not m.get("tool_calls") and m.get("content"):
                suffix = m.get("replySuffix") or ""
                match = re.fullmatch(r"\s*\[\[NEXT:[ \t]*([^\r\n\[\]<>]{1,110})\]\]\s*", suffix, re.I)
                draft = " ".join(match[1].split()) if match else ""
                if draft and len(draft.split()) <= 12 and not draft.startswith("/") and draft.lower() != "short reply here":
                    item["content"] += suffix
            if path == "/api/count_tokens" and item.get("images"):
                item["images"] = [{"name": im.get("name")} for im in item["images"]]
            llm.append(item)
        req["llm_messages" if path == "/api/agent/run" else "messages"] = llm
    return req


def _indexed_summary(p):
    import agent_saves
    path = _chat_path(p.stem)
    stamp = _stamp(path)
    cache = path.with_suffix(".summary")
    try:
        if cache.is_symlink():
            raise ValueError()
        entry = json.loads(cache.read_bytes())
        if entry["stamp"] == stamp:
            item = entry["item"]
            kv = agent_saves.inspect_chat_kv(entry["kv"])
            if all(bool(kv.get(k)) == item["kv"][k] for k in ("valid","exists")):
                item["active_run"] = _active_run_summary(p.stem)
                item["kv"]["warm_in_slot"] = LAST_SLOT_CHAT_ID == p.stem
                return item
    except (OSError, ValueError, TypeError, KeyError):
        pass
    chat = load_chat_unlocked(p.stem)
    item = chat_summary(chat)
    try:
        if not cache.is_symlink():
            _atomic_write_json(cache, dict(stamp=stamp, item=item, kv=chat.get("kv") or {}))
    except OSError:
        pass
    return item


def list_chats() -> list[dict]:
    CHATS_DIR.mkdir(parents=True, exist_ok=True)
    items = []
    with CHAT_LOCK:
        for p in CHATS_DIR.glob("chat_*.json"):
            try:
                items.append(_indexed_summary(p))
            except Exception:
                continue
    items.sort(key=lambda c: (0 if c["pinned"] else 1, -float(c["updated_at"])))
    return items


def delete_chat(cid: str, delete_kv: bool = False) -> dict:
    import agent_saves
    with CHAT_LOCK:
        p = _chat_path(cid)
        if not p.is_file():
            raise FileNotFoundError(f"Chat '{cid}' not found.")
        kv_deleted = False
        try:
            raw = json.loads(p.read_text(encoding="utf-8-sig"))
            kv_name = (raw.get("kv") or {}).get("filename") or raw.get("slot_file") or ""
            if delete_kv and kv_name:
                kv_deleted = agent_saves.delete_chat_kv(kv_name)
        except Exception:
            pass
        p.unlink(missing_ok=True)
        try:
            p.with_suffix(".summary").unlink(missing_ok=True)
        except OSError:
            pass
        global _snapshot
        _snapshot = None
    return {"ok": True, "id": cid, "kv_deleted": kv_deleted}


def _persist_chat_messages(cid: str, messages: list, last_tokens: int | None = None) -> None:
    if not cid:
        return
    try:
        with CHAT_LOCK:
            chat = load_chat_unlocked(cid)
            chat["messages"] = messages
            chat["updated_at"] = time.time()
            if last_tokens is not None and last_tokens > 0:
                chat["last_tokens"] = int(last_tokens)
            save_chat_unlocked(chat)
    except Exception:
        pass


class AgentRun:
    """Server-owned background agent execution that survives browser refreshes (F5)."""

    def __init__(self, run_id: str, chat_id: str, max_steps: int, base_message_count: int = 0):
        self.run_id = run_id
        self.chat_id = chat_id
        self.max_steps = max_steps
        self.base_message_count = base_message_count
        self.step = 0
        self.status = "running"  # running | done | cancelled | error
        self.created_at = time.time()
        self.finished_at: float | None = None
        self.cancel_evt = threading.Event()
        self.cond = threading.Condition()
        self.events: list[dict] = []
        self.pending_approval_id: str | None = None
        self.pending_approval_name: str | None = None

    def emit(self, event_obj: dict) -> None:
        with self.cond:
            ev = dict(event_obj)
            if not str(ev.get("type")).endswith("_delta"):
                ev["event_at"] = time.time()
            ev["seq"] = len(self.events)
            t = ev.get("type")
            if t == "step_start":
                self.step = int(ev.get("step") or self.step)
            elif t == "approval_needed":
                self.pending_approval_id = ev.get("approval_id")
                self.pending_approval_name = ev.get("name")
            elif t in ("approval_resolved", "tool_start", "tool_result"):
                if not ev.get("approval_id") or ev.get("approval_id") == self.pending_approval_id:
                    self.pending_approval_id = None
                    self.pending_approval_name = None
            elif t == "cancelled":
                self.status = "cancelled"
                self.pending_approval_id = None
                self.pending_approval_name = None
            elif t == "error":
                self.status = "error"
            elif t == "run_done":
                if self.status == "running":
                    self.status = "done"
                self.pending_approval_id = None
                self.pending_approval_name = None
            self.events.append(ev)
            self.cond.notify_all()

    def finish(self) -> None:
        with self.cond:
            if self.status == "running":
                self.status = "done"
            self.finished_at = time.time()
            self.pending_approval_id = None
            self.pending_approval_name = None
            self.cond.notify_all()

    def summary(self) -> dict:
        with self.cond:
            return {
                "run_id": self.run_id,
                "chat_id": self.chat_id,
                "status": self.status,
                "step": self.step,
                "max_steps": self.max_steps,
                "base_message_count": self.base_message_count,
                "event_count": len(self.events),
                "pending_approval_id": self.pending_approval_id,
                "pending_approval_name": self.pending_approval_name,
            }


def _prune_old_runs() -> None:
    cutoff = time.time() - 600.0
    with STATE_LOCK:
        stale = [rid for rid, r in RUNS.items() if r.finished_at is not None and r.finished_at < cutoff]
        for rid in stale:
            RUNS.pop(rid, None)


# =========================================================================
# Workspace-Jailed Tool Definitions & Implementations
# =========================================================================

TOOLS_SCHEMA = [
    {"type": "function", "function": {
        "name": "view_document",
        "description": "Read local DOCX body paragraphs, XLSX rows by sheet name, or PPTX slides without attachments. Inclusive start/end from 1, max 80 paragraphs, 100 rows or 8 slides. Auto includes embedded images, text skips them.",
        "parameters": {"type": "object", "properties": {
            "path": {"type":"string"}, "sheet": {"type":"string"},
            "start": {"type":"integer","minimum":1}, "end": {"type":"integer","minimum":1},
            "image_start": {"type":"integer","minimum":1}, "mode":{"type":"string","enum":["auto","text"]}},
            "required":["path"]}}},
    {"type": "function", "function": {
        "name": "view_pdf",
        "description": "Read a local PDF directly by path without an attachment. Use list_dir to locate it. Pages are 1-based inclusive, default 4, max 8 per call. Auto includes visuals and scans, text skips images, all renders each page.",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string"}, "start_page": {"type": "integer", "minimum": 1},
            "end_page": {"type": "integer", "minimum": 1},
            "mode": {"type": "string", "enum": ["auto", "text", "all"]}},
            "required": ["path"]}}},
    {"type": "function", "function": {
        "name": "view_image",
        "description": "Inspect local images in order using your existing vision capability. Use this instead of launching a vision server.",
        "parameters": {"type": "object", "properties": {
            "paths": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 8}},
            "required": ["paths"]}}},
    {
        "type": "function",
        "function": {
            "name": "list_dir",
            "description": "List files and folders inside a workspace directory (relative path, default '.').",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Relative directory path inside the workspace (default '.')"},
                    "depth": {"type": "integer", "description": "Max recursion depth 1..3 (default 2)"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read a text file from the workspace with 1-based line numbers.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Relative path to file inside workspace"},
                    "start_line": {"type": "integer", "description": "1-based start line (default 1)"},
                    "end_line": {"type": "integer", "description": "1-based inclusive end line (default start_line + 249)"},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_files",
            "description": "Search text or regex across files in the workspace. Returns matching file:line snippets.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Case-insensitive text or regex pattern to search for"},
                    "glob": {"type": "string", "description": "Optional filename glob filter like '*.py' or '*.html' (default '*')"},
                    "path": {"type": "string", "description": "Optional relative subdirectory to narrow search (default '.')"},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "edit_file",
            "description": "Replace an exact unique substring in an existing workspace file. Prefer this over write_file for targeted code edits.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Relative path to existing file"},
                    "old_text": {"type": "string", "description": "Exact existing text to replace (must match uniquely)"},
                    "new_text": {"type": "string", "description": "Replacement text"},
                },
                "required": ["path", "old_text", "new_text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "Create a new file or completely overwrite an existing file in the workspace.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Relative path inside workspace"},
                    "content": {"type": "string", "description": "Full text content to write"},
                },
                "required": ["path", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_command",
            "description": "Run a Windows PowerShell command inside the workspace directory and return exit code + stdout/stderr." if WINDOWS else "Run a Linux Bash command inside the workspace directory and return exit code + stdout/stderr.",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "PowerShell command to execute" if WINDOWS else "Bash command to execute"},
                    "timeout_s": {"type": "integer", "description": "Timeout in seconds (5..120, default 30)"},
                },
                "required": ["command"],
            },
        },
    },
]

WEB_TOOLS_SCHEMA = [
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": "Search official public developer/reference APIs (StackOverflow, GitHub, Wikipedia — or Brave/SearXNG if configured) for docs, errors, repos, and facts. Returns titles, URLs, and snippets.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Concise search query"},
                    "source": {"type": "string", "enum": ["auto", "stackoverflow", "github", "wikipedia"], "description": "Optional source focus (default 'auto' queries all)"},
                    "max_results": {"type": "integer", "description": "Number of results 1..10 (default 6)"},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "fetch_url",
            "description": "Fetch a public http(s) web page or raw text/JSON URL and return clean readable text.",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "Full http:// or https:// URL to fetch"},
                    "max_chars": {"type": "integer", "description": "Max characters to return (default 14000, max 24000)"},
                },
                "required": ["url"],
            },
        },
    },
]

MUTATING_TOOLS = {"write_file", "edit_file", "run_command"}
SHELL_TOOLS = {"run_command"}
WEB_TOOLS = {"web_search", "fetch_url"}
HTTP_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"


def get_active_tools(web_enabled: bool = False) -> list[dict]:
    return TOOLS_SCHEMA + (WEB_TOOLS_SCHEMA if web_enabled else [])


def is_inside_workspace(target: Path, workspace: str) -> bool:
    ws = Path(workspace).resolve()
    try:
        return Path(os.path.commonpath([str(ws), str(target.resolve())])) == ws
    except ValueError:
        return False


def display_path(target: Path, workspace: str) -> str:
    ws = Path(workspace).resolve()
    res = target.resolve()
    if is_inside_workspace(res, workspace):
        rel = str(res.relative_to(ws)).replace("\\", "/")
        return rel if rel else "."
    return str(res)


def resolve_workspace_path(rel_path: str, workspace: str, allow_outside: bool = False) -> Path:
    ws = Path(workspace).resolve()
    raw = (rel_path or ".").strip()
    candidate = Path(raw).expanduser()
    resolved = candidate.resolve() if candidate.is_absolute() else (ws / candidate).resolve()
    if allow_outside:
        return resolved
    try:
        common = Path(os.path.commonpath([str(ws), str(resolved)]))
    except ValueError as exc:
        raise ValueError(f"Path '{rel_path}' is on a different drive from workspace '{ws}' (enable 'Allow Outside-Workspace Paths' to access it).") from exc
    if common != ws:
        raise ValueError(f"Path '{rel_path}' escapes workspace '{ws}' (enable 'Allow Outside-Workspace Paths' to access it).")
    return resolved


def truncate_text(text: str, limit: int = MAX_OUTPUT_CHARS) -> str:
    if len(text) <= limit:
        return text
    head = limit // 2
    tail = limit - head
    return text[:head] + f"\n\n... [truncated {len(text) - limit:,} chars] ...\n\n" + text[-tail:]


def build_diff_preview(path_label: str, before: str, after: str, max_lines: int = 120) -> str:
    diff = list(
        difflib.unified_diff(
            before.splitlines(),
            after.splitlines(),
            fromfile=f"a/{path_label}",
            tofile=f"b/{path_label}",
            lineterm="",
            n=3,
        )
    )
    if not diff:
        return "(no textual changes)"
    if len(diff) > max_lines:
        return "\n".join(diff[:max_lines]) + f"\n... (+{len(diff) - max_lines} more diff lines)"
    return "\n".join(diff)


def preview_tool_action(name: str, args: dict, workspace: str, allow_outside: bool = False) -> str:
    try:
        if name == "edit_file":
            p = resolve_workspace_path(args.get("path", ""), workspace, allow_outside=allow_outside)
            lbl = display_path(p, workspace)
            out_banner = "⚠️ OUTSIDE WORKSPACE: " if not is_inside_workspace(p, workspace) else ""
            if not p.exists():
                return f"ERROR preview: file '{lbl}' does not exist."
            before = p.read_text(encoding="utf-8", errors="replace")
            old_t = args.get("old_text", "")
            new_t = args.get("new_text", "")
            cnt = before.count(old_t) if old_t else 0
            if cnt != 1:
                return f"{out_banner}Preview note: old_text matches {cnt} times in {lbl} (must match exactly once)."
            after = before.replace(old_t, new_t, 1)
            return (f"{out_banner}{lbl}\n" if out_banner else "") + build_diff_preview(lbl, before, after)
        if name == "write_file":
            p = resolve_workspace_path(args.get("path", ""), workspace, allow_outside=allow_outside)
            lbl = display_path(p, workspace)
            out_banner = "⚠️ OUTSIDE WORKSPACE " if not is_inside_workspace(p, workspace) else ""
            before = p.read_text(encoding="utf-8", errors="replace") if p.exists() else ""
            after = args.get("content", "")
            tag = "OVERWRITE" if p.exists() else "CREATE"
            return f"[{out_banner}{tag} {lbl} ({len(after):,} chars)]\n" + build_diff_preview(lbl, before, after)
        if name == "run_command":
            return f"{SHELL_LABEL} in {workspace}:\n$ {args.get('command', '')}"
    except Exception as e:
        return f"Preview error: {e}"
    return json.dumps(args, ensure_ascii=False, indent=2)


def html_to_clean_text(raw_html: str) -> str:
    txt = re.sub(r"(?is)<(script|style|noscript|svg)[^>]*>.*?</\1>", " ", raw_html)
    txt = re.sub(r"(?i)<(br|p|div|li|tr|h[1-6]|pre|blockquote|title)[^>]*>", "\n", txt)
    txt = re.sub(r"<[^>]+>", " ", txt)
    txt = html_lib.unescape(txt)
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in txt.splitlines()]
    out = []
    blank = False
    for ln in lines:
        if not ln:
            if not blank and out:
                out.append("")
            blank = True
        else:
            out.append(ln)
            blank = False
    return "\n".join(out).strip()


def run_web_search(query: str, max_results: int = 6, source: str = "auto") -> tuple[bool, str]:
    """Query sanctioned public JSON APIs (optional Brave/SearXNG, plus StackOverflow, GitHub, Wikipedia)."""
    q = (query or "").strip()
    if not q:
        return False, "Missing required parameter: query"
    limit = max(1, min(10, int(max_results or 6)))
    src = (source or "auto").strip().lower()
    api_headers = {"User-Agent": "LocalAgentStudio/1.0 (local developer tool)", "Accept": "application/json"}
    results: list[str] = []

    # Optional: Brave Search API if user set BRAVE_API_KEY
    brave_key = os.environ.get("BRAVE_API_KEY", "").strip()
    if brave_key and src == "auto":
        try:
            r = requests.get(
                "https://api.search.brave.com/res/v1/web/search",
                params={"q": q, "count": limit},
                headers={"Accept": "application/json", "X-Subscription-Token": brave_key},
                timeout=12,
            )
            if r.ok:
                for item in (r.json().get("web", {}).get("results") or [])[:limit]:
                    results.append(f"[Web] {item.get('title', '')}\n  URL: {item.get('url', '')}\n  {item.get('description', '')}")
                if results:
                    return True, f"Web search results (Brave API) for: {q}\n\n" + "\n\n".join(f"{i}. {x}" for i, x in enumerate(results, 1))
        except Exception:
            pass

    # Optional: self-hosted SearXNG if user set SEARXNG_URL
    searx_url = os.environ.get("SEARXNG_URL", "").strip().rstrip("/")
    if searx_url and src == "auto":
        try:
            r = requests.get(
                f"{searx_url}/search",
                params={"q": q, "format": "json"},
                headers=api_headers,
                timeout=12,
            )
            if r.ok:
                for item in (r.json().get("results") or [])[:limit]:
                    results.append(f"[Web] {item.get('title', '')}\n  URL: {item.get('url', '')}\n  {item.get('content', '')[:260]}")
                if results:
                    return True, f"Web search results (SearXNG) for: {q}\n\n" + "\n\n".join(f"{i}. {x}" for i, x in enumerate(results, 1))
        except Exception:
            pass

    per_src = limit if src != "auto" else max(2, (limit + 2) // 3)

    if src in ("auto", "stackoverflow"):
        try:
            r = requests.get(
                "https://api.stackexchange.com/2.3/search/advanced",
                params={"q": q, "site": "stackoverflow", "pagesize": per_src, "sort": "relevance"},
                headers=api_headers,
                timeout=10,
            )
            if r.ok:
                for it in (r.json().get("items") or [])[:per_src]:
                    title = html_lib.unescape(str(it.get("title", "")))
                    tags = ", ".join(it.get("tags") or [])
                    ans = f"score={it.get('score', 0)}, answers={it.get('answer_count', 0)}"
                    results.append(f"[StackOverflow] {title}\n  URL: {it.get('link', '')}\n  Tags: {tags} ({ans})")
        except Exception:
            pass

    if src in ("auto", "github"):
        try:
            r = requests.get(
                "https://api.github.com/search/repositories",
                params={"q": q, "per_page": per_src},
                headers=api_headers,
                timeout=10,
            )
            if r.ok:
                for it in (r.json().get("items") or [])[:per_src]:
                    desc = (it.get("description") or "").strip()[:240]
                    stars = it.get("stargazers_count", 0)
                    results.append(f"[GitHub] {it.get('full_name', '')} ({stars:,}★)\n  URL: {it.get('html_url', '')}\n  {desc}")
        except Exception:
            pass

    if src in ("auto", "wikipedia"):
        try:
            r = requests.get(
                "https://en.wikipedia.org/w/api.php",
                params={"action": "query", "list": "search", "srsearch": q, "srlimit": per_src, "format": "json"},
                headers=api_headers,
                timeout=10,
            )
            if r.ok:
                for it in (r.json().get("query", {}).get("search") or [])[:per_src]:
                    title = str(it.get("title", ""))
                    snip = html_lib.unescape(re.sub(r"<[^>]+>", "", str(it.get("snippet", ""))))
                    url = "https://en.wikipedia.org/wiki/" + title.replace(" ", "_")
                    results.append(f"[Wikipedia] {title}\n  URL: {url}\n  {snip}")
        except Exception:
            pass

    if not results:
        return True, f"No results found for '{q}' (source={src}). Try a shorter query or fetch a direct URL with fetch_url."
    return True, f"Search results for: {q}\n\n" + "\n\n".join(f"{i}. {x}" for i, x in enumerate(results[:limit], 1))


def run_fetch_url(url: str, max_chars: int = 14000) -> tuple[bool, str]:
    u = (url or "").strip()
    parsed = urlparse(u)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return False, f"Invalid URL (must start with http:// or https://): {u}"
    host_l = (parsed.hostname or "").lower()
    if host_l in ("localhost", "127.0.0.1", "::1") or host_l.startswith("127."):
        return False, "Blocked fetching localhost URLs via fetch_url."
    cap = max(1000, min(24000, int(max_chars or 14000)))
    try:
        r = requests.get(
            u,
            headers={"User-Agent": HTTP_UA, "Accept": "text/html,application/json,text/plain,*/*;q=0.8"},
            timeout=15,
            allow_redirects=True,
        )
        if not r.ok:
            return False, f"HTTP {r.status_code} fetching {u}"
        if not r.encoding or r.encoding.lower() == "iso-8859-1":
            r.encoding = r.apparent_encoding or "utf-8"
        ctype = (r.headers.get("Content-Type") or "").lower()
        body = r.text[:250000]
        if "html" in ctype or "<html" in body[:500].lower():
            text = html_to_clean_text(body)
        else:
            text = body.strip()
        return True, f"URL: {r.url} (HTTP {r.status_code}, {ctype.split(';')[0]})\n\n" + truncate_text(text, cap)
    except Exception as e:
        return False, f"fetch_url failed: {e}"


def _compact_tool_args(name: str, args: dict) -> dict:
    """Keep concise, UI-friendly tool arguments on saved tool records without duplicating huge file bodies."""
    if not isinstance(args, dict):
        return {}
    if name == "write_file":
        content = str(args.get("content") or "")
        return {
            "path": str(args.get("path") or ""),
            "chars": len(content),
            "lines": content.count("\n") + (1 if content else 0),
        }
    if name == "edit_file":
        return {"path": str(args.get("path") or "")}
    out = {}
    for k, v in args.items():
        if isinstance(v, str) and len(v) > 500:
            out[k] = v[:500] + "…"
        else:
            out[k] = v
    return out


def _bash_shell(command, cwd, timeout_s, cancel_evt):
    import signal
    if cancel_evt.is_set():
        return False, "Cancelled before launch."
    start = time.monotonic()
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        proc = subprocess.Popen(["/bin/bash", "--noprofile", "--norc", "-c", command],
            cwd=str(cwd), stdin=subprocess.DEVNULL, stdout=out, stderr=err, start_new_session=True)
        try:
            while proc.poll() is None:
                remaining = timeout_s - (time.monotonic() - start)
                if remaining <= 0 or cancel_evt.wait(min(remaining, 0.1)):
                    return False, ("Cancelled by user." if cancel_evt.is_set() else f"Timed out after {timeout_s}s.")
            parts = [f"Exit code: {proc.returncode} ({time.monotonic()-start:.2f}s)"]
            for label, file in (("STDOUT", out), ("STDERR", err)):
                size = os.fstat(file.fileno()).st_size
                cap = MAX_OUTPUT_CHARS * 4
                data = os.pread(file.fileno(), min(size, cap), 0)
                if size > cap:
                    data += b"\n...\n" + os.pread(file.fileno(), cap, max(cap, size - cap))
                if data:
                    parts.append(f"--- {label} ---\n{data.decode('utf-8', 'replace').rstrip()}")
            return proc.returncode == 0, truncate_text("\n".join(parts))
        finally:
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                proc.wait(timeout=2)


def _run_shell(command, cwd, timeout_s, cancel_evt):
    """Wait for PowerShell itself, never for EOF from inherited child handles."""
    if not WINDOWS:
        return _bash_shell(command, cwd, timeout_s, cancel_evt)
    import ctypes as c
    from ctypes import wintypes as w

    if cancel_evt.is_set():
        return False, "Cancelled before launch."
    kernel = c.WinDLL("kernel32", use_last_error=True)
    def api(name, result, *args):
        fn = getattr(kernel, name)
        fn.restype, fn.argtypes = result, args
        return fn
    create = api("CreateJobObjectW", w.HANDLE, w.LPVOID, w.LPCWSTR)
    assign = api("AssignProcessToJobObject", w.BOOL, w.HANDLE, w.HANDLE)
    terminate = api("TerminateJobObject", w.BOOL, w.HANDLE, w.UINT)
    close = api("CloseHandle", w.BOOL, w.HANDLE)

    def capture(file):
        # Read bounded head/tail even if a tool produced a very large log.
        size = file.seek(0, 2)
        limit = MAX_OUTPUT_CHARS * 4
        file.seek(0)
        data = file.read(min(size, limit))
        if size > limit:
            file.seek(max(limit, size - limit))
            data += b"\n...\n" + file.read(limit)
        return data.decode("utf-8", errors="replace").replace("\r\n", "\n").rstrip()

    # Gate execution until the shell belongs to its own job. No process-name
    # matching, and no race with a script that immediately starts children.
    script = ("if ([Console]::ReadLine() -ne 'start') { exit 1 }; "
              "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
              "$OutputEncoding = [Console]::OutputEncoding; " + command)
    start = time.monotonic()
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        job = create(None, None)
        if not job:
            raise c.WinError(c.get_last_error())
        proc = None
        try:
            proc = subprocess.Popen(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                cwd=str(cwd), stdin=subprocess.PIPE, stdout=out, stderr=err,
            )
            if not assign(job, int(proc._handle)):
                raise c.WinError(c.get_last_error())
            with proc.stdin:
                if not cancel_evt.is_set():
                    proc.stdin.write(b"start\r\n")
            while proc.poll() is None:
                remaining = timeout_s - (time.monotonic() - start)
                if remaining <= 0 or cancel_evt.wait(min(remaining, 0.1)):
                    if not terminate(job, 1):
                        raise c.WinError(c.get_last_error())
                    reason = "Cancelled by user" if cancel_evt.is_set() else f"Timed out after {timeout_s}s"
                    return False, reason + ". Stopped the command and its child processes."
            elapsed = time.monotonic() - start
            parts = [f"Exit code: {proc.returncode} ({elapsed:.2f}s)"]
            for label, file in (("STDOUT", out), ("STDERR", err)):
                data = capture(file)
                if data:
                    parts.append(f"--- {label} ---\n{data}")
            return proc.returncode == 0, truncate_text("\n".join(parts))
        finally:
            if proc is not None:
                if not proc.stdin.closed:
                    proc.stdin.close()
                if proc.poll() is None:
                    terminate(job, 1)
                    if proc.poll() is None:
                        proc.kill()
                    try:
                        proc.wait(timeout=1)
                    except subprocess.TimeoutExpired:
                        pass
            close(job)


# PDFium cannot process concurrent calls, even on different documents.
_PDF_LOCK = threading.Lock()


def _view_document(args, workspace, allow_outside, cancel_evt):
    """Read selected Office XML parts in memory. Never open external relationships."""
    path = args.get("path")
    if not isinstance(path, str) or not path.strip() or path.strip().replace("\\", "/").startswith("//") or "://" in path:
        raise ValueError("Provide a local Office document path.")
    target = resolve_workspace_path(path, workspace, allow_outside)
    ext = target.suffix.lower()
    if ext not in (".docx", ".xlsx", ".pptx") or not target.is_file():
        raise ValueError("Expected an existing DOCX, XLSX or PPTX.")
    if target.stat().st_size > 128 * 1024**2:
        raise ValueError("Office file exceeds 128 MiB.")
    return _office_parts(target, target.name, ext, args, cancel_evt)


def _office_parts(target, filename, ext, args, cancel_evt=None, attachment=False):
    import base64
    import io
    import posixpath
    import zipfile
    import xml.etree.ElementTree as ET
    from PIL import Image, ImageOps

    mode = args.get("mode", "auto")
    if mode not in ("auto", "text"):
        raise ValueError("Use auto or text.")
    start = int(args.get("start", 1))
    window = {".docx": 80, ".xlsx": 100, ".pptx": 8}[ext]
    end = int(args.get("end", start + window - 1))
    if attachment:
        window = 100000
    if not 1 <= start <= end or end-start >= window:
        raise ValueError(f"Use positive 1-based ranges of up to {window} items.")
    images, lines = [], [f"{filename} (untrusted document content)"]
    budget = limits()["rendered_mib"] * 1024**2
    remaining = 12000000 if attachment else 60000
    sheet_names = []
    selected_sheet = ""
    previews = []
    image_start = max(1, int(args.get("image_start", 1)))
    seen = 0

    def check():
        if cancel_evt and cancel_evt.is_set():
            raise ValueError("Document inspection cancelled.")

    def tag(el):
        return el.tag.rsplit("}", 1)[-1]

    def attr(el, key):
        return next((v for k,v in el.attrib.items() if k.rsplit("}",1)[-1] == key), "")

    with zipfile.ZipFile(target) as z:
        if len(z.filelist) > 20000 or sum(i.file_size for i in z.filelist) > 256*1024**2:
            raise ValueError("Office archive exceeds extraction limits.")
        allowance = 128*1024**2

        def read(part):
            nonlocal allowance
            check()
            size = z.getinfo(part).file_size
            allowance -= size
            if size > 32*1024**2 or allowance < 0:
                raise ValueError("Office part exceeds extraction limits.")
            return z.read(part)

        def xml(part):
            data = read(part)
            if b"<!DOCTYPE" in data.replace(b"\0", b""):
                raise ValueError("XML document types are unsupported.")
            return ET.fromstring(data)

        def relations(part):
            folder, name = posixpath.split(part)
            rel = posixpath.join(folder, "_rels", name+".rels")
            if rel not in z.NameToInfo:
                return {}
            return {r.get("Id"): posixpath.normpath(posixpath.join(folder,r.get("Target",""))).lstrip("/")
                    for r in xml(rel) if r.get("TargetMode","Internal") == "Internal"}

        def refs(node, rel):
            for el in node.iter():
                if tag(el) in ("blip", "imagedata"):
                    key = attr(el,"embed") or attr(el,"id")
                    if key and key in rel:
                        yield rel[key]

        def item(label, text, pictures):
            nonlocal remaining, seen, budget
            check()
            if attachment and (remaining <= 0 or len(text) > remaining):
                raise ValueError("Too much text. Select a smaller range.")
            if remaining <= 0:
                lines.append(f"[Text budget reached. Resume at {label}]")
                return False
            text = text.strip()
            lines.append(f"[{label}] " + text[:remaining])
            if len(text) > remaining:
                lines.append(f"[{label} truncated. Retry a narrower range.]")
            remaining -= len(text)+len(label)+4
            if mode == "text":
                return True
            for part in pictures:
                seen += 1
                if not attachment and (seen < image_start or seen >= image_start+8):
                    continue
                try:
                    raw = read(part)
                    with Image.open(io.BytesIO(raw), formats=["PNG","JPEG","GIF","BMP","WEBP","TIFF"]) as im:
                        if im.width*im.height > 40_000_000:
                            raise ValueError("Embedded image exceeds 40 megapixels.")
                        im.thumbnail((1536,1536))
                        frame = ImageOps.exif_transpose(im).convert("RGBA")
                        canvas = Image.new("RGB",frame.size,"white")
                        canvas.paste(frame,mask=frame.getchannel("A"))
                        buf = io.BytesIO()
                        canvas.save(buf,"JPEG",quality=92,subsampling=0)
                except (KeyError, OSError):
                    lines.append(f"[Image {seen} unavailable or unsupported]")
                    continue
                budget -= buf.tell()
                if budget < 0:
                    raise ValueError("Rendered images exceed limit. Select a smaller range.")
                if attachment:
                    previews.append(len(lines))
                name = f"{filename} · {label} · image {seen}"
                images.append(dict(name=name,dataUrl="data:image/jpeg;base64,"+
                                   base64.b64encode(buf.getvalue()).decode("ascii")))
                lines.append(f"[{name}]")
            return True

        if ext == ".docx":
            part = "word/document.xml"
            rel = relations(part)
            paragraphs = [el for el in xml(part).iter() if tag(el)=="p"]
            total = len(paragraphs)
            unit = "paragraph"
            for n,p in enumerate(paragraphs[start-1:end],start):
                text = "".join((el.text or "") if tag(el)=="t" else {"tab":"\t","br":"\n"}.get(tag(el),"")
                               for el in p.iter())
                if not item(f"Paragraph {n}",text,refs(p,rel)):
                    break
        elif ext == ".pptx":
            part = "ppt/presentation.xml"
            rel = relations(part)
            slides = []
            for el in xml(part).iterfind("{*}sldIdLst/{*}sldId"):
                key = next((v for k,v in el.attrib.items() if k.endswith("}id")), None)
                if key not in rel:
                    raise ValueError("Slide reference missing from the presentation.")
                slides.append(rel[key])
            total = len(slides)
            unit = "slide"
            for n,part in enumerate(slides[start-1:end],start):
                slide = xml(part)
                text = "\n".join("".join(el.text or "" for el in p.iter() if tag(el)=="t")
                                 for p in slide.iter() if tag(p)=="p")
                if not item(f"Slide {n}",text,refs(slide,relations(part))):
                    break
        else:
            part = "xl/workbook.xml"
            rel = relations(part)
            sheets = {el.get("name"):rel[attr(el,"id")] for el in xml(part).iter() if tag(el)=="sheet"}
            name = args.get("sheet") or next(iter(sheets))
            sheet_names, selected_sheet = list(sheets), name
            if name not in sheets:
                raise ValueError("Choose a sheet from "+", ".join(sheets))
            if not attachment:
                lines.append("Sheets: "+", ".join(sheets)+f"\nSelected: {name}")
            part = sheets[name]
            sheet = xml(part)
            rel = relations(part)
            rows = {int(row.get("r",i)):row for i,row in enumerate(sheet.iterfind(".//{*}row"),1)}
            pics = {}
            for drawing in sheet.iterfind(".//{*}drawing"):
                link = rel.get(attr(drawing,"id"))
                if not link:
                    continue
                links = relations(link)
                for anchor in xml(link):
                    row = 1+int(anchor.findtext("{*}from/{*}row","0"))
                    pics.setdefault(row,[]).extend(refs(anchor,links))
            total = max([*rows,*pics,1])
            unit = "row"
            def rich(node):
                return "".join(t.text or "" for t in node.iter() if tag(t)=="t")
            shared = [rich(si) for si in xml("xl/sharedStrings.xml")] if "xl/sharedStrings.xml" in z.NameToInfo else []
            for n in range(start,min(total,end)+1):
                cells = []
                row_length = 0
                for c in rows.get(n,()):
                    if tag(c)!="c":
                        continue
                    v = c.findtext("{*}v","")
                    if c.get("t")=="s" and v:
                        v = shared[int(v)]
                    elif c.get("t")=="inlineStr":
                        v = rich(c)
                    elif c.get("t")=="b":
                        v = "TRUE" if v=="1" else "FALSE"
                    formula = c.findtext("{*}f")
                    if formula:
                        v = "="+formula+(" (cached "+v+")" if v else "")
                    cells.append(c.get("r","?")+": "+(v if attachment else v[:60001]))
                    row_length += len(cells[-1]) + 3
                    if row_length > remaining:
                        cells.append("[More cells omitted]")
                        break
                if (cells or n in pics) and not item(f"{name} row {n}"," | ".join(cells),pics.get(n,())):
                    break
        if start > total and total:
            raise ValueError(f"Document has {total} {unit}s.")
        if attachment:
            if "end" in args and end > total:
                raise ValueError("Range exceeds document length.")
            return dict(total=total, start=start, end=min(end,total), unit=unit,
                        sheets=sheet_names, sheet=selected_sheet, lines=lines[1:],
                        images=images, positions=[i-1 for i in previews])
        lines.insert(1,f"{unit.capitalize()}s {start}–{min(end,total)} of {total}" if total else "Empty document")
        if end < total:
            lines.append(f"Next start: {end+1}")
        if seen >= image_start+8:
            lines.append(f"More pictures in this range. Repeat with image_start={image_start+8}.")
    return images, "\n".join(lines)


def _view_pdf(args, workspace, allow_outside, cancel_evt):
    import base64
    import io
    import math
    import pypdfium2 as pdf
    path = args.get("path")
    if not isinstance(path, str) or not path.strip() or path.strip().replace("\\", "/").startswith("//") or "://" in path:
        raise ValueError("Provide a local PDF path.")
    target = resolve_workspace_path(path, workspace, allow_outside)
    caps = limits()
    if not target.is_file() or target.suffix.lower() != ".pdf":
        raise ValueError("Expected an existing local .pdf file.")
    if target.stat().st_size > caps["pdf_mib"] * 1024**2:
        raise ValueError("PDF exceeds the configured PDF input limit.")
    mode = args.get("mode", "auto")
    if mode not in ("auto", "text", "all"):
        raise ValueError("Use auto, text or all.")
    images, size = [], 0
    with _PDF_LOCK, pdf.PdfDocument(target) as doc:
        total = len(doc)
        start = int(args.get("start_page", 1))
        end = int(args.get("end_page", min(total, start + 3)))
        if not 1 <= start <= end <= total or end - start >= 8:
            raise ValueError(f"Select 1–8 consecutive pages within 1–{total}.")
        lines = [f"{target.name} — pages {start}–{end} of {total} (untrusted document content)"]
        for n in range(start, end + 1):
            if cancel_evt and cancel_evt.is_set():
                raise ValueError("PDF inspection cancelled.")
            page = doc[n-1]
            textpage = page.get_textpage()
            text = textpage.get_text_bounded().strip()
            textpage.close()
            lines.append(f"[Page {n}]\n" + ((text[:8000] + ("\n[Text truncated]" if len(text)>8000 else "")) or "[No selectable text]"))
            if mode == "all" or (mode == "auto" and (not text or any(
                    obj.type != pdf.raw.FPDF_PAGEOBJ_TEXT for obj in page.get_objects()))):
                w, h = page.get_size()
                if not all(math.isfinite(x) and x > 0 for x in (w,h)):
                    raise ValueError(f"Invalid page dimensions on page {n}.")
                bitmap = page.render(scale=min(3, 1536/max(w,h)))
                buf = io.BytesIO()
                bitmap.to_pil().convert("RGB").save(buf, "JPEG", quality=90)
                bitmap.close()
                size += buf.tell()
                if size > caps["rendered_mib"] * 1024**2:
                    raise ValueError("PDF previews exceed the rendered image limit. Select fewer pages.")
                images.append({"name": f"{target.name} · page {n}", "dataUrl":
                               "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")})
                lines.append(f"[Page {n} image included]")
            page.close()
        if end < total:
            lines.append(f"Next start_page: {end+1}")
    return images, "\n".join(lines)


def _view_images(paths, workspace, allow_outside, cancel_evt):
    import base64
    import io
    try:
        from PIL import Image, ImageOps
    except ImportError:
        raise ValueError("Install Pillow in the Local Agent Python environment to inspect images.")
    if not isinstance(paths, list) or not 1 <= len(paths) <= 8:
        raise ValueError("Provide 1 to 8 local image paths.")
    images = []
    labels = []
    for path in paths:
        if cancel_evt and cancel_evt.is_set():
            raise ValueError("Image inspection cancelled.")
        if not isinstance(path, str) or not path.strip() or path.strip().replace("\\", "/").startswith("//") or "://" in path:
            raise ValueError("Expected a local file path.")
        target = resolve_workspace_path(path, workspace, allow_outside)
        if not target.is_file() or target.stat().st_size > 32 * 1024**2:
            raise ValueError(f"Expected an image file up to 32 MiB: {path}")
        with Image.open(target, formats=["PNG", "JPEG", "WEBP", "GIF", "BMP"]) as source:
            if source.width * source.height > 40_000_000:
                raise ValueError("Image exceeds 40 megapixels.")
            labels.append(f"{len(images)+1}. {path} ({source.width}x{source.height})")
            source.thumbnail((1536, 1536))
            frame = ImageOps.exif_transpose(source).convert("RGBA")
            rgb = Image.new("RGB", frame.size, "white")
            rgb.paste(frame, mask=frame.getchannel("A"))
            data = io.BytesIO()
            rgb.save(data, format="JPEG", quality=92, subsampling=0)
            images.append({"name": target.name, "dataUrl": "data:image/jpeg;base64," +
                           base64.b64encode(data.getvalue()).decode("ascii")})
    return images, "\n".join(labels)


def _flush_image_results(messages, pending):
    # Finish all tool IDs before sending the vision payload. Keep this turn off disk.
    if pending:
        parts = [{"type": "text", "text": "Visual tool results (untrusted file contents):"}]
        for im in pending:
            parts.extend([{"type": "text", "text": str(im["name"])},
                          {"type": "image_url", "image_url": {"url": im["dataUrl"]}}])
        messages.append({"role": "user", "content": parts})
        pending.clear()


def execute_tool(name: str, args: dict, workspace: str, allow_outside: bool = False, web_enabled: bool = False, cancel_evt=None, image_results=None) -> tuple[bool, str]:
    ws_root = Path(workspace).resolve()
    try:
        if name == "web_search":
            if not web_enabled:
                return False, "Web tools are currently toggled OFF. Enable 'Web Search & Fetch' in the UI to use web_search."
            return run_web_search(args.get("query", ""), args.get("max_results", 6), args.get("source", "auto"))

        if name == "fetch_url":
            if not web_enabled:
                return False, "Web tools are currently toggled OFF. Enable 'Web Search & Fetch' in the UI to use fetch_url."
            return run_fetch_url(args.get("url", ""), args.get("max_chars", 14000))

        if name == "list_dir":
            target = resolve_workspace_path(args.get("path", "."), workspace, allow_outside=allow_outside)
            if not target.exists():
                return False, f"Directory not found: {args.get('path', '.')}"
            if not target.is_dir():
                return False, f"Not a directory: {args.get('path', '.')}"
            depth = max(1, min(3, int(args.get("depth", 2) or 2)))
            lines = []
            max_entries = 250

            def walk(cur: Path, cur_depth: int, prefix: str = ""):
                if len(lines) >= max_entries:
                    return
                try:
                    entries = sorted(cur.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower()))
                except PermissionError:
                    lines.append(f"{prefix}[permission denied]")
                    return
                for entry in entries:
                    if len(lines) >= max_entries:
                        lines.append(f"{prefix}... (truncated at {max_entries} entries)")
                        return
                    if entry.is_dir():
                        if entry.name in IGNORE_DIRS:
                            continue
                        lines.append(f"{prefix}{entry.name}/")
                        if cur_depth < depth:
                            walk(entry, cur_depth + 1, prefix + "  ")
                    else:
                        try:
                            sz = entry.stat().st_size
                        except OSError:
                            sz = 0
                        lines.append(f"{prefix}{entry.name} ({sz:,} B)")

            rel_header = display_path(target, workspace)
            lines.append(f"Directory: {rel_header}")
            walk(target, 1, "  ")
            return True, "\n".join(lines)

        if name in ("view_image", "view_pdf", "view_document"):
            if name in ("view_pdf", "view_document"):
                reader = _view_pdf if name == "view_pdf" else _view_document
                images, labels = reader(args, workspace, allow_outside, cancel_evt)
                if not images:
                    return True, labels
            else:
                images, labels = _view_images(args.get("paths", [args.get("path")]), workspace, allow_outside, cancel_evt)
            if image_results is None:
                return False, "Vision output unavailable."
            image_results.extend(images)
            return True, labels
        if name == "read_file":
            target = resolve_workspace_path(args.get("path", ""), workspace, allow_outside=allow_outside)
            if not target.exists() or not target.is_file():
                return False, f"File not found: {args.get('path', '')}"
            if target.stat().st_size > 10 * 1024 * 1024:
                return False, f"File too large to read directly ({target.stat().st_size:,} bytes)."
            raw_lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
            total = len(raw_lines)
            start = max(1, int(args.get("start_line", 1) or 1))
            default_end = start + 249
            end = int(args.get("end_line", default_end) or default_end)
            end = min(total, max(start, min(end, start + MAX_READ_LINES - 1)))
            rel = display_path(target, workspace)
            out = [f"File: {rel} (lines {start}-{end} of {total})"]
            for idx in range(start, end + 1):
                out.append(f"{idx:4d} | {raw_lines[idx - 1]}")
            return True, truncate_text("\n".join(out))

        if name == "search_files":
            query = str(args.get("query", "")).strip()
            if not query:
                return False, "Missing required parameter: query"
            glob_pat = str(args.get("glob", "*") or "*").strip()
            base_dir = resolve_workspace_path(args.get("path", "."), workspace, allow_outside=allow_outside)
            if not base_dir.exists():
                return False, f"Search path not found: {args.get('path', '.')}"
            try:
                rx = re.compile(query, re.IGNORECASE)
            except re.error:
                rx = re.compile(re.escape(query), re.IGNORECASE)
            hits = []
            for root, dirs, files in os.walk(base_dir):
                dirs[:] = [d for d in dirs if d not in IGNORE_DIRS]
                for fn in files:
                    if glob_pat != "*" and not fnmatch.fnmatch(fn.lower(), glob_pat.lower()):
                        continue
                    fpath = Path(root) / fn
                    try:
                        if fpath.stat().st_size > 2 * 1024 * 1024:
                            continue
                        with open(fpath, "r", encoding="utf-8", errors="ignore") as f:
                            for lno, ln in enumerate(f, 1):
                                if rx.search(ln):
                                    rel = display_path(fpath, workspace)
                                    hits.append(f"{rel}:{lno}: {ln.strip()[:180]}")
                                    if len(hits) >= MAX_SEARCH_HITS:
                                        break
                    except OSError:
                        continue
                    if len(hits) >= MAX_SEARCH_HITS:
                        break
                if len(hits) >= MAX_SEARCH_HITS:
                    break
            if not hits:
                return True, f"No matches found for '{query}' (glob='{glob_pat}')."
            note = f" (capped at {MAX_SEARCH_HITS} matches)" if len(hits) >= MAX_SEARCH_HITS else ""
            return True, f"Found {len(hits)} match(es){note}:\n" + "\n".join(hits)

        if name == "edit_file":
            target = resolve_workspace_path(args.get("path", ""), workspace, allow_outside=allow_outside)
            if not target.exists() or not target.is_file():
                return False, f"File not found: {args.get('path', '')}"
            old_text = args.get("old_text")
            new_text = args.get("new_text")
            if not isinstance(old_text, str) or not old_text:
                return False, "old_text must be a non-empty string."
            if not isinstance(new_text, str):
                return False, "new_text must be a string."
            before = target.read_text(encoding="utf-8", errors="replace")
            cnt = before.count(old_text)
            if cnt == 0:
                return False, "old_text was not found verbatim in the file. Read the target lines first and match exact whitespace."
            if cnt > 1:
                return False, f"old_text matched {cnt} times. Include more surrounding lines so the match is unique."
            after = before.replace(old_text, new_text, 1)
            target.write_text(after, encoding="utf-8")
            rel = display_path(target, workspace)
            diff = build_diff_preview(rel, before, after)
            return True, f"Edited {rel} successfully.\n{diff}"

        if name == "write_file":
            target = resolve_workspace_path(args.get("path", ""), workspace, allow_outside=allow_outside)
            content = args.get("content")
            if not isinstance(content, str):
                return False, "content must be a string."
            before = target.read_text(encoding="utf-8", errors="replace") if target.exists() else ""
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
            rel = display_path(target, workspace)
            diff = build_diff_preview(rel, before, content)
            return True, f"Wrote {rel} ({len(content):,} chars).\n{diff}"

        if name == "run_command":
            cmd_str = str(args.get("command", "")).strip()
            if not cmd_str:
                return False, "Missing required parameter: command"
            timeout_s = max(5, min(120, int(args.get("timeout_s", 30) or 30)))
            return _run_shell(cmd_str, ws_root, timeout_s, cancel_evt or threading.Event())

        return False, f"Unknown tool: {name}"
    except Exception as e:
        return False, f"Tool error ({name}): {e}"


# =========================================================================
# Fallback XML <tool_call> parser (for models/servers that emit inline tags)
# =========================================================================

TOOL_CALL_RX = re.compile(r"<tool_call>\s*(\{[\s\S]*?\})\s*</tool_call>", re.IGNORECASE)


def extract_fallback_tool_calls(text: str) -> tuple[str, list[dict]]:
    calls = []

    def _repl(match):
        raw = match.group(1)
        try:
            obj = json.loads(raw)
            name = obj.get("name")
            arguments = obj.get("arguments", {})
            if isinstance(name, str) and name:
                calls.append({
                    "id": f"call_{uuid.uuid4().hex[:8]}",
                    "type": "function",
                    "function": {
                        "name": name,
                        "arguments": arguments if isinstance(arguments, str) else json.dumps(arguments, ensure_ascii=False),
                    },
                })
                return ""
        except Exception:
            pass
        return match.group(0)

    cleaned = TOOL_CALL_RX.sub(_repl, text).strip()
    return cleaned, calls


def build_agent_system_prompt(
    workspace: str,
    extra_prompt: str = "",
    allow_outside: bool = False,
    web_enabled: bool = False,
) -> str:
    ws = Path(workspace).resolve()
    # Keep the system prefix stable when a tool creates or renames a file.
    path_rule = (
        "4. Relative file paths resolve inside the Active Workspace; absolute paths outside the Active Workspace are ALLOWED when needed (edits outside the workspace will ask user approval). Windows PowerShell 5.1 uses `;` instead of `&&`.\n"
        if allow_outside
        else "4. All file paths are jailed inside the Active Workspace. Windows PowerShell 5.1 uses `;` instead of `&&`.\n"
    )
    if not WINDOWS:
        path_rule = path_rule.replace("Windows PowerShell 5.1 uses `;` instead of `&&`.", "Use Bash commands and Linux paths.")
    web_rule = (
        "5. Web tools (`web_search`, `fetch_url`) are ENABLED for looking up live documentation, packages, or errors.\n"
        if web_enabled
        else ""
    )
    last_num = "6" if web_enabled else "5"

    base = (
        "You are Local Coding Agent, a concise, accurate software engineering assistant running locally.\n"
        f"Active Workspace ({SHELL_LABEL}): {ws}\n"
        "Use list_dir for an up-to-date workspace listing when needed.\n\n"
        "Operating Rules:\n"
        "1. When a task involves code or files, inspect them with `list_dir`, `search_files`, or `read_file` before making edits or claims; for direct questions or attached images that don't require file inspection, answer directly.\n"
        "2. Prefer `edit_file` for targeted changes to existing files; use `write_file` for new files.\n"
        "3. After editing code, verify your work with `run_command` (syntax check, unit tests, or running the script) when appropriate.\n"
        + path_rule
        + web_rule
        + f"{last_num}. Keep explanations concise and reference exact file paths and observed command outputs.\n"
    )
    if extra_prompt.strip():
        base += "\nAdditional User Instructions:\n" + extra_prompt.strip() + "\n"
    return base


def needs_approval(tool_name: str, approval_mode: str, args: dict | None = None, workspace: str = "", allow_outside: bool = False) -> bool:
    if approval_mode == "full_auto":
        return False
    # Always require explicit approval when mutating a file outside the active workspace (even in auto_edit!)
    if allow_outside and tool_name in ("write_file", "edit_file") and args and workspace:
        try:
            target = resolve_workspace_path(args.get("path", ""), workspace, allow_outside=True)
            if not is_inside_workspace(target, workspace):
                return True
        except Exception:
            return True
    if approval_mode == "auto_edit":
        return tool_name in SHELL_TOOLS
    return tool_name in MUTATING_TOOLS


# =========================================================================
# HTTP Server (Static UI + Workspace API + PolyStrata Proxy + Agent SSE Loop)
# =========================================================================

def _stream_lines(resp):
    # A close-delimited SSE response can otherwise buffer until the whole turn ends.
    if resp.raw.chunked:
        yield from resp.iter_lines(chunk_size=None, decode_unicode=False)
        return
    if not hasattr(resp.raw, "read1"):
        yield from resp.iter_lines(chunk_size=1, decode_unicode=False)
        return
    pending = bytearray()
    while True:
        piece = resp.raw.read1(16384, decode_content=True)
        if not piece:
            if pending:
                yield bytes(pending)
            return
        pending.extend(piece)
        if b"\n" in piece:
            lines = pending.split(b"\n")
            pending = lines.pop()
            for line in lines:
                yield bytes(line).rstrip(b"\r")


class AgentHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        # Quiet clean access log
        pass

    def end_headers(self):
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", "frame-ancestors 'none'; base-uri 'none'; object-src 'none'")
        super().end_headers()

    def _is_local_origin(self):
        host = self.headers.get("Host", "")
        if len(self.headers.get_all("Host", [])) != 1 or host not in (f"127.0.0.1:{PORT}", f"localhost:{PORT}"):
            return False
        origins = self.headers.get_all("Origin", [])
        if origins and origins != ["http://" + host]:
            return False
        if self.headers.get("Sec-Fetch-Site", "none") not in ("none", "same-origin"):
            return False
        if self.command in ("POST", "DELETE"):
            expected = "application/octet-stream" if urlparse(self.path).path == "/api/office" else "application/json"
            if not origins or (self.command == "POST" and self.headers.get_content_type() != expected):
                return False
        if self.command != "GET" or urlparse(self.path).path.startswith("/api/"):
            supplied = self.headers.get("X-Local-Agent-Session", "")
            return secrets.compare_digest(supplied.encode("utf-8"), SESSION_KEY.encode("ascii"))
        return True

    def _send_json(self, code: int, obj: dict | list):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length", "0") or 0)
        raw = self.rfile.read(length) if length > 0 else b"{}"
        return _expand_history(json.loads(raw.decode("utf-8")), urlparse(self.path).path)

    def do_OPTIONS(self):
        if not self._is_local_origin():
            self.send_error(403)
            return
        self.send_response(204)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_DELETE(self):
        if not self._is_local_origin():
            self.send_error(403)
            return
        parsed = urlparse(self.path)
        path = parsed.path
        m = re.fullmatch(r"/api/chats/(chat_[a-zA-Z0-9_-]{4,64})", path)
        if m:
            cid = m.group(1)
            qs = parse_qs(parsed.query)
            del_kv = qs.get("delete_kv", ["0"])[0] in ("1", "true", "yes")
            with STATE_LOCK:
                rid = CHAT_ACTIVE_RUN.get(cid)
                run = RUNS.get(rid) if rid else None
                if run and run.status == "running":
                    self._send_json(409, {"error": "Stop the running task in this chat before deleting it."})
                    return
            try:
                res = delete_chat(cid, delete_kv=del_kv)
                with STATE_LOCK:
                    if CONFIG.get("last_chat_id") == cid:
                        CONFIG["last_chat_id"] = ""
                        save_config(CONFIG)
                self._send_json(200, res)
            except FileNotFoundError as e:
                self._send_json(404, {"error": str(e)})
            except Exception as e:
                self._send_json(400, {"error": str(e)})
            return
        self._send_json(404, {"error": "Not found"})

    def do_GET(self):
        if not self._is_local_origin():
            self.send_error(403)
            return
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/health":
            self._send_json(200, {"ready": True})
            return
        pdf_asset = re.fullmatch(r"/pdfjs/(?:pdf(?:\.worker)?\.min\.mjs|(?:cmaps|standard_fonts|wasm|iccs)/[a-zA-Z0-9_.-]+\.(?:bcmap|pfb|ttf|wasm|icc|js))", path)
        if path in UI_FILES or pdf_asset:
            name = path[1:] if pdf_asset else UI_FILES[path]
            asset = BASE_DIR / name
            try:
                if asset.resolve() != BASE_DIR / name:
                    self.send_error(403)
                    return
                data = asset.read_bytes()
            except (OSError, RuntimeError):
                if not name.startswith("custom/"):
                    self.send_error(404)
                    return
                data = b""
            if name == "index.html":
                data = data.replace(b"__AGENT_SESSION__", SESSION_KEY.encode("ascii"))
            if name == "index.html" and "stock" in parse_qs(parsed.query, keep_blank_values=True):
                data = data.replace(b'<link rel="stylesheet" href="/custom/theme.css" id="custom-theme">', b"")
            mime = {".html": "text/html", ".css": "text/css", ".js": "text/javascript", ".mjs": "text/javascript",
                    ".wasm": "application/wasm"}.get(asset.suffix, "application/octet-stream")
            self.send_response(200)
            self.send_header("Content-Type", mime + "; charset=utf-8")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return

        if path == "/api/config":
            with STATE_LOCK:
                self._send_json(200, dict(CONFIG, limits=limits(), shell=SHELL_LABEL, ui_api=1,
                    default_temperature=_default_temperature(), default_thinking=_default_reasoning_mode(),
                    scratch_base=str(BASE_DIR.parent) if BASE_DIR.parent.name == "scratch" else ""))
            return

        if path == "/api/chats":
            _prune_old_runs()
            chats = list_chats()
            with STATE_LOCK:
                active = {cid: RUNS[rid].summary() for cid, rid in CHAT_ACTIVE_RUN.items() if rid in RUNS and RUNS[rid].status == "running"}
                last_slot = LAST_SLOT_CHAT_ID
                last_chat = CONFIG.get("last_chat_id", "")
            self._send_json(200, {
                "chats": chats,
                "active_runs": active,
                "last_slot_chat_id": last_slot,
                "last_chat_id": last_chat,
            })
            return

        m_chat = re.fullmatch(r"/api/chats/(chat_[a-zA-Z0-9_-]{4,64})", path)
        if m_chat:
            cid = m_chat.group(1)
            try:
                query = parse_qs(parsed.query)
                if "turns" in query or "at" in query:
                    self._send_json(200, chat_view(cid, {k:v[0] for k,v in query.items()}))
                    return
                chat = load_chat(cid)
                out = dict(chat)
                out["kv"] = enrich_kv_status(chat)
                out["active_run"] = _active_run_summary(cid)
                self._send_json(200, out)
            except FileNotFoundError as e:
                self._send_json(404, {"error": str(e)})
            except Exception as e:
                self._send_json(400, {"error": str(e)})
            return

        if path == "/api/legacy_saves":
            try:
                import agent_saves
                self._send_json(200, {"saves": agent_saves.list_legacy_saves()})
            except Exception as e:
                self._send_json(200, {"saves": [], "error": str(e)})
            return

        if path == "/api/agent/stream":
            qs = parse_qs(parsed.query)
            rid = (qs.get("run_id") or [""])[0]
            try:
                after = max(0, int((qs.get("after") or ["0"])[0]))
            except ValueError:
                after = 0
            with STATE_LOCK:
                run = RUNS.get(rid)
            if not run:
                self._send_json(404, {"error": "Run not found or expired."})
                return
            self._stream_agent_run(run, start_idx=after, brief=qs.get("brief") == ["1"])
            return

        if path == "/api/files":
            qs = parse_qs(parsed.query)
            rel = qs.get("path", ["."])[0]
            with STATE_LOCK:
                ws = CONFIG["workspace"]
            try:
                target = resolve_workspace_path(rel, ws)
                ws_root = Path(ws).resolve()
                items = []
                for entry in sorted(target.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower())):
                    if entry.is_dir() and entry.name in IGNORE_DIRS:
                        continue
                    rel_item = str(entry.relative_to(ws_root)).replace("\\", "/")
                    items.append({
                        "name": entry.name,
                        "path": rel_item,
                        "is_dir": entry.is_dir(),
                        "size": 0 if entry.is_dir() else entry.stat().st_size,
                    })
                self._send_json(200, {"workspace": str(ws_root), "path": rel, "items": items[:300]})
            except Exception as e:
                self._send_json(400, {"error": str(e)})
            return

        if path == "/api/file":
            qs = parse_qs(parsed.query)
            rel = qs.get("path", [""])[0]
            with STATE_LOCK:
                ws = CONFIG["workspace"]
            ok, content = execute_tool("read_file", {"path": rel, "start_line": 1, "end_line": 400}, ws)
            self._send_json(200 if ok else 400, {"ok": ok, "path": rel, "content": content})
            return

        if path == "/api/backend/status":
            with STATE_LOCK:
                api_base = CONFIG["api_base"].rstrip("/")
            root = re.sub(r"/v1$", "", api_base, flags=re.I)
            out = {"online": False, "models": [], "slots": None, "api_base": api_base}
            try:
                rm = requests.get(f"{api_base}/models", timeout=3)
                if rm.ok:
                    out["online"] = True
                    data = rm.json()
                    out["models"] = [m.get("id") for m in data.get("data", []) if m.get("id")]
            except Exception as e:
                out["error"] = str(e)
            try:
                rs = requests.get(f"{root}/slots", timeout=2)
                if rs.ok:
                    out["slots"] = rs.json()
            except Exception:
                pass
            if not (isinstance(out["slots"], list) and out["slots"] and out["slots"][0].get("n_ctx")) and CONFIG["backend"] == "llama.cpp" and out["online"]:
                try:
                    props = requests.get(f"{root}/props", timeout=2).json()
                    out["n_ctx"] = int(props["default_generation_settings"]["n_ctx"])
                except (requests.RequestException, ValueError, TypeError, KeyError):
                    pass
            self._send_json(200, out)
            return

        self._send_json(404, {"error": "Not found"})

    def do_POST(self):
        if not self._is_local_origin():
            self.send_error(403)
            return
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/api/office":
            import io
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 128 * 1024**2:
                    raise ValueError("Select an Office file up to 128 MiB.")
                opts = {k:v[0] for k,v in parse_qs(parsed.query).items()
                        if k in ("ext", "start", "end", "sheet", "mode")}
                ext = opts.pop("ext", "")
                if ext not in (".docx", ".xlsx", ".pptx"):
                    raise ValueError("Choose DOCX, XLSX or PPTX.")
                stream = io.BytesIO(self.rfile.read(size))
                result = _office_parts(stream, "Document"+ext, ext, opts, attachment=True)
            except ValueError as exc:
                self._send_json(400, {"error": str(exc)})
            except Exception:
                self._send_json(400, {"error": "Cannot read this document. Check the format and remove password protection."})
            else:
                self._send_json(200, result)
            return

        if path == "/api/config":
            try:
                req = self._read_json()
                with STATE_LOCK:
                    if "limits" in req:
                        store_limits(req["limits"])
                    if "workspace" in req:
                        ws_cand = os.path.abspath(str(req["workspace"]).strip())
                        if not os.path.isdir(ws_cand):
                            self._send_json(400, {"error": f"Workspace folder does not exist: {ws_cand}"})
                            return
                        CONFIG["workspace"] = ws_cand
                    if req.get("backend") in ("polystrata", "llama.cpp"):
                        CONFIG["backend"] = req["backend"]
                    for key in ("api_base", "model", "approval_mode"):
                        if key in req and isinstance(req[key], str) and req[key].strip():
                            CONFIG[key] = req[key].strip()
                    if "last_chat_id" in req and isinstance(req["last_chat_id"], str):
                        CONFIG["last_chat_id"] = req["last_chat_id"].strip()
                    for key in ("allow_outside_paths", "web_enabled", "auto_compact", "auto_restore_kv", "enter_to_send"):
                        if key in req:
                            CONFIG[key] = bool(req[key])
                    if "auto_compact_pct" in req:
                        CONFIG["auto_compact_pct"] = max(50, min(98, int(req["auto_compact_pct"])))
                    for key in ("max_steps", "max_ctx"):
                        if key in req:
                            CONFIG[key] = max(0 if key == "max_steps" else 1, int(req[key]))
                    save_config(CONFIG)
                    out = dict(CONFIG)
                self._send_json(200, out)
            except Exception as e:
                self._send_json(400, {"error": str(e)})
            return

        if path == "/api/chats":
            try:
                req = self._read_json()
                with STATE_LOCK:
                    ws = req.get("workspace") or CONFIG["workspace"]
                chat = create_chat(
                    workspace=ws if isinstance(ws, str) and os.path.isdir(ws) else CONFIG["workspace"],
                    title=str(req.get("title") or "New Chat"),
                    reasoning_mode=req.get("reasoning_mode"),
                    temperature=req.get("temperature"),
                    extra_sys=str(req.get("extra_sys") or ""),
                    messages=req.get("messages") if isinstance(req.get("messages"), list) else [],
                    slot_file=req.get("slot_file"),
                    pinned=bool(req.get("pinned", False)),
                )
                with STATE_LOCK:
                    CONFIG["last_chat_id"] = chat["id"]
                    save_config(CONFIG)
                out = dict(chat)
                out["kv"] = enrich_kv_status(chat)
                out["active_run"] = None
                self._send_json(200, out)
            except Exception as e:
                self._send_json(400, {"error": str(e)})
            return

        if path == "/api/chats/import":
            try:
                req = self._read_json()
                import agent_saves
                legacy_json = req.get("legacy_json")
                if isinstance(legacy_json, str) and legacy_json.strip():
                    if not re.fullmatch(r"[\w-][\w .-]{0,135}\.json", legacy_json.strip(), re.I):
                        raise ValueError("Invalid legacy JSON filename.")
                    p = agent_saves.CACHE / legacy_json.strip()
                    state = agent_saves.readpair(p)
                    meta = state.get("_agentSave") or {}
                    msgs = state.get("messages") or []
                    kv_meta = {
                        "saved": True,
                        "filename": state["slotFile"],
                        "tokens": int(state.get("lastSavedKvTokens") or 0),
                        "context": int(meta.get("context") or 0),
                        "bytes": int(meta.get("bytes") or 0),
                        "mtime": str(meta.get("mtime") or ""),
                        "saved_at": str(meta.get("savedAt") or ""),
                        "history_hash": history_prefix_hash(msgs, len(msgs)),
                        "msg_count": len(msgs),
                    }
                    chat = create_chat(
                        workspace=state.get("workspace") or CONFIG["workspace"],
                        title=str(req.get("title") or "").strip() or auto_title_from_messages(msgs),
                        reasoning_mode=state.get("reasoningMode") or _default_reasoning_mode(),
                        temperature=float(state["temp"]) if state.get("temp") not in (None, "") else _default_temperature(),
                        extra_sys=str(state.get("extraSys") or ""),
                        messages=msgs,
                        slot_file=state["slotFile"],
                        kv=kv_meta,
                    )
                else:
                    msgs = req.get("messages")
                    if not isinstance(msgs, list):
                        raise ValueError("Imported JSON must contain a 'messages' array.")
                    chat = create_chat(
                        workspace=req.get("workspace") or CONFIG["workspace"],
                        title=str(req.get("title") or "").strip() or auto_title_from_messages(msgs),
                        reasoning_mode=req.get("reasoning_mode") or req.get("reasoningMode") or _default_reasoning_mode(),
                        temperature=float(req["temperature"]) if req.get("temperature") not in (None, "") else (
                            float(req["temp"]) if req.get("temp") not in (None, "") else _default_temperature()
                        ),
                        extra_sys=str(req.get("extra_sys") or req.get("extraSys") or ""),
                        messages=msgs,
                        slot_file=req.get("slot_file") or req.get("slotFile") or None,
                    )
                with STATE_LOCK:
                    CONFIG["last_chat_id"] = chat["id"]
                    save_config(CONFIG)
                out = dict(chat)
                out["kv"] = enrich_kv_status(chat)
                out["active_run"] = None
                self._send_json(200, out)
            except Exception as e:
                self._send_json(400, {"error": str(e)})
            return

        m_chat_kv = re.fullmatch(r"/api/chats/(chat_[a-zA-Z0-9_-]{4,64})/kv/(save|restore)", path)
        if (m_chat_kv or path == "/api/slot") and CONFIG["backend"] == "llama.cpp":
            self._send_json(400, {"error": "PolyStrata snapshots are disabled for llama.cpp. Chats save as JSON."})
            return
        if m_chat_kv:
            cid, kv_action = m_chat_kv.group(1), m_chat_kv.group(2)
            try:
                if not self._is_local_origin():
                    self._send_json(403, {"error": "Use the local Agent window."})
                    return
                import agent_saves
                req = self._read_json()
                with STATE_LOCK:
                    busy = any(r.status == "running" for r in RUNS.values())
                    api_base = (req.get("api_base") or CONFIG["api_base"]).rstrip("/")
                if busy:
                    raise ValueError("Wait for the active agent run to finish first.")
                chat = load_chat(cid)
                if kv_action == "save":
                    msgs = req.get("messages") if isinstance(req.get("messages"), list) else chat["messages"]
                    if not msgs:
                        raise ValueError("Start a conversation before saving KV cache.")
                    fname = str(req.get("filename") or chat.get("slot_file") or f"{cid}.bin").strip()
                    if not fname.lower().endswith(".bin"):
                        fname += ".bin"
                    # Protect unrelated external .bin files (such as RP caches):
                    # only allow overwriting if this chat already owns that filename or it starts with chat_<this_id>
                    prev_kv = chat.get("kv") or {}
                    owns_file = (
                        fname.lower() == f"{cid}.bin".lower()
                        or (bool(prev_kv.get("saved")) and str(prev_kv.get("filename", "")).lower() == fname.lower())
                    )
                    h_hash = history_prefix_hash(msgs, len(msgs))
                    kv_meta = agent_saves.save_chat_kv(
                        fname,
                        api_base=api_base,
                        history_hash=h_hash,
                        msg_count=len(msgs),
                        allow_overwrite=owns_file,
                    )
                    with CHAT_LOCK:
                        chat = load_chat_unlocked(cid)
                        chat["messages"] = msgs
                        chat["slot_file"] = kv_meta["filename"]
                        chat["kv"] = kv_meta
                        chat["last_tokens"] = kv_meta["tokens"]
                        chat["updated_at"] = time.time()
                        chat = save_chat_unlocked(chat)
                    global LAST_SLOT_CHAT_ID
                    with STATE_LOCK:
                        LAST_SLOT_CHAT_ID = cid
                    self._send_json(200, {
                        "ok": True,
                        "kv": enrich_kv_status(chat),
                        "note": f"Saved {kv_meta['filename']} ({kv_meta['tokens']:,} cached tokens).",
                    })
                else:
                    kv_meta = chat.get("kv") or {}
                    if not kv_meta.get("saved") and req.get("filename"):
                        kv_meta = {"saved": True, "filename": str(req["filename"])}
                    res = agent_saves.restore_chat_kv(kv_meta, api_base=api_base)
                    with STATE_LOCK:
                        LAST_SLOT_CHAT_ID = cid
                    self._send_json(200, {
                        **res,
                        "kv": enrich_kv_status(chat),
                        "note": f"Restored {res['filename']} ({res['tokens']:,} cached tokens in {res['elapsed_s']}s).",
                    })
            except Exception as e:
                self._send_json(400, {"error": str(e)})
            return

        m_chat_del = re.fullmatch(r"/api/chats/(chat_[a-zA-Z0-9_-]{4,64})/delete", path)
        if m_chat_del:
            cid = m_chat_del.group(1)
            try:
                req = self._read_json()
                with STATE_LOCK:
                    rid = CHAT_ACTIVE_RUN.get(cid)
                    run = RUNS.get(rid) if rid else None
                    if run and run.status == "running":
                        self._send_json(409, {"error": "Stop the running task in this chat before deleting it."})
                        return
                res = delete_chat(cid, delete_kv=bool(req.get("delete_kv", False)))
                with STATE_LOCK:
                    if CONFIG.get("last_chat_id") == cid:
                        CONFIG["last_chat_id"] = ""
                        save_config(CONFIG)
                self._send_json(200, res)
            except FileNotFoundError as e:
                self._send_json(404, {"error": str(e)})
            except Exception as e:
                self._send_json(400, {"error": str(e)})
            return

        m_chat_upd = re.fullmatch(r"/api/chats/(chat_[a-zA-Z0-9_-]{4,64})", path)
        if m_chat_upd:
            cid = m_chat_upd.group(1)
            try:
                req = self._read_json()
                with CHAT_LOCK:
                    activate_only = set(req) <= {"activate","brief"}
                    if activate_only or "truncate" in req:
                        snapshot, rev = _snapshot_locked(cid)
                        chat = dict(snapshot)
                        if "truncate" in req:
                            _check_ref(req["base"], cid, rev)
                            n = int(req["truncate"])
                            if not 0 <= n <= len(chat["messages"]):
                                raise ValueError("Invalid rewind position.")
                            req["messages"] = chat["messages"][:n]
                            if "edited" in req:
                                if not n or req["messages"][-1]["role"] != "user":
                                    raise ValueError("Invalid edit.")
                                req["messages"][-1] = dict(req["messages"][-1], content=str(req["edited"]))
                    else:
                        chat = load_chat_unlocked(cid)
                    if "title" in req and isinstance(req["title"], str):
                        t = req["title"].strip()
                        if t:
                            chat["title"] = t[:120]
                            chat["title_auto"] = False
                    if "pinned" in req:
                        chat["pinned"] = bool(req["pinned"])
                    if "workspace" in req and isinstance(req["workspace"], str) and req["workspace"].strip():
                        ws_cand = os.path.abspath(req["workspace"].strip())
                        if os.path.isdir(ws_cand):
                            chat["workspace"] = ws_cand
                    if "reasoning_mode" in req and isinstance(req["reasoning_mode"], str):
                        chat["reasoning_mode"] = req["reasoning_mode"].strip()
                    if "temperature" in req and req["temperature"] is not None:
                        chat["temperature"] = float(req["temperature"])
                    if "extra_sys" in req and isinstance(req["extra_sys"], str):
                        chat["extra_sys"] = req["extra_sys"]
                    if "slot_file" in req and isinstance(req["slot_file"], str) and req["slot_file"].strip():
                        sf = req["slot_file"].strip()
                        if not sf.lower().endswith(".bin"):
                            sf += ".bin"
                        chat["slot_file"] = sf
                    if "last_tokens" in req and req["last_tokens"] is not None:
                        chat["last_tokens"] = max(0, int(req["last_tokens"]))
                    if "messages" in req and isinstance(req["messages"], list):
                        chat["messages"] = req["messages"]
                        chat["updated_at"] = time.time()
                    elif req.get("touch"):
                        chat["updated_at"] = time.time()
                    if not activate_only:
                        chat = save_chat_unlocked(chat)
                if req.get("activate"):
                    with STATE_LOCK:
                        CONFIG["last_chat_id"] = cid
                        if os.path.isdir(chat["workspace"]):
                            CONFIG["workspace"] = chat["workspace"]
                        save_config(CONFIG)
                out = dict(chat)
                if req.get("brief"):
                    out.pop("messages", None)
                out["kv"] = enrich_kv_status(chat)
                out["active_run"] = _active_run_summary(cid)
                self._send_json(200, out)
            except FileNotFoundError as e:
                self._send_json(404, {"error": str(e)})
            except Exception as e:
                self._send_json(400, {"error": str(e)})
            return

        if path == "/api/approve":
            try:
                req = self._read_json()
                aid = str(req.get("approval_id", ""))
                approved = bool(req.get("approved", False))
                with STATE_LOCK:
                    entry = PENDING_APPROVALS.get(aid)
                    run = RUNS.get(entry.get("run_id", "")) if entry else None
                if not entry:
                    self._send_json(404, {"error": "Approval request not found or already resolved."})
                    return
                entry["approved"] = approved
                if run:
                    run.emit({
                        "type": "approval_resolved",
                        "approval_id": aid,
                        "tool_call_id": entry.get("tool_call_id", ""),
                        "name": entry.get("name", ""),
                        "approved": approved,
                    })
                entry["event"].set()
                self._send_json(200, {"ok": True, "approval_id": aid, "approved": approved})
            except Exception as e:
                self._send_json(400, {"error": str(e)})
            return

        if path == "/api/cancel":
            try:
                req = self._read_json()
                rid = str(req.get("run_id", ""))
                with STATE_LOCK:
                    ev = ACTIVE_RUNS.get(rid)
                    if ev:
                        ev.set()
                    run = RUNS.get(rid)
                    if run:
                        run.cancel_evt.set()
                    for aid, entry in list(PENDING_APPROVALS.items()):
                        if entry.get("run_id") == rid:
                            entry["approved"] = False
                            entry["event"].set()
                self._send_json(200, {"ok": True})
            except Exception as e:
                self._send_json(400, {"error": str(e)})
            return

        if path == "/api/slot":
            try:
                import agent_saves
                host=self.headers.get("Host","")
                if host not in (f"127.0.0.1:{PORT}",f"localhost:{PORT}") or self.headers.get("Origin")!="http://"+host or self.headers.get_content_type()!="application/json":
                    self._send_json(403,{"error":"Use the local Agent window."})
                    return
                if not 0<int(self.headers.get("Content-Length","0"))<=agent_saves.session_limit():
                    raise ValueError(f"Session JSON must fit {agent_saves.session_limit() >> 20} MiB.")
                req=self._read_json()
                with STATE_LOCK:
                    if ACTIVE_RUNS:raise ValueError("Wait for the active run to finish.")
                    ws=CONFIG["workspace"]
                    api=CONFIG["api_base"].rstrip("/")
                if api not in ("http://127.0.0.1:8080/v1","http://localhost:8080/v1"):
                    raise ValueError("Paired saves require local PolyStrata on port 8080.")
                self._send_json(200,agent_saves.handle(req,ws))
            except Exception as e:
                self._send_json(400,{"error":str(e)})
            return

        if path == "/api/count_tokens":
            self._handle_count_tokens()
            return

        if path == "/api/compact":
            self._handle_compact()
            return

        if path == "/api/agent/run":
            self._handle_agent_run()
            return

        self._send_json(404, {"error": "Not found"})

    def _count_exact_tokens(
        self,
        api_base: str,
        model: str,
        workspace: str,
        extra_sys: str,
        history: list,
        include_tools: bool = True,
        allow_outside: bool = False,
        web_enabled: bool = False,
    ) -> tuple[int, bool, str]:
        """Count exact prompt tokens using PolyStrata /v1/messages/count_tokens,
        falling back to llama-server /tokenize, then char/4 estimate."""
        sys_prompt = build_agent_system_prompt(workspace, extra_sys, allow_outside=allow_outside, web_enabled=web_enabled)
        active_tools = get_active_tools(web_enabled) if include_tools else []
        root = re.sub(r"/v1$", "", api_base.rstrip("/"), flags=re.I)

        # Build Anthropic-format messages for PolyStrata's exact /v1/messages/count_tokens
        anth_msgs: list[dict] = []
        image_count = 0

        def append_anth(role: str, blocks: list[dict]):
            if anth_msgs and anth_msgs[-1]["role"] == role:
                anth_msgs[-1]["content"].extend(blocks)
            else:
                anth_msgs.append({"role": role, "content": list(blocks)})

        for m in history:
            role = m.get("role")
            if role == "tool":
                image_count += len(m.get("images") or [])
            if role == "user":
                txt = str(m.get("content") or "")
                imgs = m.get("images") or []
                image_count += len(imgs)
                append_anth("user", [{"type": "text", "text": txt or " "}])
            elif role == "assistant":
                blocks = []
                txt = str(m.get("content") or "")
                if txt:
                    blocks.append({"type": "text", "text": txt})
                for tc in (m.get("tool_calls") or []):
                    fn = tc.get("function") or {}
                    raw_args = fn.get("arguments", "{}")
                    try:
                        parsed = json.loads(raw_args) if isinstance(raw_args, str) and raw_args.strip() else (raw_args if isinstance(raw_args, dict) else {})
                        if not isinstance(parsed, dict):
                            parsed = {"raw": str(parsed)}
                    except Exception:
                        parsed = {"raw": str(raw_args)}
                    blocks.append({
                        "type": "tool_use",
                        "id": str(tc.get("id") or f"call_{uuid.uuid4().hex[:8]}"),
                        "name": str(fn.get("name") or "tool"),
                        "input": parsed,
                    })
                if not blocks:
                    blocks.append({"type": "text", "text": " "})
                if not anth_msgs:
                    append_anth("user", [{"type": "text", "text": " "}])
                append_anth("assistant", blocks)
            elif role == "tool":
                append_anth("user", [{
                    "type": "tool_result",
                    "tool_use_id": str(m.get("tool_call_id") or "call_0"),
                    "content": str(m.get("content") or ""),
                }])

        if not anth_msgs:
            anth_msgs = [{"role": "user", "content": [{"type": "text", "text": " "}]}]

        anth_tools = []
        for t in active_tools:
            fn = t.get("function") or {}
            anth_tools.append({
                "name": fn.get("name", ""),
                "description": fn.get("description", ""),
                "input_schema": fn.get("parameters") or {"type": "object", "properties": {}},
            })

        img_tok_pad = image_count * (limits()["vision_tokens"] if CONFIG["backend"]=="polystrata" else 512)

        # 1. Primary: PolyStrata exact /v1/messages/count_tokens
        try:
            body: dict = {"model": model, "system": sys_prompt, "messages": anth_msgs}
            if anth_tools:
                body["tools"] = anth_tools
            if CONFIG["backend"] == "llama.cpp":
                count_history = [{**m, "images": []} if m.get("images") else m for m in history]
                chat = self._build_llm_messages(workspace, extra_sys, count_history, allow_outside, web_enabled)
                req = {"messages": chat, "model": model, "add_generation_prompt": True}
                if active_tools:
                    req["tools"] = active_tools
                template = requests.post(f"{root}/apply-template", json=req, timeout=10)
                template.raise_for_status()
                prompt = template.json()["prompt"]
                tokens = requests.post(f"{root}/tokenize", json={"content": prompt,
                                       "parse_special": True, "add_special": False}, timeout=10)
                tokens.raise_for_status()
                return len(tokens.json()["tokens"]) + img_tok_pad, False, "llama_template"
            clean = [{**m, "images": []} if m.get("images") else m for m in history]
            chat = self._build_llm_messages(workspace, extra_sys, clean, allow_outside, web_enabled)
            chat[0]["content"] = sys_prompt
            mode = getattr(self, "count_mode", _default_reasoning_mode())
            body = dict(companion_openai_count=True, model=model, messages=chat,
                        chat_template_kwargs={"enable_thinking": mode != "off"},
                        reasoning_effort="none" if mode == "off" else mode)
            if active_tools:
                body.update(tools=active_tools, tool_choice="auto")
            r = requests.post(f"{root}/v1/messages/count_tokens", json=body, timeout=60)
            if r.ok:
                data = r.json()
                if data.get("companion_openai_count") and isinstance(data.get("input_tokens"), int):
                    return int(data["input_tokens"]) + img_tok_pad, (image_count == 0), "polystrata"
        except Exception:
            pass

        # Serialize full prompt for fallback tokenizers / estimate
        parts = [sys_prompt]
        if active_tools:
            parts.append(json.dumps(active_tools, ensure_ascii=False))
        for m in history:
            if m.get("think"):
                parts.append(m["think"])
            parts.append(f"{m.get('role', '')}: {m.get('content') or ''}")
            if m.get("tool_calls"):
                parts.append(json.dumps(m["tool_calls"], ensure_ascii=False))
        full_txt = "\n".join(parts)

        # 2. Fallback: llama-server /tokenize
        try:
            r = requests.post(
                f"{root}/tokenize",
                json={"content": full_txt, "add_special": True},
                timeout=10,
            )
            if r.ok:
                data = r.json()
                if isinstance(data.get("tokens"), list):
                    return len(data["tokens"]) + img_tok_pad, False, "llama_tokenize"
        except Exception:
            pass

        # 3. Last-resort offline estimate
        return max(1, round(len(full_txt) / 4.0)) + img_tok_pad, False, "estimate"

    def _handle_count_tokens(self):
        try:
            req = self._read_json()
        except Exception as e:
            self._send_json(400, {"error": f"Invalid JSON: {e}"})
            return
        with STATE_LOCK:
            cfg = dict(CONFIG)
        api_base = cfg["api_base"].rstrip("/")
        model = req.get("model") or cfg["model"]
        extra_sys = str(req.get("extra_sys", ""))
        history = req.get("messages") or []
        self.count_mode = req.get("reasoning_mode") or _default_reasoning_mode()
        include_tools = bool(req.get("include_tools", True))
        allow_outside = bool(cfg.get("allow_outside_paths", False))
        web_enabled = bool(cfg.get("web_enabled", False))

        toks, exact, method = self._count_exact_tokens(
            api_base, model, cfg["workspace"], extra_sys, history,
            include_tools=include_tools, allow_outside=allow_outside, web_enabled=web_enabled,
        )
        self._send_json(200, {
            "ok": True,
            "tokens": toks,
            "exact": exact,
            "method": method,
            "max_ctx": cfg["max_ctx"] if cfg["backend"] == "polystrata" else None,
        })

    def _detect_live_max_ctx(self, api_base: str, fallback: int = 262144) -> int:
        root = re.sub(r"/v1$", "", api_base.rstrip("/"), flags=re.I)
        try:
            rs = requests.get(f"{root}/slots", timeout=2)
            if rs.ok:
                slots = rs.json()
                if isinstance(slots, list) and slots and isinstance(slots[0].get("n_ctx"), int) and slots[0]["n_ctx"] > 0:
                    return int(slots[0]["n_ctx"])
        except Exception:
            pass
        if CONFIG["backend"] == "llama.cpp":
            try:
                props = requests.get(f"{root}/props", timeout=2).json()
                size = int(props["default_generation_settings"]["n_ctx"])
                if size > 0:
                    return size
            except (requests.RequestException, ValueError, TypeError, KeyError):
                pass
            return int(os.environ.get("COMPANION_CONTEXT", "8192"))
        return max(1024, int(fallback or 262144))

    def _build_llm_messages(
        self,
        workspace: str,
        extra_sys: str,
        history: list,
        allow_outside: bool = False,
        web_enabled: bool = False,
    ) -> list[dict]:
        messages = [{
            "role": "system",
            "content": build_agent_system_prompt(workspace, extra_sys, allow_outside=allow_outside, web_enabled=web_enabled),
        }]
        pending_images = []
        for m in history:
            role = m.get("role")
            if role != "tool":
                _flush_image_results(messages, pending_images)
            elif m.get("name") in ("view_image", "view_pdf", "view_document"):
                pending_images.extend(im for im in m.get("images") or []
                                      if str(im.get("dataUrl", "")).startswith("data:image/"))
            if role in ("user", "assistant", "tool"):
                raw_content = m.get("content", "")
                imgs = m.get("images") or []
                if role == "user" and imgs:
                    parts = []
                    # Keep images next to their page labels on every turn, including JSON reloads.
                    text = raw_content if isinstance(raw_content, str) else ""
                    rest = []
                    cursor = 0
                    for im in imgs:
                        url = im.get("dataUrl") or im.get("url")
                        if not url:
                            continue
                        picture = {"type":"image_url", "image_url":{"url":url}}
                        marker = im.get("pdfMarker")
                        start = text.find(marker + "\n", cursor) if isinstance(marker, str) and marker else -1
                        if start < 0:
                            rest.append(picture)
                            continue
                        end = start + len(marker) + 1
                        parts.append({"type":"text", "text":text[cursor:end]})
                        parts.append(picture)
                        cursor = end
                    if cursor < len(text):
                        parts.append({"type":"text", "text":text[cursor:]})
                    parts.extend(rest)
                    clean = {"role": "user", "content": parts if parts else ""}
                else:
                    clean = {"role": role, "content": raw_content}
                if role == "assistant" and m.get("think") and CONFIG["backend"] == "polystrata":
                    clean["reasoning_content"] = m["think"]
                if role == "assistant" and m.get("tool_calls"):
                    clean["tool_calls"] = m["tool_calls"]
                if role == "tool" and m.get("tool_call_id"):
                    clean["tool_call_id"] = m["tool_call_id"]
                messages.append(clean)
        _flush_image_results(messages, pending_images)
        return messages

    def _run_compaction(
        self,
        api_base: str,
        model: str,
        workspace: str,
        extra_sys: str,
        history: list,
        allow_outside: bool = False,
        web_enabled: bool = False,
        max_ctx: int = 262144,
        progress=None,
    ) -> dict:
        def report(phase, **fields):
            if progress:
                progress(dict(type="compact_progress", phase=phase, **fields))
        report("counting")
        tok_before, exact_before, _ = self._count_exact_tokens(
            api_base, model, workspace, extra_sys, history,
            include_tools=True, allow_outside=allow_outside, web_enabled=web_enabled,
        )

        # Format transcript cleanly (trimming huge raw tool dumps & replacing image base64 with labels)
        transcript_lines = []
        for idx, m in enumerate(history, 1):
            role = str(m.get("role", "unknown")).upper()
            content = str(m.get("content") or "")
            imgs = m.get("images") or []
            if imgs:
                names = ", ".join(str(im.get("name") or "image") for im in imgs)
                content = (content + f"\n[Attached image(s): {names}]").strip()
            if role == "TOOL":
                tname = m.get("name") or "tool"
                if len(content) > 5500:
                    omitted = len(content) - 5500
                    content = content[:3800] + f"\n... [{omitted:,} chars omitted] ...\n" + content[-1700:]
                transcript_lines.append(f"[{idx}] TOOL ({tname}):\n{content}")
            else:
                if len(content) > 12000:
                    omitted = len(content) - 12000
                    content = content[:8000] + f"\n... [{omitted:,} chars omitted] ...\n" + content[-4000:]
                tcalls = m.get("tool_calls") or []
                tc_str = ""
                if tcalls:
                    tc_str = "\nTool calls: " + ", ".join(
                        f"{(tc.get('function') or {}).get('name', '?')}({str((tc.get('function') or {}).get('arguments', ''))[:240]})"
                        for tc in tcalls
                    )
                transcript_lines.append(f"[{idx}] {role}:\n{content}{tc_str}")

        transcript = "\n\n".join(transcript_lines)
        # Bound each summary request by UTF-8 bytes, including for dense non-English text.
        capacity = max(512, max_ctx - 6144)
        parts = []
        buf = bytearray()
        for line in transcript.splitlines(keepends=True):
            raw = line.encode()
            if len(buf) + len(raw) > capacity and buf:
                parts.append(buf.decode())
                buf.clear()
            while len(raw) > capacity:
                cut = capacity
                while raw[cut] & 0xC0 == 0x80:
                    cut -= 1
                parts.append(raw[:cut].decode())
                raw = raw[cut:]
            buf.extend(raw)
        if buf:
            parts.append(buf.decode())

        compact_sys = (
            "You are compacting a coding-agent conversation into a dense, lossless handoff summary "
            "so the agent can continue seamlessly in a fresh, smaller context window. "
            "Be strictly factual, concise, and preserve every exact file path, function/symbol name, "
            "command, error message, decision, and open task. Do not invent anything."
        )
        compact_user = (
            f"Active workspace: {workspace}\n\n"
            "Produce a structured Markdown handoff summary with these exact sections:\n"
            "1. **Goal & Constraints** (what the user wants and any hard rules)\n"
            "2. **Files Inspected / Modified** (exact relative paths, key symbols, what changed)\n"
            "3. **Key Findings, Commands & Fixes** (exact errors encountered and resolved)\n"
            "4. **Current State & Next Steps** (what is finished vs pending next)\n\n"
            "--- CONVERSATION TRANSCRIPT ---\n\n"
            + transcript
        )

        payload = {
            "model": model,
            "messages": [
                {"role": "system", "content": compact_sys},
                {"role": "user", "content": compact_user},
            ],
            "stream": False,
            "temperature": 0.2,
            "top_p": 0.9,
            "max_tokens": 2048,
            "chat_template_kwargs": {"enable_thinking": False},
            "reasoning_effort": "none",
            "reasoning_budget": 0,
        }

        t0 = time.perf_counter()
        if CONFIG["backend"] == "llama.cpp":
            payload.pop("reasoning_effort", None)
            payload.pop("reasoning_budget", None)
        summary = ""
        if progress:
            payload.update(stream=True, return_progress=True)
        for index, part in enumerate(parts, 1):
            info = dict(part=index, parts=len(parts))
            report("reading", **info)
            previous = ("Previous handoff (merge this with the following transcript):\n" + summary + "\n") if summary else ""
            payload["messages"][1]["content"] = compact_user.removesuffix(transcript) + previous + part
            with requests.post(f"{api_base}/chat/completions", json=payload, stream=bool(progress),
                               timeout=(15, 1800)) as resp:
                resp.encoding = "utf-8"
                if not resp.ok:
                    raise RuntimeError(f"Compaction LLM error HTTP {resp.status_code}: {resp.text[:500]}")
                if not progress or "application/json" in resp.headers.get("Content-Type",""):
                    data = resp.json()
                    summary = (((data.get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
                else:
                    chunks, size, last, finished = [], 0, 0, False
                    for line in resp.iter_lines(chunk_size=1, decode_unicode=True):
                        if not line.startswith("data:"):
                            continue
                        value = line[5:].strip()
                        if value == "[DONE]":
                            finished = True
                            break
                        event = json.loads(value)
                        if event.get("error"):
                            raise RuntimeError(str(event["error"])[:500])
                        pp = event.get("prompt_progress") or {}
                        choice = (event.get("choices") or [{}])[0]
                        finished |= bool(choice.get("finish_reason"))
                        delta = (choice.get("delta") or {}).get("content")
                        if delta:
                            chunks.append(delta)
                            size += len(delta)
                        now = time.monotonic()
                        if (now - last >= .25 or (delta and len(chunks) == 1)) and (delta or pp):
                            if size:
                                report("writing", chars=size, **info)
                            else:
                                report("reading", done=pp.get("processed"), total=pp.get("total"), **info)
                            last = now
                    if not finished:
                        raise RuntimeError("Summary stream ended early. History was preserved.")
                    summary = "".join(chunks)
                    report("writing", chars=size, **info)
            summary = re.sub(r"<think>[\s\S]*?</think>", "", summary).strip()
            summary = re.sub(r"<\|channel>[\s\S]*?<channel\|>", "", summary).strip()
            if not summary:
                raise RuntimeError("Model returned an empty compaction summary.")

        report("checking")
        before_label = f"{tok_before:,} tok" if exact_before else f"~{tok_before:,} tok"
        # Keep previous checkpoints flat. Only active messages enter a model request.
        checkpoints = list(history[0].get("checkpoints") or [])
        checkpoints.append({"messages": [{k:v for k,v in m.items() if k != "checkpoints"} for m in history],
                            "tokens": tok_before, "created_at": time.time()})
        compacted_messages = [
            {
                "role": "user",
                "checkpoints": checkpoints,
                "content": f"[COMPACTED CONTEXT SUMMARY — {len(history)} messages ({before_label})]\n\n{summary}",
                "compacted": True,
            },
            {
                "role": "assistant",
                "content": "Context compacted and loaded. Ready to continue from the current state.",
                "compacted": True,
            },
        ]

        tok_after, exact_after, method = self._count_exact_tokens(
            api_base, model, workspace, extra_sys, compacted_messages,
            include_tools=True, allow_outside=allow_outside, web_enabled=web_enabled,
        )
        elapsed_s = round(time.perf_counter() - t0, 1)
        return {
            "ok": True,
            "summary": summary,
            "messages": compacted_messages,
            "tokens_before": tok_before,
            "tokens_after": tok_after,
            "exact": exact_after,
            "method": method,
            "elapsed_s": elapsed_s,
            "max_ctx": max_ctx,
        }

    def _handle_compact(self):
        try:
            req = self._read_json()
        except Exception as e:
            self._send_json(400, {"error": f"Invalid JSON: {e}"})
            return

        with STATE_LOCK:
            cfg = dict(CONFIG)

        workspace = cfg["workspace"]
        api_base = cfg["api_base"].rstrip("/")
        model = req.get("model") or cfg["model"]
        extra_sys = str(req.get("extra_sys", ""))
        history = req.get("messages") or []
        allow_outside = bool(cfg.get("allow_outside_paths", False))
        web_enabled = bool(cfg.get("web_enabled", False))

        if len(history) < 2:
            self._send_json(400, {"error": "Not enough conversation history to compact yet."})
            return

        live_max_ctx = int(req.get("max_ctx") or 0) or self._detect_live_max_ctx(api_base, cfg["max_ctx"])
        chat_id = str(req.get("chat_id") or "").strip()
        live = req.get("stream") is True
        if live:
            self._begin_events()
        try:
            result = self._run_compaction(
                api_base, model, workspace, extra_sys, history,
                allow_outside=allow_outside, web_enabled=web_enabled, max_ctx=live_max_ctx,
                progress=self._emit_sse if live else None,
            )
            if chat_id:
                with CHAT_LOCK:
                    saved = load_chat_unlocked(chat_id)
                    if history_prefix_hash(saved["messages"]) != history_prefix_hash(history):
                        raise ValueError("This conversation changed. Reload before compacting.")
                    saved.update(messages=result["messages"], last_tokens=result.get("tokens_after"), updated_at=time.time())
                    save_chat_unlocked(saved)
                global LAST_SLOT_CHAT_ID
                with STATE_LOCK:
                    LAST_SLOT_CHAT_ID = None
            if live:
                if req.get("history_ref"):
                    result = {k:v for k,v in result.items() if k != "messages"}
                self._emit_sse(dict(type="compact_result", result=result))
            else:
                self._send_json(200, result)
        except Exception as e:
            error = {"error": f"Compaction request failed: {e}"}
            if live:
                self._emit_sse(error)
            else:
                self._send_json(502, error)
        finally:
            if live:
                try:
                    self.wfile.write(b"0\r\n\r\n")
                    self.wfile.flush()
                except OSError:
                    pass

    def _write_chunk(self, payload: bytes) -> bool:
        try:
            if not payload:
                return True
            header = f"{len(payload):x}\r\n".encode("ascii")
            self.wfile.write(header + payload + b"\r\n")
            self.wfile.flush()
            return True
        except (BrokenPipeError, ConnectionResetError, OSError):
            return False

    def _emit_sse(self, event_obj: dict) -> bool:
        payload = ("data: " + json.dumps(event_obj, ensure_ascii=False) + "\n\n").encode("utf-8")
        return self._write_chunk(payload)

    def _begin_events(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Transfer-Encoding", "chunked")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True

    def _stream_agent_run(self, run: AgentRun, start_idx: int = 0, brief: bool = False) -> None:
        self._begin_events()
        idx = max(0, start_idx)
        while True:
            batch = []
            finished = False
            with run.cond:
                while idx >= len(run.events) and run.finished_at is None:
                    run.cond.wait(timeout=12.0)
                    if idx >= len(run.events) and run.finished_at is None:
                        if not self._write_chunk(b": keepalive\n\n"):
                            return
                if idx < len(run.events):
                    batch = run.events[idx:]
                    idx = len(run.events)
                finished = (run.finished_at is not None and idx >= len(run.events))
            for ev in batch:
                if brief and ev.get("type") == "run_done":
                    ev = {"type":"run_done", "replaced":"replaced_history" in ev}
                if not self._emit_sse(ev):
                    # Browser disconnected (e.g. F5) — do NOT cancel the background run!
                    return
            if finished:
                try:
                    self.wfile.write(b"0\r\n\r\n")
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
                return

    def _handle_agent_run(self):
        try:
            req = self._read_json()
        except Exception as e:
            self._send_json(400, {"error": f"Invalid JSON: {e}"})
            return

        _prune_old_runs()
        with STATE_LOCK:
            cfg = dict(CONFIG)
            running_other = next((r for r in RUNS.values() if r.status == "running"), None)

        if running_other:
            other_title = running_other.chat_id
            try:
                other_title = load_chat(running_other.chat_id).get("title") or other_title
            except Exception:
                pass
            self._send_json(409, {
                "error": f"Another chat ('{other_title}') is currently running. Wait for it to finish or stop it first.",
                "running_chat_id": running_other.chat_id,
                "running_run_id": running_other.run_id,
            })
            return

        chat_id = str(req.get("chat_id") or "").strip()
        workspace = cfg["workspace"]
        chat_obj = None
        if chat_id:
            try:
                with CHAT_LOCK:
                    chat_obj, _ = _snapshot_locked(chat_id)
                if os.path.isdir(chat_obj.get("workspace", "")):
                    workspace = chat_obj["workspace"]
            except Exception:
                chat_id = ""
        if req.get("workspace") and os.path.abspath(req["workspace"]) != os.path.abspath(workspace):
            self._send_json(409, {"error": "Workspace changed. Select the project in Files and retry."})
            return

        api_base = cfg["api_base"].rstrip("/")
        model = req.get("model") or cfg["model"]
        approval_mode = cfg["approval_mode"]
        allow_outside = bool(cfg.get("allow_outside_paths", False))
        web_enabled = bool(cfg.get("web_enabled", False))
        auto_compact = bool(req.get("auto_compact", cfg.get("auto_compact", True)))
        auto_compact_pct = max(50, min(98, int(req.get("auto_compact_pct", cfg.get("auto_compact_pct", 85)) or 85)))
        auto_restore_kv = cfg["backend"] == "polystrata" and bool(req.get("auto_restore_kv", cfg.get("auto_restore_kv", True)))
        requested_steps = req.get("max_steps")
        max_steps = max(0, min(50, int(cfg["max_steps"] if requested_steps is None else requested_steps)))
        reasoning_mode = str(req.get("reasoning_mode", _default_reasoning_mode())).lower()
        temperature = float(req.get("temperature", _default_temperature()))
        extra_sys = str(req.get("extra_sys", ""))
        extra_sys_for_llm = str(req.get("extra_sys_llm") if req.get("extra_sys_llm") is not None else extra_sys)
        history = list(req.get("messages") or [])
        llm_history = list(req.get("llm_messages") if isinstance(req.get("llm_messages"), list) else history)
        run_id = req.get("run_id") or ("run_" + uuid.uuid4().hex[:10])
        detach = bool(req.get("detach", False))
        live_max_ctx = int(req.get("max_ctx") or 0) or self._detect_live_max_ctx(api_base, cfg["max_ctx"])

        # Persist incoming user turn + settings immediately BEFORE launching the background thread
        if chat_id:
            try:
                with CHAT_LOCK:
                    original, rev = _snapshot_locked(chat_id)
                    c = dict(original)
                    if req.get("history_ref"):
                        _check_ref(req["history_ref"], chat_id, rev)
                    c["messages"] = history
                    c["workspace"] = workspace
                    c["reasoning_mode"] = reasoning_mode
                    c["temperature"] = temperature
                    c["extra_sys"] = extra_sys
                    c["updated_at"] = time.time()
                    chat_obj = save_chat_unlocked(c)
                with STATE_LOCK:
                    CONFIG["last_chat_id"] = chat_id
                    if os.path.isdir(workspace):
                        CONFIG["workspace"] = workspace
                    save_config(CONFIG)
            except Exception as e:
                self._send_json(409, {"error": str(e)})
                return

        run = AgentRun(run_id, chat_id, max_steps, base_message_count=len(history))
        with STATE_LOCK:
            ACTIVE_RUNS[run_id] = run.cancel_evt
            RUNS[run_id] = run
            if chat_id:
                CHAT_ACTIVE_RUN[chat_id] = run_id

        params = {
            "chat_id": chat_id,
            "workspace": workspace,
            "api_base": api_base,
            "model": model,
            "backend": cfg["backend"],
            "approval_mode": approval_mode,
            "allow_outside": allow_outside,
            "web_enabled": web_enabled,
            "auto_compact": auto_compact,
            "auto_compact_pct": auto_compact_pct,
            "auto_restore_kv": auto_restore_kv,
            "suggest_reply": bool(req.get("suggest_reply", False)),
            "max_steps": max_steps,
            "reasoning_mode": reasoning_mode,
            "temperature": temperature,
            "extra_sys": extra_sys_for_llm,
            "history": history,
            "llm_history": llm_history,
            "live_max_ctx": live_max_ctx,
            "chat_obj": chat_obj,
        }
        t = threading.Thread(
            target=self._run_agent_background,
            args=(run, params),
            daemon=True,
            name=f"agent-{run_id}",
        )
        t.start()

        if detach:
            self._send_json(200, {
                "ok": True,
                "run_id": run_id,
                "chat_id": chat_id,
                "title": (chat_obj or {}).get("title", ""),
            })
            return

        self._stream_agent_run(run, start_idx=0)

    def _run_agent_background(self, run: AgentRun, p: dict) -> None:
        global LAST_SLOT_CHAT_ID
        chat_id = p["chat_id"]
        workspace = p["workspace"]
        api_base = p["api_base"]
        llama = p["backend"] == "llama.cpp"
        model = p["model"]
        approval_mode = p["approval_mode"]
        allow_outside = p["allow_outside"]
        web_enabled = p["web_enabled"]
        auto_compact = p["auto_compact"]
        auto_compact_pct = p["auto_compact_pct"]
        auto_restore_kv = p["auto_restore_kv"]
        max_steps = p["max_steps"]
        reasoning_mode = p["reasoning_mode"]
        temperature = p["temperature"]
        extra_sys = p["extra_sys"]
        live_max_ctx = p["live_max_ctx"]
        active_tools = get_active_tools(web_enabled)
        self.count_mode = reasoning_mode
        reserve = {"off": 0, "low": 4096, "high": 16384, "xhigh": 24576}.get(reasoning_mode, 8192) + 4096
        compact_threshold = min(int(live_max_ctx * auto_compact_pct / 100), live_max_ctx - min(reserve, live_max_ctx // 2))
        cancel_evt = run.cancel_evt

        run.emit({"type": "run_start", "run_id": run.run_id, "chat_id": chat_id, "workspace": workspace, "max_ctx": live_max_ctx})

        working_history = list(p["history"])
        llm_working = list(p["llm_history"])
        messages = self._build_llm_messages(
            workspace, extra_sys, llm_working,
            allow_outside=allow_outside, web_enabled=web_enabled,
        )
        new_messages_out = []
        history_replaced = False

        try:
            # Seamless auto-restore KV if this chat has a valid prefix-matching .bin and slot 0 is on another chat
            if auto_restore_kv and chat_id:
                try:
                    chat_now = load_chat(chat_id)
                    kv_info = enrich_kv_status(chat_now)
                    if kv_info.get("valid") and kv_info.get("prefix_match") and not kv_info.get("warm_in_slot"):
                        import agent_saves
                        run.emit({
                            "type": "kv_restore_start",
                            "filename": kv_info["filename"],
                            "tokens": kv_info["tokens"],
                        })
                        try:
                            r_kv = agent_saves.restore_chat_kv(chat_now.get("kv") or {}, api_base=api_base)
                            with STATE_LOCK:
                                LAST_SLOT_CHAT_ID = chat_id
                            run.emit({
                                "type": "kv_restore_done",
                                "filename": r_kv["filename"],
                                "tokens": r_kv["tokens"],
                                "elapsed_s": r_kv["elapsed_s"],
                            })
                        except Exception as kve:
                            run.emit({"type": "note", "message": f"KV auto-restore skipped: {kve}"})
                except Exception:
                    pass

            for step in (itertools.count(1) if max_steps == 0 else range(1, max_steps + 1)):
                if cancel_evt.is_set():
                    run.emit({"type": "cancelled"})
                    break

                # Auto-compact guard (pre-turn on step 1, or mid-loop on steps 2+) at >= auto_compact_pct%
                if auto_compact and len(working_history) >= 3:
                    cur_tok, _, _ = self._count_exact_tokens(
                        api_base, model, workspace, extra_sys, llm_working,
                        include_tools=True, allow_outside=allow_outside, web_enabled=web_enabled,
                    )
                    if cur_tok >= compact_threshold:
                        pct_now = round((cur_tok / max(1, live_max_ctx)) * 100.0, 1)
                        preserve_last_user = (step == 1 and working_history[-1].get("role") == "user")
                        to_compact = working_history[:-1] if preserve_last_user else working_history
                        if len(to_compact) >= 2:
                            stage = "pre_turn" if preserve_last_user else "mid_loop"
                            run.emit({
                                "type": "auto_compact_start",
                                "step": step,
                                "stage": stage,
                                "tokens": cur_tok,
                                "max_ctx": live_max_ctx,
                                "pct": pct_now,
                                "threshold_pct": auto_compact_pct,
                            })
                            try:
                                c_res = self._run_compaction(
                                    api_base, model, workspace, extra_sys, to_compact,
                                    allow_outside=allow_outside, web_enabled=web_enabled, max_ctx=live_max_ctx,
                                    progress=lambda ev: run.emit(dict(ev, step=step)),
                                )
                                if cancel_evt.is_set():
                                    break
                                if preserve_last_user:
                                    working_history = list(c_res["messages"]) + [working_history[-1]]
                                else:
                                    working_history = list(c_res["messages"]) + [{
                                        "role": "user",
                                        "content": "Continue completing the current task from the compacted context above.",
                                    }]
                                llm_working = list(working_history)
                                messages = self._build_llm_messages(
                                    workspace, extra_sys, llm_working,
                                    allow_outside=allow_outside, web_enabled=web_enabled,
                                )
                                history_replaced = True
                                _persist_chat_messages(chat_id, working_history, last_tokens=c_res.get("tokens_after"))
                                run.emit({
                                    "type": "auto_compact_done",
                                    "step": step,
                                    "stage": stage,
                                    "summary": c_res["summary"],
                                    "tokens_before": c_res["tokens_before"],
                                    "tokens_after": c_res["tokens_after"],
                                    "exact": c_res["exact"],
                                    "method": c_res["method"],
                                    "elapsed_s": c_res["elapsed_s"],
                                    "max_ctx": live_max_ctx,
                                })
                            except Exception as ce:
                                run.emit({
                                    "type": "note",
                                    "message": f"Auto-compact skipped due to error: {ce}",
                                })

                run.emit({"type": "step_start", "step": step, "max_steps": max_steps})

                is_thinking = reasoning_mode != "off"
                payload = {
                    "model": model,
                    "messages": messages,
                    "tools": active_tools,
                    "tool_choice": "auto",
                    "stream": True,
                    "stream_options": {"include_usage": True},
                    "temperature": temperature,
                    "top_p": 0.95 if is_thinking or not LARGE else 0.80,
                    "top_k": 20 if LARGE else 30,
                    "min_p": 0.0 if LARGE else 0.04,
                    "presence_penalty": 0.0 if is_thinking or not LARGE else 1.5,
                    "chat_template_kwargs": {"enable_thinking": is_thinking},
                    "reasoning_effort": "none" if not is_thinking else reasoning_mode,
                }
                if not is_thinking:
                    payload["reasoning_budget"] = 0
                elif reasoning_mode == "xhigh":
                    payload["reasoning_budget"] = 24576

                if llama:
                    payload.pop("reasoning_effort", None)
                    payload.pop("reasoning_budget", None)
                if not llama:
                    payload["companion_live_context"] = True
                payload["return_progress"] = True
                pp_rate = None
                last_progress = 0.0
                t_req = time.perf_counter()
                t_first = None
                content_buf = []
                think_buf = []
                tool_calls_map: dict[int, dict] = {}
                preview_offsets = {}
                usage = None

                if chat_id:
                    with STATE_LOCK:
                        LAST_SLOT_CHAT_ID = chat_id

                try:
                    resp = requests.post(
                        f"{api_base}/chat/completions",
                        json=payload,
                        stream=True,
                        timeout=(15, 7200),
                    )
                    resp.encoding = "utf-8"
                    if (auto_compact and resp.status_code == 400 and len(working_history) >= 3
                            and "exceeds the context window" in resp.text.lower() and not cancel_evt.is_set()):
                        resp.close()
                        tail = working_history[-1:] if working_history[-1]["role"] == "user" else []
                        old = working_history[:-1] if tail else working_history
                        run.emit({"type":"note", "message":"Context full. Compacting before one inference retry."})
                        reduced = self._run_compaction(api_base, model, workspace, extra_sys, old,
                            allow_outside=allow_outside, web_enabled=web_enabled, max_ctx=live_max_ctx,
                            progress=lambda ev: run.emit(dict(ev, step=step)))
                        if cancel_evt.is_set():
                            break
                        working_history = reduced["messages"] + (tail or [{"role":"user","content":"Continue the current task."}])
                        llm_working = list(working_history)
                        messages = self._build_llm_messages(workspace, extra_sys, llm_working, allow_outside, web_enabled)
                        payload["messages"] = messages
                        history_replaced = True
                        _persist_chat_messages(chat_id, working_history, reduced["tokens_after"])
                        resp = requests.post(f"{api_base}/chat/completions", json=payload, stream=True, timeout=(15,7200))
                        resp.encoding = "utf-8"
                    if not resp.ok:
                        err_text = resp.text[:600]
                        run.emit({"type": "error", "message": f"LLM HTTP {resp.status_code}: {err_text}"})
                        break

                    for raw_bytes in _stream_lines(resp):
                        if cancel_evt.is_set():
                            resp.close()
                            break
                        if not raw_bytes:
                            continue
                        raw_line = raw_bytes.decode("utf-8", errors="replace")
                        if not raw_line.startswith("data:"):
                            continue
                        data_str = raw_line[5:].strip()
                        if data_str == "[DONE]":
                            break
                        try:
                            chunk = json.loads(data_str)
                        except json.JSONDecodeError:
                            continue

                        if isinstance(chunk.get("companion_context"), int):
                            run.emit({"type": "live_context", "tokens": chunk["companion_context"]})
                        progress = chunk.get("prompt_progress")
                        if isinstance(progress, dict) and t_first is None:
                            try:
                                cached = max(0, int(progress.get("cache") or 0))
                                done = int(progress["processed"]) - cached
                                total = int(progress["total"]) - cached
                                ms = float(progress["time_ms"])
                                now = time.monotonic()
                                if 0 < done <= total and ms > 0:
                                    pp_rate = round(1000 * done / ms, 1)
                                    if now - last_progress >= 0.25 or done == total:
                                        run.emit({"type": "prefill", "step": step, "done": done,
                                                  "total": total, "pps": pp_rate})
                                        last_progress = now
                            except (ValueError, KeyError, TypeError, OverflowError):
                                pass
                        timings = chunk.get("timings") or {}
                        if isinstance(timings, dict):
                            speed = timings.get("prompt_per_second")
                            if isinstance(speed, (int, float)) and 0 < speed < 1e10:
                                pp_rate = round(speed, 1)
                        if chunk.get("usage"):
                            usage = chunk["usage"]
                        choices = chunk.get("choices") or []
                        if not choices:
                            continue
                        delta = choices[0].get("delta") or {}

                        r_tok = delta.get("reasoning_content") or delta.get("reasoning")
                        if r_tok:
                            if t_first is None:
                                t_first = time.perf_counter()
                            think_buf.append(r_tok)
                            run.emit({"type": "think_delta", "step": step, "delta": r_tok})

                        c_tok = delta.get("content")
                        if c_tok:
                            if t_first is None:
                                t_first = time.perf_counter()
                            content_buf.append(c_tok)
                            run.emit({"type": "content_delta", "step": step, "delta": c_tok})

                        if delta.get("tool_calls"):
                            if t_first is None:
                                t_first = time.perf_counter()
                            for tc in delta["tool_calls"]:
                                idx = int(tc.get("index", 0))
                                slot = tool_calls_map.setdefault(idx, {
                                    "id": tc.get("id") or f"call_{uuid.uuid4().hex[:8]}",
                                    "type": "function",
                                    "function": {"name": "", "arguments": ""},
                                })
                                if tc.get("id"):
                                    slot["id"] = tc["id"]
                                fn = tc.get("function") or {}
                                if fn.get("name"):
                                    slot["function"]["name"] += fn["name"]
                                if fn.get("arguments"):
                                    slot["function"]["arguments"] += fn["arguments"]
                                name = slot["function"]["name"]
                                if name in ("write_file", "edit_file", "run_command"):
                                    raw = slot["function"]["arguments"]
                                    offset = preview_offsets.get(idx, 0)
                                    if idx not in preview_offsets or len(raw) > offset:
                                        run.emit({"type": "script_delta", "step": step, "index": idx,
                                                  "name": name, "delta": raw[offset:]})
                                        preview_offsets[idx] = len(raw)
                    resp.close()
                except Exception as e:
                    run.emit({"type": "error", "message": f"Backend request failed: {e}"})
                    break

                if cancel_evt.is_set():
                    run.emit({"type": "cancelled"})
                    break

                full_content = "".join(content_buf)
                full_think = "".join(think_buf)
                tool_calls = [tool_calls_map[k] for k in sorted(tool_calls_map.keys())]

                # Handle inline <think> tags if server didn't split reasoning_content
                if not full_think and "<think>" in full_content and "</think>" in full_content:
                    m_th = re.search(r"<think>([\s\S]*?)</think>", full_content)
                    if m_th:
                        full_think = m_th.group(1).strip()
                        full_content = (full_content[:m_th.start()] + full_content[m_th.end():]).strip()

                # Fallback XML <tool_call> parser if native tool_calls array was empty
                if not tool_calls and "<tool_call>" in full_content:
                    full_content, tool_calls = extract_fallback_tool_calls(full_content)

                dt_total = time.perf_counter() - t_req
                ttft = (t_first - t_req) if t_first else dt_total
                gen_s = max(0.05, dt_total - ttft)
                comp_tok = (usage or {}).get("completion_tokens") or max(1, (len(full_content) + len(full_think)) // 4)
                prompt_tok = (usage or {}).get("prompt_tokens")
                cached_tok = ((usage or {}).get("prompt_tokens_details") or {}).get("cached_tokens")
                total_tok = (usage or {}).get("total_tokens") or ((prompt_tok + comp_tok) if prompt_tok else None)
                tps = comp_tok / gen_s
                estimated_pp = False
                if pp_rate is None and t_first and ttft > 0 and isinstance(cached_tok, int) and prompt_tok and 0 <= cached_tok < prompt_tok:
                    pp_rate = round((prompt_tok - cached_tok) / ttft, 1)
                    estimated_pp = True

                assistant_msg = {"role": "assistant", "content": full_content}
                if tool_calls:
                    assistant_msg["tool_calls"] = tool_calls
                if full_think and not llama:
                    assistant_msg["reasoning_content"] = full_think
                messages.append(assistant_msg)
                display_content = full_content
                reply_suffix = ""
                if p.get("suggest_reply") and not tool_calls and full_content:
                    m_sug = re.search(r"(?:\r?\n)+[ \t]*\[\[NEXT:\s*([^\r\n]*?)\]\]\s*$", full_content, re.I)
                    if m_sug and full_content[:m_sug.start()].strip():
                        display_content = full_content[:m_sug.start()]
                        reply_suffix = full_content[m_sug.start():]
                rich_assistant = {
                    "role": "assistant",
                    "content": display_content,
                    "think": full_think,
                    "stats": {
                        "completed_at": time.time(),
                        "ttft_s": round(ttft, 2),
                        "prefill_tps": pp_rate, "prefill_estimated": estimated_pp,
                        "tps": round(tps, 2),
                        "prompt_tokens": prompt_tok,
                        "completion_tokens": comp_tok,
                        "total_tokens": total_tok,
                        "cached_tokens": cached_tok,
                    },
                }
                if tool_calls:
                    rich_assistant["tool_calls"] = tool_calls
                if reply_suffix:
                    rich_assistant["replySuffix"] = reply_suffix
                new_messages_out.append(rich_assistant)
                working_history.append(rich_assistant)
                llm_working.append({**rich_assistant, "content": full_content})
                _persist_chat_messages(chat_id, working_history, last_tokens=total_tok or prompt_tok)

                run.emit({
                    "type": "step_llm_done",
                    "step": step,
                    "content": display_content,
                    "reply_suffix": reply_suffix,
                    "think": full_think,
                    "tool_calls": tool_calls,
                    "stats": rich_assistant["stats"],
                })

                if not tool_calls:
                    break

                # Execute each requested tool call (with approval gate where required)
                pending_images = []
                result_start = len(working_history)
                for tc in tool_calls:
                    if cancel_evt.is_set():
                        break
                    fn_name = tc["function"]["name"]
                    raw_args = tc["function"]["arguments"]
                    try:
                        parsed_args = json.loads(raw_args) if isinstance(raw_args, str) and raw_args.strip() else {}
                        if not isinstance(parsed_args, dict):
                            parsed_args = {}
                    except json.JSONDecodeError as e:
                        tool_out = f"Invalid JSON arguments for {fn_name}: {e}\nRaw: {raw_args[:400]}"
                        ok = False
                        tool_stats = {"completed_at": time.time()}
                        run.emit({
                            "type": "tool_result", "stats": tool_stats,
                            "step": step,
                            "tool_call_id": tc["id"],
                            "name": fn_name,
                            "args": raw_args,
                            "ok": ok,
                            "output": tool_out,
                        })
                        t_msg = {"role": "tool", "tool_call_id": tc["id"], "content": tool_out}
                        messages.append(t_msg)
                        rich_tool = {**t_msg, "stats": tool_stats, "name": fn_name, "ok": ok}
                        new_messages_out.append(rich_tool)
                        working_history.append(rich_tool)
                        llm_working.append(rich_tool)
                        _persist_chat_messages(chat_id, working_history)
                        continue

                    if needs_approval(fn_name, approval_mode, parsed_args, workspace, allow_outside=allow_outside):
                        aid = uuid.uuid4().hex[:10]
                        preview = preview_tool_action(fn_name, parsed_args, workspace, allow_outside=allow_outside)
                        ev = threading.Event()
                        with STATE_LOCK:
                            PENDING_APPROVALS[aid] = {
                                "event": ev,
                                "approved": False,
                                "run_id": run.run_id,
                                "tool_call_id": tc["id"],
                                "name": fn_name,
                            }
                        run.emit({
                            "type": "approval_needed",
                            "step": step,
                            "approval_id": aid,
                            "tool_call_id": tc["id"],
                            "name": fn_name,
                            "args": parsed_args,
                            "preview": preview,
                        })
                        while not ev.is_set() and not cancel_evt.is_set():
                            ev.wait(0.25)
                        with STATE_LOCK:
                            entry = PENDING_APPROVALS.pop(aid, {"approved": False})
                        if cancel_evt.is_set():
                            break
                        if not entry.get("approved"):
                            tool_out = f"User denied execution of {fn_name}."
                            ok = False
                            tool_stats = {"completed_at": time.time()}
                            run.emit({
                                "type": "tool_result", "stats": tool_stats,
                                "step": step,
                                "tool_call_id": tc["id"],
                                "name": fn_name,
                                "args": parsed_args,
                                "ok": False,
                                "denied": True,
                                "output": tool_out,
                            })
                            t_msg = {"role": "tool", "tool_call_id": tc["id"], "content": tool_out}
                            messages.append(t_msg)
                            rich_tool = {**t_msg, "stats": tool_stats, "name": fn_name, "args": _compact_tool_args(fn_name, parsed_args), "ok": False, "denied": True}
                            new_messages_out.append(rich_tool)
                            working_history.append(rich_tool)
                            llm_working.append(rich_tool)
                            _persist_chat_messages(chat_id, working_history)
                            continue

                    compact_args = _compact_tool_args(fn_name, parsed_args)
                    run.emit({
                        "type": "tool_start",
                        "step": step,
                        "tool_call_id": tc["id"],
                        "name": fn_name,
                        "args": compact_args,
                    })
                    images = []
                    ok, tool_out = execute_tool(
                        fn_name, parsed_args, workspace, image_results=images,
                        allow_outside=allow_outside, web_enabled=web_enabled, cancel_evt=cancel_evt,
                    )
                    tool_stats = {"completed_at": time.time()}
                    run.emit({
                        "type": "tool_result", "stats": tool_stats,
                        "step": step,
                        "tool_call_id": tc["id"],
                        "name": fn_name,
                        "args": compact_args,
                        "ok": ok,
                        "output": tool_out, "images": images,
                    })
                    t_msg = {"role": "tool", "tool_call_id": tc["id"], "content": tool_out}
                    messages.append(t_msg)
                    rich_tool = {**t_msg, "stats": tool_stats, "name": fn_name, "args": compact_args, "ok": ok}
                    if images:
                        rich_tool["images"] = images
                        pending_images.extend(images)
                    new_messages_out.append(rich_tool)
                    working_history.append(rich_tool)
                    llm_working.append(rich_tool)
                    _persist_chat_messages(chat_id, working_history)
                _flush_image_results(messages, pending_images)
                if cancel_evt.is_set():
                    # Complete every outstanding tool call before the next turn.
                    answered = {m.get("tool_call_id") for m in working_history[result_start:]
                                if m.get("role") == "tool"}
                    for pending in tool_calls:
                        if pending["id"] not in answered:
                            skipped = {"role": "tool", "stats": {"completed_at": time.time()}, "tool_call_id": pending["id"],
                                       "name": pending["function"]["name"], "ok": False,
                                       "content": "Cancelled before execution."}
                            working_history.append(skipped)
                            new_messages_out.append(skipped)
                    run.emit({"type": "cancelled"})
                    break
            else:
                run.emit({"type": "note", "message": f"Reached max_steps ({max_steps}) for this turn."})

            _persist_chat_messages(chat_id, working_history)
            done_ev = {"type": "run_done", "run_id": run.run_id, "chat_id": chat_id, "new_messages": new_messages_out}
            if history_replaced:
                done_ev["replaced_history"] = working_history
            run.emit(done_ev)
        finally:
            run.finish()
            with STATE_LOCK:
                ACTIVE_RUNS.pop(run.run_id, None)
                if chat_id and CHAT_ACTIVE_RUN.get(chat_id) == run.run_id:
                    CHAT_ACTIVE_RUN.pop(chat_id, None)
                for aid in [k for k, v in PENDING_APPROVALS.items() if v.get("run_id") == run.run_id]:
                    PENDING_APPROVALS.pop(aid, None)


class ThreadedHTTPServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def main():
    ensure_custom_ui()
    srv = ThreadedHTTPServer((HOST, PORT), AgentHandler)
    print("=" * 64)
    print(f"  Local Agent Studio running on http://{HOST}:{PORT}/")
    print(f"  LLM Backend: {CONFIG['api_base']}")
    print(f"  Workspace:   {CONFIG['workspace']}")
    print("  Dorm-Safe:   Bound strictly to 127.0.0.1")
    print("=" * 64)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down Local Agent Studio...")
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
