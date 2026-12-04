"""PROJECT VERITAS: pinned successor of the installed SENTINEL + GUARDIAN Reflow release.

Native  horus_blink_recovery 1.4.0 -> 1.5.0 (VERITAS ledger, sources, runtime; full event ids)
Native  horus_background     (new)  1.0.0  (read-only actions; loaded as a dependency of
                                           horus_blink_recovery, so configuration.yaml is unchanged)
Frontend reflow.1 (sha256 1ffe89a4) -> veritas.1 (display telemetry)

One owner-approved transaction: exact predecessors verified (SENTINEL 1.4.0 native files,
no horus_background directory, the GUARDIAN Reflow frontend), native snapshot, atomic
directory swap plus the new directory, Core configuration validation, then the frontend;
any failure restores the predecessors before a restart can happen. Rollback restores the
frontend first, then 1.4.0, and removes horus_background only if it is byte-identical to
the pinned 1.0.0. The VERITAS SQLite ledger (.storage/horus_veritas.sqlite3) is left in
place and is inert under 1.4.0. No production writes on import.
"""
import base64
import shutil
from pathlib import Path
import household_watchdogs_install as hw
import asset_manager as assets
import sentinel_install as sentinel
import guardian_reflow_upgrade as reflow

REF = "071d59bdf78eae14d11692ed04ef635d3438c6a7"
RELEASE = "0.3.60"
BACKUP = Path("/data/horus-veritas.before")
BACKGROUND = "horus_background"
BACKGROUND_SOURCE = "home_assistant/custom_components/horus_background/"
BLINK_CHANGED = {
    "__init__.py": ("e6dc45c2fabaa5520f3f303937e9d53d1563bd54", 99682),
    "manifest.json": ("d019ee550ca3375e98956e3120405ebeea6be12f", 325),
    "motion.py": ("1c95b483ccf94585544b9b85f0adf35cde399549", 9230),
    "veritas.py": ("38daf908d5619dd548f8f951c8b37b51ca95370b", 45162),
    "veritas_sources.py": ("8a50d7c2d7cc46888e834888477ebb2494cb3eda", 10697),
    "veritas_runtime.py": ("e89c16b8d357d89409207f168542007f09455894", 20238),
}
BACKGROUND_FILES = {
    "__init__.py": ("205cfa9bbb4a4fbdbd4d20c77a206849b34602ef", 3949),
    "manifest.json": ("d5d11829585120f6b374f71832c6429fc82ccbbb", 248),
    "services.yaml": ("1e5d02ebd372ce7c7c3458bf45fd80d8ad766652", 3695),
}
BLINK_BEFORE = dict(sentinel.BLINK_NEW)
BLINK_AFTER = {**BLINK_BEFORE, **BLINK_CHANGED}
ASSET = {"ref": REF, "files": [{"path": "horus-security-kiosk.js", "size": 426548,
    "sha256": "4b0f5f5a48b1d31472064d6e669ba875826939e3531c19807ed4e50ae1df6e13", "register": True}]}
PRIOR = reflow.ASSET["files"][0]["sha256"]
PRIOR_RESOURCE = {"url": "/local/horus/horus-security-kiosk.js?v=" + PRIOR[:16], "type": "module"}
OPERATION = "veritas_candidate"


def _download(fetch, source, pins):
    out = {}
    for name, (sha, size) in pins.items():
        item = fetch(source + name, ref=REF)
        if not isinstance(item, dict) or item.get("encoding") != "base64" or item.get("sha") != sha:
            raise ValueError("Pinned VERITAS file unavailable: " + source + name)
        raw = base64.b64decode(item["content"])
        if len(raw) != size or hw.blob(raw) != sha:
            raise ValueError("VERITAS integrity mismatch: " + source + name)
        out[name] = raw
    return out


def blink_candidate(fetch, target):
    data = _download(fetch, hw.SOURCES[hw.BLINK], BLINK_CHANGED)
    for name, (sha, size) in BLINK_AFTER.items():
        if name not in data:
            raw = (target / name).read_bytes()
            if len(raw) != size or hw.blob(raw) != sha:
                raise ValueError("VERITAS unchanged-file mismatch: " + name)
            data[name] = raw
    sentinel.prev.verify(data, hw.BLINK, "1.5.0")
    return data


def background_candidate(fetch):
    data = _download(fetch, BACKGROUND_SOURCE, BACKGROUND_FILES)
    sentinel.prev.verify(data, BACKGROUND, "1.0.0")
    return data


def layout(root, backup):
    cfg, parent, targets, backup = sentinel.layout(root, backup)
    blink = targets[hw.BLINK]
    background = blink.parent / BACKGROUND
    if background.is_symlink() or any(p.is_symlink() for p in background.parents):
        raise ValueError("Unsafe horus_background path")
    return cfg, blink, background, Path(backup)


