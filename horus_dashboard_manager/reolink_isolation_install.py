"""Approval-gated, pinned Blink recovery 1.2.2 -> 1.2.3. No config writes or restart."""
import base64
import json
import shutil
from pathlib import Path
import household_watchdogs_install as old
import playback_dot_install as previous

REF = "1d0f89fd29d2952f5ea41bb4071b083c8d61abe9"
BACKUP = Path("/data/blink-isolation-123.before")
CHANGED = {
    "__init__.py": ("63685928ce5edbf5fdf0c53589d800a733e93b91", 53558),
    "manifest.json": ("c5669820d583b07fb61865c6da16661d4658c785", 299),
}
PREVIOUS = previous.NEW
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
    if manifest.get("domain") != old.BLINK or manifest.get("version") != "1.2.3":
        raise ValueError("Unexpected playback manifest")
    return data

def stage(fetch, root=Path("/homeassistant"), backup=BACKUP):
    cfg, parent, target = layout(root)
    backup = Path(backup)
    if backup.exists() or backup.is_symlink() or not old.installed_matches(target, PREVIOUS):
        raise ValueError("Expected exact Blink 1.2.2 and no existing playback snapshot")
    original = cfg.read_bytes()
    data = payload(fetch, target)
    replacement = displaced = None
    made = done = False
    try:
        replacement = old._write_dir(parent, ".horus-playback-123-", data)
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
        return "Blink recovery 1.2.3 staged. Restart Core after configuration validation. Then Preview and Apply the matching eight-camera dashboard. Existing modes and ledger unchanged."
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
        return "Blink 1.2.2 restored. Restart Core to activate. Playback snapshot retained."
    finally:
        for tmp in (restored, displaced):
            if tmp is not None and tmp.exists():
                shutil.rmtree(tmp, ignore_errors=True)
