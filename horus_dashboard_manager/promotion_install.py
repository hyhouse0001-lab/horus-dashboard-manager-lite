"""PROJECT VERITAS — Blink motion promotion evidence: pinned successor of the installed
VERITAS native components and the camera presentation (camui.1) frontend.

Native  horus_blink_recovery 1.5.0 -> 1.5.1 (per-stage motion latency, Camera Promotion Test
                                           services, Nanit source lookup fix)
Native  horus_background 1.0.0 unchanged (verified, never written)
Frontend camui.1 (sha256 8fef4f72) -> promo.1 (latency fields, iPad band fit)

One owner-approved transaction, same shape as VERITAS: exact predecessors verified, native
snapshot, atomic directory swap, Core configuration validation, then the frontend; any failure
restores the predecessors before a restart can happen. Rollback restores the frontend first,
then 1.5.0. The VERITAS ledger keeps its additive 1.5.1 columns, which 1.5.0 ignores.
No production writes on import.
"""
import base64
import shutil
from pathlib import Path
import household_watchdogs_install as hw
import asset_manager as assets
import sentinel_install as sentinel
import veritas_install as veritas
import camera_presentation_upgrade as camui

REF = "f8878da95223018d903e1088ca40af148aba19bd"
RELEASE = "0.3.62"
BACKUP = Path("/data/horus-promotion.before")
BLINK_CHANGED = {
    "__init__.py": ("512cefdb1db6a7aa62d1edbaa563bc7fa17dcee2", 102477),
    "manifest.json": ("c609b2a20fb6774a5763caece3893c3314c48649", 325),
    "services.yaml": ("9fd286c6673ffd41041948f585549464724a5ae6", 3941),
    "veritas.py": ("791d1dce2fa9d54461d9d87c4f34241cf9339992", 56010),
    "veritas_runtime.py": ("598c88ff5c5b48a78ae9c1294627dcfb9b98f0a7", 21741),
}
BLINK_BEFORE = dict(veritas.BLINK_AFTER)
BLINK_AFTER = {**BLINK_BEFORE, **BLINK_CHANGED}
ASSET = {"ref": REF, "files": [{"path": "horus-security-kiosk.js", "size": 433376,
    "sha256": "99d67e442068617cdec61a03382ed69131d938d4769427036171df2bbddd2d52", "register": True}]}
PRIOR = camui.ASSET["files"][0]["sha256"]
PRIOR_RESOURCE = {"url": "/local/horus/horus-security-kiosk.js?v=" + PRIOR[:16], "type": "module"}
OPERATION = "promotion_candidate"


def _download(fetch, source, pins):
    out = {}
    for name, (sha, size) in pins.items():
        item = fetch(source + name, ref=REF)
        if not isinstance(item, dict) or item.get("encoding") != "base64" or item.get("sha") != sha:
            raise ValueError("Pinned promotion file unavailable: " + source + name)
        raw = base64.b64decode(item["content"])
        if len(raw) != size or hw.blob(raw) != sha:
            raise ValueError("Promotion integrity mismatch: " + source + name)
        out[name] = raw
    return out


def blink_candidate(fetch, target):
    data = _download(fetch, hw.SOURCES[hw.BLINK], BLINK_CHANGED)
    for name, (sha, size) in BLINK_AFTER.items():
        if name not in data:
            raw = (target / name).read_bytes()
            if len(raw) != size or hw.blob(raw) != sha:
                raise ValueError("Promotion unchanged-file mismatch: " + name)
            data[name] = raw
    sentinel.prev.verify(data, hw.BLINK, "1.5.1")
    return data


def layout(root, backup):
    cfg, blink, background, _ = veritas.layout(root, veritas.BACKUP)
    if Path(backup).is_symlink():
        raise ValueError("Unsafe promotion snapshot path")
    return cfg, blink, background, Path(backup)


def frontend_preflight(resource):
    if assets.pending():
        raise ValueError("Recover pending frontend transaction first")
    entry = assets.plan(ASSET, resource)[0]
    if entry["before"] != PRIOR or not assets.same(entry["old"], PRIOR_RESOURCE):
        raise ValueError("Exact camera presentation (camui.1) frontend required")
    return entry


def native_state(root, backup):
    cfg, blink, background, backup = layout(root, backup)
    if not hw.installed_matches(background, veritas.BACKGROUND_FILES):
        return "unknown"
    if hw.installed_matches(blink, BLINK_BEFORE):
        return "before"
    if hw.installed_matches(blink, BLINK_AFTER):
        return "after"
    return "unknown"


