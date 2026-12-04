"""VERITAS native-only successor: bounded synthetic Blink promotion tests.
No frontend, configuration.yaml, arming, camera recording, Alexa or relay writes.
Explicit manager approval and Core validation are required before restart.
"""
import base64
import shutil
from pathlib import Path
import household_watchdogs_install as hw
import veritas_install as v
import camera_presentation_upgrade as camui

REF = "3b6cc4f215975c84ca2534e9aa7bf38e09bf93fe"
RELEASE_ID = "blink-promotion-tests@" + REF
BACKUP = Path("/data/horus-promotion-test.before")
BEFORE = {hw.BLINK: v.BLINK_AFTER, v.BACKGROUND: v.BACKGROUND_FILES}
CHANGED = {
    hw.BLINK: {
        "__init__.py": ("0284259f2ae33ef68e238280b8f89565ee16cce2", 102662),
        "manifest.json": ("c609b2a20fb6774a5763caece3893c3314c48649", 325),
        "motion.py": ("f821770d7dfe6e3a986fb10ffefd8b27d9b0d674", 11706),
        "veritas.py": ("5dbc49d3aad911dd637384b7e8df2e66114035e3", 51629),
        "veritas_runtime.py": ("65920d7a266d243dbbb47301df5fe6eb9e9c02d0", 21076),
    },
    v.BACKGROUND: {
        "__init__.py": ("9598dd7903bb1f51ae0bb3902b24d7d02223b0c2", 7065),
        "manifest.json": ("6a9404bec4eac49ef42ab2b07bd65967fe2480f1", 248),
        "services.yaml": ("d8e30bf7890dafbc3b7906c9537f7a17c9fba815", 4870),
    },
}
AFTER = {d: {**pins, **CHANGED[d]} for d, pins in BEFORE.items()}
SOURCES = {hw.BLINK: hw.SOURCES[hw.BLINK], v.BACKGROUND: v.BACKGROUND_SOURCE}
VERSIONS = {hw.BLINK: "1.5.1", v.BACKGROUND: "1.0.1"}


def layout(root, backup):
    cfg, blink, background, backup = v.layout(root, backup)
    return cfg, {hw.BLINK: blink, v.BACKGROUND: background}, backup


def matches(targets, pins):
    return all(hw.installed_matches(targets[d], pins[d]) for d in pins)


def snapshot_ok(backup):
    return backup.is_dir() and not backup.is_symlink() and matches({d: backup / d for d in BEFORE}, BEFORE)


def phase(resource, root=Path("/homeassistant"), backup=BACKUP, predecessor_backup=v.BACKUP):
    try:
        cfg, targets, backup = layout(root, backup)
        if camui.effective(resource)[0] != "installed":
            return "waiting"
        if matches(targets, AFTER) and snapshot_ok(backup):
            return "installed"
        if matches(targets, BEFORE) and camui.veritas_native_intact(root, predecessor_backup):
            if snapshot_ok(backup):
                return "rolled_back"
            if not backup.exists() and not backup.is_symlink():
                return "new"
        if backup.exists() or backup.is_symlink() or any(hw.installed_matches(targets[d], AFTER[d]) for d in AFTER):
            return "recovery_required"
    except (ValueError, OSError):
        return "recovery_required" if Path(backup).exists() or Path(backup).is_symlink() else "waiting"
    return "waiting"


def candidates(fetch, targets):
    result = {}
    for d, pins in AFTER.items():
        files = {}
        for name, (sha, size) in pins.items():
            if name in CHANGED[d]:
                item = fetch(SOURCES[d] + name, ref=REF)
                if not isinstance(item, dict) or item.get("encoding") != "base64" or item.get("sha") != sha:
                    raise ValueError("Pinned test candidate unavailable: " + d + "/" + name)
                raw = base64.b64decode(item["content"], validate=False)
            else:
                raw = (targets[d] / name).read_bytes()
            if len(raw) != size or hw.blob(raw) != sha:
                raise ValueError("Pinned test candidate mismatch: " + d + "/" + name)
            files[name] = raw
        v.sentinel.prev.verify(files, d, VERSIONS[d])
        result[d] = files
    return result


def replace_exact(targets, payload, before, after):
    """Prepare both directories before writes; restore both on a synchronous failure."""
    prepared, displaced = {}, {}
    try:
        for d, files in payload.items():
            prepared[d] = hw._write_dir(targets[d].parent, ".horus-test-", files)
        if not matches(targets, before) or not matches(prepared, after):
            raise ValueError("Promotion test predecessor or candidate changed")
        for d in prepared:
            displaced[d] = hw._swap(targets[d], prepared[d])
        if not matches(targets, after):
            raise ValueError("Promotion test install did not verify")
    except Exception:
        for d, old in reversed(list(displaced.items())):
            failed = hw._swap(targets[d], old)
            shutil.rmtree(failed)
        raise
    finally:
        for p in prepared.values():
            if p.exists():
                shutil.rmtree(p)
    for old in displaced.values():
        shutil.rmtree(old)


def apply(fetch, resource, validate, root=Path("/homeassistant"), backup=BACKUP, predecessor_backup=v.BACKUP):
    if phase(resource, root, backup, predecessor_backup) != "new":
        raise ValueError("Exact camera presentation and native VERITAS predecessor required")
    cfg, targets, backup = layout(root, backup)
    original = cfg.read_bytes()
    data = candidates(fetch, targets)
    if not matches(targets, BEFORE) or cfg.read_bytes() != original:
        raise ValueError("Configuration changed before snapshot")
    backup.mkdir(mode=0o700)
    for d, pins in BEFORE.items():
        (backup / d).mkdir(mode=0o700)
        for name in pins:
            (backup / d / name).write_bytes((targets[d] / name).read_bytes())
    if not snapshot_ok(backup):
        raise ValueError("Promotion test rollback snapshot did not verify")
    replace_exact(targets, data, BEFORE, AFTER)
    try:
        if cfg.read_bytes() != original:
            raise ValueError("Configuration changed during staging")
        validate()
    except Exception:
        restore(resource, root, backup)
        raise
    return "Pinned native camera test components staged and verified; Core restart required."


def restore(resource, root=Path("/homeassistant"), backup=BACKUP):
    cfg, targets, backup = layout(root, backup)
    if camui.effective(resource)[0] != "installed" or not snapshot_ok(backup):
        raise ValueError("Exact camera presentation and promotion test snapshot required")
    current = {}
    for d in BEFORE:
        if hw.installed_matches(targets[d], AFTER[d]):
            current[d] = AFTER[d]
        elif hw.installed_matches(targets[d], BEFORE[d]):
            current[d] = BEFORE[d]
        else:
            raise ValueError("Unknown native bytes; manual recovery required")
    data = {d: {name: (backup / d / name).read_bytes() for name in pins} for d, pins in BEFORE.items()}
    replace_exact(targets, data, current, BEFORE)
    # Snapshot remains as an auditable record; no automatic re-apply after rollback.
    return "Exact VERITAS native files restored; Core validation and restart required."
