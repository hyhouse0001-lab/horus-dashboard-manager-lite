"""Pinned standby-TV readiness upgrade, isolated from dashboard and configuration."""
import base64
import shutil
import tempfile
import zipfile
from pathlib import Path
import illuminated_install as old
import illuminated_early_progress as previous

REF = "f9f9296069083047fca5bf926a4e4b3c444fb68e"
BACKUP = Path("/data/illuminated-mystery-108.before")
CHANGED = {
    "const.py": ("c031b57e828720a7a7930b9a011afe0e99144ce6", 1807),
    "manifest.json": ("14bfbc2085c0c90b84d18374b8fb17c69027fc9b", 415),
    "frontend/horus-engine.js": ("51871156da536d3609c1a6b4888967c92db85a20", 64118),
    "frontend/horus-awaken.js": ("10227ffc34ec5768322cc674d39ff7f25b19074c", 8309),
    "frontend/zero-exposure.html": ("d7e49994d9cec52acc50fff4d3616242aee92849", 16102),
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
            archive.writestr("horus-zero/zero-exposure.html", (replacement / "frontend/zero-exposure.html").read_bytes())
        verify(replacement, NEW)
        backup.mkdir(mode=0o700)
        made = True
        shutil.copytree(target, backup / old.DOMAIN, symlinks=True, ignore=shutil.ignore_patterns("__pycache__"))
        verify(backup / old.DOMAIN, previous.NEW)
        verify(target, previous.NEW)
        swap(target, replacement)
        done = True
        return "ILLUMINATED 1.0.8 ceremonial presentation staged."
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
        return "ILLUMINATED 1.0.7 restored. Restart Core and refresh kiosk."
    finally:
        shutil.rmtree(temp, ignore_errors=True)
