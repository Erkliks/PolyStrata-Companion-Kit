import datetime, http.client, json, os, re, secrets, socket, subprocess, sys
import tempfile, threading, time, webbrowser
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
CACHE = Path(os.environ.get("COMPANION_SLOT_DIR") or (ROOT/"slot_cache" if os.name != "nt" or (ROOT/"strata-poly.exe").exists() or (ROOT/"companion.py").exists() else Path(r"D:\LLM\PolyStrata\slot_cache")))
HOST = "127.0.0.1"
LOCK = threading.Lock()
MODEL = "qwen4-35b-a3b"
PRESETS = {98304:"96k",262144:"256k",524288:"512k",786432:"768k",1048576:"1m"}

LIMIT_PATH = Path.home() / ".polystrata-limits.json"
LIMIT_DEFAULTS = dict(pdf_mib=128, rendered_mib=224, body_mib=256, vision_tokens=512)

def user_limits():
    try:
        with LIMIT_PATH.open(encoding="utf-8") as file:
            data = json.loads(file.read(4096))
        return {k:v for k,v in data.items() if k in LIMIT_DEFAULTS and type(v) is int and 1 <= v <= 2147483647}
    except (OSError, ValueError, AttributeError):
        return {}


def limits():
    return {**LIMIT_DEFAULTS, **user_limits()}

def store_limits(values):
    if not isinstance(values, dict) or values.keys()!=LIMIT_DEFAULTS.keys() or any(
            type(v) is not int or not 1<=v<=2147483647 for v in values.values()):
        raise ValueError("Enter positive whole numbers up to 2147483647.")
    with tempfile.NamedTemporaryFile("w", dir=LIMIT_PATH.parent, delete=False, encoding="utf-8") as f:
        tmp=Path(f.name)
        json.dump(values,f)
    try:
        os.replace(tmp,LIMIT_PATH)
    finally:
        tmp.unlink(missing_ok=True)

def session_limit():
    return max(64,limits()["body_mib"]) << 20


def request(path,body=None,port=8080,timeout=600):
    c=http.client.HTTPConnection(HOST,port,timeout=timeout)
    try:
        c.request("GET" if body is None else "POST",path,None if body is None else json.dumps(body),
                  {"Content-Type":"application/json"})
        res=c.getresponse()
        data=json.loads(res.read())
        if res.status!=200:
            err=data.get("error","Server error") if isinstance(data,dict) else "Server error"
            raise ValueError(err.get("message",str(err)) if isinstance(err,dict) else str(err))
        return data
    finally:
        c.close()

def validate(state):
    if not isinstance(state,dict) or not isinstance(state.get("messages"),list) or not state["messages"]:
        raise ValueError("No chat messages to save or load.")
    if any(not isinstance(m,dict) or m.get("role") not in ("assistant","user","system","tool") or not isinstance(m.get("content",""),str) for m in state["messages"]):
        raise ValueError("Invalid agent message format.")
    name=state.get("slotFile","")
    if not isinstance(name,str) or not re.fullmatch(r"[\w-][\w .-]{0,135}\.bin",name,re.I) or len(name.encode())>180 or Path(name).is_reserved():
        raise ValueError("Use a plain .bin filename without a drive or folders.")
    p=CACHE/name
    if any(f.is_symlink() or f.resolve().parent!=CACHE.resolve() for f in (p,p.with_suffix(".json"))):
        raise ValueError("Unsupported save path.")
    return p

def atomic(path,data):
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as t:
        temp=Path(t.name)
        try:
            t.write(json.dumps(data,ensure_ascii=False,indent=2).encode("utf8"))
            t.flush()
            os.fsync(t.fileno())
        except Exception:
            t.close()
            temp.unlink(missing_ok=True)
            raise
    try:os.replace(temp,path)
    finally:temp.unlink(missing_ok=True)

def stamp(state,kv,ctx):
    stat=kv.stat()
    state["_agentSave"]={"format":1,"model":MODEL,"context":ctx,"bytes":stat.st_size,
                      "mtime":str(stat.st_mtime_ns),"savedAt":datetime.datetime.now().astimezone().isoformat()}

