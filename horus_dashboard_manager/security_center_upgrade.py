"""Approval-gated Security command center frontend successor; exact asset transaction and rollback."""
from pathlib import Path
import asset_manager as assets
import ipad_polish_upgrade as prior
import velocity_hotfix as velocity
import promotion_test_install as native

REF = "d9aca1fd40d31d65f29f68bc3b52fa629246b4a8"
RELEASE_ID = "security-center@" + REF
ASSET = {"ref": REF, "files": [{"path": "horus-security-kiosk.js", "size": 460539, "sha256": "112a7cbb76c7d68e929f96917c8b5dcb179511b15fd0e3c7ab46f131a4221db8", "register": True}]}
PRIOR = prior.ASSET["files"][0]["sha256"]
PRIOR_RESOURCE = {"url": "/local/horus/horus-security-kiosk.js?v=" + PRIOR[:16], "type": "module"}
OPERATION = "security_center_upgrade"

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
        raise ValueError("Missing Security command center rollback journal")
    assets.verify(ASSET, resource)
    return max(found)[1]

def phase(resource, root=Path("/homeassistant"), backup=native.BACKUP):
    candidate = False
    try:
        pending = assets.pending()
        if pending:
            if any(assets.load(name).get("context", {}).get("operation") == OPERATION for name in pending):
                return "recovering"
            return "waiting"
        entry = assets.plan(ASSET, resource)[0]
        candidate = entry["before"] == ASSET["files"][0]["sha256"]
        if candidate:
            return "installed" if installed_journal(resource) and velocity.native_intact(root, backup) else "recovery_required"
        if entry["before"] == PRIOR and assets.same(entry["old"], PRIOR_RESOURCE) and prior.phase(resource, root, backup) == "installed":
            return "new"
        return "waiting"
    except (ValueError, OSError, assets.AssetError):
        return "recovery_required" if candidate else "waiting"

def apply(fetch, resource, root=Path("/homeassistant"), backup=native.BACKUP):
    if phase(resource, root, backup) != "new":
        raise ValueError("Exact verified iPad polish.1 required")
    plan = assets.plan(ASSET, resource)
    if plan[0]["before"] != PRIOR or not assets.same(plan[0]["old"], PRIOR_RESOURCE):
        raise ValueError("iPad polish.1 predecessor changed")
    journal = assets.install(ASSET, assets.digest(assets.canonical(plan)), fetch, resource, {"operation": OPERATION})
    try:
        assets.verify(ASSET, resource)
        assets.finish(journal)
    except Exception:
        assets.restore(journal, resource)
        raise
    return "Security command center frontend applied and verified. Reload the dashboard once; no Core restart."

def restore(resource, root=Path("/homeassistant"), backup=native.BACKUP):
    if phase(resource, root, backup) != "installed":
        raise ValueError("Verified Security command center frontend required")
    journal = installed_journal(resource)
    assets.check_restore(journal, resource)
    assets.restore(journal, resource)
    if prior.phase(resource, root, backup) != "installed":
        raise ValueError("Predecessor verification failed; inspect asset journal")
    return "Exact iPad polish.1 frontend restored."
