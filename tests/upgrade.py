"""Windows integration test. Pass the folder holding v1.2.5 and v1.2.6 release ZIPs."""
from pathlib import Path
import tempfile,sys,zipfile,subprocess,os
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import updater as u
out=Path(sys.argv[1]).resolve()
v="1.2.6"
def release(n):
    return out/(u.NAME+"-v"+n+".zip")
data=release(v).read_bytes()
files=u.unpack(data,v)
assets=[dict(name=release(v).name,size=len(data),digest="sha256:"+u.digest(data),
             browser_download_url="https://github.com/"+u.REPO+"/releases/download/v"+v+"/"+release(v).name)]
def denied(fn,*args):
    try:fn(*args)
    except ValueError:return
    raise AssertionError(args[:1])
for n in ["../file","app/../../file","local-agent/custom/theme.css","models/x","slot_cache/a",
          "app/test:foo","local-agent/agent_config.json","app/CON","app/temp. ","local-agent/chats/a.json"]:
    denied(u.managed,n)
with patch.object(u,"fetch",return_value=b"X"*len(data)):
    denied(u.download,v,assets)
with tempfile.TemporaryDirectory() as td:
    path=Path(td).resolve()
    root=path/"Downloads"/"Kit with spaces"
    root.parent.mkdir()
    with zipfile.ZipFile(release("1.2.5")) as z:
        z.extractall(root.parent)
    (root.parent/u.NAME).rename(root)
    with patch.object(Path,"home",return_value=path):
        denied(u.check_root,root.parent)
    denied(u.check_root,path)
    assert u.check_root(root)=="1.2.5"
    keep=["runtime/cuda-poly18/strata-poly-dp4a.exe.choice","local-agent/agent_config.json","local-agent/chats/test.json","local-agent/custom/theme.css",
          "local-agent/custom/extensions.js","models/weights.gguf","model_path.txt","runtime/cuda-poly16/BUILD.json",
          "slot_cache/sample.bin","pin_cache/x","companion-configs/extra.json","other.txt"]
    for n in keep:
        f=root/n
        f.parent.mkdir(parents=True,exist_ok=True)
        f.write_text("unchanged")
    with patch.object(u,"latest",side_effect=TimeoutError("offline")):
        assert u.main(root,True)==0
    with patch.object(u,"latest",return_value=(v,assets)),patch("builtins.input",return_value="d"):
        assert u.main(root,True)==0
        with patch.object(u,"latest",side_effect=AssertionError):
            assert u.main(root,True)==0
    with patch.object(u,"latest",return_value=(v,assets)),patch("builtins.input",return_value="n"):
        assert u.main(root,False)==0 and u.check_root(root)=="1.2.5"
    original=u.write_file
    before={n:(root/n).read_bytes() for n in files if (root/n).exists()}
    count=0
    def fail(p,b):
        global count
        count+=1
        if count==5: raise OSError("test interrupted replacement")
        original(p,b)
    try:
        with patch.object(u,"write_file",fail):
            u.install(root,files)
    except OSError as e:assert str(e)=="test interrupted replacement"
    else:raise AssertionError
    assert {n:(root/n).read_bytes() for n in files if (root/n).exists()}==before
    assert not (root/u.STATE/"pending.json").exists()
    print("PASS offline, disable, decline, invalid paths, wrong digest and rollback")
    for mode in ("versioned","legacy"):
        if mode=="legacy":
            (root/u.VERSION).unlink()
            (root/"local-agent/core.js").write_text("old code")
            assert u.check_root(root)=="0.0.0"
        with patch.object(u,"latest",return_value=(v,assets)),patch.object(u,"fetch",return_value=data),patch.object(u,"idle"),patch("builtins.input",return_value="y"):
            assert u.main(root,False)==10
        assert all((root/n).read_bytes()==b for n,b in files.items())
        assert all((root/n).read_text()=="unchanged" for n in keep)
        assert u.check_root(root)==v
        print("PASS",mode,"upgrade, all package and user files verified")
    (root/u.STATE/"skip-checks").unlink()
    bat=(out/"Update_Companion.bat").read_text()
    assert bat.split("# PYTHON CODE\n")[1]==Path(u.__file__).read_text()
    # Inject a local fixture for the HTTP responses, retaining the actual CMD bootstrap.
    bat=bat.replace('if __name__=="__main__":','latest=lambda:("1.2.6",[])\nif __name__=="__main__":')
    (root/"Update_Companion.bat").write_text(bat)
    run=subprocess.run(["cmd","/d","/c","Update_Companion.bat"],cwd=root,input="\n",capture_output=True,text=True,timeout=30)
    assert run.returncode==0 and "Already current" in run.stdout,(run.stdout,run.stderr)
    print("PASS standalone BAT")
