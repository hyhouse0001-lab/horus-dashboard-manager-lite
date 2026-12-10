"""VERITAS Nanit discovery hotfix (Dec 10 2026): horus_blink_recovery 1.5.3 -> 1.5.4.

Only four files of horus_blink_recovery change (veritas_runtime.py, veritas_sources.py, plus the version in
__init__.py and manifest.json). Production evidence: the installed HACS Nanit 1.14.1 keeps its
cloud coordinator at entry.runtime_data.cameras[uid].cloud_coordinator, which VERITAS 1.5.3
never looked at, so Nanit source coverage was always "coordinator not found".

Same safety model as every native release: the exact STABILIZATION predecessor is required,
every file is verified by git blob SHA-1 and size, a verified rollback snapshot is written first,
the directory is replaced atomically, and any failure restores the snapshot. No frontend,
configuration.yaml, enrollment or nursery change. Core config check, then one Core restart.
"""
import base64
import shutil
from pathlib import Path

import household_watchdogs_install as hw
import stabilization_install as prev

REF = "fd90b17e8893c8d6845d5e6046dbc254452a0bd0"
RELEASE_ID = "veritas-nanit@" + REF
BACKUP = Path("/data/horus-veritas-nanit.before")
DOMAIN = hw.BLINK
SOURCE = prev.SOURCES[DOMAIN]
VERSION = "1.5.4"

BEFORE = prev.AFTER[DOMAIN]                 # installed STABILIZATION natives: horus_blink_recovery 1.5.3
CHANGED = {
    "__init__.py": ("53b5b199f4612a28de0410d9a0e8c9d219724431", 113107),
    "manifest.json": ("b5392929da61b82c6da40c70f2d4e665a5b6309b", 325),
    "veritas_runtime.py": ("43e19a319cf1277bc6a2678188674fb5a865cc4b", 22799),
    "veritas_sources.py": ("7972550c6f5a1e46496e2c52eb87c5789edf7fd4", 13640),
}
AFTER = {**BEFORE, **CHANGED}


def layout(root=Path("/homeassistant"), backup=BACKUP):
    target = Path(root) / "custom_components" / DOMAIN
    if target.is_symlink() or Path(backup).is_symlink():
        raise ValueError("Unsafe horus_blink_recovery path")
    return target, Path(backup)


def snapshot_ok(backup):
    return backup.is_dir() and not backup.is_symlink() and hw.installed_matches(backup, BEFORE)


def phase(resource=None, root=Path("/homeassistant"), backup=BACKUP):
    """'new' | 'installed' | 'rolled_back' | 'waiting' | 'recovery_required'."""
    try:
        target, backup = layout(root, backup)
        if hw.installed_matches(target, AFTER):
            return "installed" if snapshot_ok(backup) else "recovery_required"
        if hw.installed_matches(target, BEFORE):
            if prev.phase(resource, root) != "installed":
                return "waiting"
            if snapshot_ok(backup):
                return "rolled_back"
            return "new" if not backup.exists() else "recovery_required"
        return "recovery_required" if backup.exists() else "waiting"
    except (ValueError, OSError, KeyError):
        return "recovery_required" if Path(backup).exists() else "waiting"


def _fetch_exact(fetch, name, pin):
    item = fetch(SOURCE + name, ref=REF)
    if not isinstance(item, dict) or item.get("encoding") != "base64" or item.get("sha") != pin[0]:
        raise ValueError("Pinned VERITAS Nanit file unavailable: " + name)
    raw = base64.b64decode(item["content"], validate=False)
    if len(raw) != pin[1] or hw.blob(raw) != pin[0]:
        raise ValueError("Pinned VERITAS Nanit file mismatch: " + name)
    return raw


def candidate(fetch, target):
    files = {}
    for name, pin in AFTER.items():
        raw = _fetch_exact(fetch, name, pin) if name in CHANGED else (target / name).read_bytes()
        if len(raw) != pin[1] or hw.blob(raw) != pin[0]:
            raise ValueError("Installed predecessor changed: " + name)
        files[name] = raw
    prev.v.sentinel.prev.verify(files, DOMAIN, VERSION)      # manifest domain/version + every .py compiles
    return files


def apply(fetch, resource, validate, root=Path("/homeassistant"), backup=BACKUP):
    if phase(resource, root, backup) not in ("new", "rolled_back"):
        raise ValueError("Exact STABILIZATION horus_blink_recovery 1.5.3 predecessor required")
    target, backup = layout(root, backup)
    files = candidate(fetch, target)
    if not hw.installed_matches(target, BEFORE):
        raise ValueError("horus_blink_recovery changed before snapshot")
    # 1. Verified rollback snapshot first (a rolled_back snapshot is already exact).
    if not snapshot_ok(backup):
        backup.mkdir(mode=0o700)
        for name in BEFORE:
            (backup / name).write_bytes((target / name).read_bytes())
        if not snapshot_ok(backup):
            raise ValueError("VERITAS Nanit rollback snapshot did not verify")
    prepared = displaced = None
    try:
        prepared = hw._write_dir(target.parent, ".horus-veritas-nanit-", files)
        displaced = hw._swap(target, prepared)
        prepared = None
        if not hw.installed_matches(target, AFTER):
            raise ValueError("VERITAS Nanit install did not verify")
        validate()
    except Exception as exc:
        try:
            restore(resource, root, backup)
        except Exception as undo:
            raise ValueError("VERITAS Nanit apply interrupted; rollback incomplete; do not restart: " + str(undo)) from exc
        raise
    finally:
        if prepared is not None and prepared.exists():
            shutil.rmtree(prepared)
        if displaced is not None and displaced.exists():
            shutil.rmtree(displaced)
    return ("VERITAS Nanit discovery staged and verified (horus_blink_recovery " + VERSION + "; 4 files). "
            "No frontend, configuration, enrollment or nursery change. Core restart required to activate.")


def restore(resource=None, root=Path("/homeassistant"), backup=BACKUP):
    """Exact predecessor: STABILIZATION horus_blink_recovery 1.5.3. Snapshot retained."""
    target, backup = layout(root, backup)
    if not snapshot_ok(backup):
        raise ValueError("Exact VERITAS Nanit rollback snapshot required")
    if hw.installed_matches(target, BEFORE):
        return "horus_blink_recovery 1.5.3 already installed; nothing changed."
    if not hw.installed_matches(target, AFTER):
        raise ValueError("Installed horus_blink_recovery is neither 1.5.4 nor 1.5.3; manual review required")
    payload = {name: (backup / name).read_bytes() for name in BEFORE}
    prepared = hw._write_dir(target.parent, ".horus-veritas-nanit-undo-", payload)
    try:
        displaced = hw._swap(target, prepared)
    finally:
        if prepared.exists():
            shutil.rmtree(prepared)
    shutil.rmtree(displaced)
    if not hw.installed_matches(target, BEFORE):
        raise ValueError("Predecessor did not verify after rollback")
    return "horus_blink_recovery 1.5.3 restored exactly; snapshot retained. Core restart required."
