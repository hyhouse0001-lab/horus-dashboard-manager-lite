"""Approval-gated, pinned Blink recovery 1.2.0 -> 1.2.1. No config writes or restart."""
import base64
import json
import shutil
from pathlib import Path
import household_watchdogs_install as old

REF = "d781a73a20e6f79d5489dcb5a59fd2a41d64deb2"
BACKUP = Path("/data/blink-playback-121.before")
CHANGED = {
    "__init__.py": ("f7bbce94adc79c09df2ff8faf9000aff55cb5ff8", 54417),
    "manifest.json": ("965ef1dba1d7740cdfbafb50b264f61356b2fb0d", 299),
}
PREVIOUS = {**old.BLINK_110,
    "__init__.py": ("3337a907ca68011587dd5a7ea720e29e91941d16", 48921),
    "manifest.json": ("7fac15c6d0bca7fbd1bdc982af1a13276abeeb11", 299),
    "services.yaml": ("0351670056224365e78bf3f7e1d0a43dd1a2b0b6", 1490),
}
NEW = {**PREVIOUS, **CHANGED}

def layout(root):
    root = Path(root)
    cfg, parent = root / "configuration.yaml", root / "custom_components"
    if root.is_symlink() or not root.is_dir() or cfg.is_symlink() or not cfg.is_file() or parent.is_symlink() or not parent.is_dir():
        raise ValueError("Unexpected configuration layout")
    if not old._key_present(cfg.read_bytes(), old.BLINK):
        raise ValueError("Native Blink recovery is not configured")
    return cfg, parent, parent / old.BLINK

def payload(fetch, target):
    data = {}
    for name, (sha, size) in NEW.items():
        if name in CHANGED:
            item = fetch(old.SOURCES[old.BLINK] + name, ref=REF)
            if not isinstance(item, dict) or item.get("encoding") != "base64" or item.get("sha") != sha:
                raise ValueError("Pinned playback file unavailable: " + name)
            raw = base64.b64decode(item["content"])
        else:
            raw = (target / name).read_bytes()
        if len(raw) != size or old.blob(raw) != sha:
            raise ValueError("Playback integrity mismatch: " + name)
        if name.endswith(".py"):
            compile(raw, name, "exec")
        data[name] = raw
    manifest = json.loads(data["manifest.json"])
    if manifest.get("domain") != old.BLINK or manifest.get("version") != "1.2.1":
        raise ValueError("Unexpected playback manifest")
    return data

def stage(fetch, root=Path("/homeassistant"), backup=BACKUP):
    cfg, parent, target = layout(root)
    backup = Path(backup)
    if backup.exists() or backup.is_symlink() or not old.installed_matches(target, PREVIOUS):
        raise ValueError("Expected exact Blink 1.2.0 and no existing playback snapshot")
    original = cfg.read_bytes()
    data = payload(fetch, target)
    replacement = displaced = None
    made = done = False
    try:
        replacement = old._write_dir(parent, ".horus-playback-121-", data)
        if not old.installed_matches(replacement, NEW):
            raise ValueError("Replacement verification failed")
        backup.mkdir(mode=0o700)
        made = True
        snap = backup / old.BLINK
        snap.mkdir(mode=0o700)
        for name in PREVIOUS:
            (snap / name).write_bytes((target / name).read_bytes())
        if not old.installed_matches(snap, PREVIOUS) or cfg.read_bytes() != original or not old.installed_matches(target, PREVIOUS):
            raise ValueError("Existing installation changed during staging")
        displaced = old._swap(target, replacement)
        replacement = None
        done = True
        return "Blink recovery 1.2.1 staged. Restart Core after configuration validation. Existing kiosk asset is compatible; no new dashboard apply required. Existing modes and ledger unchanged."
    finally:
        for tmp in (replacement, displaced):
            if tmp is not None and tmp.exists():
                shutil.rmtree(tmp, ignore_errors=True)
        if made and not done:
            shutil.rmtree(backup, ignore_errors=True)

def unstage(root=Path("/homeassistant"), backup=BACKUP):
    cfg, parent, target = layout(root)
    backup = Path(backup)
    snap = backup / old.BLINK
    if backup.is_symlink() or not old.installed_matches(snap, PREVIOUS) or not old.installed_matches(target, NEW):
        raise ValueError("Unsafe playback rollback; expected exact pinned versions")
    original = cfg.read_bytes()
    restored = displaced = None
    try:
        restored = old._write_dir(parent, ".horus-playback-restore-", {n:(snap/n).read_bytes() for n in PREVIOUS})
        if not old.installed_matches(restored, PREVIOUS) or cfg.read_bytes() != original or not old.installed_matches(target, NEW):
            raise ValueError("Installation changed during rollback")
        displaced = old._swap(target, restored)
        restored = None
        return "Blink 1.2.0 restored. Restart Core to activate. Playback snapshot retained."
    finally:
        for tmp in (restored, displaced):
            if tmp is not None and tmp.exists():
                shutil.rmtree(tmp, ignore_errors=True)
