"""Approval-gated, independently reversible camera presentation frontend (camui.1).

Frontend-only successor of the installed PROJECT VERITAS release:
  veritas.1 (sha256 9bf91f4e) -> veritas.1-dotonly.1-camui.1
Dot-only compact thumbnails, names centred under their footage through GUARDIAN
drop-off/restore, and the Blink Live Cameras selector in the Ring/Routine control family.

The existing asset_manager journal is the sole durable transaction record. No native
files, camera streams, configuration.yaml or Home Assistant restart are touched. VERITAS
native components must be installed exactly; rollback restores the VERITAS frontend so the
VERITAS rollback path stays available afterwards.
"""
from pathlib import Path
import asset_manager as assets
import household_watchdogs_install as hw
import veritas_install as veritas

ASSET = {"ref": "53d0ca6882f3f87fdb9ee8154954369058deef35", "files": [{
    "path": "horus-security-kiosk.js", "size": 432013,
    "sha256": "8fef4f7295e48685bd7fc50bbca01361eea639b3845df58997620c3a53ef14e6", "register": True}]}
PRIOR = veritas.ASSET["files"][0]["sha256"]
PRIOR_RESOURCE = {"url": "/local/horus/horus-security-kiosk.js?v=" + PRIOR[:16], "type": "module"}
OPERATION = "camera_presentation_upgrade"
RELEASE_ID = "camera-presentation-1.0.0@" + ASSET["ref"]


def veritas_native_intact(root=Path("/homeassistant"), backup=None):
    """VERITAS native files and its rollback snapshot still verify exactly (read-only)."""
    backup = Path(veritas.BACKUP if backup is None else backup)
    try:
        return (veritas.native_state(root, backup) == "after"
                and hw.installed_matches(backup / hw.BLINK, veritas.BLINK_BEFORE))
    except (ValueError, OSError):
        return False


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
            raise ValueError("Camera presentation asset has no matching completed installation journal")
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
            return "Camera presentation frontend already verified; no changes made."
        if phase != "new" or prerequisite() is not True:
            raise ValueError("Verify the exact PROJECT VERITAS predecessor before applying the camera presentation update")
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
                raise ValueError("Camera presentation install interrupted; use Recover assets or inspect journal") from exc
            raise ValueError("Camera presentation did not verify; exact VERITAS frontend restored") from exc
    try:
        refreshed = bool(refresh())
    except Exception:
        refreshed = False
    return "Camera presentation frontend verified. No Core restart required. Kiosk refresh " + ("accepted." if refreshed else "unconfirmed.")


def rollback(resource):
    phase, backup = effective(resource)
    if phase != "installed" or not backup:
        raise ValueError("No verified camera presentation installation to roll back")
    try:
        assets.restore(backup, resource)
        if effective(resource)[0] != "new":
            raise ValueError("VERITAS frontend did not verify after rollback")
    except assets.AssetError as exc:
        raise ValueError(str(exc)) from exc
    return "Previous PROJECT VERITAS frontend restored."
