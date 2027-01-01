"""PolyStrata Companion Kit. Windows x64, CUDA 12.9/13 or HIP RDNA 2/3/4, Qwen4 35B A3B."""
from __future__ import annotations
import argparse, csv, json, os, re, socket, struct, subprocess as sp, sys, time
from pathlib import Path
import urllib.request, webbrowser
import ctypes, weights, runtime
from app import hardware

ROOT = Path(__file__).resolve().parent
APP = ROOT / "app"
CONF = ROOT / "companion-configs"
VENV = ROOT / ".companion-env"
PY = VENV / "Scripts" / "python.exe"
REQUIRED = [
            "app/serve/server.py", "tokenizer/vocab.json", "profiles/qwen4exp-40x256.prof",
            "local-agent/agent_saves.py","local-agent/local_agent.py", "local-agent/index.html", "requirements-companion.txt"]
from app.device_profiles import CONTEXT, plan
IMPORTS = "import numpy,jinja2,regex,yaml,tqdm,requests,PIL.Image,pypdfium2,psutil,colorama"

def require(ok, message):
    if not ok:
        raise ValueError(message)

def preflight():
    missing = [n for n in REQUIRED if not (ROOT/n).is_file()]
    require(not missing, "Extract the full ZIP into one writable folder. Missing files: " + ", ".join(missing))
    require(struct.calcsize("P")==8 and (3,10) <= sys.version_info[:2] <= (3,12),
            "Use 64-bit Python 3.10, 3.11 or 3.12. Python 3.12 is recommended.")

def prepare():
    def ready(exe):
        try:
            return sp.run([str(exe),"-B","-c",IMPORTS],cwd=ROOT,stdout=sp.DEVNULL,
                          stderr=sp.DEVNULL,timeout=45).returncode == 0
        except (OSError,sp.TimeoutExpired):
            return False
    if PY.is_file() and ready(PY):
        return str(PY)
    if ready(sys.executable):
        return sys.executable
    print("Setting up Python dependencies in this folder. The first install needs internet.",flush=True)
    sp.run([sys.executable,"-m","venv",str(VENV)],check=True)
    sp.run([str(PY),"-m","pip","install","--no-cache-dir","--disable-pip-version-check","--only-binary=:all:",
            "-r",str(ROOT/"requirements-companion.txt")],check=True)
    require(ready(PY),"Dependency check failed. Verify the Python installation and network, then retry.")
    return str(PY)

def detect():
    command = [os.environ.get("COMPANION_SMI","nvidia-smi"),"--query-gpu=uuid,name,memory.total,compute_cap","--format=csv,noheader,nounits"]
    try:
        text = sp.check_output(command, text=True, timeout=15)
        cards = [(u.strip(),n.strip(),int(m.strip()),int(round(float(c)*10)))
                 for u,n,m,c in csv.reader(text.strip().splitlines())]
    except (ValueError,sp.SubprocessError,OSError) as exc:
        raise ValueError("Cannot query the NVIDIA driver. Check nvidia-smi and the NVIDIA driver.") from exc
    require(cards, "No NVIDIA card was detected.")
    if len(cards)==1:
        return cards[0]
    for i,(_,n,m,c) in enumerate(cards,1):
        print(f"  {i}. {n}, {m} MiB, SM{c}")
    selected=input("Choose a GPU [1]: ").strip() or "1"
    require(selected.isdigit() and 1<=int(selected)<=len(cards),"Invalid GPU selection.")
    return cards[int(selected)-1]

def system_ram():
    kib=ctypes.c_uint64()
    if ctypes.windll.kernel32.GetPhysicallyInstalledSystemMemory(ctypes.byref(kib)) and kib.value:
        return kib.value//(1024*1024)
    # Fall back to the installed memory modules, never the usable/free memory.
    try:
        powershell=Path(os.environ["SystemRoot"])/"System32/WindowsPowerShell/v1.0/powershell.exe"
        total=sp.check_output([str(powershell),"-NoProfile","-NonInteractive","-Command",
            "[uint64]((Get-CimInstance Win32_PhysicalMemory | Measure-Object Capacity -Sum).Sum)"],
            text=True,timeout=20)
        installed=int(total.strip())//2**30
        if installed>0:
            return installed
    except (OSError,ValueError,KeyError,sp.SubprocessError):
        pass
    raise ValueError("Cannot determine physical RAM from firmware or installed memory modules.")