def readpair(path):
    if path.is_symlink() or path.stat().st_size>session_limit():raise ValueError("Invalid JSON file.")
    state=json.loads(path.read_text("utf-8-sig"))
    kv=validate(state)
    meta=state.get("_agentSave") or {}
    if kv.with_suffix(".json")!=path or meta.get("model")!=MODEL or meta.get("context") not in PRESETS:
        raise ValueError("Unrecognized chat save.")
    return state

def latest(workspace):
    for path in sorted(CACHE.glob("*.json"),key=lambda p:p.stat().st_mtime_ns,reverse=True):
        try:
            state=readpair(path)
            if same_project(state.get("workspace"),workspace):return state
        except (ValueError,OSError,TypeError,AttributeError):continue

def same_project(saved,current):
    return isinstance(saved,str) and bool(saved) and os.path.normcase(os.path.normpath(saved))==os.path.normcase(os.path.normpath(current))

def slot():
    models=request("/v1/models",timeout=6)
    if not any(str(m.get("id","")).lower().startswith(MODEL) for m in models["data"]):
        raise ValueError("Port 8080 is serving a different model. Start the PolyStrata Qwen4 preset.")
    s=request("/slots",timeout=8)[0]
    if s.get("n_ctx") not in PRESETS:raise ValueError("Unsupported PolyStrata context.")
    if s.get("is_processing") or s.get("queued_requests"):raise ValueError("PolyStrata is busy. Wait until it is idle.")
    return s

def save(state):
    kv=validate(state)
    side=kv.with_suffix(".json")
    if side.exists():
        previous_state=readpair(side)
        if not same_project(previous_state.get("workspace"),state["workspace"]):raise ValueError("This filename belongs to another workspace. Choose a different slot filename.")
    elif kv.exists():raise ValueError("This KV has no matching agent JSON. Use a new slot filename to preserve it.")
    s=slot()
    nonce=secrets.token_hex(8)
    stage=CACHE/f"agent-stage-{nonce}.bin"
    previous=CACHE/f"agent-before-{nonce}.bin"
    try:
        data=request("/slots/0?action=save",{"filename":stage.name})
        count=data.get("n_saved",0)
        if not count or not stage.is_file() or stage.stat().st_size<=0 or (data.get("n_written") and data["n_written"]!=stage.stat().st_size):
            raise ValueError("No matching PolyStrata cache was written. Check the slot directory and generate a reply first.")
        state["lastSavedKvTokens"]=count
        stamp(state,stage,s["n_ctx"])
        if kv.exists():os.replace(kv,previous)
        try:
            os.replace(stage,kv)
            atomic(side,state)
        except Exception:
            if previous.exists():os.replace(previous,kv)
            elif not stage.exists():kv.unlink(missing_ok=True)
            raise
        if previous.exists():
            try:previous.unlink()
            except OSError:print("Old KV retained:",previous)
        return dict(data,filename=kv.name,json=side.name)
    finally:
        stage.unlink(missing_ok=True)

def resume(body,workspace):
    if body.get("slotFile"):
        kv=validate({"slotFile":body["slotFile"],"messages":[{"role":"user","content":""}]})
        state=readpair(kv.with_suffix(".json"))
    else:state=latest(workspace)
    if not state:return {"state":None,"note":"No disk save yet. Import your chat or start a new one."}
    if not same_project(state.get("workspace"),workspace):raise ValueError("This save belongs to another workspace. Switch projects first.")
    kv=validate(state)
    meta=state["_agentSave"]
    result={"state":state,"json":kv.with_suffix(".json").name}
    try:
        st=kv.stat()
        if st.st_size!=meta["bytes"] or str(st.st_mtime_ns)!=meta["mtime"]:
            raise ValueError("The KV file changed since this JSON was saved.")
        s=slot()
        if s["n_ctx"]!=meta["context"]:raise ValueError("Restart with the "+PRESETS[meta["context"]]+" preset to load this KV.")
        if (s.get("n_prompt_tokens",0) or body.get("hasLocal")) and not body.get("replace"):
            return dict(result,confirm=True)
        data=request("/slots/0?action=restore",{"filename":kv.name})
        count=data.get("n_restored",0)
        if not count:raise ValueError("No KV tokens were restored.")
        result.update(tokens=count,note=f"Loaded {result['json']} and {kv.name} ({count:,} cached tokens).")
    except Exception as e:
        result.update(note=f"Chat loaded from JSON only. KV unavailable: {e}")
    return result


