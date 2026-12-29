"""Build the two GitHub release assets from a committed, clean checkout."""
import argparse, json, zipfile, subprocess
from pathlib import Path
import updater as u

BAT = r"""@echo off
setlocal DisableDelayedExpansion
set "COMPANION_UPDATE_BAT=%~f0"
cd /d "%SystemRoot%\System32" || exit /b 1
set "RUNPY="
set "PYFLAG="
for %%V in (312 311 310) do (
 if not defined RUNPY if exist "%LOCALAPPDATA%\Programs\Python\Python%%V\python.exe" set "RUNPY=%LOCALAPPDATA%\Programs\Python\Python%%V\python.exe"
 if not defined RUNPY if exist "%ProgramFiles%\Python%%V\python.exe" set "RUNPY=%ProgramFiles%\Python%%V\python.exe"
)
if defined RUNPY goto run
if exist "%SystemRoot%\py.exe" (
 set "RUNPY=%SystemRoot%\py.exe"
 set "PYFLAG=-3"
 goto run
)
set "RUNPY=python.exe"
:run
"%RUNPY%" %PYFLAG% -I -B -u -c "import os;exec(open(os.environ['COMPANION_UPDATE_BAT'],encoding='utf-8-sig').read().split('# PYTHON CODE'+chr(10),1)[1])"
set "rc=%errorlevel%"
if not "%rc%"=="0" echo No further changes. Check the message above. Requires Python 3.10 or later.
pause
exit /b %rc%
# PYTHON CODE
"""

def build(out):
    def git(*args):
        return subprocess.check_output(["git",*args],cwd=Path(__file__).parent)
    if git("status","--porcelain","--untracked-files=no").strip():
        raise SystemExit("Commit changes before building.")
    entries=git("ls-tree","-r","-z","HEAD").split(b"\0")
    paths={}
    for entry in filter(None,entries):
        meta,path=entry.split(b"\t",1)
        n=path.decode()
        if n in (".gitattributes",".gitignore","release.py") or n.startswith("tests/"):
            continue
        u.managed(n)
        assert meta.startswith((b"100644 blob ",b"100755 blob "))
        paths[n]=meta.split()[-1]
    proc=subprocess.run(["git","cat-file","--batch"],cwd=Path(__file__).parent,
                        input=b"\n".join(paths.values())+b"\n",stdout=subprocess.PIPE,check=True)
    stream=u.io.BytesIO(proc.stdout)
    files={}
    for n,key in paths.items():
        ref,kind,length=stream.readline().split()
        assert ref==key and kind==b"blob"
        files[n]=stream.read(int(length))
        assert stream.read(1)==b"\n"
    version=files[u.VERSION].decode().strip()
    u.version(version)
    files[u.MANIFEST]=json.dumps({n:u.digest(data) for n,data in files.items()},sort_keys=True,indent=2).encode()
    out.mkdir(exist_ok=True,parents=True)
    archive=out/(u.NAME+"-v"+version+".zip")
    with zipfile.ZipFile(archive,"w") as z:
        for n,b in sorted(files.items()):
            i=zipfile.ZipInfo(u.NAME+"/"+n)
            i.external_attr=(0o100755 if n.endswith(".sh") else 0o100644)<<16
            z.writestr(i,b,compress_type=zipfile.ZIP_DEFLATED)
    assert u.unpack(archive.read_bytes(),version)==files
    bat=out/"Update_Companion.bat"
    bat.write_bytes((BAT+files["updater.py"].decode()).replace("\r\n","\n").replace("\n","\r\n").encode("ascii"))
    for f in (archive,bat):
        print(f.name,u.digest(f.read_bytes()))

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("destination",type=Path)
    build(parser.parse_args().destination)

