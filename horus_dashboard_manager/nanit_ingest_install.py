"""Nanit motion ingestion fix (Dec 10 2026): horus_nanit_motion 1.2.1 -> 1.3.0.

Production evidence: Nanit cloud MOTION at 13:54:08 (native sensor on at 13:54:20) never became a
HORUS event, because 1.2.1 published cloud motion only while REFLEX was *not* ready. 1.3.0
arbitrates every cloud event against REFLEX (ingest.py) and records an explicit outcome.

The payload is bundled in this add-on (as SENTINEL's was). Exact SENTINEL 1.2.1 predecessor
required, git-blob pins, verified snapshot first, atomic directory swap, Core configuration check,
exact-byte rollback. reflex.py / timing.py / services.yaml are byte-identical to 1.2.1.
"""
import json
import shutil
from pathlib import Path

import household_watchdogs_install as hw
import sentinel_install as sentinel

PAYLOAD = Path(__file__).with_name("nanit_ingest_payload")
DOMAIN = "horus_nanit_motion"
VERSION = "1.3.0"
BACKUP = Path("/data/horus-nanit-ingest.before")
BEFORE = dict(sentinel.NANIT_PINS)                         # installed SENTINEL horus_nanit_motion 1.2.1
AFTER = {                                              # exact 1.3.0, independent of the bundled files
    "__init__.py": ("3fd30004e18acb654bc75f73a0b5cfc8a091c2d1", 11392),
    "manifest.json": ("275760c2a7dea52ca6ad9088181f3280356697dc", 316),
    "ingest.py": ("f4bb79b5374276b098b5c52800ee18fb13adf4bd", 7853),
    "reflex.py": BEFORE["reflex.py"], "timing.py": BEFORE["timing.py"], "services.yaml": BEFORE["services.yaml"],
}
RELEASE_ID = "nanit-ingest@" + VERSION


def layout(root=Path("/homeassistant"), backup=BACKUP):
    target = Path(root) / "custom_components" / DOMAIN
    if target.is_symlink() or Path(backup).is_symlink():
        raise ValueError("Unsafe horus_nanit_motion path")
    return target, Path(backup)


def candidate():
    files = {name: (PAYLOAD / name).read_bytes() for name in AFTER}
    for name, raw in files.items():
        if (hw.blob(raw), len(raw)) != AFTER[name]:
            raise ValueError("Bundled Nanit ingestion payload does not match its pins: " + name)
        if name.endswith(".py"):
            compile(raw, name, "exec")
    manifest = json.loads(files["manifest.json"])
    if (manifest.get("domain"), manifest.get("version")) != (DOMAIN, VERSION):
        raise ValueError("Unexpected horus_nanit_motion manifest")
    return files


def snapshot_ok(backup):
    return backup.is_dir() and not backup.is_symlink() and hw.installed_matches(backup, BEFORE)


def phase(resource=None, root=Path("/homeassistant"), backup=BACKUP):
    """'new' | 'installed' | 'rolled_back' | 'waiting' | 'recovery_required'."""
    try:
        target, backup = layout(root, backup)
        if hw.installed_matches(target, AFTER):
            return "installed" if snapshot_ok(backup) else "recovery_required"
        if hw.installed_matches(target, BEFORE):
            if snapshot_ok(backup):
                return "rolled_back"
            return "new" if not backup.exists() else "recovery_required"
        return "recovery_required" if backup.exists() else "waiting"
    except (ValueError, OSError, KeyError):
        return "recovery_required" if Path(backup).exists() else "waiting"


def apply(resource, validate, root=Path("/homeassistant"), backup=BACKUP):
    if phase(resource, root, backup) not in ("new", "rolled_back"):
        raise ValueError("Exact SENTINEL horus_nanit_motion 1.2.1 predecessor required")
    target, backup = layout(root, backup)
    files = candidate()
    if not hw.installed_matches(target, BEFORE):
        raise ValueError("horus_nanit_motion changed before snapshot")
    if not snapshot_ok(backup):
        # Atomic snapshot (review #9): written and verified in a sibling, then renamed into place.
        temp = backup.with_name(backup.name + ".partial")
        if temp.exists():
            shutil.rmtree(temp)
        temp.mkdir(mode=0o700)
        for name in BEFORE:
            (temp / name).write_bytes((target / name).read_bytes())
        if not hw.installed_matches(temp, BEFORE):
            shutil.rmtree(temp)
            raise ValueError("Nanit ingestion rollback snapshot did not verify")
        temp.rename(backup)
    prepared = displaced = None
    try:
        prepared = hw._write_dir(target.parent, ".horus-nanit-ingest-", files)
        displaced = hw._swap(target, prepared)
        prepared = None
        if not hw.installed_matches(target, AFTER):
            raise ValueError("Nanit ingestion install did not verify")
        validate()
    except Exception as exc:
        try:
            restore(resource, root, backup)
        except Exception as undo:
            raise ValueError("Nanit ingestion apply interrupted; rollback incomplete; do not restart: " + str(undo)) from exc
        raise
    finally:
        if prepared is not None and prepared.exists():
            shutil.rmtree(prepared)
        if displaced is not None and displaced.exists():
            shutil.rmtree(displaced)
    return ("Nanit motion ingestion staged and verified (horus_nanit_motion " + VERSION + "; REFLEX unchanged). "
            "No frontend, configuration or nursery change. Core restart required to activate.")


def restore(resource=None, root=Path("/homeassistant"), backup=BACKUP):
    target, backup = layout(root, backup)
    if not snapshot_ok(backup):
        raise ValueError("Exact Nanit ingestion rollback snapshot required")
    if hw.installed_matches(target, BEFORE):
        return "horus_nanit_motion 1.2.1 already installed; nothing changed."
    if not hw.installed_matches(target, AFTER):
        raise ValueError("Installed horus_nanit_motion is neither 1.3.0 nor 1.2.1; manual review required")
    prepared = hw._write_dir(target.parent, ".horus-nanit-ingest-undo-",
                             {name: (backup / name).read_bytes() for name in BEFORE})
    try:
        displaced = hw._swap(target, prepared)
    finally:
        if prepared.exists():
            shutil.rmtree(prepared)
    if not hw.installed_matches(target, BEFORE):          # verify before discarding the displaced copy
        raise ValueError("Predecessor did not verify after rollback; displaced copy kept at " + displaced.name)
    shutil.rmtree(displaced, ignore_errors=True)
    return "horus_nanit_motion 1.2.1 restored exactly; snapshot retained. Core restart required."
