"""Project SENTINEL: pinned successor of the installed combined REFLEX candidate.

Native  horus_blink_recovery 1.2.6 -> 1.4.0 (health.py state machine, breakers, budget;
        motion.py shared Standby motion record, Off/Standby/On contract)
Native  horus_nanit_motion   1.2.0 -> 1.2.1 (adds the missing services.yaml only)
Branding ILLUMINATED 1.0.8 -> 1.0.9 (bounded strict-kiosk readiness)
Frontend reflexsuite.1 (sha256 1fb2dda4) -> SENTINEL standby.1 kiosk frontend

One owner-approved transaction: exact predecessors are verified, both native
directories are snapshotted and swapped together, Core configuration is
validated, then the frontend is installed; any failure restores the native
predecessors before a restart can happen. No production writes on import.
"""
import base64
import json
from pathlib import Path
import household_watchdogs_install as hw
import reflex_install as reflex
import reflex_suite_install as prev
import asset_manager as assets
import sentinel_illuminated as illuminated

REF = "f052aaff06ffa16f44c86c956449d0ec22a6f65d"
RELEASE = "0.3.58"
BACKUP = Path("/data/horus-sentinel.before")
PAYLOAD = Path(__file__).with_name("sentinel_payload")
NANIT = prev.NANIT
NANIT_FILES = ("__init__.py", "manifest.json", "reflex.py", "timing.py", "services.yaml")
BLINK_CHANGED = {
    "__init__.py": ("d18bfe3058c5853326cc29568927e6083ed50560", 97945),
    "manifest.json": ("2074ca0f13341e7a8a4af88b5b6e548ba90bf194", 299),
    "services.yaml": ("00a44c5c74dcbc03c82532f015edfb659bbe3e92", 3017),
    "health.py": ("cbcac378eb7397ddf8a2ef33b3646b5c7ec12b9f", 31438),
    "motion.py": ("477037223f852daa503bbf05ac515e5f8a970545", 9134),
}
BLINK_NEW = {**prev.BLINK_NEW, **BLINK_CHANGED}
# Exact Nanit 1.2.1 payload, pinned independently of the bundled files (review M3).
NANIT_PINS = {
    "__init__.py": ("db5f07e4c5fc8558b8a04df7b8a6bfe17b90ed46", 8687),
    "manifest.json": ("362f0975b7388ee1378ac9ee8f16c78e928b84b1", 316),
    "reflex.py": ("b8c6d933a5146fe32cc265b4a3fa90f2635dea33", 10823),
    "services.yaml": ("a320245fff5318160d8c8190f0aab7aa1631e079", 1265),
    "timing.py": ("968d6098b3d28beda5b69911e5c55649d54887d7", 5869),
}
ASSET = {"ref": REF, "files": [{"path": "horus-security-kiosk.js", "size": 411478,
    "sha256": "19a5caa240ec34e44cbfb8d421944ebadf51ff463d4acdad3a5e5ed55bfd735e", "register": True}]}
PRIOR = prev.ASSET["files"][0]["sha256"]
PRIOR_RESOURCE = {"url": "/local/horus/horus-security-kiosk.js?v=" + PRIOR[:16], "type": "module"}
OPERATION = "sentinel_candidate"
SERVICES = ("test_motion", "clock_probe", "report_timing", "timing_history")


def candidate():
    data = reflex.read_set(PAYLOAD, NANIT_FILES)
    if reflex.pins(data) != NANIT_PINS:
        raise ValueError("Bundled Nanit payload does not match its pins")
    prev.verify(data, NANIT, "1.2.1")
    # The only native change: describe exactly the services the observer registers.
    text = data["services.yaml"].decode("utf-8")
    tops = [line.split(":", 1)[0] for line in text.splitlines() if line and not line[0].isspace()]
    if tuple(tops) != SERVICES:
        raise ValueError("Unexpected Nanit services description")
    source = data["__init__.py"].decode("utf-8")
    if any('"%s"' % name not in source for name in SERVICES):
        raise ValueError("Services description does not match registrations")
    old = prev.candidate()
    for name in ("__init__.py", "reflex.py", "timing.py"):
        if data[name] != old[name]:
            raise ValueError("Nanit observer code must be unchanged")
    return data


def blink_candidate(fetch, target):
    result = {}
    for name, (sha, size) in BLINK_NEW.items():
        if name in BLINK_CHANGED:
            item = fetch(hw.SOURCES[hw.BLINK] + name, ref=REF)
            if not isinstance(item, dict) or item.get("encoding") != "base64" or item.get("sha") != sha:
                raise ValueError("Pinned SENTINEL file unavailable: " + name)
            raw = base64.b64decode(item["content"])
        else:
            raw = (target / name).read_bytes()
        if len(raw) != size or hw.blob(raw) != sha:
            raise ValueError("SENTINEL integrity mismatch: " + name)
        result[name] = raw
    prev.verify(result, hw.BLINK, "1.4.0")
    return result


def layout(root, backup):
    return prev.layout(root, backup)


def predecessor():
    return prev.successor()


def successor():
    return {NANIT: reflex.pins(candidate()), hw.BLINK: BLINK_NEW}


def frontend_preflight(resource):
    if assets.pending():
        raise ValueError("Recover pending frontend transaction first")
    entry = assets.plan(ASSET, resource)[0]
    if entry["before"] != PRIOR or not assets.same(entry["old"], PRIOR_RESOURCE):
        raise ValueError("Exact REFLEX suite frontend required")
    return entry


