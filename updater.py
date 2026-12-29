"""Companion Kit update client. Standard library only, runs before model startup."""
import contextlib, ctypes, hashlib, io, json, os, re, shutil, socket, stat, sys
import tempfile, time, urllib.request, uuid, zipfile
from pathlib import Path

NAME = "PolyStrata-Companion-Kit"
REPO = "Erkliks/" + NAME
LATEST = "https://api.github.com/repos/" + REPO + "/releases/latest"
STATE = ".kit-updates"
VERSION = "KIT-VERSION.txt"
MANIFEST = "KIT-SHA256.json"
ROOT_FILES = {VERSION, MANIFEST, "Start_PolyStrata.bat", "setup.ps1", "companion.py",
              "requirements-companion.txt", "runtime.py", "weights.py", "updater.py",
              "README.md", "START_HERE.txt", "THIRD_PARTY_NOTICES.md"}
AGENT_FILES = {"local_agent.py","agent_saves.py","start_agent.py","start_agent.sh",
               "Start_Portable_Agent.bat","index.html","index-rtx.html","core.js","components.js",
               "pdf.js","style.css","PORTABLE.md","CUSTOMIZE.md"}
REQUIRED = {"Start_PolyStrata.bat","setup.ps1","companion.py","runtime.py","weights.py",
            "local-agent/local_agent.py","app/serve/server.py","tokenizer/vocab.json"}
MAX_ZIP = 96 << 20

def require(cond, msg):
    if not cond:
        raise ValueError(msg)

def version(text):
    require(re.fullmatch(r"(?:0|[1-9]\d{0,6})(?:\.(?:0|[1-9]\d{0,6})){2}",text,flags=re.ASCII), "Invalid release version")
    return tuple(map(int,text.split(".")))

def digest(data):
    return hashlib.sha256(data).hexdigest()

def managed(name):
    parts=name.split("/")
    require(all(p not in ("",".","..") and p.rstrip(" .")==p and
                not re.search(r'[\\:<>"|?*\x00-\x1f]',p) and not Path(p).is_reserved()
                for p in parts), "Invalid package path")
    require(name in ROOT_FILES or name in {"local-agent/"+x for x in AGENT_FILES} or
            name.startswith(("app/","licenses/","profiles/","tokenizer/","vision/","local-agent/pdfjs/")),
            "Unmanaged file in update: "+name)
    return parts

def linked(path):
    try:
        info=path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info,"st_file_attributes",0) & 1024)

def target(root,name):
    path=root
    for part in managed(name):
        path=path/part
        require(not linked(path),"Refusing redirected path: "+name)
    require(not path.exists() or path.is_file(), "Expected an ordinary file: "+name)
    return path

def check_root(root):
    home=Path.home()
    blocked=[home,home/"Downloads",home/"Documents",home/"Desktop",Path(root.anchor),
             Path(tempfile.gettempdir())]
    if os.name=="nt":
        for fid in ("374DE290-123F-4565-9164-39C4925E467B","B4BFCC3A-DB2C-424C-B029-7FE99A87C641",
                    "FDD39AD0-238F-46AF-ADB4-6C85480369C7"):
            result=ctypes.c_wchar_p()
            if ctypes.windll.shell32.SHGetKnownFolderPath(uuid.UUID(fid).bytes_le,0,None,ctypes.byref(result))==0:
                blocked.append(Path(result.value))
                ctypes.windll.ole32.CoTaskMemFree(result)
    require(root not in [p.resolve() for p in blocked],"Use a dedicated kit folder. Never update directly in Downloads, Desktop or Documents.")
    require(not (root/".git").exists(),"This is a Git checkout. Use Git to update it.")
    require(all(target(root,n).is_file() for n in REQUIRED) and
            b"companion-configs" in (root/"companion.py").read_bytes() and
            b"setup.ps1" in (root/"Start_PolyStrata.bat").read_bytes(),
            "Place this BAT beside Start_PolyStrata.bat in a complete Companion Kit.")
    require(not linked(root/STATE),"Update state folder is redirected.")
    marker=target(root,VERSION)
    current=marker.read_text(encoding="ascii").strip() if marker.exists() else "0.0.0"
    version(current)
    return current

def fetch(url,cap,timeout):
    req=urllib.request.Request(url,headers={"User-Agent":"PolyStrata-Companion-Kit"})
    with urllib.request.urlopen(req,timeout=timeout) as response:
        require(response.geturl().startswith("https://"),"Expected HTTPS")
        data=response.read(cap+1)
    require(len(data)<=cap,"Download too large")
    return data

def latest():
    release=json.loads(fetch(LATEST,1<<20,4))
    tag=release["tag_name"]
    require(tag.startswith("v") and not release["draft"] and not release["prerelease"],"Expected a stable release")
    version(tag[1:])
    return tag[1:], release["assets"]

def download(new,assets):
    filename=NAME+"-v"+new+".zip"
    url="https://github.com/"+REPO+"/releases/download/v"+new+"/"+filename
    asset=next((x for x in assets if x["name"]==filename),None)
    require(asset and asset["browser_download_url"]==url and 0<asset["size"]<=MAX_ZIP,
            "Expected release ZIP missing")
    sha=asset.get("digest") or ""
    require(re.fullmatch("sha256:[a-f0-9]{64}",sha),"GitHub did not provide a SHA-256 checksum")
    data=fetch(url,MAX_ZIP,60)
    require(len(data)==asset["size"] and "sha256:"+digest(data)==sha,"Release ZIP failed verification")
    return data

