"""Pinned public GGUFs. No third-party Python dependencies."""
from pathlib import Path
import hashlib, shutil, urllib.request, time, http.client, os, tempfile

BASE = "https://huggingface.co/"
FIRST = BASE+"SC117/Qwen4-35B-A3B-abliterated-GSQ-RCO-GGUF/resolve/6e9fe5b00021fe8b28d062e8467598b855819dc0/"
SECOND = BASE+"ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF/resolve/5b8788d17dd22efd7ba0b78c05ac2d02ce35a121/ngram/Qwen4-35B-A3B-ngram-Q8_0.gguf"
HASHES = {
    "IQ2_S": (13386391840,"e3a5937bda38d3fed42c6897b32abb40c56faf837e9403c5be98881319bd0c38"),
    "IQ3_XXS": (15537914144,"8c10000e08a4c97def0fdddf0aeda3bb9c801c832eb256d56aee03c0b5e4b4f3")
}
TABLE = (21760487616,"537fac733dd303202d4d13e517fd27eb0726b4e6452a45ae6540fa5db067ba0e")
MMPROJ = (
    "mmproj-Qwen4-35B-A3B-BF16.gguf",
    BASE+"ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF/resolve/5b8788d17dd22efd7ba0b78c05ac2d02ce35a121/mmproj-Qwen4-35B-A3B-BF16.gguf",
    902822048,
    "93d26db1c905ea7fe0635cd85ff7622c477b94dc5d6fbe3f9926a14ad123d69a",
)

def files(quant):
    prefix=f"Qwen4-35B-A3B-GSQ-RCO-{quant}-abliterated-"
    one=prefix+"00001-of-00002.gguf"
    return [(one,FIRST+one,*HASHES[quant]),(prefix+"00002-of-00002.gguf",SECOND,*TABLE)]

def matches(path,size):
    try:
        if path.stat().st_size==size:
            with path.open('rb') as f:
                return f.read(4)==b'GGUF'
    except OSError:
        pass
    return False

def locations(root,extra=()):
    home=Path.home()
    for p in extra:
        yield p if p.is_dir() else p.parent,3
    for folder in (root/"models",root,home/".lmstudio"/"models",home/".cache"/"lm-studio"/"models",home/"Downloads"):
        yield folder,3
    hub=Path(os.environ.get("HF_HUB_CACHE",Path(os.environ.get("HF_HOME",home/".cache"/"huggingface"))/"hub"))
    for repo in ("ISTA-DASLab--Qwen4-35B-A3B-GSQ-RCO-GGUF","SC117--Qwen4-35B-A3B-abliterated-GSQ-RCO-GGUF"):
        yield hub/("models--"+repo)/"snapshots",3

def candidates(root,extra=()):
    seen=set()
    for folder,depth in locations(root,extra):
        if not folder.is_dir():
            continue
        for i in range(depth+1):
            try:
                for p in folder.glob("*/"*i+"*.gguf"):
                    if p not in seen and p.is_file():
                        seen.add(p)
                        yield p
            except OSError:
                continue

def find(root,quant):
    pair=files(quant)
    for p in candidates(root):
        if p.name.lower()==pair[0][0].lower() and not p.is_symlink() and all(matches(p.with_name(n),size) for n,_,size,_ in pair):
            return p

def partial(p):
    return p.with_suffix(p.suffix+".part")

def verify(p,digest):
    print("\nChecking SHA-256:",p.name,flush=True)
    h=hashlib.sha256()
    with p.open('rb') as f:
        for chunk in iter(lambda:f.read(4*1024*1024),b''):
            h.update(chunk)
    if h.hexdigest()!=digest:
        raise ValueError(f"Checksum failed. Move this file aside before retrying: {p}")

def fetch(dest,url,size,digest):
    if dest.exists():
        verify(dest,digest)
        return
    tmp=partial(dest)
    offset=tmp.stat().st_size if tmp.exists() else 0
    if offset>size:
        raise ValueError(f"Oversized partial download. Move aside: {tmp}")
    print("Downloading",dest.name,flush=True)
    if offset<size:
        req=urllib.request.Request(url,headers={"Range":f"bytes={offset}-","Accept-Encoding":"identity"})
        try:
            with urllib.request.urlopen(req,timeout=90) as response:
                if response.status==206:
                    if response.headers.get("Content-Range")!=f"bytes {offset}-{size-1}/{size}":
                        raise ValueError("Unexpected server range. Partial file kept.")
                elif response.status!=200 or offset:
                    raise ValueError("Resume unavailable. Partial file kept.")
                if int(response.headers.get("Content-Length",size-offset))!=size-offset:
                    raise ValueError("Download size mismatch.")
                last=0
                with tmp.open("ab" if tmp.exists() else "xb") as f:
                    if f.tell()!=offset:
                        raise OSError("Partial download changed. Close other installers")
                    while offset<size:
                        chunk=response.read(min(4*1024*1024,size-offset))
                        if not chunk:
                            raise OSError("Transfer interrupted")
                        f.write(chunk)
                        offset+=len(chunk)
                        if time.monotonic()-last>1:
                            print(f"\r{offset/1e9:.2f} / {size/1e9:.2f} GB",end="",flush=True)
                            last=time.monotonic()
        except (OSError,http.client.HTTPException) as e:
            raise OSError(f"{e}. Run the launcher again to resume.") from e
    verify(tmp,digest)
    tmp.rename(dest)

