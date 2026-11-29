"""Approval-gated, immutable ILLUMINATED overlay-only staging.
Never restarts Core, changes dashboards, shadows HA static routes or changes Fully.
"""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile

REF = "c70b325efcd099d85e5d24296740045856e6392c"
SOURCE = "branding_engine/custom_components/horus_branding/"
DOMAIN = "horus_branding"
BACKUP = Path("/data/illuminated.before")
FRAGMENT = b"horus_branding:\n  shadow_static_icons: false\n  manifest: false\n"
FILES = {
    "__init__.py": ("c1976c3b00cac3e93b727f5602bd39da392fb39f", 7755),
    "brand/dark_icon.png": ("0c240a14988f6cc0a454e3827aae3096096112f7", 16205),
    "brand/dark_icon@2x.png": ("2e1c7719a56353c9e8dc955a0de4a56632635078", 37783),
    "brand/dark_logo.png": ("347e201865bf9addc3279551bab57cc4db072641", 13424),
    "brand/dark_logo@2x.png": ("a14aadc0726622d85b8b52e5a5857a96e8aeed9f", 31287),
    "brand/icon.png": ("0c240a14988f6cc0a454e3827aae3096096112f7", 16205),
    "brand/icon@2x.png": ("2e1c7719a56353c9e8dc955a0de4a56632635078", 37783),
    "brand/logo.png": ("347e201865bf9addc3279551bab57cc4db072641", 13424),
    "brand/logo@2x.png": ("a14aadc0726622d85b8b52e5a5857a96e8aeed9f", 31287),
    "compat.py": ("13ed17271534f79d6d6ad2bd8115430210206de4", 3456),
    "const.py": ("02a3725ceec2fafb226d2d73aa3b9a3473ccdcfd", 1810),
    "frontend/assets/hall-1920x1080.webp": ("62d56e8df76e62767517030ff349c81e0a8182d8", 63628),
    "frontend/assets/obsidian-1280x800.webp": ("85a426918d6faf0474fe1e812f7760e0ff27b648", 9210),
    "frontend/fonts/inter-light-latin.woff": ("72e32994437e07503608f7fd02535454c3e3df86", 10420),
    "frontend/fonts/inter-medium-latin.woff": ("acd33621a8ded53ce816bc8216a9bc1db2ef96d5", 10656),
    "frontend/horus-art.js": ("8c9a3a016e1fce5d357968565532254169412ae4", 64959),
    "frontend/horus-awaken.js": ("679da59ec7ee8a012081bffb8c5bd4a2b8701500", 5380),
    "frontend/horus-engine.js": ("a5e7e7caf69e2e8f658330d6c0d092bbcf4b66ba", 46466),
    "frontend/icons/apple-touch-icon-180-opaque.png": ("c1c382ab67dc43cbd3f3c0a2a96192e391792081", 12271),
    "frontend/icons/favicon-16.png": ("22438ec6339ede9502ff6e2f2ec87bcfdd6336a5", 728),
    "frontend/icons/favicon-32.png": ("06ca8177381199af638b242c76b639f69b83edd8", 1853),
    "frontend/icons/favicon.ico": ("7435f271cf619a2d1bbe83e47f8a675152522faa", 12933),
    "frontend/icons/icon-192.png": ("557f075b2ccc1c8f53b733a315e3284e512ce80e", 22376),
    "frontend/icons/icon-512.png": ("15eb0e3812fe2aa1342edb9b2927f25fbc4895f4", 72066),
    "frontend/icons/icon-maskable-192.png": ("b250a0e1bc628a676891fd154c202ab4f349f5dd", 13270),
    "frontend/icons/icon-maskable-512.png": ("17b8caab300b2c775b9c6f9c58e2e792755e8f86", 44164),
    "frontend/icons/icon.svg": ("e51c5c266c535bc6bb07bc0e7fde47dc0718d130", 3452),
    "frontend/icons/loading-logo.svg": ("c158c24762fd53cab6c2c1004ecd7fecf305b9e0", 3079),
    "manifest.json": ("ccef972cd4ca34658eb3bafc314d1fedcc5fc7c8", 415),
}

def blob(raw):
    return hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()

