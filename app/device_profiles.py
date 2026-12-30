"""Select the quant, context menu and runtime for a single physical GPU."""
from dataclasses import dataclass
import re

CONTEXT={f"{k}k":k*1024 for k in (32,64,96,128,256,512,768)}
CONTEXT["1m"]=1048576

# VRAM tier -> minimum installed RAM, default and available presets in Ki tokens.
TIERS={
 1:[(12,32,(32,64)),(16,64,(64,96,128))],
 2:[(12,64,(64,)),(16,128,(64,96,128,256)),(20,256,(128,256,512))],
 3:[(8,32,(32,64)),(12,64,(64,96,128)),(16,256,(128,256)),(20,256,(128,256,512)),
    (24,256,(256,512,768)),(32,256,(256,512,768,1024))],
 4:[(8,32,(32,64,96)),(12,128,(96,128,256)),(16,256,(128,256,512)),(24,256,(256,512,768,1024))],
 5:[(8,64,(64,96,128)),(12,256,(128,256)),(16,256,(128,256,512,768)),(24,256,(256,512,768,1024))],
 8:[(8,256,(128,256,512)),(12,256,(256,512)),(16,256,(256,512,768,1024)),(24,512,(256,512,768,1024))],
 12:[(8,256,(256,512)),(12,256,(256,512,768)),(16,512,(256,512,768,1024))],
 16:[(8,256,(256,512)),(12,512,(256,512,768)),(16,512,(256,512,768,1024))],
 20:[(8,256,(256,512)),(12,512,(256,512,768,1024))]
}
# Only the custom CUDA targets that actually have binaries are routed here.
NVIDIA=[
    (61,r"(?:GTX|GT)\s*10\d\d|MX(?:150|250|330|350)|Quadro\s*P\d+", "Pascal","experimental-sm61"),
    (75,r"GTX\s*16\d\d", "GTX 16","dp4a"),
    (75,r"RTX\s*20\d\d", "RTX 20","rtx20-sm75"),
    (86,r"RTX\s*30\d\d", "RTX 30","sm86"),
    (89,r"RTX\s*40\d\d", "RTX 40","rtx40-sm89"),
    (120,r"RTX\s*50\d\d", "RTX 50","rtx50-sm120"),
]
AMD={
 "hip2":(("gfx1030","gfx1031","gfx1032"),"RDNA 2","experimental-rdna2"),
 "hip":(("gfx1100","gfx1101","gfx1102"),"RDNA 3","gfx1102"),
 "hip4":(("gfx1200","gfx1201"),"RDNA 4","experimental-rdna4"),
}

def device(card):
    _,name,_,arch=card
    for sm,pattern,series,asset in NVIDIA:
        if arch==sm and re.search(r"\b(?:"+pattern+r")(?=\b|ti|super|m\b)",name,re.I):
            return ("cuda12" if sm==61 else "cuda",series,asset)
    for kind,(archs,series,asset) in AMD.items():
        if arch in archs and re.search(r"\bRX\s*"+{"hip2":"6","hip":"7","hip4":"9"}[kind]+r"\d{3}",name,re.I):
            return kind,series,asset
    raise ValueError(f"No supported engine for {name} ({arch}).")

@dataclass(frozen=True)
class Profile:
    key:str
    kind:str
    series:str
    gb:int
    ram:int
    threads:int
    kv:str
    quant:str
    menu:dict
    default:str

def plan(card,ram):
    _,name,mib,sm=card
    kind,series,_=device(card)
    # Allow for driver reservation. Never add shared memory to the GPU budget.
    gb=(mib+min(256,mib//8))//1024
    if gb<1:
        raise ValueError("At least 1 GiB dedicated VRAM required.")
    tier=max(x for x in TIERS if x<=gb)
    rows=TIERS[tier]
    if ram<rows[0][0]:
        raise ValueError(f"This GPU needs at least {rows[0][0]} GiB installed RAM.")
    _,default,choices=max(row for row in rows if row[0]<=ram)
    kv="nvfp4" if sm in (86,89) else "q8_0"
    if kv=="nvfp4":
        if gb==4 and 12<=ram<16:
            choices=(128,256,512)
        elif gb==4 and 16<=ram<24:
            choices=(128,256,512,768)
        elif 6<=gb<8 and 16<=ram<24:
            choices=(256,512,768,1024)
        elif 8<=gb<12 and 12<=ram<16:
            choices=(256,512,768)
    quant="IQ3_XXS" if gb>=12 or (gb>=8 and ram>=12) else "IQ2_S"
    key=f"{kind}-{sm}-{gb}gb"
    if re.search(r"GTX\s*1650\b",name,re.I):key="gtx1650"
    elif re.search(r"RTX\s*3050\b",name,re.I) and gb<8:key="rtx3050"
    elif sm in (75,86,89) and series.startswith("RTX") and gb in (8,16):key=f"rtx{gb}"
    elif sm==120 and gb==16 and re.search(r"5060\s*Ti",name,re.I):key="rtx5060ti"
    elif kind=="hip" and re.search(r"RX\s*7600\s*$",name,re.I):key="rx7600"
    threads=4 if gb<=3 or key=="gtx1650" else 8 if gb>=16 or (kind.startswith("hip") and gb>=8) else 6
    def label(n):return "1m" if n==1024 else f"{n}k"
    def reserve(n):
        if gb<=2:return 256 if gb==1 else 384
        if gb>=16:return {512:1280,768:1408,1024:1536}.get(n,1024)
        return {512:640,768:768,1024:896}.get(n,512)
    return Profile(key,kind,series,gb,int(ram),threads,kv,quant,
                   {label(n):reserve(n) for n in choices},label(default))
