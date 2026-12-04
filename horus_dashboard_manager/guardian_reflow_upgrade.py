"""Approval-gated, independently reversible GUARDIAN Reflow frontend.

The existing asset_manager journal is the sole durable transaction record.
No duplicate deployment journal, camera stream, or Home Assistant restart.
"""
from pathlib import Path
import asset_manager as assets

ASSET = {"ref": "8200f7a87d5cff9519ce81160b717dff5d4378c3", "files": [{
    "path": "horus-security-kiosk.js", "size": 412383,
    "sha256": "1ffe89a4b40749e45e27f289256e9c50b9cdfae8814d32e8a46d1e5542efd5c6", "register": True}]}
PRIOR = "19a5caa240ec34e44cbfb8d421944ebadf51ff463d4acdad3a5e5ed55bfd735e"
PRIOR_RESOURCE = {"url": "/local/horus/horus-security-kiosk.js?v=" + PRIOR[:16], "type": "module"}
OPERATION = "guardian_reflow_upgrade"
RELEASE_ID = "guardian-reflow-1.0.0@" + ASSET["ref"]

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
            raise ValueError("GUARDIAN Reflow asset has no matching completed installation journal")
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
            return "GUARDIAN Reflow frontend already verified; no changes made."
        if phase != "new" or prerequisite() is not True:
            raise ValueError("Verify the exact SENTINEL Standby.1 predecessor before applying GUARDIAN Reflow")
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
                raise ValueError("GUARDIAN Reflow install interrupted; use Recover assets or inspect journal") from exc
            raise ValueError("GUARDIAN Reflow did not verify; exact SENTINEL predecessor restored") from exc
    try:
        refreshed = bool(refresh())
    except Exception:
        refreshed = False
    return "GUARDIAN Reflow frontend verified. No Core restart required. Kiosk refresh " + ("accepted." if refreshed else "unconfirmed.")

def rollback(resource):
    phase, backup = effective(resource)
    if phase != "installed" or not backup:
        raise ValueError("No verified GUARDIAN Reflow installation to roll back")
    try:
        assets.restore(backup, resource)
        if effective(resource)[0] != "new":
            raise ValueError("SENTINEL predecessor did not verify after rollback")
    except assets.AssetError as exc:
        raise ValueError(str(exc)) from exc
    return "Previous SENTINEL Standby.1 frontend restored."