def stage(fetch, resource, root=Path("/homeassistant"), backup=BACKUP):
    frontend_preflight(resource)
    cfg, blink, background, backup = layout(root, backup)
    if backup.exists() or native_state(root, backup) != "before":
        raise ValueError("Exact VERITAS 1.5.0 native files, horus_background 1.0.0 and an unused snapshot required")
    original = cfg.read_bytes()
    data = blink_candidate(fetch, blink)
    backup.mkdir(mode=0o700)
    snap = backup / hw.BLINK
    snap.mkdir(mode=0o700)
    for name in BLINK_BEFORE:
        (snap / name).write_bytes((blink / name).read_bytes())
    if not hw.installed_matches(snap, BLINK_BEFORE):
        raise ValueError("Snapshot verification failed; review before retry")
    replacement = displaced = None
    try:
        replacement = hw._write_dir(blink.parent, ".horus-promotion-", data)
        if (not hw.installed_matches(replacement, BLINK_AFTER) or not hw.installed_matches(blink, BLINK_BEFORE)
                or cfg.read_bytes() != original):
            raise ValueError("Candidate or predecessor changed")
        displaced = hw._swap(blink, replacement)
        replacement = None
        if native_state(root, backup) != "after":
            raise ValueError("Promotion staging verification failed")
    except Exception:
        if displaced is not None:
            failed = hw._swap(blink, displaced)
            displaced = None
            shutil.rmtree(failed)
        raise
    finally:
        for path in (replacement, displaced):
            if path is not None and Path(path).exists():
                shutil.rmtree(path)
    return "Promotion native components staged. Core configuration check and restart required."


def rollback_native(root=Path("/homeassistant"), backup=BACKUP):
    cfg, blink, background, backup = layout(root, backup)
    snap = backup / hw.BLINK
    if not hw.installed_matches(snap, BLINK_BEFORE) or native_state(root, backup) != "after":
        raise ValueError("Exact promotion installation and rollback snapshot required")
    data = {name: (snap / name).read_bytes() for name in BLINK_BEFORE}
    replacement = hw._write_dir(blink.parent, ".horus-promotion-rb-", data)
    try:
        displaced = hw._swap(blink, replacement)
    except Exception:
        shutil.rmtree(replacement)
        raise
    shutil.rmtree(displaced)
    if native_state(root, backup) != "before":
        raise ValueError("Rollback verification failed; recovery required")
    return "VERITAS 1.5.0 native files restored. Core restart required; snapshot retained."


def approve_frontend(fetch, resource, lock, prerequisite):
    with lock:
        if prerequisite() is not True:
            raise ValueError("Promotion native components not verified")
        frontend_preflight(resource)
        plan = assets.plan(ASSET, resource)
        journal = assets.install(ASSET, assets.digest(assets.canonical(plan)), fetch, resource, {"operation": OPERATION})
        try:
            assets.verify(ASSET, resource)
            assets.finish(journal)
        except Exception:
            assets.restore(journal, resource)
            raise
        return journal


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
        if (len(entries) == 1 and entries[0].get("item") == ASSET["files"][0] and entries[0].get("before") == PRIOR
                and assets.same(entries[0].get("old"), PRIOR_RESOURCE)):
            found.append((path.stat().st_mtime_ns, path.stem))
    if not found:
        raise ValueError("Missing verified promotion frontend journal")
    assets.verify(ASSET, resource)
    return max(found)[1]


def phase(resource, root=Path("/homeassistant"), backup=BACKUP):
    try:
        state = native_state(root, backup)
        installed = frontend_backup(resource)
    except ValueError:
        return "recovery_required"
    backup = Path(backup)
    if installed and state == "after" and hw.installed_matches(backup / hw.BLINK, BLINK_BEFORE):
        return "installed"
    if not installed and state == "before" and not backup.exists():
        try:
            frontend_preflight(resource)
        except ValueError:
            return "waiting"
        return "new"
    return "recovery_required"


def apply(fetch, resource, lock, validate, root=Path("/homeassistant"), backup=BACKUP):
    """One owner-approved transaction; no restart until native files and the frontend verify."""
    with lock:
        if phase(resource, root, backup) != "new":
            raise ValueError("Promotion prerequisites not verified")
        stage(fetch, resource, root, backup)
        try:
            validate()
            journal = approve_frontend(fetch, resource, lock, lambda: native_state(root, backup) == "after")
        except Exception as exc:
            try:
                rollback_native(root, backup)
            except Exception as undo:
                raise ValueError("Promotion apply failed and native undo was incomplete (%s). Recovery required; "
                                 "do not restart Home Assistant." % undo) from exc
            raise
        return journal


def rollback_all(resource, lock, root=Path("/homeassistant"), backup=BACKUP):
    with lock:
        if phase(resource, root, backup) != "installed":
            raise ValueError("Promotion installation or rollback snapshot is not verified")
        journal = frontend_backup(resource)
        assets.check_restore(journal, resource)
        done, problems = [], []
        try:
            assets.restore(journal, resource)          # frontend first: never newer than its backend
            frontend_preflight(resource)
            done.append("frontend")
        except Exception as exc:
            problems.append("frontend: %s" % exc)
        if not problems:
            try:
                rollback_native(root, backup)
                done.append("native")
            except Exception as exc:
                problems.append("native: %s" % exc)
        if problems:
            raise ValueError("Promotion rollback incomplete (restored: %s; failed: %s). Recovery required; "
                             "do not restart Home Assistant." % (", ".join(done) or "none", "; ".join(problems)))
        return "Camera presentation frontend and VERITAS 1.5.0 native files restored; Core validation and restart required."