def frontend_preflight(resource):
    if assets.pending():
        raise ValueError("Recover pending frontend transaction first")
    entry = assets.plan(ASSET, resource)[0]
    if entry["before"] != PRIOR or not assets.same(entry["old"], PRIOR_RESOURCE):
        raise ValueError("Exact GUARDIAN Reflow frontend required")
    return entry


def native_state(root, backup):
    cfg, blink, background, backup = layout(root, backup)
    if hw.installed_matches(blink, BLINK_BEFORE) and not background.exists():
        return "before"
    if hw.installed_matches(blink, BLINK_AFTER) and hw.installed_matches(background, BACKGROUND_FILES):
        return "after"
    return "unknown"


def stage(fetch, resource, root=Path("/homeassistant"), backup=BACKUP):
    frontend_preflight(resource)
    cfg, blink, background, backup = layout(root, backup)
    if backup.exists() or native_state(root, backup) != "before":
        raise ValueError("Exact SENTINEL 1.4.0 native files, no horus_background and an unused snapshot required")
    original = cfg.read_bytes()
    data = blink_candidate(fetch, blink)
    extra = background_candidate(fetch)
    backup.mkdir(mode=0o700)
    snap = backup / hw.BLINK
    snap.mkdir(mode=0o700)
    for name in BLINK_BEFORE:
        (snap / name).write_bytes((blink / name).read_bytes())
    if not hw.installed_matches(snap, BLINK_BEFORE):
        raise ValueError("Snapshot verification failed; review before retry")
    replacement = new_dir = displaced = None
    try:
        replacement = hw._write_dir(blink.parent, ".horus-veritas-", data)
        new_dir = hw._write_dir(blink.parent, ".horus-veritas-bg-", extra)
        if (not hw.installed_matches(replacement, BLINK_AFTER) or not hw.installed_matches(new_dir, BACKGROUND_FILES)
                or not hw.installed_matches(blink, BLINK_BEFORE) or background.exists() or cfg.read_bytes() != original):
            raise ValueError("Candidate or predecessor changed")
        new_dir.rename(background)
        new_dir = None
        displaced = hw._swap(blink, replacement)
        replacement = None
        if native_state(root, backup) != "after":
            raise ValueError("VERITAS staging verification failed")
    except Exception:
        if displaced is not None:
            failed = hw._swap(blink, displaced)
            displaced = None
            shutil.rmtree(failed)
        if background.exists() and hw.installed_matches(background, BACKGROUND_FILES):
            shutil.rmtree(background)
        raise
    finally:
        for path in (replacement, new_dir, displaced):
            if path is not None and Path(path).exists():
                shutil.rmtree(path)
    return "VERITAS native components staged. Core configuration check and restart required."


def rollback_native(root=Path("/homeassistant"), backup=BACKUP):
    cfg, blink, background, backup = layout(root, backup)
    snap = backup / hw.BLINK
    if not hw.installed_matches(snap, BLINK_BEFORE) or native_state(root, backup) != "after":
        raise ValueError("Exact VERITAS installation and rollback snapshot required")
    data = {name: (snap / name).read_bytes() for name in BLINK_BEFORE}
    replacement = hw._write_dir(blink.parent, ".horus-veritas-rb-", data)
    try:
        displaced = hw._swap(blink, replacement)
    except Exception:
        shutil.rmtree(replacement)
        raise
    shutil.rmtree(displaced)
    shutil.rmtree(background)
    if native_state(root, backup) != "before":
        raise ValueError("Rollback verification failed; recovery required")
    return "SENTINEL 1.4.0 native files restored and horus_background removed. Core restart required; snapshot retained."


def approve_frontend(fetch, resource, lock, prerequisite):
    with lock:
        if prerequisite() is not True:
            raise ValueError("VERITAS native components not verified")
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
        raise ValueError("Missing verified VERITAS frontend journal")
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
            raise ValueError("VERITAS prerequisites not verified")
        stage(fetch, resource, root, backup)
        try:
            validate()
            journal = approve_frontend(fetch, resource, lock, lambda: native_state(root, backup) == "after")
        except Exception as exc:
            try:
                rollback_native(root, backup)
            except Exception as undo:
                raise ValueError("VERITAS apply failed and native undo was incomplete (%s). Recovery required; "
                                 "do not restart Home Assistant." % undo) from exc
            raise
        return journal


def rollback_all(resource, lock, root=Path("/homeassistant"), backup=BACKUP):
    with lock:
        if phase(resource, root, backup) != "installed":
            raise ValueError("VERITAS installation or rollback snapshot is not verified")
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
            raise ValueError("VERITAS rollback incomplete (restored: %s; failed: %s). Recovery required; "
                             "do not restart Home Assistant." % (", ".join(done) or "none", "; ".join(problems)))
        return "GUARDIAN Reflow frontend and SENTINEL 1.4.0 native files restored; Core validation and restart required."
