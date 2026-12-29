"""Start only Local Agent or manage a local CPU llama-server alongside it."""
import argparse, os, shutil, socket, subprocess, sys, time, webbrowser
from pathlib import Path
from urllib.request import urlopen
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent
def ready(url):
    try:
        with urlopen(url, timeout=1) as r:
            return r.status == 200
    except OSError:
        return False

def free(port):
    with socket.socket() as sock:
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            raise SystemExit(f"Port {port} is already in use. Close the other launcher or connect to its server instead.")

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend", choices=["llama.cpp","polystrata"], default="llama.cpp")
    parser.add_argument("--api", help="Existing local API URL with /v1")
    parser.add_argument("--model", type=Path, help="Start a CPU llama-server using this local GGUF")
    parser.add_argument("--server", default="llama-server", help="Path to llama-server executable")
    parser.add_argument("--ctx", type=int, default=8192, help="Context for managed CPU server")
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    if sys.version_info < (3,10):
        parser.error("Use Python 3.10 or later.")
    if args.model and (args.backend != "llama.cpp" or args.api):
        parser.error("--model starts its own llama-server. Omit --api and use llama.cpp.")
    if args.api:
        u=urlparse(args.api)
        if u.scheme != "http" or u.hostname not in ("localhost","127.0.0.1") or u.path.rstrip("/") != "/v1" or u.username or u.query or u.fragment:
            parser.error("--api should look like http://127.0.0.1:8080/v1")
    env=dict(os.environ,LOCAL_AGENT_PORTABLE="1",LOCAL_AGENT_BACKEND=args.backend)
    port=int(env.get("LOCAL_AGENT_PORT","8780"))
    free(port)
    if args.api or args.model:
        env["LOCAL_AGENT_API"]=args.api or "http://127.0.0.1:8080/v1"
    ui=f"http://127.0.0.1:{port}/"
    children=[]
    try:
        if args.model:
            exe=shutil.which(args.server)
            if not exe:
                parser.error("Cannot find llama-server. Install llama.cpp or supply --server with the executable path.")
            model=args.model.expanduser().resolve()
            if not model.is_file() or args.ctx < 512:
                parser.error("Check the GGUF path and use --ctx of at least 512.")
            free(8080)
            env["COMPANION_CONTEXT"]=str(args.ctx)
            children.append(subprocess.Popen([exe,"-m",str(model),"--device","none","-ngl","0",
                "-c",str(args.ctx),"-np","1","--jinja","--host","127.0.0.1","--port","8080"]))
            while not ready("http://127.0.0.1:8080/health"):
                if children[0].poll() is not None:
                    raise SystemExit("llama-server exited. Check its output above.")
                time.sleep(0.5)
        children.append(subprocess.Popen([sys.executable,"-u",str(ROOT/"local_agent.py")],env=env))
        opened=False
        while all(child.poll() is None for child in children):
            if not opened and ready(ui+"health"):
                print("Local Agent",ui,flush=True)
                if not args.no_browser:
                    webbrowser.open(ui)
                opened=True
            time.sleep(0.5)
        for child in children:
            if child.returncode:
                raise SystemExit(child.returncode)
    except KeyboardInterrupt:
        pass
    finally:
        for child in reversed(children):
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()
if __name__=="__main__":
    main()

