"""Opt-in patched Windows engines. Never replace an existing runtime binary."""
import hashlib
import json
import re
import tempfile
import zipfile
from pathlib import Path

import runtime
import weights

SOURCE = "https://github.com/Erkliks/PolyStrata/releases/download/v0.2.20-poly.18-kit.1/"
STOCK = {
    "cuda": "6595dc89db59d0daa4c6f1111c08a696052603e447f96d9b4de20a4016d453d7",
    "hip": "97b394b7376f435b545aed17de9e9729c735ef65d9ca359946b8d8eae297c983",
}
BUILDS = (
    (75, r"GTX\s*1650\b", "dp4a"),
    (75, r"RTX\s*20\d\d\b", "rtx20-sm75"),
    (86, r"RTX\s*30\d\d\b", "sm86"),
    (89, r"RTX\s*40\d\d\b", "rtx40-sm89"),
    (120, r"RTX\s*5060\s*Ti\b", "rtx50-sm120"),
    ("gfx1102", r"RX\s*7600\s*$", "gfx1102"),
)
HELPER = "Enable_Custom_Engine.bat"
BAT = b'@echo off\r\nsetlocal DisableDelayedExpansion\r\n"%~dp0Start_PolyStrata.bat" --choose-engine\r\n'

def variant(card):
    for sm, pattern, build in BUILDS:
        if card[3] == sm and re.search(pattern, card[1], re.I):
            return "strata-poly-" + build + ".exe"

def digest(path):
    if not path.is_file() or path.is_symlink():
        return None
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024**2), b""):
            h.update(chunk)
    return h.hexdigest()

def remember(root, folder, name, enabled):
    state = folder / (name + ".choice")
    with tempfile.NamedTemporaryFile(dir=folder, delete=False) as tmp:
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
            url = "https://api.github.com/repos/Erkliks/PolyStrata/releases/tags/v0.2.20-poly.18-kit.1"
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
        return official(folder, kind), False
    meta = json.loads((root/"profiles/hardware-assets.json").read_bytes())[name]
    state = folder / (name + ".choice")
    choice = state.read_text("utf8").strip() if state.is_file() else ""
    if not state.exists() and folder == runtime.directory(root, kind):
        prior = root / "runtime" / (kind + "-poly16") / state.name
        if prior.is_file() and not prior.is_symlink():
            choice = prior.read_text("utf8").strip()
    if stock:
        choice = "stock"
    elif ask or choice not in ("custom", "stock"):
        print(f"Optional community engine for {card[1]}: {name} ({meta['bytes']/2**20:.1f} MiB).")
        print("Includes KV fixes" + (" and GTX DP4A prefill" if "dp4a" in name else "") + ".")
        print("Experimental. Opting in includes future verified engine updates with kit releases.")
        choice = "custom" if input("Use this build? [y/N] ").strip().lower() in ("y","yes") else "stock"
    if choice == "custom":
        try:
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
            print(f"Custom engine unavailable ({exc}). Switching to stock.")
    remember(root, folder, name, False)
    return official(folder, kind), False