def reuse(src,dest,digest,copy):
    if not copy:
        try:
            dest.hardlink_to(src.resolve(strict=True))
            print("Linked",dest.name)
            return
        except FileExistsError:
            raise
        except OSError as e:
            print("Hard link unavailable:",e)
            if input("Make a local copy instead? [y/N] ").strip().lower() not in ("y","yes"):
                raise ValueError("Copy cancelled. Original file unchanged.")
    if shutil.disk_usage(dest.parent).free<src.stat().st_size:
        raise ValueError("Insufficient space for a local copy. Extract the kit on the source drive.")
    print("Copying",src,"to",dest)
    with tempfile.TemporaryDirectory(dir=dest.parent) as temp:
        tmp=Path(temp)/dest.name
        shutil.copyfile(src,tmp)
        verify(tmp,digest)
        tmp.rename(dest)

def install(root,quant,extra=()):
    folder=root/"models"/quant
    pair=files(quant)
    local=list(candidates(root,extra))
    remaining=copies=0
    reuse_plan=[]
    downloads=[]
    for name,url,size,digest in pair:
        dest=folder/name
        if dest.exists():
            if not matches(dest,size):
                raise ValueError(f"Conflicting file. Move it aside: {dest}")
            verify(dest,digest)
            continue
        checked=set()
        for src in local:
            if not matches(src,size):
                continue
            info=src.stat()
            key=(info.st_dev,info.st_ino)
            if key in checked:
                continue
            checked.add(key)
            try:
                verify(src,digest)
            except (OSError,ValueError):
                print("Skipping unverifiable file:",src)
                continue
            copy=info.st_dev!=root.stat().st_dev
            copies+=size if copy else 0
            print("Copy" if copy else "Hard link",src,"as",name)
            reuse_plan.append((src,dest,digest,copy))
            break
        else:
            tmp=partial(dest)
            offset=tmp.stat().st_size if tmp.exists() else 0
            if offset>size:
                raise ValueError(f"Oversized partial download. Move aside: {tmp}")
            remaining+=size-offset
            downloads.append((dest,url,size,digest))
            print("Download",name,f"({(size-offset)/1e9:.2f} GB remaining)")
    free=shutil.disk_usage(root).free
    print(f"Qwen4 35B A3B {quant} from SC117 + ISTA-DASLab on Hugging Face")
    print(f"{remaining/1e9:.2f} GB to download, {copies/1e9:.2f} GB to copy, {free/1e9:.2f} GB free. Destination: {folder}")
    if remaining+copies and free<remaining+copies+2*1024**3:
        raise ValueError("Leave at least 2 GiB free after download or extract the kit to a larger SSD.")
    if input("Proceed with this plan? [y/N] ").strip().lower() not in ("y","yes"):
        return None
    folder.mkdir(parents=True,exist_ok=True)
    for job in reuse_plan:
        reuse(*job)
    for job in downloads:
        fetch(*job)
    return folder/pair[0][0]

def _valid_mmproj(p):
    name,_,size,_=MMPROJ
    try:
        if not p.is_file():
            return False
        if p.name.lower()==name.lower():
            return matches(p,size)
        if p.stat().st_size<1024*1024:
            return False
        with p.open("rb") as f:
            return f.read(4)==b"GGUF"
    except OSError:
        return False

def _writable_dir(folder):
    try:
        folder.mkdir(parents=True,exist_ok=True)
        probe=folder/f".polystrata-write-test-{os.getpid()}"
        probe.write_bytes(b"")
        probe.unlink()
        return True
    except OSError:
        return False

def ensure_mmproj(root,model,allow_download=True):
    name,url,size,digest=MMPROJ
    model=Path(model)
    for cand in sorted(model.parent.glob("*mmproj*.gguf")):
        if _valid_mmproj(cand):
            return cand
    fallback=Path(root)/"models"/name
    if _valid_mmproj(fallback):
        return fallback
    checked=set()
    for src in candidates(root,[model.parent]):
        if not matches(src,size):
            continue
        info=src.stat()
        key=(info.st_dev,info.st_ino)
        if key in checked:
            continue
        checked.add(key)
        try:
            verify(src,digest)
        except (OSError,ValueError):
            print("Skipping unverifiable mmproj:",src)
            continue
        dest_dir=model.parent if _writable_dir(model.parent) else Path(root)/"models"
        dest=dest_dir/name
        if src.resolve()==dest.resolve():
            return dest
        if info.st_dev==dest_dir.stat().st_dev:
            try:
                if not dest.exists():
                    dest.hardlink_to(src.resolve(strict=True))
                    print("Linked",name,"beside model")
                return dest
            except OSError:
                pass
        print("Reusing verified",name,"at",src)
        return src.resolve(strict=True)
    if not allow_download:
        return None
    dest_dir=model.parent if _writable_dir(model.parent) else Path(root)/"models"
    dest_dir.mkdir(parents=True,exist_ok=True)
    dest=dest_dir/name
    tmp=partial(dest)
    offset=tmp.stat().st_size if tmp.exists() else 0
    if offset>size:
        print(f"WARNING: Oversized partial mmproj ({tmp}). Continuing without image vision.")
        return None
    remaining=size-offset
    free=shutil.disk_usage(dest_dir).free
    if free<remaining+1024**3:
        print(f"WARNING: Low disk space for {name} ({remaining/1e9:.2f} GB needed, {free/1e9:.2f} GB free). Continuing without image vision.")
        return None
    print(f"Vision projector ({name}, {remaining/1e9:.2f} GB) not found — downloading from ISTA-DASLab on Hugging Face...",flush=True)
    try:
        fetch(dest,url,size,digest)
        return dest
    except (OSError,ValueError) as e:
        print(f"WARNING: Could not download {name} ({e}). Continuing without image vision; re-run Start_PolyStrata.bat when online to retry.")
        return None
