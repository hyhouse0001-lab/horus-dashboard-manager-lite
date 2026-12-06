"""Approval-gated nursery frontend: exact predecessor, one-asset transaction, rollback."""
import asset_manager as assets
import fullpage_upgrade as fullpage

REF = "ffb4438ba7e9b9933859f8bb49ed5d664327c618"
RELEASE_ID = "nursery-1@" + REF
OPERATION = "nursery_upgrade"
ASSET = {"ref": REF, "files": [{"path": "horus-security-kiosk.js", "size": 477137,
    "sha256": "e665e70d803f56ac4cd29a2d7f80ce28d9ac502aa59df367e61ffda113e6c665", "register": True}]}
PRIOR = fullpage.ASSET["files"][0]
SPORTS = {"ref": fullpage.REF, "files": [fullpage.ASSET["files"][1]]}

def predecessor(entry):
    return entry.get("before") == PRIOR["sha256"] and assets.same(entry.get("old"), assets.desired(PRIOR))

def installed_journal():
    found = []
    for path in assets.JOURNALS.glob("*.json"):
        record = assets.load(path.stem)
        es = record.get("entries", [])
        if (record.get("context", {}).get("operation") == OPERATION and record.get("status") == "installed"
                and len(es) == 1 and es[0].get("item") == ASSET["files"][0] and predecessor(es[0])):
            found.append((path.stat().st_mtime_ns, path.stem))
    return max(found)[1] if found else None

def phase(resource):
    candidate = False
    try:
        pending = assets.pending()
        if pending:
            return "recovering" if any(assets.load(n).get("context", {}).get("operation") == OPERATION for n in pending) else "waiting"
        entry = assets.plan(ASSET, resource)[0]
        candidate = entry["before"] == ASSET["files"][0]["sha256"]
        if candidate:
            assets.verify(ASSET, resource)
            assets.verify(SPORTS, resource)
            return "installed" if installed_journal() and fullpage.security.velocity.native_intact(fullpage.security.Path("/homeassistant"), fullpage.security.native.BACKUP) else "recovery_required"
        if predecessor(entry) and fullpage.phase(resource) == "installed":
            return "new"
        return "waiting"
    except (ValueError, OSError, assets.AssetError, KeyError):
        return "recovery_required" if candidate else "waiting"

def apply(fetch, resource):
    if phase(resource) != "new":
        raise ValueError("Exact verified Fullpage predecessor required")
    entries = assets.plan(ASSET, resource)
    if not predecessor(entries[0]):
        raise ValueError("Nursery frontend predecessor changed")
    journal = assets.install(ASSET, assets.digest(assets.canonical(entries)), fetch, resource, {"operation": OPERATION})
    try:
        assets.verify(ASSET, resource)
        assets.verify(SPORTS, resource)
        assets.finish(journal)
    except Exception:
        assets.restore(journal, resource)
        raise
    return "Nursery frontend applied and verified. Reload dashboard once; no Core restart."

def restore(resource):
    if phase(resource) != "installed":
        raise ValueError("Verified nursery frontend required")
    journal = installed_journal()
    assets.check_restore(journal, resource)
    assets.restore(journal, resource)
    if fullpage.phase(resource) != "installed":
        raise ValueError("Fullpage predecessor verification failed; inspect journal")
    return "Exact Fullpage frontend restored."
