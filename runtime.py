"""Verified Windows engine discovery with a known compatible fallback."""
import ctypes, json, os, re, shutil, subprocess, tempfile, zipfile
from pathlib import Path
import weights

BASE="https://github.com/simplexai-labs/PolyStrata/releases/download/v0.2.20-poly.19/strata-poly-windows-x64-"
CUDA=("cuda-engine",BASE+"48f533fef5ea3daa.zip",164469144,"1f46e2e171d8f929a9df5fa296ef439363f2464dbf2abf7f8ee612b1555fc5af")
BLAS=("cublas","https://developer.download.nvidia.com/compute/cuda/redist/libcublas/windows-x86_64/libcublas-windows-x86_64-13.0.0.19-archive.zip",399809469,"c8fb12715b9639f51983315cc4b195e272128c675aa3766b13c4f470b892e6c8")
HIP=("hip-rdna3",BASE+"hip-rdna3-3232ad0b3c8f8aaf.zip",241734910,"a5d5dda09809310b63c81229458ccdb0bfd34a06cb87ba7ff53b0b2fda7c91d2")
PACKAGES={"hip":[HIP],"cuda":[CUDA,BLAS]}
PACKAGES.update({'cuda12': [('cuda_cudart',
             'https://developer.download.nvidia.com/compute/cuda/redist/cuda_cudart/windows-x86_64/cuda_cudart-windows-x86_64-12.9.79-archive.zip',
             3521238,
             '179e9c43b0735ffe67207b3da556eb5a0c50f3047961882b7657d3b822d34ef8'),
            ('libcublas',
             'https://developer.download.nvidia.com/compute/cuda/redist/libcublas/windows-x86_64/libcublas-windows-x86_64-12.9.1.4-archive.zip',
             549755186,
             'd534d98b0b453a98914dbf3adf47d7e84b55037abf02f87466439e1dcef581ed')],
 'hip2': [("hip-rdna2",BASE+"hip-rdna2-3232ad0b3c8f8aaf.zip",188175349,"15d54ac638e048df05c8432f5505656dc9e08726154af18a3c389296893fa11e")],
 'hip4': [("hip-rdna4",BASE+"hip-rdna4-3232ad0b3c8f8aaf.zip",556711983,"5ace613f872b747478592ff435108192f8b735a450263bd11c08fde2abfe89fc")]})
CUDA12_DLLS=["cublas64_12.dll","cublasLt64_12.dll","cudart64_12.dll"]
DLLS=["cublas64_13.dll","cublasLt64_13.dll","nvblas64_13.dll"]
UPSTREAM = "https://github.com/simplexai-labs/PolyStrata/releases/download/"
LATEST = "https://api.github.com/repos/simplexai-labs/PolyStrata/releases/latest"
ACTIVE = {}
BASELINE = (0,2,20,19)

def directory(root,kind):
    return ACTIVE.get((root,kind),root/"runtime"/(kind+("-poly18" if kind=="cuda12" else "-poly19")))

def release_asset(release,kind):
    tag=release["tag_name"]
    match=re.fullmatch(r"v(\d{1,5})\.(\d{1,5})\.(\d{1,5})-poly\.(\d{1,5})",tag)
    if not match or release["draft"] or release["prerelease"]:
        raise ValueError("Expected a stable PolyStrata release")
    prefix={"cuda":"","hip2":"hip-rdna2-","hip":"hip-rdna3-","hip4":"hip-rdna4-"}[kind]
    pattern="strata-poly-windows-x64-"+prefix+r"[0-9a-f]{16}\.zip"
    item,=[a for a in release["assets"] if re.fullmatch(pattern,a["name"])]
    url=UPSTREAM+tag+"/"+item["name"]
    if (item["browser_download_url"]!=url or not 0<item["size"]<=1024**3 or
            not re.fullmatch("sha256:[0-9a-f]{64}",item.get("digest") or "")):
        raise ValueError("Invalid upstream engine asset")
    return tuple(map(int,match.groups())), (PACKAGES[kind][0][0],url,item["size"],item["digest"][7:])

def install(root,kind):
    import updater
    from app import hardware
    if kind=="cuda12":
        return _install(root,kind,directory(root,kind),PACKAGES[kind])
    key=root,kind
    ACTIVE.pop(key,None)
    baseline=directory(root,kind)
    receipt=root/"runtime"/(kind+"-official.json")
    current=BASELINE
    selected=None
    if receipt.is_file():
        try:
            saved=json.loads(receipt.read_bytes())
            version,package=release_asset(saved,kind)
            folder=receipt.parent/(kind+"-"+saved["tag_name"])
            if version>BASELINE and hardware.digest(folder/"strata-poly.exe")==saved["exe_sha256"] and saved["exe_sha256"]:
                validate(folder,kind)
                current,selected=version,folder
        except (ValueError,OSError,KeyError,TypeError):
            pass
    if not (root/updater.STATE/"skip-checks").exists():
        try:
            release=json.loads(updater.fetch(LATEST,2<<20,5))
            version,package=release_asset(release,kind)
            if version>current:
                tag=release["tag_name"]
                print("New official engine:",tag,kind)
                folder=receipt.parent/(kind+"-"+tag)
                if folder.exists():
                    raise ValueError("Unverified runtime folder already exists")
                folder=_install(root,kind,folder,[package]+PACKAGES[kind][1:],verify=True)
                release["exe_sha256"]=hardware.digest(folder/"strata-poly.exe")
                updater.write_file(receipt,json.dumps(release).encode())
                selected=folder
        except (ValueError,OSError,KeyError,TypeError,RuntimeError,zipfile.BadZipFile,subprocess.SubprocessError) as exc:
            print("Official update unavailable. Using verified fallback.",exc)
    if selected:
        ACTIVE[key]=selected
        return selected
    return _install(root,kind,baseline,PACKAGES[kind])