def handle(body,workspace):
    with LOCK:
        CACHE.mkdir(parents=True,exist_ok=True)
        if not same_project(body.get("workspace"),workspace):raise ValueError("Workspace changed. Refresh first.")
        action=body.get("action")
        if action=="save":
            state=body["state"]
            state["workspace"]=workspace
            state["slotFile"]=body.get("filename")
            return save(state)
        if action not in ("restore","latest"):raise ValueError("Invalid slot action.")
        name=body.get("filename") if action=="restore" else None
        if action=="restore" and not name:raise ValueError("Enter a slot filename.")
        return resume(dict(slotFile=name,replace=body.get("replace") is True,hasLocal=body.get("hasLocal") is True),workspace)


def _valid_bin_path(filename):
    if not isinstance(filename,str) or not re.fullmatch(r"[\w-][\w .-]{0,135}\.bin",filename,re.I) or len(filename.encode())>180 or Path(filename).is_reserved():
        raise ValueError("Use a plain .bin filename without a drive or folders.")
    CACHE.mkdir(parents=True,exist_ok=True)
    p=CACHE/filename
    if p.is_symlink() or p.resolve().parent!=CACHE.resolve():
        raise ValueError("Unsupported KV cache path.")
    return p


def _kv_slot(api_base="http://127.0.0.1:8080/v1"):
    u=urlsplit(api_base or "http://127.0.0.1:8080/v1")
    if (u.hostname or "").lower() not in ("127.0.0.1","localhost"):
        raise ValueError("KV cache requires a local PolyStrata server.")
    port=u.port or 8080
    slots=request("/slots",port=port,timeout=8)
    if not isinstance(slots,list) or not slots:
        raise ValueError("Backend does not expose /slots.")
    s=slots[0]
    if not isinstance(s.get("n_ctx"),int) or s["n_ctx"]<=0:
        raise ValueError("Unsupported slot context size.")
    if s.get("is_processing") or s.get("queued_requests"):
        raise ValueError("PolyStrata is busy. Wait until it finishes.")
    return s,port


def inspect_chat_kv(kv_meta):
    """Return live on-disk validity for a chat's KV metadata dict (fast, no HTTP calls)."""
    if not isinstance(kv_meta,dict) or not kv_meta.get("saved") or not kv_meta.get("filename"):
        return {"saved":False,"exists":False,"valid":False,"filename":(kv_meta or {}).get("filename","") if isinstance(kv_meta,dict) else ""}
    try:
        p=_valid_bin_path(kv_meta["filename"])
        if not p.is_file():
            return {**kv_meta,"exists":False,"valid":False}
        st=p.stat()
        size_ok=(not kv_meta.get("bytes")) or st.st_size==kv_meta.get("bytes")
        mtime_ok=(not kv_meta.get("mtime")) or str(st.st_mtime_ns)==str(kv_meta.get("mtime"))
        valid=bool(st.st_size>0 and size_ok and mtime_ok)
        return {**kv_meta,"exists":True,"valid":valid,"disk_bytes":st.st_size}
    except Exception:
        return {**kv_meta,"exists":False,"valid":False}


