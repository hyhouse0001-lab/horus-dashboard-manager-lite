"""Pinned strict title-gate upgrade, isolated from dashboard and configuration."""
import base64
import shutil
import tempfile
from pathlib import Path
import illuminated_install as old
import illuminated_progress as previous

REF = "b2a063aa1c61ef00a158aede5985b4292494494a"
BACKUP = Path("/data/illuminated-title-gate.before")
CHANGED = {
    "__init__.py": ("803519c526a2edbeb0eba399bc15d57f9bf7434d", 8650),
    "const.py": ("78765dddbefd7d1dcd78449bb9b26a269c524145", 1807),
    "frontend/horus-engine.js": ("6b12490fb287a536eae893bd073e0b21ac3b5643", 60460),
    "frontend/horus-awaken.js": ("87eed2aefe4dc27a633e52520e61f1966ee0e0c6", 5388),
    "manifest.json": ("e2a2dd522444942f9c772a3d1990ae2d42eb8a3a", 415),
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
        return "Strict readiness and final title staged. Validate Core, restart and refresh kiosk."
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
        return "Previous dynamic-readiness ILLUMINATED overlay restored. Restart Core and refresh kiosk."
    finally:
        shutil.rmtree(temp, ignore_errors=True)