def validate(folder,kind):
    if kind=="cuda12":
        if not all((folder/n).is_file() for n in CUDA12_DLLS):
            raise ValueError("Incomplete Pascal CUDA 12.9 runtime.")
        return
    meta=json.loads((folder/"BUILD.json").read_text("utf8"))
    required=["strata-poly.exe"]
    if kind.startswith("hip"):
        from app.device_profiles import AMD
        archs=AMD[kind][0]
        if not set(archs).issubset(meta.get("archs",[])):
            raise ValueError("Wrong HIP runtime for the selected GPU.")
        required+=["amdhip64_7.dll", "rocm/bin/hipblas.dll"]
        required += [f"rocm/.kpack/blas_lib_{arch}.kpack" for arch in archs]
        if not (folder/"rocm/bin").is_dir():
            raise ValueError("Missing HIP runtime libraries.")
    else:
        required+=DLLS
        if str(meta.get("cuda"))!="13.0":
            raise ValueError("Wrong CUDA release.")
    for name in required:
        if not (folder/name).is_file():
            raise ValueError(f"Missing runtime file {name}. Extract the kit into a fresh folder and retry.")

def extract(archive,stage,blas):
    with zipfile.ZipFile(archive) as z:
        for entry in z.infolist():
            name=entry.filename
            p=Path(name)
            if p.anchor or ".." in p.parts or ":" in name:
                raise ValueError("Unexpected archive path.")
            if blas:
                if p.name not in DLLS+CUDA12_DLLS+["LICENSE"]:
                    continue
                target=stage/(str(blas)+"-LICENSE" if p.name=="LICENSE" else p.name)
                with z.open(entry) as src,target.open("xb") as dst:
                    shutil.copyfileobj(src,dst,1024*1024)
            else:
                z.extract(entry,stage)

def _install(root,kind,target,packages,verify=False):
    if target.exists():
        validate(target,kind)
        return target
    print(f"Installing {kind.upper()} runtime from "+("NVIDIA" if kind=="cuda12" else "PolyStrata and NVIDIA" if kind=="cuda" else "PolyStrata")+
          f" ({sum(x[2] for x in packages)/1e6:.0f} MB).")
    if shutil.disk_usage(root).free < 2*2**30:
        raise ValueError("Allow 2 GiB free for runtime setup.")
    target.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent,prefix="setup-") as tmp:
        stage=Path(tmp)/"engine"
        stage.mkdir()
        archives=[]
        for name,url,size,digest in packages:
            archive=target.parent/(name+"-"+digest[:10]+".zip")
            weights.fetch(archive,url,size,digest)
            extract(archive,stage,name if name in ("cublas","cuda_cudart","libcublas") else False)
            archives.append(archive)
        validate(stage,kind)
        if verify:
            probe(stage,kind)
        stage.rename(target)
        for archive in archives:
            archive.unlink()
    return target

def environment(folder,kind):
    env=os.environ.copy()
    paths=[str(folder)]
    if kind.startswith("hip"):
        paths.append(str(folder/"rocm/bin"))
        for k in ("HIP_PATH","HIP_DEVICE_LIB_PATH","LLVM_PATH","CUDA_VISIBLE_DEVICES","HIP_VISIBLE_DEVICES","ROCR_VISIBLE_DEVICES","GPU_DEVICE_ORDINAL"):
            env.pop(k,None)
    env["PATH"]=os.pathsep.join(paths+[env.get("PATH","")])
    return env

def probe(folder,kind,exe=None):
    result=subprocess.run([str(exe or folder/"strata-poly.exe"),"--help"],cwd=folder,
            env=environment(folder,kind),stdout=subprocess.PIPE,stderr=subprocess.STDOUT,timeout=45)
    if b"--model" not in result.stdout:
        raise RuntimeError(f"{kind.upper()} engine check failed ({result.returncode}). Check your display driver and Microsoft Visual C++ x64 runtime.")

def amd_card(folder,kind):
    from app.device_profiles import AMD
    with os.add_dll_directory(str(folder)),os.add_dll_directory(str(folder/"rocm/bin")):
        hip=ctypes.WinDLL(str(folder/"amdhip64_7.dll"))
        def check(code):
            if code:
                raise RuntimeError(f"HIP error {code}. Update AMD Software Adrenalin Edition, restart and retry.")
        count=ctypes.c_int()
        check(hip.hipGetDeviceCount(ctypes.byref(count)))
        for i in range(count.value):
            name=ctypes.create_string_buffer(256)
            check(hip.hipDeviceGetName(name,len(name),i))
            label=name.value.decode(errors="replace")
            wanted=os.environ.get("COMPANION_AMD_NAME","")
            def model(text):
                match=re.search(r"\bRX\s*(\d{4}\s*(?:XTX|XT|GRE|M|S)?)",text,re.I)
                return match[1].replace(" ","").upper() if match else None
            if not model(label) or (wanted and model(label)!=model(wanted)):
                continue
            # HIP's versioned device properties include the NUL-terminated gcnArchName.
            props=ctypes.create_string_buffer(8192)
            check(hip.hipGetDevicePropertiesR0600(props,i))
            arch=re.search(rb"\x00(gfx[0-9a-f]+)[:\x00]",props.raw)
            if not arch or arch[1].decode() not in AMD[kind][0]:
                continue
            size=ctypes.c_size_t()
            check(hip.hipDeviceTotalMem(ctypes.byref(size),i))
            return (str(i),label,size.value//2**20,arch[1].decode())
    raise ValueError("HIP did not find the selected supported Radeon architecture. Check the AMD driver.")
