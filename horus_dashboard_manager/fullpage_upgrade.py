"""Approval-gated two-asset fullpage.1 frontend transaction. No Core restart."""
import asset_manager as assets
import security_center_upgrade as security
import sports_record_upgrade as sports

REF = "3329ec4844980f6a51a512cf0e41ae541a81f7fb"
RELEASE_ID = "fullpage-1@" + REF
OPERATION = "fullpage_upgrade"
ASSET = {"ref": REF, "files": [
    {"path": "horus-security-kiosk.js", "size": 466227, "sha256": "f94012ecae0d7c706ad5a2b820fd2385ecf8fe7213159d4de24d545b93e02a10", "register": True},
    {"path": "horus-sports-data.js", "size": 24548, "sha256": "acb913f3512dac9c2c3d463f01de09ceba8578ac8cc10fc5b01462ae65d04e4d", "register": True},
]}
PRIOR = {i["path"]: i for i in (security.ASSET["files"][0], sports.ASSET["files"][0])}

def predecessor(entries):
    return len(entries) == 2 and all(
        e["item"]["path"] in PRIOR and e.get("before") == PRIOR[e["item"]["path"]]["sha256"]
        and assets.same(e.get("old"), assets.desired(PRIOR[e["item"]["path"]]))
        for e in entries
    )

def installed_journal():
    matches = []
    for p in assets.JOURNALS.glob("*.json"):
        r = assets.load(p.stem)
        es = r.get("entries", [])
        if (r.get("context", {}).get("operation") == OPERATION and
                r.get("status") == "installed" and [e.get("item") for e in es] == ASSET["files"] and predecessor(es)):
            matches.append((p.stat().st_mtime_ns, p.stem))
    return max(matches)[1] if matches else None

def phase(resource):
    candidate = False
    try:
        pending = assets.pending()
        if pending:
            return "recovering" if any(assets.load(n).get("context", {}).get("operation") == OPERATION for n in pending) else "waiting"
        entries = assets.plan(ASSET, resource)
        candidate = any(e["before"] == e["item"]["sha256"] for e in entries)
        if candidate:
            assets.verify(ASSET, resource)
            return "installed" if installed_journal() and security.velocity.native_intact(security.Path("/homeassistant"), security.native.BACKUP) else "recovery_required"
        if predecessor(entries) and security.phase(resource) == "installed" and sports.effective(resource)[0] == "installed":
            return "new"
        return "waiting"
    except (ValueError, OSError, assets.AssetError, KeyError):
        return "recovery_required" if candidate else "waiting"

def apply(fetch, resource):
    if phase(resource) != "new":
        raise ValueError("Exact Security command center and Sports predecessor required")
    plan = assets.plan(ASSET, resource)
    if not predecessor(plan):
        raise ValueError("Frontend predecessor changed")
    journal = assets.install(ASSET, assets.digest(assets.canonical(plan)), fetch, resource, {"operation": OPERATION})
    try:
        assets.verify(ASSET, resource)
        assets.finish(journal)
    except Exception:
        assets.restore(journal, resource)
        raise
    return "Full-screen frontend and Sports theme applied and verified. No Core restart."

def restore(resource):
    if phase(resource) != "installed":
        raise ValueError("Verified full-screen frontend required")
    journal = installed_journal()
    assets.check_restore(journal, resource)
    assets.restore(journal, resource)
    if phase(resource) != "new":
        raise ValueError("Predecessor verification failed; inspect the asset journal")
    return "Exact Security command center and Sports frontend restored. No Core restart."
