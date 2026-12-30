"""Opt-in patched Windows engines. Never replace an existing runtime binary."""
import hashlib
import json
import re
import tempfile
import zipfile
from pathlib import Path

import runtime
import weights

SOURCE = "https://github.com/Erkliks/PolyStrata/releases/download/v0.2.20-poly.18-gtx.1/"
STOCK = {
    "cuda": "3061a1d55b59005f528ada852ad8261d07b084194230967b5f6b733d0c94ad83",
    "hip2": "ded7e35dfe3ec7925d0531a095ea2f3f7f02d9b72638e0f0482e26b6f609fee8",
    "hip": "2c57e58f997c950ff2251ad6513b31528da18a78a437574a9288baf7de23c392",
    "hip4": "6d00020a76d3721acf5f9443ef3f15a6693637e2eb1ced5f71849f58d703b80d"
}
HELPER = "Enable_Custom_Engine.bat"
BAT = b'@echo off\r\nsetlocal DisableDelayedExpansion\r\n"%~dp0Start_PolyStrata.bat" --choose-engine\r\n'

def variant(card):
    from app.device_profiles import device
    try:
        target = device(card)[2]
        if target in ("dp4a", "experimental-sm61"):
            return "strata-poly-" + target + ".exe"
        return None
    except ValueError:
        return None

def digest(path):
    if not path.is_file() or path.is_symlink():
        return None
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024**2), b""):
            h.update(chunk)
    return h.hexdigest()

def remember(root, folder, name, enabled):
    state = (root if folder.name=="cuda12-poly18" else folder) / (name + ".choice")
    with tempfile.NamedTemporaryFile(dir=state.parent, delete=False) as tmp:
        tmp.write(b"custom" if enabled else b"stock")
    Path(tmp.name).replace(state)
    helper = root / HELPER
    if enabled:
        if helper.is_file() and not helper.is_symlink() and helper.read_bytes() == BAT:
            helper.unlink()
    elif not helper.exists():
        with helper.open("xb") as out:
            out.write(BAT)

def official(folder, kind):
    if kind=="cuda12":
        raise ValueError("There is no official Pascal engine. Run Enable_Custom_Engine.bat to opt in.")
    if folder in runtime.ACTIVE.values():
        return folder/"strata-poly.exe"
    for filename in ("strata-poly.exe", "kit-stock/strata-poly.exe"):
        candidate = folder / filename
        if digest(candidate) == STOCK[kind]:
            return candidate
    print("Existing executable differs from stock. Keeping it and retrieving verified stock separately.")
    _, url, size, sha = runtime.PACKAGES[kind][0]
    with tempfile.TemporaryDirectory(dir=folder) as temp:
        archive = Path(temp) / "stock.zip"
        weights.fetch(archive, url, size, sha)
        with zipfile.ZipFile(archive) as z:
            p = Path(z.extract("strata-poly.exe", temp))
        if digest(p) != STOCK[kind]:
            raise ValueError("Unexpected official engine hash.")
        if candidate.exists() or candidate.is_symlink():
            raise ValueError("Unexpected kit-stock/strata-poly.exe. Move it aside and retry.")
        candidate.parent.mkdir(exist_ok=True)
        p.rename(candidate)
    return candidate

def engine_update(root, folder, name, pinned):
    """Offer optional -r2, -r3, ... assets on this exact release, including between kit releases."""
    import updater
    current = dict(pinned, revision=1, asset=name)
    receipt = folder / (name + ".v1.2.1.json")
    if receipt.is_file():
        saved = json.loads(receipt.read_bytes())
        if saved["asset"] == f"{name[:-4]}-r{int(saved['revision'])}.exe" and saved["revision"] > 1:
            current = saved
    if not (root/updater.STATE/"skip-checks").exists():
        try:
            url = "https://api.github.com/repos/Erkliks/PolyStrata/releases/tags/v0.2.20-poly.18-gtx.1"
            release = json.loads(updater.fetch(url, 1<<20, 4))
            newer = current
            for item in release["assets"]:
                asset = item["name"]
                m = re.fullmatch(re.escape(name[:-4])+r"-r([1-9][0-9]{0,5})\.exe", asset)
                if (m and int(m[1]) > newer["revision"] and 0 < item["size"] < 512<<20
                        and item["browser_download_url"] == SOURCE+asset
                        and re.fullmatch(r"sha256:[a-f0-9]{64}", item.get("digest") or "")):
                    newer = dict(revision=int(m[1]), asset=asset, bytes=item["size"], sha256=item["digest"][7:])
            if newer != current and input(f"GitHub engine update available: {newer['asset']}. Install? [y/N] ").strip().lower() in ("y","yes"):
                current = newer
        except (OSError, KeyError, TypeError, ValueError) as e:
            print("Engine update check unavailable:", e)
    return current, receipt