def model_file(s):
    s = str(s).strip().strip('"').strip("'")
    if not s:
        raise ValueError("Select the first GGUF file.")
    path=Path(s).expanduser().resolve()
    require(path.is_file() and path.suffix.lower()==".gguf" and "mmproj" not in path.name.lower(),
            "Choose the language model GGUF file, not a folder or vision projector.")
    m=re.match(r"^(.*)-(\d{5})-of-(\d{5})\.gguf$",path.name,re.I)
    expected=[path]
    if m:
        require(m[2]=="00001" and m[3]=="00002","Select shard 00001-of-00002 of the Qwen4 model.")
        expected.append(path.with_name(m[1]+"-00002-of-00002.gguf"))
    for shard in expected:
        require(shard.is_file(),f"Missing shard: {shard}")
        with shard.open("rb") as f:
            require(f.read(4)==b"GGUF",f"Invalid GGUF header in {shard.name}. Check the download.")
    return path

def pick_model(arg,quant):
    record=ROOT/"model_path.txt"
    extra=[]
    pair=weights.files(quant)
    if arg:
        path=Path(str(arg).strip().strip('"')).expanduser()
        if path.is_dir() or weights.matches(path,weights.TABLE[0]) or (path.name.lower()==pair[0][0].lower() and not path.with_name(pair[1][0]).exists()):
            selected=weights.install(ROOT,quant,[path])
            if not selected:
                raise KeyboardInterrupt
            value=model_file(selected)
        else:
            value=model_file(arg)
    else:
        if record.is_file():
            for enc in ("utf-8-sig","oem","mbcs"):
                try:
                    raw=record.read_text(encoding=enc).splitlines()[0].strip().strip('"')
                    if not raw:
                        continue
                    location=Path(raw).expanduser()
                    if location.parent.is_dir():
                        extra.append(location)
                    saved=model_file(raw)
                    if weights.matches(saved,weights.TABLE[0]) or any(saved.name==weights.files(q)[0][0] and q!=quant for q in weights.HASHES):
                        break
                    if saved.name.lower()==pair[0][0].lower() and not all(weights.matches(saved.with_name(n),size) for n,_,size,_ in pair):
                        break
                    return saved
                except (OSError,ValueError,LookupError):
                    pass
            print("Saved path unavailable or for a different GPU profile.")
        print(f"Looking for Qwen4 {quant} on this PC...")
        value=weights.find(ROOT,quant)
        if not value:
            print("No complete pair found. Setup will look for reusable shards before downloading.")
        while not value:
            entered=input(f"Enter to scan for {quant} and Q8_0, drag in either GGUF or a folder, Q to quit: ")
            if entered.strip().lower()=="q":
                raise KeyboardInterrupt
            try:
                if entered.strip():
                    location=Path(entered.strip().strip('"').strip("'")).expanduser()
                    if not location.is_dir() and not (location.is_file() and location.suffix.lower()==".gguf"):
                        print("Choose a GGUF file or model folder.")
                        continue
                    if location.is_file() and location.name.lower().endswith("00001-of-00002.gguf") and location.name.lower()!=pair[0][0].lower():
                        value=model_file(location)
                        break
                    extra.append(location)
                selected=weights.install(ROOT,quant,extra)
                if selected:
                    value=model_file(selected)
            except (OSError,ValueError) as e:
                print(e)
    record.write_text(str(value)+"\n",encoding="utf-8")
    return value