def unpack(data,new):
    result={}
    seen=set()
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        require(len(z.infolist())<6000 and sum(i.file_size for i in z.infolist())<=384<<20,"Oversized package")
        for info in z.infolist():
            require(info.filename.startswith(NAME+"/") and not stat.S_ISLNK(info.external_attr>>16),"Wrong ZIP structure")
            n=info.filename[len(NAME)+1:]
            managed(n)
            require(n.casefold() not in seen,"Duplicate package entry")
            seen.add(n.casefold())
            result[n]=z.read(info)
    require(REQUIRED|{VERSION,MANIFEST,"updater.py"} <= result.keys(),"Incomplete release")
    require(result[VERSION].decode("ascii").strip()==new,"Version mismatch")
    require(json.loads(result[MANIFEST])=={n:digest(b) for n,b in result.items() if n!=MANIFEST},"Manifest mismatch")
    return result

def write_file(path,data):
    path.parent.mkdir(parents=True,exist_ok=True)
    fd,tmp=tempfile.mkstemp(dir=path.parent,prefix=".kit-")
    try:
        with os.fdopen(fd,"wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp,path)
    finally:
        Path(tmp).unlink(missing_ok=True)

def idle():
    for port in (8080,8780):
        with socket.socket() as sock:
            try:
                sock.bind(("127.0.0.1",port))
            except OSError:
                raise ValueError("Close the model server and Local Agent first.")

@contextlib.contextmanager
def lock(state):
    import msvcrt
    state.mkdir(exist_ok=True)
    require(not linked(state/"lock"),"Invalid update lock")
    with (state/"lock").open("a+b") as f:
        f.seek(0)
        msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
        yield

def restore(root):
    state=root/STATE
    pending=state/"pending.json"
    plan=json.loads(pending.read_bytes())
    require(re.fullmatch("[a-f0-9]{32}",plan["id"]),"Bad backup identifier")
    backup=state/plan["id"]
    require(not linked(backup),"Backup folder is redirected")
    for n,old,new in reversed(plan["files"]):
        p=target(root,n)
        current=digest(p.read_bytes()) if p.is_file() else None
        if current==old:
            continue
        require(current==new,"File changed during recovery: "+n)
        if old is None:
            p.unlink()
        else:
            require(re.fullmatch("[a-f0-9]{64}",old),"Bad backup entry")
            data=(backup/old).read_bytes()
            require(digest(data)==old,"Backup checksum mismatch")
            write_file(p,data)
    pending.unlink()

def install(root,files):
    state=root/STATE
    require(not (state/"pending.json").exists(),"Interrupted update needs recovery")
    backup=state/uuid.uuid4().hex
    backup.mkdir()
    plan={"id":backup.name,"files":[]}
    for n,data in sorted(files.items(),key=lambda x:x[0]==VERSION):
        p=target(root,n)
        old=p.read_bytes() if p.exists() else None
        if old==data:
            continue
        if old is not None:
            (backup/digest(old)).write_bytes(old)
        plan["files"].append([n,None if old is None else digest(old),digest(data)])
    record=json.dumps(plan).encode()
    (backup/"files.json").write_bytes(record)
    pending=state/"pending.json"
    write_file(pending,record)
    try:
        for n,old,new in plan["files"]:
            p=target(root,n)
            require((digest(p.read_bytes()) if p.exists() else None)==old,"File changed during update: "+n)
            write_file(p,files[n])
            require(digest(p.read_bytes())==new,"Write verification failed: "+n)
        pending.unlink()
    except BaseException:
        restore(root)
        raise
    print("Updated",len(plan["files"]),"files. Backup:",backup)

def main(root,startup):
    state=root/STATE
    disabled=state/"skip-checks"
    current=check_root(root)
    if (state/"pending.json").exists():
        with lock(state):
            idle()
            restore(root)
        print("Recovered interrupted update. Restart the launcher.")
        return 10
    if startup and disabled.exists():
        return 0
    try:
        new,assets=latest()
    except Exception as e:
        print("Update check unavailable:",e)
        return 0 if startup else 1
    if version(new)<=version(current):
        if not startup:
            print("Already current:",current)
            if disabled.exists() and input("Enable startup checks again? [y/N] ").strip().lower()=="y":
                disabled.unlink()
        return 0
    print("Companion Kit",current if current!="0.0.0" else "(legacy)","->",new)
    print("https://github.com/"+REPO+"/releases/tag/v"+new)
    print("Updates kit code, including stock UI edits. Keeps models, settings, chats, caches and custom/.")
    choice=input("Update now? [y/N/d = disable startup checks] ").strip().lower()
    if choice=="d":
        state.mkdir(exist_ok=True)
        disabled.touch(exist_ok=True)
        return 0
    if choice!="y":
        return 0
    with lock(state):
        require(check_root(root)==current,"Installation changed. Retry.")
        idle()
        print("Downloading and verifying v"+new+" ...")
        files=unpack(download(new,assets),new)
        idle()
        install(root,files)
    print("Updated to v"+new+". Run Start_PolyStrata.bat again.")
    return 10

if __name__=="__main__":
    try:
        manual="--startup" not in sys.argv
        directory=Path(os.environ["COMPANION_UPDATE_BAT"] if manual and os.getenv("COMPANION_UPDATE_BAT") else __file__).resolve().parent
        code=main(directory,not manual)
        sys.exit(0 if manual and code==10 else code)
    except Exception as e:
        print("Update stopped:",e)
        sys.exit(1)

