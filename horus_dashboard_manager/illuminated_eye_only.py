"""Pinned strict title-gate upgrade, isolated from dashboard and configuration."""
import base64
import shutil
import tempfile
from pathlib import Path
import illuminated_install as old
import illuminated_title_gate as previous

REF = "41a5d624ea968f8f174f3ee6aa6ffe08f588c9a8"
BACKUP = Path("/data/illuminated-eye-only.before")
CHANGED = {
    "const.py": ("5c09f14629f26e8c559c3e8f43477e3796d3334a", 1807),
    "frontend/horus-engine.js": ("317e1525a38e88ee9eab7b7fa0e53f1ff02e532e", 59959),
    "frontend/horus-awaken.js": ("3f9127b8d603ce8a983eb56d5faf92290e7579ca", 5388),
    "manifest.json": ("6633a2dc3a21e7c9cf7c79744d1b15888d8945fd", 415),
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
        verify(replacement, NEW)
        backup.mkdir(mode=0o700)
        made = True
        shutil.copytree(target, backup / old.DOMAIN, symlinks=True, ignore=shutil.ignore_patterns("__pycache__"))
        verify(backup / old.DOMAIN, previous.NEW)
        verify(target, previous.NEW)
        swap(target, replacement)
        done = True
        return "Continuous Eye-only readiness staged. Validate Core, restart and refresh kiosk."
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
        return "Previous ILLUMINATED strict completion overlay restored. Restart Core and refresh kiosk."
    finally:
        shutil.rmtree(temp, ignore_errors=True)
