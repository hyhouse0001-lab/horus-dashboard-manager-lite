"""Approval-gated asset-only Living Gallery upgrade; no Core restart."""
from pathlib import Path
import json
import asset_manager as assets

STATE=Path("/data/horus-gallery-upgrade.json")
ASSET={"ref":"aed900463388713bf04a0d75593809de4e9d255d","files":[{"path":"horus-security-kiosk.js","size":314441,"sha256":"7a791a15f037e3206ce48f5ef82a23feaf96484bc32c0a9a2ea7a8df4b21425e","register":True}]}
PRIOR="34d4febe4aa1855bd9383664b5a72dce1ae9e2273e5b32337715cdbfb6a19163"

def status():
    if STATE.is_symlink(): raise ValueError("Unsafe gallery upgrade journal")
    return json.loads(STATE.read_text()) if STATE.exists() else {"phase":"new"}

def save(row):
    assets.atomic(STATE,assets.canonical(row),0o600)

def apply(fetch,resource):
    if status()["phase"] not in ("new","rolled_back") or assets.pending():
        raise ValueError("Gallery update already started or unfinished asset transaction")
    plan=assets.plan(ASSET,resource)
    old={"url":"/local/horus/horus-security-kiosk.js?v="+PRIOR[:16],"type":"module"}
    if plan[0]["before"]!=PRIOR or not assets.same(plan[0]["old"],old):
        raise ValueError("Expected exact Camera Reliability dashboard baseline; no changes made")
    save({"phase":"preparing"})
    try:
        backup=assets.install(ASSET,assets.digest(assets.canonical(plan)),fetch,resource,{"operation":"gallery_observability"})
        save({"phase":"installed","asset_backup":backup})
        assets.finish(backup)
        assets.verify(ASSET,resource)
    except Exception:
        raise
    return "Gallery resource installed and verified. No Core restart required."

def rollback(resource):
    row=status()
    if row.get("phase")!="installed" or assets.pending(): raise ValueError("No safe gallery rollback available")
    assets.verify(ASSET,resource)
    assets.restore(row["asset_backup"],resource)
    save({"phase":"rolled_back","asset_backup":row["asset_backup"]})
    return "Previous camera dashboard resource restored."
