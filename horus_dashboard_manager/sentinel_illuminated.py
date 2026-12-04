"""Project SENTINEL: ILLUMINATED 1.0.8 -> 1.0.9 bounded readiness, pinned and reversible.

Only __init__.py (optional-warning episodes), const.py, manifest.json and frontend/horus-engine.js change. Zero Exposure
(zero-exposure.html / .zip), art, fonts and configuration are untouched.
"""
import base64
import shutil
import tempfile
from pathlib import Path
import illuminated_install as old
import illuminated_mystery as previous

REF = "605de119ec58d22ab40f1bea2a49b4b36c7bf751"
BACKUP = Path("/data/horus-sentinel-illuminated.before")
CHANGED = {
    "__init__.py": ("a9aba859356170813cdb053b964688f288305429", 16086),
    "const.py": ("d52b66b25e8b74c503c689a909bd6c47457a861a", 1807),
    "manifest.json": ("e96859187a83fb7af20c3aa56f73927edb7dc59d", 415),
    "frontend/horus-engine.js": ("e1eaf565849d8df3f94fe6119081e97da8ccb300", 68067),
}
NEW = {**previous.NEW, **CHANGED}


def target(root):
    return old.layout(root)


def installed(root=Path("/homeassistant")):
    """'old' (1.0.8), 'new' (1.0.9) or None."""
    _, _, path = target(root)
    for name, pins in (("new", NEW), ("old", previous.NEW)):
        try:
            previous.verify(path, pins)
            return name
        except ValueError:
            continue
    return None


def fetch_payload(fetch):
    payload = {}
    for name, (sha, size) in CHANGED.items():
        item = fetch(old.SOURCE + name, ref=REF)
        if not isinstance(item, dict) or item.get("encoding") != "base64" or item.get("sha") != sha:
            raise ValueError("Pinned ILLUMINATED file unavailable: " + name)
        raw = base64.b64decode(item["content"], validate=False)
        if len(raw) != size or old.blob(raw) != sha:
            raise ValueError("ILLUMINATED integrity mismatch: " + name)
        if name.endswith(".py"):
            compile(raw, name, "exec")
        payload[name] = raw
    return payload


def stage(fetch, root=Path("/homeassistant"), backup=BACKUP):
    cfg, parent, path = target(root)
    backup = Path(backup)
    if old.exists(backup):
        raise ValueError("ILLUMINATED rollback snapshot already exists")
    previous.verify(path, previous.NEW)
    if old.FRAGMENT.strip() not in cfg.read_bytes():
        raise ValueError("Existing overlay-only configuration not found")
    payload = fetch_payload(fetch)
    temp = Path(tempfile.mkdtemp(prefix=".illuminated-sentinel-", dir=parent))
    made = done = False
    try:
        replacement = temp / old.DOMAIN
        shutil.copytree(path, replacement, symlinks=True, ignore=shutil.ignore_patterns("__pycache__"))
        for name, raw in payload.items():
            (replacement / name).write_bytes(raw)
        previous.verify(replacement, NEW)
        backup.mkdir(mode=0o700)
        made = True
        shutil.copytree(path, backup / old.DOMAIN, symlinks=True, ignore=shutil.ignore_patterns("__pycache__"))
        previous.verify(backup / old.DOMAIN, previous.NEW)
        previous.swap(path, replacement)
        done = True
        return "ILLUMINATED 1.0.9 bounded readiness staged."
    finally:
        shutil.rmtree(temp, ignore_errors=True)
        if made and not done:
            shutil.rmtree(backup, ignore_errors=True)


def unstage(root=Path("/homeassistant"), backup=BACKUP):
    _, parent, path = target(root)
    backup = Path(backup)
    if backup.is_symlink():
        raise ValueError("Unsafe ILLUMINATED rollback snapshot")
    previous.verify(path, NEW)
    previous.verify(backup / old.DOMAIN, previous.NEW)
    temp = Path(tempfile.mkdtemp(prefix=".illuminated-sentinel-restore-", dir=parent))
    try:
        replacement = temp / old.DOMAIN
        shutil.copytree(backup / old.DOMAIN, replacement, symlinks=True)
        previous.verify(replacement, previous.NEW)
        previous.swap(path, replacement)
        return "ILLUMINATED 1.0.8 restored."
    finally:
        shutil.rmtree(temp, ignore_errors=True)
