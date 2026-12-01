"""Pinned combined REFLEX and Blink candidate. No production writes on import.
Native files are staged together; frontend approval requires verified runtime and review.
"""
import base64
import json
import shutil
from pathlib import Path
import household_watchdogs_install as hw
import camera_continuity_install as blink
import reflex_install as reflex
import asset_manager as assets

REF = "eec5b4dbadc56e67d1ff3a5e6029b8cfbae1a77c"
BACKUP = Path("/data/horus-reflex-suite.before")
PAYLOAD = Path(__file__).with_name("reflex_suite_payload")
FILES = ("__init__.py", "manifest.json", "reflex.py", "timing.py")
NANIT = "horus_nanit_motion"
CHANGED = {
    "__init__.py": ("a9b07b7263424d438a0180d75fdba0a1ece5ca9a", 65077),
    "manifest.json": ("2ad93a422820b16a7238dcccd5431f3e202d96d3", 299),
    "services.yaml": ("deaf3fc155e3ce773924c1584677528ff3dafae8", 1973),
}
BLINK_NEW = {**blink.NEW, **CHANGED}
ASSET = {"ref": REF, "files": [{"path": "horus-security-kiosk.js", "size": 380821,
    "sha256": "1fb2dda403451996261807d6c65c729999de8e83bc5e0a9b097b6bf7ba806b9e", "register": True}]}
PRIOR = "f2b64fe445c542b573109649e2c2a035e0cc0d0962dab0c401100725c55389e4"
PRIOR_RESOURCE = {"url": "/local/horus/horus-security-kiosk.js?v=" + PRIOR[:16], "type": "module"}
OPERATION = "reflex_suite_candidate"

def candidate():
    data = reflex.read_set(PAYLOAD, FILES)
    verify(data, NANIT, "1.2.0")
    return data

def verify(data, domain, version):
    manifest = json.loads(data["manifest.json"])
    if (manifest.get("domain"), manifest.get("version")) != (domain, version):
        raise ValueError("Unexpected component manifest")
    for name, raw in data.items():
        if name.endswith(".py"):
            compile(raw, name, "exec")

def blink_candidate(fetch, target):
    result = {}
    for name, (sha, size) in BLINK_NEW.items():
        if name in CHANGED:
            item = fetch(hw.SOURCES[hw.BLINK] + name, ref=REF)
            if not isinstance(item, dict) or item.get("encoding") != "base64" or item.get("sha") != sha:
                raise ValueError("Pinned Blink candidate unavailable: " + name)
            raw = base64.b64decode(item["content"])
        else:
            raw = (target / name).read_bytes()
        if len(raw) != size or hw.blob(raw) != sha:
            raise ValueError("Blink candidate integrity mismatch: " + name)
        result[name] = raw
    verify(result, hw.BLINK, "1.2.6")
    return result

def layout(root, backup):
    root, backup = Path(root), Path(backup)
    cfg, parent, bt = blink.layout(root)
    nt, _ = reflex.checked(root, backup)
    if not hw._key_present(cfg.read_bytes(), NANIT):
        raise ValueError("REFLEX is not configured")
    return cfg, parent, {NANIT: nt, hw.BLINK: bt}, backup

def predecessor():
    return {NANIT: reflex.pins(reflex.candidate()), hw.BLINK: blink.NEW}

def successor():
    return {NANIT: reflex.pins(candidate()), hw.BLINK: BLINK_NEW}

def matches(targets, pins):
    return all(hw.installed_matches(targets[name], pin) for name, pin in pins.items())

def replace_all(targets, payloads, before, after, cfg, original):
    """Prepare both replacements before swapping; undo both on a caught failure."""
    replacements, displaced = {}, {}
    try:
        for name, data in payloads.items():
            replacements[name] = hw._write_dir(targets[name].parent, ".horus-suite-", data)
        if not matches(replacements, after) or not matches(targets, before) or cfg.read_bytes() != original:
            raise ValueError("Candidate or predecessor changed")
        for name in targets:
            displaced[name] = hw._swap(targets[name], replacements[name])
        if not matches(targets, after):
            raise ValueError("Combined staging verification failed")
    except Exception:
        for name in reversed(list(displaced)):
            old = displaced.pop(name)
            failed = hw._swap(targets[name], old)
            shutil.rmtree(failed)
        raise
    finally:
        for path in list(replacements.values()) + list(displaced.values()):
            if path.exists():
                shutil.rmtree(path)

def frontend_preflight(resource):
    if assets.pending():
        raise ValueError("Recover pending frontend transaction first")
    entry = assets.plan(ASSET, resource)[0]
    if entry["before"] != PRIOR or not assets.same(entry["old"], PRIOR_RESOURCE):
        raise ValueError("Exact Gallery readiness frontend required")
    return entry

