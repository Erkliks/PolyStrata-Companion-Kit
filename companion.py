"""PolyStrata Companion Kit. Windows x64, CUDA 13 or HIP RDNA3, Qwen4 35B A3B."""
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
PROFILES = {
    "gtx1650": ("GTX 1650", 4, 16, 4, {"256k":512,"512k":640,"96k":512}),
    "rtx3050": ("RTX 3050", 4, 16, 6, {"256k":512,"512k":640}),
    "rtx8": ("RTX 20 / 30 / 40", 8, 16, 6, {"256k":512,"512k":640,"1m":896}),
    "rtx16": ("RTX 20 / 30 / 40", 16, 32, 8, {"256k":1024,"512k":1280,"1m":1536})
}
PROFILES["rtx5060ti"] = ("RTX 5060 Ti",16,32,8,{"256k":1024,"512k":1280,"1m":1536})
PROFILES["rx7600"] = ("Radeon RX 7600",8,32,8,{"256k":512,"512k":640,"768k":768,"1m":896})
CONTEXT = {"96k":98304, "256k":262144, "512k":524288, "768k":786432, "1m":1048576}
IMPORTS = "import numpy,jinja2,regex,yaml,tqdm,requests,PIL.Image,psutil,colorama"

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
        raise ValueError("Cannot query the NVIDIA driver. Check nvidia-smi and your CUDA 13 driver.") from exc
    require(cards, "No NVIDIA card was detected.")
    if len(cards)==1:
        return cards[0]
    for i,(_,n,m,c) in enumerate(cards,1):
        print(f"  {i}. {n}, {m} MiB, SM{c}")
    selected=input("Choose a GPU [1]: ").strip() or "1"
    require(selected.isdigit() and 1<=int(selected)<=len(cards),"Invalid GPU selection.")
    return cards[int(selected)-1]

def system_ram():
    class Status(ctypes.Structure):
        _fields_=[("length",ctypes.c_uint32),("load",ctypes.c_uint32),("total",ctypes.c_uint64),("rest",ctypes.c_uint64*6)]
    info=Status()
    info.length=ctypes.sizeof(info)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(info)):
        raise ctypes.WinError()
    return info.total/2**30

def automatic(card,ram):
    _,name,mib,sm=card
    require(ram>=15,"These profiles need 16 GB of installed system RAM or more.")
    if sm=="gfx1102":
        require(ram>=31,"The RX 7600 profile needs 32 GB of installed system RAM.")
        profile="rx7600"
    elif re.search(r"\bRTX\s*5060\s*Ti\b",name,re.I):
        require(ram>=31,"The RTX 5060 Ti profile requires 32 GB of system RAM.")
        profile="rtx5060ti"
    elif re.search(r"\bGTX\s*1650\b",name,re.I):
        profile="gtx1650"
    elif re.search(r"\bRTX\s*3050\b",name,re.I) and mib<7936:
        profile="rtx3050"
    elif re.search(r"\bRTX\s*[234]0\d\d",name,re.I):
        profile="rtx16" if mib>=16128 and ram>=31 else "rtx8"
    else:
        raise ValueError(f"No supported profile for {name} ({mib} MiB).")
    choose_format(profile,card)
    return profile

def choose_format(profile,card):
    _,name,mib,sm=card
    _,gb,_,_,_=PROFILES[profile]
    if profile=="rx7600":
        require(sm=="gfx1102" and re.search(r"\bRX\s*7600\s*$",name,re.I) and mib>=7936,
                "The AMD profile requires an RX 7600 with 8 GB VRAM.")
        return "q8_0"
    require(isinstance(sm,int),"This profile requires NVIDIA hardware.")
    if profile=="rtx5060ti":
        require(sm==120 and re.search(r"\bRTX\s*5060\s*Ti\b",name,re.I),
                "This kit is for an RTX 5060 Ti 16 GB with compute capability 12.0.")
        require(mib>=16128,"The 8 GB RTX 5060 Ti cannot use this 16 GB profile.")
        return "q8_0"
    require(sm<120 and not re.search(r'RTX\s*50\d\d',name,re.I),
            "The only supported RTX 50 card is the 16 GB RTX 5060 Ti.")
    require(sm in (75,80,86,89),f"No tested runtime architecture for SM{sm} in these profiles.")
    require(mib >= gb*1024-256, f"Detected {mib} MiB. This profile needs {gb} GB of VRAM.")
    if profile in ("gtx1650","rtx3050"):
        require(re.search(r'GTX\s*1650' if profile=="gtx1650" else r'RTX\s*3050',name,re.I),
                "Select the launcher matching your GPU.")
        return "q8_0"
    require("RTX" in name.upper(), "Choose a GeForce RTX 20, 30 or 40 series GPU for this launcher.")
    if sm>=80:
        return "nvfp4"
    return "q8_0"