def download(fetch):
    out = {}
    for name, (sha, size) in FILES.items():
        item = fetch(SOURCE + name, ref=REF)
        if not isinstance(item, dict) or item.get("encoding") != "base64" or item.get("sha") != sha:
            raise ValueError("Pinned branding file unavailable: " + name)
        raw = base64.b64decode(item["content"])
        if len(raw) != size or blob(raw) != sha:
            raise ValueError("Branding integrity mismatch: " + name)
        if name.endswith(".py"):
            compile(raw, name, "exec")
        out[name] = raw
    manifest = json.loads(out["manifest.json"])
    if manifest.get("domain") != DOMAIN or manifest.get("version") != "1.0.0":
        raise ValueError("Unexpected branding manifest")
    return out

def layout(root):
    root = Path(root)
    cfg, parent = root / "configuration.yaml", root / "custom_components"
    if root.is_symlink() or cfg.is_symlink() or not cfg.is_file() or parent.is_symlink() or not parent.is_dir():
        raise ValueError("Unexpected configuration layout")
    return cfg, parent, parent / DOMAIN

def exists(path):
    return path.exists() or path.is_symlink()

def atomic_config(cfg, data):
    fd, path = tempfile.mkstemp(prefix=".illuminated-config-", dir=cfg.parent)
    temp = Path(path)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        temp.chmod(cfg.stat().st_mode & 0o777)
        os.replace(temp, cfg)
    finally:
        if temp.exists():
            temp.unlink()

def staged_config(original):
    return original.rstrip(b"\n") + b"\n\n" + FRAGMENT

def stage(fetch, root=Path("/homeassistant"), backup=BACKUP):
    cfg, parent, target = layout(root)
    backup = Path(backup)
    if exists(target) or exists(backup):
        raise ValueError("Branding or rollback snapshot already exists; refusing overwrite")
    original = cfg.read_bytes()
    if len(original) > 2_000_000 or re.search(rb"(?m)^\s*['\"]?horus_branding['\"]?\s*:", original):
        raise ValueError("Existing or oversized configuration; refusing to stage")
    payload = download(fetch)
    temp = Path(tempfile.mkdtemp(prefix=".illuminated-", dir=parent))
    made_backup = placed = committed = False
    try:
        for name, raw in payload.items():
            p = temp / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(raw)
        temp.chmod(0o755)
        backup.mkdir(mode=0o700)
        made_backup = True
        (backup / "configuration.yaml").write_bytes(original)
        (backup / "ref").write_text(REF)
        if cfg.read_bytes() != original or exists(target):
            raise ValueError("Configuration changed while preparing branding")
        temp.rename(target)
        placed = True
        atomic_config(cfg, staged_config(original))
        committed = True
        return "ILLUMINATED overlay staged. Run Core configuration check before restarting. Dashboard and kiosk settings unchanged."
    finally:
        if not committed:
            if placed:
                shutil.rmtree(target)
            if made_backup:
                shutil.rmtree(backup)
        if temp.exists():
            shutil.rmtree(temp)

def unstage(root=Path("/homeassistant"), backup=BACKUP):
    cfg, _, target = layout(root)
    backup = Path(backup)
    if backup.is_symlink() or not backup.is_dir() or (backup / "configuration.yaml").is_symlink() or (backup / "ref").is_symlink():
        raise ValueError("No trustworthy rollback snapshot")
    if (backup / "ref").read_text() != REF:
        raise ValueError("Rollback snapshot revision mismatch")
    original = (backup / "configuration.yaml").read_bytes()
    if cfg.read_bytes() != staged_config(original):
        raise ValueError("Configuration changed after staging; refusing overwrite")
    if target.is_symlink() or not target.is_dir():
        raise ValueError("Unexpected branding directory")
    for name, (sha, size) in FILES.items():
        p = target / name
        if p.is_symlink() or any(a.is_symlink() for a in p.parents if a != target.parent and target in a.parents) or not p.is_file():
            raise ValueError("Branding files changed; refusing rollback")
        raw = p.read_bytes()
        if len(raw) != size or blob(raw) != sha:
            raise ValueError("Branding files changed; refusing rollback")
    atomic_config(cfg, original)
    # Keep payload and backup intact for forensic/recovery purposes. Core restart deactivates it.
    return "Original configuration restored. Branding files retained inactive; restart Core to deactivate."