def configs(profile,card,model,mmproj=None):
    gb,threads,menu,kv=profile.gb,profile.threads,profile.menu,profile.kv
    large=gb>=8
    modelname="qwen4-35b-a3b-gsq-rco-iq3-xxs" if "iq3_xxs" in model.name.lower() else "qwen4-35b-a3b-abliterated-gsq-rco"
    kind=profile.kind
    engine=runtime.directory(ROOT,kind)
    base=dict(model_name=modelname,aliases=["qwen4-35b-a3b","qwen4"],arch="qwen4exp",effort_position="start",backend="hip" if kind.startswith("hip") else "cuda",
              exe=str(engine/"strata-poly.exe"),cwd=str(engine),tokenizer=str(ROOT/"tokenizer"),
              host="127.0.0.1",port=8080,memory_guard=False,idle_unload_s=0,engine_silence_s=0,
              fit_max_tokens=True,reasoning_loop_recovery="wrap",anthropic_thinking="on_request",
              reasoning_budget_tokens=16384 if large else 8192,slot_save_path=str(ROOT/"slot_cache"),
              pin_dir=str(ROOT/"pin_cache"),trusted_origins=[f"http://{h}:{pt}" for pt in (8765,8780)
                                                          for h in ("localhost","127.0.0.1")],
              env={"STRATA_QWEN4_PLE_AHEAD":"1","STRATA_NO_QWEN4_MEMORY_GUARD":"1"})
    base["cors_origins"]=base["trusted_origins"][:]
    if kind.startswith("hip"):
        base["hip_ordinal"]=int(card[0])
        base["env"]["HIP_VISIBLE_DEVICES"]=card[0]
    if large:
        base.update(reasoning_effort="high",reasoning_close_retry=True,
            sampling=dict(temperature=1.0,top_p=0.95,top_k=20,min_p=0.0,presence_penalty=0.0))
    else:
        base["sampling"]=dict(temperature=0.40,top_p=0.95,top_k=30,min_p=0.04,presence_penalty=0.0)
    vision=engine/"strata-vision.exe"
    if not vision.is_file():
        vision=ROOT/"vision"/"strata-vision.exe"
    mm=[Path(mmproj)] if mmproj and Path(mmproj).is_file() else sorted(model.parent.glob("*mmproj*.gguf"))
    if not mm and (ROOT/"models"/weights.MMPROJ[0]).is_file():
        mm=[ROOT/"models"/weights.MMPROJ[0]]
    if vision.is_file() and mm:
        base["vision"]=dict(exe=str(vision),mmproj=str(mm[0]),model=str(model),gpu=False,
                            elastic=True,elastic_idle_s=60,threads=threads,max_tokens=512)
    data={}
    for key,res in menu.items():
        args=["--model",str(model),"--threads",str(threads),"--kv",kv,
              "--kv-block-cache","1024","--kv-block-stage-above","0",
              "--vram-physical","--max-vram-mib",str(min(gb*1024,card[2])),"--vram-reserve-mib",str(res),
              "--max-context",str(CONTEXT[key]),"--prompt-batch","128" if gb<=2 else "512" if not large and CONTEXT[key]>=524288 else "1024",
              "--stage-mib","128" if large else "64","--stage-read-mib","512" if large else "128"]
        if large or key!="512k":
            args+=["--stage-ring","1"]
        if profile.series=="RTX 20":
            args+=["--prompt-int8"]
        args+=["--ple-direct","--ram-experts-mib","-1","--prompt-cache","4",
               "--expert-profile",str(ROOT/"profiles"/"qwen4exp-40x256.prof"),"--no-draft"]
        data[key]=dict(base,args=args)
    return data

def select_context(menu,ctx,default):
    options=list(menu)
    if not ctx:
        print()
        for i,k in enumerate(options,1):
            print(f"[{i}] {k.upper()}")
        ctx=input(f"\nContext [{options.index(default)+1}]: ").strip().lower() or default
    if ctx.isdigit() and 1<=int(ctx)<=len(options):
        ctx=options[int(ctx)-1]
    require(ctx in options,"Available contexts: "+", ".join(options))
    return ctx

