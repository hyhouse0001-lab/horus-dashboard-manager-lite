"""Approval-gated, independently reversible Nanit native watchdog reporting frontend.

The existing asset_manager journal is the sole durable transaction record.
No duplicate deployment journal, camera stream, or Home Assistant restart.
"""
from pathlib import Path
import asset_manager as assets

ASSET = {"ref": "ea55204bf8e4f208f4da9748344114386ae4fce2", "files": [{
    "path": "horus-security-kiosk.js", "size": 361048,
    "sha256": "43611ffd461d71966640fe7bebc0f7fe486f9864f1232ad2e4765c3132ae46e9", "register": True}]}
PRIOR = "9d44b595f1559c39b417317bd74a74fd68e5fdb0f9bcd30cc8cd9f69865ab26a"
PRIOR_RESOURCE = {"url": "/local/horus/horus-security-kiosk.js?v=" + PRIOR[:16], "type": "module"}
OPERATION = "nanit_watchdog_frontend"
RELEASE_ID = "nanit-watchdog-1.0.0@" + ASSET["ref"]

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
            raise ValueError("Nanit watchdog frontend asset has no matching completed installation journal")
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
            return "Nanit native watchdog reporting frontend already verified; no changes made."
        if phase != "new" or prerequisite() is not True:
            raise ValueError("Verify the exact Manual Gallery predecessor before applying Nanit watchdog frontend")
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
                raise ValueError("Nanit watchdog frontend install interrupted; use Recover assets or inspect journal") from exc
            raise ValueError("Nanit watchdog frontend did not verify; exact Manual Gallery predecessor restored") from exc
    try:
        refreshed = bool(refresh())
    except Exception:
        refreshed = False
    return "Nanit native watchdog reporting frontend verified. No Core restart required. Kiosk refresh " + ("accepted." if refreshed else "unconfirmed.")

def rollback(resource):
    phase, backup = effective(resource)
    if phase != "installed" or not backup:
        raise ValueError("No verified Nanit watchdog frontend installation to roll back")
    try:
        assets.restore(backup, resource)
        if effective(resource)[0] != "new":
            raise ValueError("Manual Gallery predecessor did not verify after rollback")
    except assets.AssetError as exc:
        raise ValueError(str(exc)) from exc
    return "Previous Manual Gallery frontend restored."
