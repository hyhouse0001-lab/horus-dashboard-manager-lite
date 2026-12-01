"""Stage a separate Gallery import without editing HACS Nanit or touching video. Explicit Core restart required."""
from pathlib import Path
import json
import base64
import re
import asset_manager as assets

DOMAIN="horus_gallery_ingest"
PAYLOAD=Path(__file__).with_name("gallery_ingest_payload")
BACKUP=Path("/data/horus-gallery-ingest-before.json")
FILES=("__init__.py","manifest.json","transport.py","gallery_assets.py","manual_gallery.py","services.yaml")
FRAGMENT=b"\nhorus_gallery_ingest:\n"

def read(path):
    if any(p.is_symlink() for p in (path,*path.parents)) or not path.is_file():
        raise ValueError("Unexpected Gallery import service path")
    return path.read_bytes()

def stage(root=Path("/homeassistant"),backup=BACKUP):
    root,backup=Path(root),Path(backup)
    cfg=root/"configuration.yaml"
    target=root/"custom_components"/DOMAIN
    before=read(cfg)
    if backup.exists() or backup.is_symlink() or re.search(rb"(?m)^horus_gallery_ingest\s*:",before):
        raise ValueError("Gallery import already staged or requires rollback review")
    if not target.parent.is_dir() or any(p.is_symlink() for p in (target,*target.parents)):
        raise ValueError("Unsafe Gallery import directory")
    payload={name:read(PAYLOAD/name) for name in FILES if name!="manual_gallery.py"}
    raw=read(Path(__file__).with_name("manual_gallery.py"))
    old=b"import asset_manager as assets"
    if raw.count(old)!=1: raise ValueError("Unexpected importer source")
    payload["manual_gallery.py"]=raw.replace(old,b"from . import gallery_assets as assets").replace(b'/homeassistant/www/living-gallery/manual',b'/config/www/living-gallery/manual')
    for name,raw in payload.items():
        if name.endswith(".py"): compile(raw,name,"exec")
    if json.loads(payload["manifest.json"]).get("domain")!=DOMAIN:
        raise ValueError("Unexpected Gallery import manifest")
    if target.exists() and (not target.is_dir() or any(read(target/name)!=raw for name,raw in payload.items())):
        raise ValueError("Existing Gallery import files differ; preserved")
    if read(cfg)!=before: raise ValueError("Configuration changed")
    after=before+FRAGMENT
    # Preserve original configuration and refuse a second stage. New files are
    # inert until the single config write and approved Core restart.
    assets.atomic(backup,json.dumps({"before":base64.b64encode(before).decode(),"after":assets.digest(after)}).encode(),0o600)
    try:
        for name,raw in payload.items():
            assets.atomic(target/name,raw)
        if read(cfg)!=before: raise ValueError("Configuration changed during staging")
        assets.atomic(cfg,after)
        if read(cfg)!=after: raise ValueError("Gallery import configuration verification failed")
    except Exception:
        if read(cfg)==after: assets.atomic(cfg,before)
        if read(cfg)==before: backup.unlink(missing_ok=True)
        raise
    return "Gallery import service staged. Validate configuration and restart Home Assistant Core to activate."

def rollback(root=Path("/homeassistant"),backup=BACKUP):
    cfg=Path(root)/"configuration.yaml"
    backup=Path(backup)
    saved=json.loads(read(backup))
    before=base64.b64decode(saved["before"])
    if assets.digest(read(cfg))!=saved["after"] or assets.digest(before+FRAGMENT)!=saved["after"]:
        raise ValueError("Configuration changed; remove only horus_gallery_ingest key after review")
    assets.atomic(cfg,before)
    backup.unlink()
    return "Gallery import configuration restored. Core restart required; inert Gallery import files retained."
