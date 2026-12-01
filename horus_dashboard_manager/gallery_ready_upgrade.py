"""Approval-gated, independently reversible Gallery readiness and nursery alerts frontend.

The existing asset_manager journal is the sole durable transaction record.
No duplicate deployment journal, camera stream, or Home Assistant restart.
"""
from pathlib import Path
import asset_manager as assets

ASSET = {"ref": "062c715e239c09b564d59a3bc9fd9d0318fa4e7d", "files": [{
    "path": "horus-security-kiosk.js", "size": 366086,
    "sha256": "dba28b5283d18e2d06c69d3fdd542e5a1ad8849e93a37d6aee320b1d74c36a25", "register": True}]}
PRIOR = "43611ffd461d71966640fe7bebc0f7fe486f9864f1232ad2e4765c3132ae46e9"
PRIOR_RESOURCE = {"url": "/local/horus/horus-security-kiosk.js?v=" + PRIOR[:16], "type": "module"}
OPERATION = "gallery_ready_upgrade"
RELEASE_ID = "gallery-ready-1.0.0@" + ASSET["ref"]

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
            raise ValueError("Gallery readiness frontend asset has no matching completed installation journal")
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
            return "Gallery readiness and nursery alerts frontend already verified; no changes made."
        if phase != "new" or prerequisite() is not True:
            raise ValueError("Verify the exact Nanit watchdog predecessor before applying Gallery readiness frontend")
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
                raise ValueError("Gallery readiness frontend install interrupted; use Recover assets or inspect journal") from exc
            raise ValueError("Gallery readiness frontend did not verify; exact Nanit watchdog predecessor restored") from exc
    if refresh is None:
        return "Gallery readiness and nursery alerts verified; kiosk refresh deferred."
    try:
        refreshed = bool(refresh())
    except Exception:
        refreshed = False
    return "Gallery readiness and nursery alerts frontend verified. No Core restart required. Kiosk refresh " + ("accepted." if refreshed else "unconfirmed.")

def rollback(resource):
    phase, backup = effective(resource)
    if phase != "installed" or not backup:
        raise ValueError("No verified Gallery readiness frontend installation to roll back")
    try:
        assets.restore(backup, resource)
        if effective(resource)[0] != "new":
            raise ValueError("Nanit watchdog predecessor did not verify after rollback")
    except assets.AssetError as exc:
        raise ValueError(str(exc)) from exc
    return "Previous Nanit watchdog frontend restored."