def ports_free():
    for port in (8080,8780):
        with socket.socket() as sock:
            try:
                sock.bind(("127.0.0.1",port))
            except OSError as e:
                raise ValueError(f"Local port {port} is busy. Close the other server and try again.") from e

def serve(py,config,card,profile,ctx,autobrowse):
    ports_free()
    kind=profile.kind
    env=dict(runtime.environment(runtime.directory(ROOT,kind),kind),PYTHONPATH=os.pathsep.join([str(APP),str(APP/"tools")]),
             PYTHONUNBUFFERED="1",PYTHONDONTWRITEBYTECODE="1",
             STRATA_QWEN4_PLE_AHEAD="1",STRATA_NO_QWEN4_MEMORY_GUARD="1",
             LOCAL_AGENT_PORT="8780",COMPANION_SLOT_DIR=str(ROOT/"slot_cache"),COMPANION_CONTEXT=str(CONTEXT[ctx]),
             COMPANION_LARGE="1" if profile.gb>=8 else "0")
    env["HIP_VISIBLE_DEVICES" if kind.startswith("hip") else "CUDA_VISIBLE_DEVICES"]=card[0]
    children=[]
    opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
    def check():
        for proc in children:
            if proc.poll() is not None:
                raise RuntimeError(f"A service exited with code {proc.returncode}. Check the log above.")
    def start(args,url,limit):
        children.append(sp.Popen([py,"-B",*args],cwd=ROOT,env=env))
        deadline=time.monotonic()+limit
        while time.monotonic()<deadline:
            check()
            try:
                with opener.open(url,timeout=2) as r:
                    if r.status==200 and isinstance(json.load(r),dict):
                        return
            except (OSError,ValueError):
                pass
            time.sleep(.6)
        raise RuntimeError(f"Timed out waiting for {url}. Check model files and free RAM.")
    try:
        print("Starting the model server. Keep this window open.",flush=True)
        try:
            start(["-m","serve.server","--engine","strata","--config",str(config),"--host","127.0.0.1",
               "--port","8080","--no-api-key"],"http://127.0.0.1:8080/v1/models",600)
        except (RuntimeError,OSError) as exc:
            raise EngineStartupError(str(exc)) from exc
        start([str(ROOT/"local-agent"/"local_agent.py")],"http://127.0.0.1:8780/health",60)
        print("\nREADY   http://127.0.0.1:8780/    |    Ctrl+C stops both services.",flush=True)
        if autobrowse:
            webbrowser.open("http://127.0.0.1:8780/?resume=1")
        while True:
            time.sleep(1)
            check()
    finally:
        for proc in reversed(children):
            if proc.poll() is None:
                proc.terminate()
            try:proc.wait(12)
            except sp.TimeoutExpired:
                proc.kill()
                proc.wait()

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile",choices=["auto","gtx1650","rtx3050","rtx8","rtx16","rx7600","rtx5060ti"])
    parser.add_argument("context",nargs="?",type=str.lower)
    parser.add_argument("--model")
    parser.add_argument("--config-only",action="store_true")
    parser.add_argument("--no-browser",action="store_true")
    parser.add_argument("--skip-mmproj-download",action="store_true")
    parser.add_argument("--choose-engine",action="store_true")
    parser.add_argument("--stock",action="store_true")
    opts=parser.parse_args()
    preflight()
    kind=os.environ.get("COMPANION_BACKEND","cuda")
    require(kind in ("cuda","hip","hip2","hip4"),"Unknown GPU backend")
    physical=system_ram()
    if kind.startswith("hip"):
        require(physical>=8,"At least 8 GiB installed RAM required.")
        engine=runtime.install(ROOT,kind)
        for key in ("HIP_VISIBLE_DEVICES","ROCR_VISIBLE_DEVICES","CUDA_VISIBLE_DEVICES","GPU_DEVICE_ORDINAL","HIP_PATH","HIP_DEVICE_LIB_PATH","LLVM_PATH"):
            os.environ.pop(key,None)
        card=runtime.amd_card(engine,kind)
    else:
        card=detect()
    profile=plan(card,physical)
    require(opts.profile in ("auto",profile.key),"The selected profile does not match detected hardware. Use auto.")
    kind,kv=profile.kind,profile.kv
    print(f"{card[1]} ({profile.series}, {card[3]}) | {card[2]} MiB VRAM | {physical} GiB RAM")
    print(f"{profile.quant} | {kv} KV | {profile.threads} threads")
    if profile.gb<4 or physical<16:
        print("Experimental memory tier. Model startup may fail or page to SSD.")
    if opts.context:
        opts.context=select_context(profile.menu,opts.context,profile.default)
    if kind=="cuda":
        engine=runtime.install(ROOT,kind)
    elif kind=="cuda12":
        engine=runtime.directory(ROOT,kind)
    exe,custom=hardware.select(ROOT,engine,kind,card,opts.choose_engine,opts.stock)
    if not custom:
        runtime.probe(engine,kind,exe)
    print("Selected engine:",exe.relative_to(engine),"(custom)" if custom else "(stock)")
    if opts.choose_engine:
        # A standalone opt-in must never trigger model or Python dependency downloads.
        for key in profile.menu:
            preset=CONF/f"strata-{profile.key}-{key}.json"
            if preset.is_file():
                cfg=json.loads(preset.read_bytes())
                cfg["exe"]=str(exe)
                tmp=preset.with_suffix(".tmp")
                tmp.write_text(json.dumps(cfg,indent=2,ensure_ascii=False)+"\n",encoding="utf-8")
                tmp.replace(preset)
        print("Engine selection saved. Run Start_PolyStrata.bat to launch.")
        return
    py=prepare()
    model=pick_model(opts.model,profile.quant)
    print("Model:",model)
    mmproj=weights.ensure_mmproj(ROOT,model,allow_download=not opts.skip_mmproj_download)
    if mmproj:
        print("Vision:",mmproj,"(CPU elastic)")
    else:
        print("Vision: disabled (mmproj not found)")
    data=configs(profile,card,model,mmproj=mmproj)
    for folder in (CONF,ROOT/"slot_cache",ROOT/"pin_cache"):
        folder.mkdir(exist_ok=True)
    write_presets(data,profile.key,exe)
    if opts.config_only:
        return
    ctx=select_context(profile.menu,opts.context,profile.default)
    if ctx in ("768k","1m"):
        size=CONTEXT[ctx]*10*(1088 if kv=="q8_0" else 576)/(2**30)
        print(f"{ctx.upper()} {kv} estimated KV backing: {size:.3f} GiB of system RAM.")
    config=CONF/f"strata-{profile.key}-{ctx}.json"
    try:
        serve(py,config,card,profile,ctx,not opts.no_browser)
    except EngineStartupError:
        if not custom or kind=="cuda12":
            raise
        print("Custom engine startup failed. Retrying once with verified stock.")
        exe,_=hardware.select(ROOT,engine,kind,card,stock=True)
        runtime.probe(engine,kind,exe)
        write_presets(data,profile.key,exe)
        serve(py,config,card,profile,ctx,not opts.no_browser)

class EngineStartupError(RuntimeError):
    pass

def write_presets(data,profile,exe):
    for key,cfg in data.items():
        cfg["exe"]=str(exe)
        f=CONF/f"strata-{profile}-{key}.json"
        tmp=f.with_suffix(".tmp")
        tmp.write_text(json.dumps(cfg,indent=2,ensure_ascii=False)+"\n",encoding="utf-8")
        tmp.replace(f)
    print("Presets written to",CONF)


if __name__=="__main__":
    try:
        main()
    except (EOFError,KeyboardInterrupt):
        print("\nStopped.")
    except (OSError,ValueError,RuntimeError,sp.SubprocessError) as problem:
        print("\nERROR:",problem,file=sys.stderr)
        sys.exit(1)