def context_menu(profile,card):
    menu=PROFILES[profile][-1]
    if profile in ("rtx8","rtx16") and card[3]==75:
        reserve=(menu["512k"]+menu["1m"])//2
        return {"256k":menu["256k"],"512k":menu["512k"],"768k":reserve,"1m":menu["1m"]}
    return menu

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
    label,gb,ram,threads,menu=PROFILES[profile]
    kv=choose_format(profile,card)
    menu=context_menu(profile,card)
    large=gb>=8
    modelname="qwen4-35b-a3b-gsq-rco-iq3-xxs" if "iq3_xxs" in model.name.lower() else "qwen4-35b-a3b-abliterated-gsq-rco"
    kind="hip" if profile=="rx7600" else "cuda"
    engine=runtime.directory(ROOT,kind)
    base=dict(model_name=modelname,aliases=["qwen4-35b-a3b","qwen4"],arch="qwen4exp",effort_position="start",backend=kind,
              exe=str(engine/"strata-poly.exe"),cwd=str(engine),tokenizer=str(ROOT/"tokenizer"),
              host="127.0.0.1",port=8080,memory_guard=False,idle_unload_s=0,engine_silence_s=0,
              fit_max_tokens=True,reasoning_loop_recovery="wrap",anthropic_thinking="on_request",
              reasoning_budget_tokens=16384 if large else 8192,slot_save_path=str(ROOT/"slot_cache"),
              pin_dir=str(ROOT/"pin_cache"),trusted_origins=[f"http://{h}:{pt}" for pt in (8765,8780)
                                                          for h in ("localhost","127.0.0.1")],
              env={"STRATA_QWEN4_PLE_AHEAD":"1","STRATA_NO_QWEN4_MEMORY_GUARD":"1"})
    base["cors_origins"]=base["trusted_origins"][:]
    if kind=="hip":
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
              "--vram-physical","--max-vram-mib",str(gb*1024),"--vram-reserve-mib",str(res),
              "--max-context",str(CONTEXT[key]),"--prompt-batch","512" if not large and key=="512k" else "1024",
              "--stage-mib","128" if large else "64","--stage-read-mib","512" if large else "128"]
        if large or key!="512k":
            args+=["--stage-ring","1"]
        if profile in ("rtx8","rtx16") and card[3]==75:
            args+=["--prompt-int8"]
        args+=["--ple-direct","--ram-experts-mib","-1","--prompt-cache","4",
               "--expert-profile",str(ROOT/"profiles"/"qwen4exp-40x256.prof"),"--no-draft"]
        data[key]=dict(base,args=args)
    return data

