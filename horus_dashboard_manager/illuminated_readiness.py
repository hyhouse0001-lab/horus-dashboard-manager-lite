"""Pinned standby-TV readiness upgrade, isolated from dashboard and configuration."""
import base64
import shutil
import tempfile
import zipfile
from pathlib import Path
import illuminated_install as old
import illuminated_standby_tv as previous

REF = "7ce94ab08982b9a7f50653e330debb298babc690"
BACKUP = Path("/data/illuminated-readiness-105.before")
CHANGED = {
    "__init__.py": ("8c95fbbc5e15d84e07c036e4b8e6b00adbb4fcef", 14858),
    "const.py": ("eda67e1dca6d0a98a0b7126220cd9caff2a25036", 1807),
    "manifest.json": ("69071cab4a125802da0701978da7ca627cb7fc89", 415),
    "frontend/horus-engine.js": ("592d13c23a8f73188b45277ce936799b5fa2c164", 62826),
    "frontend/horus-awaken.js": ("ea5957e07f906b4ae280493312becfaf9890f119", 8269),
    "frontend/zero-exposure.html": ("3ec5bfb5b1e882fb1819fe16e8f1024d586087f6", 15143),
}
NEW = {**previous.NEW, **CHANGED}

def verify(path, pins):
    if path.is_symlink() or not path.is_dir():
        raise ValueError("Unexpected branding directory")
    for name, (sha, size) in pins.items():
        p = path / name
        if p.is_symlink() or any(a.is_symlink() for a in p.parents if a == path or path in a.parents) or not p.is_file():
            raise ValueError("Branding file missing or unsafe: " + name)
        raw = p.read_bytes()
        if len(raw) != size or old.blob(raw) != sha:
            raise ValueError("Unexpected branding revision: " + name)

def swap(target, replacement):
    holder = Path(tempfile.mkdtemp(prefix=".illuminated-displaced-", dir=target.parent))
    original = holder / target.name
    target.rename(original)
    try:
        replacement.rename(target)
    except Exception:
        original.rename(target)
        holder.rmdir()
        raise
    shutil.rmtree(holder, ignore_errors=True)

def stage(fetch, root=Path("/homeassistant"), backup=BACKUP):
    cfg, parent, target = old.layout(root)
    backup = Path(backup)
    if old.exists(backup):
        raise ValueError("Progress rollback snapshot already exists")
    verify(target, previous.NEW)
    if not old.FRAGMENT.strip() in cfg.read_bytes():
        raise ValueError("Existing overlay-only configuration not found")
    payload = {}
    for name, (sha, size) in CHANGED.items():
        item = fetch(old.SOURCE + name, ref=REF)
        if item.get("encoding") != "base64" or item.get("sha") != sha:
            raise ValueError("Pinned progress file unavailable: " + name)
        raw = base64.b64decode(item["content"], validate=False)
        if len(raw) != size or old.blob(raw) != sha:
            raise ValueError("Progress integrity mismatch: " + name)
        if name.endswith(".py"):
            compile(raw, name, "exec")
        payload[name] = raw
    temp = Path(tempfile.mkdtemp(prefix=".illuminated-progress-", dir=parent))
    replacement = temp / old.DOMAIN
    made = done = False
    try:
        shutil.copytree(target, replacement, symlinks=True, ignore=shutil.ignore_patterns("__pycache__"))
        for name, raw in payload.items():
            (replacement / name).write_bytes(raw)
        with zipfile.ZipFile(replacement / "frontend/zero-exposure.zip", "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("horus-zero/zero-exposure.html", payload["frontend/zero-exposure.html"])
        verify(replacement, NEW)
        backup.mkdir(mode=0o700)
        made = True
        shutil.copytree(target, backup / old.DOMAIN, symlinks=True, ignore=shutil.ignore_patterns("__pycache__"))
        verify(backup / old.DOMAIN, previous.NEW)
        verify(target, previous.NEW)
        swap(target, replacement)
        done = True
        return "ILLUMINATED 1.0.5 priority readiness, smooth ring and independent kiosk shield packaged. Provision the local shield on the tablet after Core restarts."
    finally:
        shutil.rmtree(temp, ignore_errors=True)
        if made and not done:
            shutil.rmtree(backup, ignore_errors=True)

def unstage(root=Path("/homeassistant"), backup=BACKUP):
    _, parent, target = old.layout(root)
    backup = Path(backup)
    if backup.is_symlink():
        raise ValueError("Unsafe rollback snapshot")
    verify(target, NEW)
    verify(backup / old.DOMAIN, previous.NEW)
    temp = Path(tempfile.mkdtemp(prefix=".illuminated-restore-", dir=parent))
    try:
        replacement = temp / old.DOMAIN
        shutil.copytree(backup / old.DOMAIN, replacement, symlinks=True)
        verify(replacement, previous.NEW)
        swap(target, replacement)
        return "ILLUMINATED 1.0.4 restored. Restart Core and refresh kiosk."
    finally:
        shutil.rmtree(temp, ignore_errors=True)
