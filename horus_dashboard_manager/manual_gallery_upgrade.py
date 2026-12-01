"""Approval-gated, independently reversible Manual Gallery and Nanit motion frontend.

The existing asset_manager journal is the sole durable transaction record.
No duplicate deployment journal, camera stream, or Home Assistant restart.
"""
from pathlib import Path
import asset_manager as assets

ASSET = {"ref": "c0a2fa2ab3adf558eed6d2119b95dc4e36999744", "files": [{
    "path": "horus-security-kiosk.js", "size": 359317,
    "sha256": "9d44b595f1559c39b417317bd74a74fd68e5fdb0f9bcd30cc8cd9f69865ab26a", "register": True}]}
PRIOR = "785b43b672cc0d4245a560ca6a30983bf63907728cc6b579f08c2b2492c2ccb3"
PRIOR_RESOURCE = {"url": "/local/horus/horus-security-kiosk.js?v=" + PRIOR[:16], "type": "module"}
OPERATION = "manual_gallery_upgrade"
RELEASE_ID = "manual-gallery-1.0.0@" + ASSET["ref"]

def _installed_backup():
    matches = []
    for path in assets.JOURNALS.glob("*.json"):
        record = assets.load(path.stem)
        if record.get("context", {}).get("operation") != OPERATION:
            continue
        entries = record.get("entries", [])
        if (len(entries) == 1 and entries[0].get("item") == ASSET["files"][0]
                and entries[0].get("before") == PRIOR
                and assets.same(entries[0].get("old"), PRIOR_RESOURCE)):
            matches.append((path.stat().st_mtime_ns, path.stem, record["status"]))
    if not matches:
        return None
    _, name, status = max(matches)
    return name if status == "installed" else None

def effective(resource):
    if assets.pending():
        return "recovering", None
    entry = assets.plan(ASSET, resource)[0]
    if entry["before"] == PRIOR and assets.same(entry["old"], PRIOR_RESOURCE):
        return "new", None
    if entry["before"] == ASSET["files"][0]["sha256"] and assets.same(entry["old"], entry["new"]):
        name = _installed_backup()
        if name is None:
            raise ValueError("Manual Gallery asset has no matching completed installation journal")
        assets.verify(ASSET, resource)
        return "installed", name
    return "waiting", None

def applied(resource):
    phase, _ = effective(resource)
    if phase == "recovering":
        raise ValueError("An unfinished asset transaction requires recovery")
    return phase == "installed"

def approve(fetch, resource, refresh, lock, prerequisite):
    with lock:
        phase, _ = effective(resource)
        if phase == "installed":
            return "Manual Gallery and Nanit motion frontend already verified; no changes made."
        if phase != "new" or prerequisite() is not True:
            raise ValueError("Verify the exact GUARDIAN 1.0.0 predecessor before applying Manual Gallery")
        plan = assets.plan(ASSET, resource)
        if plan[0]["before"] != PRIOR or not assets.same(plan[0]["old"], PRIOR_RESOURCE):
            raise ValueError("Predecessor changed; no changes made")
        try:
            backup = assets.install(ASSET, assets.digest(assets.canonical(plan)), fetch, resource,
                                    {"operation": OPERATION})
        except assets.AssetError as exc:
            raise ValueError(str(exc)) from exc
        try:
            assets.verify(ASSET, resource)
            assets.finish(backup)
        except Exception as exc:
            try:
                assets.restore(backup, resource)
            except Exception:
                raise ValueError("Manual Gallery install interrupted; use Recover assets or inspect journal") from exc
            raise ValueError("Manual Gallery did not verify; exact GUARDIAN predecessor restored") from exc
    try:
        refreshed = bool(refresh())
    except Exception:
        refreshed = False
    return "Manual Gallery and Nanit motion frontend verified. No Core restart required. Kiosk refresh " + ("accepted." if refreshed else "unconfirmed.")

def rollback(resource):
    phase, backup = effective(resource)
    if phase != "installed" or not backup:
        raise ValueError("No verified Manual Gallery installation to roll back")
    try:
        assets.restore(backup, resource)
        if effective(resource)[0] != "new":
            raise ValueError("GUARDIAN predecessor did not verify after rollback")
    except assets.AssetError as exc:
        raise ValueError(str(exc)) from exc
    return "Previous GUARDIAN frontend restored."