def select_context(menu,ctx):
    options=list(menu)
    if not ctx:
        print()
        for i,k in enumerate(options,1):
            print(f"  {i}. {k.upper():>4}    {CONTEXT[k]:>9,} tokens   |   {menu[k]} MiB reserve")
        ctx=input("\nContext [1]: ").strip().lower() or "1"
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
    kind="hip" if profile=="rx7600" else "cuda"
    env=dict(runtime.environment(runtime.directory(ROOT,kind),kind),PYTHONPATH=os.pathsep.join([str(APP),str(APP/"tools")]),
             PYTHONUNBUFFERED="1",PYTHONDONTWRITEBYTECODE="1",
             STRATA_QWEN4_PLE_AHEAD="1",STRATA_NO_QWEN4_MEMORY_GUARD="1",
             LOCAL_AGENT_PORT="8780",COMPANION_SLOT_DIR=str(ROOT/"slot_cache"),COMPANION_CONTEXT=str(CONTEXT[ctx]),
             COMPANION_LARGE="1" if PROFILES[profile][1]>=8 else "0")
    env["HIP_VISIBLE_DEVICES" if kind=="hip" else "CUDA_VISIBLE_DEVICES"]=card[0]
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
    parser.add_argument("profile",choices=["auto",*PROFILES])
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
    physical=system_ram()
    if kind=="hip":
        require(physical>=31,"The RX 7600 profile requires 32 GB of system RAM.")
        engine=runtime.install(ROOT,kind)
        for key in ("HIP_VISIBLE_DEVICES","ROCR_VISIBLE_DEVICES","CUDA_VISIBLE_DEVICES","GPU_DEVICE_ORDINAL","HIP_PATH","HIP_DEVICE_LIB_PATH","LLVM_PATH"):
            os.environ.pop(key,None)
        card=runtime.amd_card(engine)
    else:
        card=detect()
    print(f"Detected {card[1]}, {card[2]} MiB VRAM, {physical:.1f} GiB usable system RAM")
    profile=automatic(card,physical) if opts.profile=="auto" else opts.profile
    label,gb,ram,threads,menu=PROFILES[profile]
    kv=choose_format(profile,card)
    print(f"\nPolyStrata Companion Kit    |    {label}    |    {gb} GB VRAM / {ram} GB RAM")
    print(f"{card[1]}   {card[2]} MiB   {kind.upper()} {card[3]}   {kv} KV   {threads} threads")
    print("Block cache 1024   Stage above 0   Reasoning loop recovery: wrap")
    if gb>=8 and kv=="q8_0":
        if card[3]==75:
            print("RTX 20 series uses Q8_0 KV and --prompt-int8 (hardware INT8 Tensor Cores). 768K needs about 8 GiB of pinned RAM for KV alone.")
        elif profile=="rtx5060ti":
            print("RTX 5060 Ti 16 GB uses Q8_0 for all contexts. CUDA 13.0 / SM120.")
        print("1M Q8_0 uses about 10.6 GiB of pinned system RAM for KV alone.")
        if ram==16:
            print("On 16 GB of RAM, start at 256K. 768K and 1M may page heavily or fail to load.")
    if kind=="cuda":
        engine=runtime.install(ROOT,kind)
    exe,custom=hardware.select(ROOT,engine,kind,card,opts.choose_engine,opts.stock)
    if not custom:
        runtime.probe(engine,kind,exe)
    print("Selected engine:",exe.relative_to(engine),"(custom)" if custom else "(stock)")
    if opts.choose_engine:
        # A standalone opt-in must never trigger model or Python dependency downloads.
        for key in context_menu(profile,card):
            preset=CONF/f"strata-{profile}-{key}.json"
            if preset.is_file():
                cfg=json.loads(preset.read_bytes())
                cfg["exe"]=str(exe)
                tmp=preset.with_suffix(".tmp")
                tmp.write_text(json.dumps(cfg,indent=2,ensure_ascii=False)+"\n",encoding="utf-8")
                tmp.replace(preset)
        print("Engine selection saved. Run Start_PolyStrata.bat to launch.")
        return
    py=prepare()
    model=pick_model(opts.model,"IQ2_S" if gb==4 else "IQ3_XXS")
    print("Model:",model)
    mmproj=weights.ensure_mmproj(ROOT,model,allow_download=not opts.skip_mmproj_download)
    if mmproj:
        print("Vision:",mmproj,"(CPU elastic)")
    else:
        print("Vision: disabled (mmproj not found)")
    data=configs(profile,card,model,mmproj=mmproj)
    for folder in (CONF,ROOT/"slot_cache",ROOT/"pin_cache"):
        folder.mkdir(exist_ok=True)
    write_presets(data,profile,exe)
    if opts.config_only:
        return
    ctx=select_context(context_menu(profile,card),opts.context)
    if ctx in ("768k","1m"):
        size=CONTEXT[ctx]*10*(1088 if kv=="q8_0" else 576)/(2**30)
        print(f"{ctx.upper()} {kv} estimated KV backing: {size:.3f} GiB of system RAM.")
    config=CONF/f"strata-{profile}-{ctx}.json"
    try:
        serve(py,config,card,profile,ctx,not opts.no_browser)
    except EngineStartupError:
        if not custom:
            raise
        print("Custom engine startup failed. Retrying once with verified stock.")
        exe,_=hardware.select(ROOT,engine,kind,card,stock=True)
        runtime.probe(engine,kind,exe)
        write_presets(data,profile,exe)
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
