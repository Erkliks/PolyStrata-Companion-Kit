"""Windows runtime installer for PolyStrata v0.2.20-poly.18."""
import ctypes, json, os, re, shutil, subprocess, tempfile, zipfile
from pathlib import Path
import weights

BASE="https://github.com/simplexai-labs/PolyStrata/releases/download/v0.2.20-poly.18/strata-poly-windows-x64-"
CUDA=("cuda-engine",BASE+"932700327a247a50.zip",141403554,"963bcf47bf0670d9e422ac0569669d0fc5ae93736b1619c52b5009f5e760e701")
BLAS=("cublas","https://developer.download.nvidia.com/compute/cuda/redist/libcublas/windows-x86_64/libcublas-windows-x86_64-13.0.0.19-archive.zip",399809469,"c8fb12715b9639f51983315cc4b195e272128c675aa3766b13c4f470b892e6c8")
HIP=("hip-rdna3",BASE+"hip-rdna3-7519242a8142cce4.zip",241197123,"6020ffbfe86b70b451b4585bbda4529e6cdf39af31d6c9038a5caaa81b3e518e")
PACKAGES={"hip":[HIP],"cuda":[CUDA,BLAS]}
PACKAGES.update({'cuda12': [('cuda_cudart',
             'https://developer.download.nvidia.com/compute/cuda/redist/cuda_cudart/windows-x86_64/cuda_cudart-windows-x86_64-12.9.79-archive.zip',
             3521238,
             '179e9c43b0735ffe67207b3da556eb5a0c50f3047961882b7657d3b822d34ef8'),
            ('libcublas',
             'https://developer.download.nvidia.com/compute/cuda/redist/libcublas/windows-x86_64/libcublas-windows-x86_64-12.9.1.4-archive.zip',
             549755186,
             'd534d98b0b453a98914dbf3adf47d7e84b55037abf02f87466439e1dcef581ed')],
 'hip2': [('hip-rdna2',
           'https://github.com/simplexai-labs/PolyStrata/releases/download/v0.2.20-poly.18/strata-poly-windows-x64-hip-rdna2-7519242a8142cce4.zip',
           187573596,
           'c4cd597a686e6635d23846fd88a831b2cfa042f49d725eda7e116d4fa4179c3e')],
 'hip4': [('hip-rdna4',
           'https://github.com/simplexai-labs/PolyStrata/releases/download/v0.2.20-poly.18/strata-poly-windows-x64-hip-rdna4-7519242a8142cce4.zip',
           556141837,
           '81ffba3ed89372170b7d7edcd76cf044b6c5bb8650657e5c6dafda19fb6904c1')]})
CUDA12_DLLS=["cublas64_12.dll","cublasLt64_12.dll","cudart64_12.dll"]
DLLS=["cublas64_13.dll","cublasLt64_13.dll","nvblas64_13.dll"]
def directory(root,kind):
    return root/"runtime"/(kind+"-poly18")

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

def install(root,kind):
    target=directory(root,kind)
    if target.exists():
        validate(target,kind)
        return target
    packages=PACKAGES[kind]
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
