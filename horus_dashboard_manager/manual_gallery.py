"""Owner-uploaded private Gallery: bounded content-addressed WebP, no generic extraction."""
import io
import fcntl
import os
import stat
import json
import re
import struct
import zipfile
from pathlib import Path
import asset_manager as assets

ROOT=Path("/homeassistant/www/living-gallery/manual")
MAX_BYTES=12_000_000
MAX_IMAGE=2_000_000
MAX_BATCH=20
MAX_WORKS=500
FIELDS={"sha256","title","artist","year","life","medium","source","description"}
HEX=re.compile(r"[a-f0-9]{64}")

def safe(name):
    if name!="catalog.json" and not re.fullmatch(r"[a-f0-9]{64}\.webp",name):
        raise assets.AssetError("Invalid private artwork name")
    p=ROOT/name
    if not ROOT.parent.is_dir() or any(x.is_symlink() for x in (p,*p.parents)):
        raise assets.AssetError("Private artwork directory unavailable")
    return p

def row(obj):
    if not isinstance(obj,dict) or set(obj)-FIELDS or not isinstance(obj.get("sha256"),str) or not HEX.fullmatch(obj["sha256"]):
        raise assets.AssetError("Invalid artwork metadata")
    out={}
    for k in FIELDS:
        v=obj.get(k,"")
        if not isinstance(v,str) or len(v)>400 or any(ord(ch)<32 for ch in v):
            raise assets.AssetError("Invalid artwork metadata text")
        out[k]=v.strip()
    if not out["title"] or not out["artist"]:
        raise assets.AssetError("Artwork title and artist are required; use Unknown if unverified")
    if out["description"]:
        # Short museum-style labels; editorial sentence counts reviewed before packaging.
        sentences = [s for s in re.split(r"(?<=[.!?])\s+", out["description"]) if s.strip()]
        if not 3 <= len(sentences) <= 5 or out["description"][-1] not in ".!?":
            raise assets.AssetError("Artwork description must contain three to five sentences")
    return out

def read_catalog():
    # An empty/uninitialized collection is not an error. Reject symlinked paths first.
    p=ROOT/"catalog.json"
    if any(x.is_symlink() for x in (p,*p.parents)):
        raise assets.AssetError("Private artwork directory unavailable")
    if not p.exists(): return []
    p=safe("catalog.json")
    if not p.is_file() or p.stat().st_size>2_000_000:
        raise assets.AssetError("Invalid private catalog")
    try:
        d=json.loads(p.read_bytes())
        if d.get("schema")!=1 or not isinstance(d.get("works"),list) or len(d["works"])>MAX_WORKS:
            raise ValueError()
        rows=[]
        for r in d["works"]:
            x=row({k:v for k,v in r.items() if k!="image"})
            if r.get("image")!="/local/living-gallery/manual/"+x["sha256"]+".webp":
                raise ValueError()
            rows.append(x)
        if len({x["sha256"] for x in rows})!=len(rows): raise ValueError()
        return rows
    except (ValueError,TypeError,AttributeError):
        raise assets.AssetError("Private catalog unreadable; existing collection preserved") from None

def webp(data):
    # Restrict to a RIFF WEBP container with at least one actual image bitstream.
    if not 20<=len(data)<=MAX_IMAGE or data[:4]!=b"RIFF" or data[8:12]!=b"WEBP" or struct.unpack("<I",data[4:8])[0]!=len(data)-8:
        return False
    pos=12; frame=False
    while pos+8<=len(data):
        kind=data[pos:pos+4]; n=struct.unpack("<I",data[pos+4:pos+8])[0]
        end=pos+8+n
        if end>len(data): return False
        if kind in (b"VP8 ",b"VP8L") and n>=5: frame=True
        if kind in (b"ANIM",b"ANMF"): return False
        pos=end+(n%2)
    return frame and pos==len(data)

def validate(raw):
    if not raw or len(raw)>MAX_BYTES: raise assets.AssetError("Invalid private artwork upload size")
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            infos=z.infolist()
            names=[x.filename for x in infos]
            if not 2<=len(names)<=MAX_BATCH+1 or len(set(names))!=len(names) or "manifest.json" not in names:
                raise assets.AssetError("Expected manifest.json and 1–20 WebP images")
            if any(x.flag_bits&1 or x.is_dir() or x.file_size>(30000 if x.filename=="manifest.json" else MAX_IMAGE) or (x.filename!="manifest.json" and not re.fullmatch(r"[a-f0-9]{64}\.webp",x.filename)) for x in infos):
                raise assets.AssetError("Invalid private archive entry")
            d=json.loads(z.read("manifest.json"))
            if not isinstance(d,dict) or d.get("schema")!=1 or not isinstance(d.get("works"),list): raise ValueError()
            rows=[row(x) for x in d["works"]]
            if not 1<=len(rows)<=MAX_BATCH or len({x["sha256"] for x in rows})!=len(rows) or set(names)!={"manifest.json",*(x["sha256"]+".webp" for x in rows)}:
                raise ValueError()
            result={}
            for x in rows:
                name=x["sha256"]+".webp"; data=z.read(name)
                if assets.digest(data)!=x["sha256"] or not webp(data): raise assets.AssetError("Artwork checksum or WebP format invalid")
                result[name]=data
            return rows,result
    except (zipfile.BadZipFile,ValueError,TypeError,RuntimeError,NotImplementedError):
        raise assets.AssetError("Invalid private artwork archive") from None

def install(raw):
    path=ROOT.parent/".gallery-import.lock"
    if not ROOT.parent.is_dir() or any(x.is_symlink() for x in (path,*path.parents)):
        raise assets.AssetError("Unsafe collection lock path")
    fd=os.open(path,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW|os.O_NONBLOCK,0o600)
    try:
        st=os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink!=1:
            raise assets.AssetError("Unsafe collection lock")
        fcntl.flock(fd,fcntl.LOCK_EX)
        return _install(raw)
    finally:
        os.close(fd)

def _install(raw):
    rows,images=validate(raw)
    existing=read_catalog()
    known={x["sha256"]:x for x in existing}
    for x in rows:
        if x["sha256"] in known and known[x["sha256"]]!=x:
            raise assets.AssetError("Existing artwork metadata differs; no changes made")
        known[x["sha256"]]=x
    if len(known)>MAX_WORKS: raise assets.AssetError("Private catalog capacity reached")
    for name,data in images.items():
        p=safe(name)
        if p.exists() and (not p.is_file() or p.stat().st_nlink!=1 or p.stat().st_size!=len(data) or assets.digest(p.read_bytes())!=name[:-5]):
            raise assets.AssetError("Existing artwork bytes differ; no changes made")
    # Write immutable images first; catalog is the sole publication boundary.
    for name,data in images.items():
        p=safe(name)
        if not p.exists(): assets.atomic(p,data)
        if assets.digest(p.read_bytes())!=name[:-5]: raise assets.AssetError("Artwork verification failed")
    catalog={"schema":1,"works":[{**x,"image":"/local/living-gallery/manual/"+x["sha256"]+".webp"} for x in known.values()]}
    assets.atomic(safe("catalog.json"),json.dumps(catalog,ensure_ascii=False,separators=(",",":")).encode())
    return len(read_catalog())