def stage(fetch, resource, root=Path("/homeassistant"), backup=BACKUP):
    frontend_preflight(resource)
    cfg, _, targets, backup = layout(root, backup)
    before, after = predecessor(), successor()
    if backup.exists() or not prev.matches(targets, before):
        raise ValueError("Exact REFLEX suite predecessors and unused snapshot required")
    original = cfg.read_bytes()
    data = {NANIT: candidate(), hw.BLINK: blink_candidate(fetch, targets[hw.BLINK])}
    backup.mkdir(mode=0o700)
    snapshots = {name: backup / name for name in targets}
    for name, path in snapshots.items():
        path.mkdir(mode=0o700)
        for filename in before[name]:
            (path / filename).write_bytes((targets[name] / filename).read_bytes())
    if not prev.matches(snapshots, before):
        raise ValueError("Snapshot verification failed; review before retry")
    prev.replace_all(targets, data, before, after, cfg, original)
    return "SENTINEL native components staged. Core configuration check and restart required."


def rollback_native(root=Path("/homeassistant"), backup=BACKUP):
    cfg, _, targets, backup = layout(root, backup)
    before, after = predecessor(), successor()
    snapshots = {name: backup / name for name in targets}
    if not prev.matches(snapshots, before) or not prev.matches(targets, after):
        raise ValueError("Exact rollback snapshot and staged versions required")
    data = {name: {filename: (path / filename).read_bytes() for filename in before[name]}
            for name, path in snapshots.items()}
    prev.replace_all(targets, data, after, before, cfg, cfg.read_bytes())
    return "REFLEX suite native predecessors restored. Core restart required; snapshot retained."


def approve_frontend(fetch, resource, lock, prerequisite):
    with lock:
        if prerequisite() is not True:
            raise ValueError("SENTINEL native components not verified")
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
        if (len(entries) == 1 and entries[0].get("item") == ASSET["files"][0] and entries[0].get("before") == PRIOR
                and assets.same(entries[0].get("old"), PRIOR_RESOURCE)):
            found.append((path.stat().st_mtime_ns, path.stem))
    if not found:
        raise ValueError("Missing verified SENTINEL frontend journal")
    assets.verify(ASSET, resource)
    return max(found)[1]


def phase(resource, root=Path("/homeassistant"), backup=BACKUP, branding_backup=illuminated.BACKUP):
    cfg, _, targets, backup = layout(root, backup)
    before, after = predecessor(), successor()
    installed = frontend_backup(resource)
    snapshots = {name: backup / name for name in targets}
    branding = illuminated.installed(root)
    if (installed and prev.matches(targets, after) and prev.matches(snapshots, before)
            and branding == "new" and Path(branding_backup).exists()):
        return "installed"
    if (not installed and not backup.exists() and prev.matches(targets, before)
            and branding == "old" and not Path(branding_backup).exists()):
        frontend_preflight(resource)
        return "new"
    return "recovery_required"


def apply(fetch, resource, lock, validate, root=Path("/homeassistant"), backup=BACKUP,
          branding_backup=illuminated.BACKUP):
    """One owner-approved transaction; no restart until all components and the frontend verify."""
    with lock:
        if phase(resource, root, backup, branding_backup) != "new":
            raise ValueError("SENTINEL prerequisites not verified")
        stage(fetch, resource, root, backup)
        branded = False
        try:
            illuminated.stage(fetch, root, branding_backup)
            branded = True
            validate()
            cfg, _, targets, _ = layout(root, backup)
            journal = approve_frontend(fetch, resource, lock,
                                       lambda: prev.matches(targets, successor()) and illuminated.installed(root) == "new")
        except Exception as exc:
            # Every undo step runs even if an earlier one fails; never report a clean state falsely.
            problems = []
            if branded:
                try:
                    illuminated.unstage(root, branding_backup)
                except Exception as undo:
                    problems.append("ILLUMINATED restore failed: %s" % undo)
            try:
                rollback_native(root, backup)
            except Exception as undo:
                problems.append("native restore failed: %s" % undo)
            if problems:
                raise ValueError("SENTINEL apply failed and automatic undo was incomplete (%s). "
                                 "Recovery required; do not restart Home Assistant." % "; ".join(problems)) from exc
            raise
        return journal


def rollback_all(resource, lock, root=Path("/homeassistant"), backup=BACKUP, branding_backup=illuminated.BACKUP):
    with lock:
        if phase(resource, root, backup, branding_backup) != "installed":
            raise ValueError("SENTINEL installation or rollback snapshot is not verified")
        journal = frontend_backup(resource)
        assets.check_restore(journal, resource)
        # Frontend first: the kiosk must never run against a newer backend than it understands.
        done, problems = [], []
        try:
            assets.restore(journal, resource)
            frontend_preflight(resource)
            done.append("frontend")
        except Exception as exc:
            problems.append("frontend: %s" % exc)
        try:
            rollback_native(root, backup)
            done.append("native")
        except Exception as exc:
            problems.append("native: %s" % exc)
        try:
            illuminated.unstage(root, branding_backup)
            done.append("ILLUMINATED")
        except Exception as exc:
            problems.append("ILLUMINATED: %s" % exc)
        if problems:
            raise ValueError("SENTINEL rollback incomplete (restored: %s; failed: %s). Recovery required; "
                             "do not restart Home Assistant." % (", ".join(done) or "none", "; ".join(problems)))
        return "Native, ILLUMINATED 1.0.8 and frontend REFLEX suite predecessors restored; Core validation and restart required."