def select(root, folder, kind, card, ask=False, stock=False):
    name = variant(card)
    if not name:
        helper = root / HELPER
        if helper.is_file() and not helper.is_symlink() and helper.read_bytes() == BAT:
            helper.unlink()
        return official(folder, kind), False
    meta = json.loads((root/"profiles/hardware-assets.json").read_bytes())[name]
    state = (root if folder.name=="cuda12-poly18" else folder) / (name + ".choice")
    choice = state.read_text("utf8").strip() if state.is_file() else ""
    if not state.exists() and folder == runtime.directory(root, kind):
        for version in ("poly19", "poly18", "poly16"):
            prior = root / "runtime" / (kind + "-" + version) / state.name
            if prior.is_file() and not prior.is_symlink():
                choice = prior.read_text("utf8").strip()
                break
    if kind=="cuda12" and (ask or choice!="custom") and not stock:
        print("Pascal requires the experimental SM61 engine and CUDA 12.9 libraries. No stock engine is available.")
    if stock:
        choice = "stock"
    elif ask or choice not in ("custom", "stock"):
        print(f"Community engine for {card[1]}: {name} ({meta['bytes']/2**20:.1f} MiB).")
        if "dp4a" in name:
            print("GTX 16 DP4A speeds up reading prompts. Potential gain: 1.5-4x pp/s (estimate).")
            print("GTX 1650: about 2x on a 2K test. Long text reported at 100-130 pp/s.")
            print("Images, file reads and writing can be slower. 4x is not a controlled result.")
            print("This older poly.18 build can use more VRAM. Enter or N keeps official PolyStrata.")
        else:
            print("Pascal compatibility build only. No verified DP4A speedup. N stops setup.")
        print("Experimental. Opting in includes future verified engine updates with kit releases.")
        choice = "custom" if input("Use this build? [y/N] ").strip().lower() in ("y","yes") else "stock"
    if choice == "custom":
        try:
            if kind=="cuda12":
                runtime.install(root,kind)
            meta, receipt = engine_update(root, folder, name, meta)
            # Reuse an existing manual drop-in if the exact bytes match.
            for path in (folder/"strata-poly.exe", folder/("kit-"+Path(name).stem)/"strata-poly.exe"):
                if digest(path) == meta["sha256"]:
                    runtime.probe(folder, kind, path)
                    break
            else:
                with tempfile.TemporaryDirectory(dir=folder) as temp:
                    staged = Path(temp) / name
                    weights.fetch(staged, SOURCE+meta["asset"], meta["bytes"], meta["sha256"])
                    if staged.stat().st_size != meta["bytes"] or digest(staged) != meta["sha256"]:
                        raise ValueError("Invalid engine download")
                    runtime.probe(folder, kind, staged)
                    path.parent.mkdir(exist_ok=True)
                    staged.replace(path)
            if meta["revision"] > 1:
                import updater
                updater.write_file(receipt, json.dumps(meta).encode())
            remember(root, folder, name, True)
            return path, True
        except Exception as exc:
            if kind=="cuda12":
                raise RuntimeError(f"Pascal engine setup failed. Retry setup. {exc}") from exc
            print(f"Custom engine unavailable ({exc}). Switching to stock.")
    remember(root, folder, name, False)
    return official(folder, kind), False
