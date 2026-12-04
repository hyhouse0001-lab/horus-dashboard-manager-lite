"""Pinned frontend-only successor of VELOCITY. No Core restart or camera settings."""
from pathlib import Path
import asset_manager as assets
import promotion_test_install as prior

REF = "ff9580cbe797c6f9947411853c22e418377e2916"
RELEASE_ID = "velocity-refinement@" + REF
ASSET = {"ref": REF, "files": [{"path": "horus-security-kiosk.js", "size": 442177, "sha256": "4f8771b4113d0be684f3fda697590ff2f826321d017aa5833117b66a148db97f", "register": True}]}
PRIOR = prior.ASSET["files"][0]["sha256"]
PRIOR_RESOURCE = {"url": "/local/horus/horus-security-kiosk.js?v=" + PRIOR[:16], "type": "module"}
OPERATION = "velocity_refinement"

def native_intact(root=Path("/homeassistant"), backup=prior.BACKUP):
    _, targets, backup = prior.layout(root, backup)
    return prior.matches(targets, prior.AFTER) and prior.snapshot_ok(backup)

def installed_journal(resource):
    entry = assets.plan(ASSET, resource)[0]
    if entry["before"] != ASSET["files"][0]["sha256"] or not assets.same(entry["old"], entry["new"]):
        return None
    found = []
    for path in assets.JOURNALS.glob("*.json"):
        record = assets.load(path.stem)
        entries = record.get("entries", [])
        if (record.get("context", {}).get("operation") == OPERATION and record.get("status") == "installed"
                and len(entries) == 1 and entries[0].get("item") == ASSET["files"][0]
                and entries[0].get("before") == PRIOR and assets.same(entries[0].get("old"), PRIOR_RESOURCE)):
            found.append((path.stat().st_mtime_ns, path.stem))
    if not found:
        raise ValueError("Missing refinement rollback journal")
    assets.verify(ASSET, resource)
    return max(found)[1]

def phase(resource, root=Path("/homeassistant"), backup=prior.BACKUP):
    try:
        if assets.pending():
            return "recovering" if Path(backup).exists() else "waiting"
        if installed_journal(resource):
            return "installed" if native_intact(root, backup) else "recovery_required"
        if prior.phase(resource, root, backup) == "installed":
            return "new"
        return "waiting"
    except (ValueError, OSError, assets.AssetError):
        return "recovery_required" if Path(backup).exists() else "waiting"

def apply(fetch, resource, root=Path("/homeassistant"), backup=prior.BACKUP):
    if phase(resource, root, backup) != "new":
        raise ValueError("Exact verified VELOCITY predecessor required")
    plan = assets.plan(ASSET, resource)
    if plan[0]["before"] != PRIOR or not assets.same(plan[0]["old"], PRIOR_RESOURCE):
        raise ValueError("VELOCITY predecessor changed")
    journal = assets.install(ASSET, assets.digest(assets.canonical(plan)), fetch, resource, {"operation": OPERATION})
    try:
        assets.verify(ASSET, resource)
        assets.finish(journal)
    except Exception:
        assets.restore(journal, resource)
        raise
    return "VELOCITY refinement applied and verified. Reload the dashboard on each display."

def restore(resource, root=Path("/homeassistant"), backup=prior.BACKUP):
    if phase(resource, root, backup) != "installed":
        raise ValueError("Verified refinement required")
    journal = installed_journal(resource)
    assets.check_restore(journal, resource)
    assets.restore(journal, resource)
    if prior.phase(resource, root, backup) != "installed":
        raise ValueError("Predecessor verification failed; recover asset journal")
    return "Exact VELOCITY frontend restored."