def save_chat_kv(filename,api_base="http://127.0.0.1:8080/v1",history_hash="",msg_count=0,allow_overwrite=False):
    """Atomically save PolyStrata slot 0 KV to slot_cache/<filename> for a disk chat."""
    with LOCK:
        kv=_valid_bin_path(filename)
        if kv.exists() and not allow_overwrite:
            raise ValueError(f"'{kv.name}' already exists in slot_cache and does not belong to this chat. Use a different filename to protect existing caches.")
        s,port=_kv_slot(api_base)
        nonce=secrets.token_hex(8)
        stage=CACHE/f"agent-stage-{nonce}.bin"
        previous=CACHE/f"agent-before-{nonce}.bin"
        try:
            data=request("/slots/0?action=save",{"filename":stage.name},port=port,timeout=600)
            count=int(data.get("n_saved",0) or 0)
            if not count or not stage.is_file() or stage.stat().st_size<=0 or (data.get("n_written") and data["n_written"]!=stage.stat().st_size):
                raise ValueError("No KV cache tokens were saved. Generate at least one reply first.")
            st=stage.stat()
            if kv.exists():
                os.replace(kv,previous)
            try:
                os.replace(stage,kv)
            except Exception:
                if previous.exists():os.replace(previous,kv)
                raise
            if previous.exists():
                try:previous.unlink()
                except OSError:pass
            st_final=kv.stat()
            return {
                "saved":True,
                "exists":True,
                "valid":True,
                "filename":kv.name,
                "tokens":count,
                "context":int(s["n_ctx"]),
                "bytes":st_final.st_size,
                "mtime":str(st_final.st_mtime_ns),
                "saved_at":datetime.datetime.now().astimezone().isoformat(),
                "history_hash":history_hash,
                "msg_count":int(msg_count),
            }
        finally:
            stage.unlink(missing_ok=True)


def restore_chat_kv(kv_meta,api_base="http://127.0.0.1:8080/v1"):
    """Verify and restore a chat's saved KV .bin into PolyStrata slot 0."""
    with LOCK:
        status=inspect_chat_kv(kv_meta)
        if not status.get("exists"):
            raise ValueError("Saved KV file is missing from slot_cache.")
        if not status.get("valid"):
            raise ValueError("KV file on disk changed since this chat saved it.")
        kv=_valid_bin_path(status["filename"])
        s,port=_kv_slot(api_base)
        saved_ctx=status.get("context")
        if saved_ctx and int(s["n_ctx"])!=int(saved_ctx):
            label=PRESETS.get(int(saved_ctx),f"{int(saved_ctx)//1024}k")
            raise ValueError(f"Saved KV needs the {label} preset (current server is {int(s['n_ctx'])//1024}k).")
        t0=time.perf_counter()
        data=request("/slots/0?action=restore",{"filename":kv.name},port=port,timeout=600)
        elapsed_s=round(time.perf_counter()-t0,2)
        count=int(data.get("n_restored",0) or 0)
        if not count:
            raise ValueError("No KV tokens were restored.")
        return {"ok":True,"filename":kv.name,"tokens":count,"context":int(s["n_ctx"]),"elapsed_s":elapsed_s}


def delete_chat_kv(filename):
    """Delete an auto-managed chat_*.bin file safely (never deletes arbitrary external .bin files unless prefixed)."""
    with LOCK:
        if not isinstance(filename,str) or not filename.lower().startswith("chat_"):
            return False
        try:
            p=_valid_bin_path(filename)
            if p.is_file():
                p.unlink()
                return True
        except Exception:
            pass
        return False


def list_legacy_saves():
    """List existing legacy paired .json/.bin saves in slot_cache for one-click import."""
    out=[]
    if not CACHE.is_dir():
        return out
    for path in sorted(CACHE.glob("*.json"),key=lambda p:p.stat().st_mtime_ns,reverse=True):
        try:
            state=readpair(path)
            meta=state.get("_agentSave") or {}
            kv_p=CACHE/state["slotFile"]
            out.append({
                "json":path.name,
                "slot_file":state["slotFile"],
                "workspace":state.get("workspace",""),
                "messages":len(state.get("messages") or []),
                "tokens":int(state.get("lastSavedKvTokens") or 0),
                "context":meta.get("context"),
                "saved_at":meta.get("savedAt",""),
                "kv_exists":kv_p.is_file(),
            })
        except Exception:
            continue
    return out
