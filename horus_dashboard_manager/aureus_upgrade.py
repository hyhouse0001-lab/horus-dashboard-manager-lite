"""Project AUREUS: approval-gated, pinned frontend asset upgrade (no Core restart).

Replaces exactly one Lovelace module, /local/horus/horus-security-kiosk.js, from the
Continuous Camera Intelligence 1.2.5 build (sha256 edbae3cc…) to the AUREUS build
(Security page redesign, camera Lights/Sirens, dashboard-wide uniformity). It runs only
after Continuous Camera has been verified complete; it never interrupts that transaction.
Frontend-only: no Home Assistant configuration, integration, dashboard JSON or
automation is changed, so no Core restart is requested. After a verified install the
existing owner-approved kiosk cache-clear/start-URL refresh is requested once.
"""
from pathlib import Path
import json
import time
import asset_manager as assets

STATE = Path("/data/horus-aureus-frontend.json")
SOURCE_BRANCH = "feat/aureus-security-20261201"
ASSET = {"ref": "b1605fa350c4bd746d41ece02a294fb540626fd8", "files": [{"path": "horus-security-kiosk.js", "size": 350391,
         "sha256": "722fb010e9ab55cb5894365b9b0c88bf9576d05050b1bea6f067e693ccef2de8", "register": True}]}
PRIOR = "edbae3cced719f1fac7c9977dd6105ea6b6d6be97bdd823da9db007ca4bbcd00"  # Continuous Camera 1.2.5
PRIOR_RESOURCE = {"url": "/local/horus/horus-security-kiosk.js?v=" + PRIOR[:16], "type": "module"}
RELEASE_ID = "aureus-frontend-1.0.1@" + ASSET["ref"]


def status():
    if STATE.is_symlink():
        raise ValueError("Unsafe AUREUS journal")
    if not STATE.exists():
        return {"phase": "new"}
    row = json.loads(STATE.read_text())
    if not isinstance(row, dict) or "phase" not in row:
        raise ValueError("Invalid AUREUS journal")
    return row


def save(row):
    assets.atomic(STATE, assets.canonical(row), 0o600)


def applied(resource):
    """True only with a verified install; False only for the exact known prior state; otherwise raise."""
    phase = status()["phase"]
    if phase == "installed":
        assets.verify(ASSET, resource)
        return True
    if phase in ("new", "rolled_back"):
        entry = assets.plan(ASSET, resource)[0]
        if entry["before"] == PRIOR and assets.same(entry["old"], PRIOR_RESOURCE):
            return False
    raise ValueError("AUREUS state requires inspection")


def approve(fetch, resource, refresh, lock, prerequisite=lambda: True):
    with lock:
        if prerequisite() is not True:
            raise ValueError("Continuous Camera Intelligence must be verified complete before AUREUS; no changes made")
        if status()["phase"] not in ("new", "rolled_back") or assets.pending():
            raise ValueError("Existing AUREUS transaction or unfinished asset journal; inspect status")
        plan = assets.plan(ASSET, resource)
        if plan[0]["before"] != PRIOR or not assets.same(plan[0]["old"], PRIOR_RESOURCE):
            raise ValueError("Expected the exact Continuous Camera frontend; no changes made")
        try:
            assets.fetch_bytes(ASSET["files"][0], ASSET["ref"], fetch)
        except assets.AssetError as exc:
            raise ValueError(str(exc)) from exc
        save({"phase": "preparing", "started_at": time.time()})
        try:
            backup = assets.install(ASSET, assets.digest(assets.canonical(plan)), fetch, resource, {"operation": "aureus_frontend"})
            assets.finish(backup)
            assets.verify(ASSET, resource)
        except Exception as exc:
            save({"phase": "activation_blocked", "error": type(exc).__name__})
            raise ValueError("AUREUS install did not verify; previous asset restored by the asset journal") from exc
        row = {"phase": "installed", "asset_backup": backup, "verified_at": time.time()}
        save(row)
    try:
        row["kiosk_refresh_accepted"] = bool(refresh())
    except Exception:
        row["kiosk_refresh_accepted"] = False
    with lock:
        save(row)
    return ("AUREUS frontend verified (sha256 " + ASSET["files"][0]["sha256"][:16] + "). No Core restart required. Kiosk refresh "
            + ("accepted." if row["kiosk_refresh_accepted"] else "unconfirmed; reload the kiosk manually if it still shows the previous Security page."))


def rollback(resource):
    row = status()
    if row["phase"] != "installed" or not row.get("asset_backup") or assets.pending():
        raise ValueError("No safe AUREUS rollback; inspect current asset journal")
    try:
        assets.check_restore(row["asset_backup"], resource)
        assets.restore(row["asset_backup"], resource)
    except assets.AssetError as exc:
        raise ValueError(str(exc)) from exc
    save({"phase": "rolled_back", "asset_backup": row["asset_backup"], "rolled_back_at": time.time()})
    return "Previous Continuous Camera frontend restored."
