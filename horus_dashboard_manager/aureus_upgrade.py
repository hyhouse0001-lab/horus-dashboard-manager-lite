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
ASSET = {"ref": "489c52093894ec40c8c830731302eefcf23faeaf", "files": [{"path": "horus-security-kiosk.js", "size": 352432,
         "sha256": "7a1fcfd631e1238138ea1d8511c59985c5a98f2fab4944986853211e0edb6b85", "register": True}]}
PRIOR = "edbae3cced719f1fac7c9977dd6105ea6b6d6be97bdd823da9db007ca4bbcd00"  # Continuous Camera 1.2.5
PRIOR_RESOURCE = {"url": "/local/horus/horus-security-kiosk.js?v=" + PRIOR[:16], "type": "module"}
RELEASE_ID = "aureus-frontend-1.0.4@" + ASSET["ref"]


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


def _journal():
    """Latest asset-journal record written for this exact AUREUS asset, or (None, None)."""
    best = (None, None, -1.0)
    for path in assets.JOURNALS.glob("*.json"):
        try:
            record = assets.load(path.stem)
            item = record["entries"][0]["item"]
            if (record.get("context", {}).get("operation") == "aureus_frontend"
                    and item["path"] == ASSET["files"][0]["path"] and item["sha256"] == ASSET["files"][0]["sha256"]):
                mtime = path.stat().st_mtime
                if mtime > best[2]:
                    best = (path.stem, record, mtime)
        except (OSError, ValueError, KeyError, IndexError, TypeError, assets.AssetError):
            continue
    return best[0], best[1]


def _live(resource):
    entry = assets.plan(ASSET, resource)[0]
    if entry["before"] == ASSET["files"][0]["sha256"] and assets.same(entry["old"], entry["new"]):
        return "aureus"
    if entry["before"] == PRIOR and assets.same(entry["old"], PRIOR_RESOURCE):
        return "prior"
    return "other"


def effective(resource):
    """Read-only reconciliation of the stored phase with the live asset and asset journal.

    Returns (phase, backup) where phase is "installed", "new", "rolled_back" or "recovering".
    Raises ValueError when the live state matches neither the candidate nor the exact prior.
    Never writes: an interrupted transaction is reported, not repaired, here.
    """
    row = status()
    phase = row["phase"]
    if assets.pending():
        return "recovering", row.get("asset_backup")
    live = _live(resource)
    if phase == "installed":
        if live != "aureus":
            raise ValueError("AUREUS recorded as installed but the live asset differs; inspect")
        return "installed", row.get("asset_backup")
    if phase in ("preparing", "activation_blocked"):
        if live == "aureus":
            name, record = _journal()
            if name and record.get("status") == "installed":
                return "installed", row.get("asset_backup") or name
            raise ValueError("AUREUS asset present without a completed journal; inspect")
        if live == "prior":
            return "new", None
        raise ValueError("Interrupted AUREUS transaction left an unexpected asset; inspect")
    if phase in ("new", "rolled_back") and live == "prior":
        return phase, row.get("asset_backup")
    if phase in ("new", "rolled_back"):
        raise ValueError("Expected the exact Continuous Camera frontend; no changes made")
    raise ValueError("AUREUS state requires inspection")


def applied(resource):
    """True only with a verified install; False only for the exact known prior state; otherwise raise."""
    phase, _ = effective(resource)
    if phase == "installed":
        assets.verify(ASSET, resource)
        return True
    if phase in ("new", "rolled_back"):
        return False
    raise ValueError("AUREUS asset transaction is recovering; use Recover assets, then reopen")


def approve(fetch, resource, refresh, lock, prerequisite=lambda: True):
    with lock:
        phase, backup = effective(resource)
        if phase == "installed":
            # Completed before an interruption; persist the outcome, never reinstall.
            save({"phase": "installed", "asset_backup": backup, "verified_at": time.time(), "recovered": True})
            return "AUREUS frontend was already installed and verified; status recorded. No changes made."
        if phase == "recovering":
            raise ValueError("Unfinished asset journal; run Recover assets first; no changes made")
        if prerequisite() is not True:
            raise ValueError("Continuous Camera Intelligence must be verified complete before AUREUS; no changes made")
        plan = assets.plan(ASSET, resource)
        if plan[0]["before"] != PRIOR or not assets.same(plan[0]["old"], PRIOR_RESOURCE):
            raise ValueError("Expected the exact Continuous Camera frontend; no changes made")
        try:
            assets.fetch_bytes(ASSET["files"][0], ASSET["ref"], fetch)
        except assets.AssetError as exc:
            raise ValueError(str(exc)) from exc
        save({"phase": "preparing", "started_at": time.time()})
        try:
            # install() restores the previous asset itself if its own write/verify fails.
            backup = assets.install(ASSET, assets.digest(assets.canonical(plan)), fetch, resource, {"operation": "aureus_frontend"})
        except Exception as exc:
            save({"phase": "new", "last_error": type(exc).__name__})
            raise ValueError("AUREUS install did not verify; previous asset kept") from exc
        save({"phase": "preparing", "started_at": time.time(), "asset_backup": backup})
        try:
            assets.finish(backup)
            assets.verify(ASSET, resource)
        except Exception as exc:
            try:
                assets.restore(backup, resource)
                save({"phase": "new", "last_error": type(exc).__name__})
                message = "AUREUS did not verify after install; previous Continuous Camera asset restored"
            except Exception:
                save({"phase": "activation_blocked", "asset_backup": backup, "error": type(exc).__name__})
                message = "AUREUS did not verify and automatic restore failed; use Recover assets or Restore previous Security page"
            raise ValueError(message) from exc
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
    phase, backup = effective(resource)
    if phase != "installed" or not backup:
        raise ValueError("No safe AUREUS rollback; inspect current asset journal")
    try:
        assets.check_restore(backup, resource)
        assets.restore(backup, resource)
    except assets.AssetError as exc:
        raise ValueError(str(exc)) from exc
    save({"phase": "rolled_back", "asset_backup": backup, "rolled_back_at": time.time()})
    return "Previous Continuous Camera frontend restored."