def stage(fetch, resource, root=Path("/homeassistant"), backup=BACKUP):
    frontend_preflight(resource)
    cfg, _, targets, backup = layout(root, backup)
    before, after = predecessor(), successor()
    if backup.exists() or not matches(targets, before):
        raise ValueError("Exact predecessors and unused snapshot required")
    original = cfg.read_bytes()
    data = {NANIT: candidate(), hw.BLINK: blink_candidate(fetch, targets[hw.BLINK])}
    backup.mkdir(mode=0o700)
    snapshots = {name: backup / name for name in targets}
    for name, path in snapshots.items():
        path.mkdir(mode=0o700)
        for filename in before[name]:
            (path / filename).write_bytes((targets[name] / filename).read_bytes())
    if not matches(snapshots, before):
        raise ValueError("Snapshot verification failed; review before retry")
    replace_all(targets, data, before, after, cfg, original)
    return "Both native components staged. Core configuration check and separately approved restart required."

def rollback_native(root=Path("/homeassistant"), backup=BACKUP):
    cfg, _, targets, backup = layout(root, backup)
    before, after = predecessor(), successor()
    snapshots = {name: backup / name for name in targets}
    if not matches(snapshots, before) or not matches(targets, after):
        raise ValueError("Exact rollback snapshot and staged versions required")
    data = {name: {filename: (path / filename).read_bytes() for filename in before[name]}
            for name, path in snapshots.items()}
    replace_all(targets, data, after, before, cfg, cfg.read_bytes())
    return "Native predecessors restored. Core restart required; snapshot retained."

def approve_frontend(fetch, resource, lock, prerequisite):
    """Caller must verify Core services, release review, and external watchdog readiness."""
    with lock:
        if prerequisite() is not True:
            raise ValueError("Combined runtime and release prerequisites not verified")
        frontend_preflight(resource)
        plan = assets.plan(ASSET, resource)
        backup = assets.install(ASSET, assets.digest(assets.canonical(plan)), fetch, resource,
                                {"operation": OPERATION})
        try:
            assets.verify(ASSET, resource)
            assets.finish(backup)
        except Exception:
            assets.restore(backup, resource)
            raise
        return backup


def frontend_backup(resource):
    if assets.pending():
        raise ValueError("Recover unfinished asset transaction first")
    entry = assets.plan(ASSET, resource)[0]
    if entry["before"] != ASSET["files"][0]["sha256"] or not assets.same(entry["old"], entry["new"]):
        return None
    found = []
    for path in assets.JOURNALS.glob("*.json"):
        record = assets.load(path.stem)
        if record.get("context", {}).get("operation") != OPERATION or record.get("status") != "installed":
            continue
        entries = record.get("entries", [])
        if len(entries) == 1 and entries[0].get("item") == ASSET["files"][0] and entries[0].get("before") == PRIOR and assets.same(entries[0].get("old"), PRIOR_RESOURCE):
            found.append((path.stat().st_mtime_ns,path.stem))
    if not found:
        raise ValueError("Missing verified combined frontend journal")
    assets.verify(ASSET, resource)
    return max(found)[1]

def phase(resource, root=Path("/homeassistant"), backup=BACKUP):
    cfg, _, targets, backup = layout(root, backup)
    before, after = predecessor(), successor()
    installed = frontend_backup(resource)
    snapshots = {name:backup/name for name in targets}
    if installed and matches(targets,after) and matches(snapshots,before):
        return "installed"
    if not installed and not backup.exists() and matches(targets,before):
        frontend_preflight(resource)
        return "new"
    return "recovery_required"

def apply(fetch, resource, lock, validate, root=Path("/homeassistant"), backup=BACKUP):
    """One owner-approved transaction; no restart until both components and frontend verify."""
    with lock:
        if phase(resource,root,backup) != "new":
            raise ValueError("Combined candidate prerequisites not verified")
        stage(fetch,resource,root,backup)
        try:
            validate()
            cfg, _, targets, _ = layout(root,backup)
            journal = approve_frontend(fetch,resource,lock,lambda:matches(targets,successor()))
        except Exception:
            rollback_native(root,backup)
            # Keep the exact backup for review; never silently retry a failed transaction.
            raise
        return journal

def rollback_all(resource, lock, root=Path("/homeassistant"), backup=BACKUP):
    with lock:
        if phase(resource,root,backup) != "installed":
            raise ValueError("Combined installation or rollback snapshot is not verified")
        journal = frontend_backup(resource)
        assets.check_restore(journal,resource)
        rollback_native(root,backup)
        try:
            assets.restore(journal,resource)
            frontend_preflight(resource)
        except Exception as exc:
            raise ValueError("Native predecessor restored; frontend recovery required before restart") from exc
        return "Native and frontend predecessors restored; Core validation and restart required."
