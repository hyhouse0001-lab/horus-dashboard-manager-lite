"""Approval-gated pinned Living Gallery & Ambient Security frontend upgrade."""
from pathlib import Path
import json
import logging
import threading
import time
import asset_manager as assets
import camera_reliability_workflow as core_api

STATE=Path("/data/horus-ambient-intelligence.json")
ASSET={"ref":"2d2ab8e34b50b783c32eb5c25364346814f448e8","files":[{"path":"horus-security-kiosk.js","size":320824,"sha256":"c161d3b318259f69bc44907d4e0580e94841e7b50eeffa00fbdadb6da84e53a8","register":True}]}
PRIOR="7a791a15f037e3206ce48f5ef82a23feaf96484bc32c0a9a2ea7a8df4b21425e"
LOG=logging.getLogger("horus-ambient-intelligence")
_worker=None

def status():
    if STATE.is_symlink(): raise ValueError("unsafe ambient journal")
    if not STATE.exists(): return {"phase":"new"}
    row=json.loads(STATE.read_text())
    if not isinstance(row,dict) or "phase" not in row: raise ValueError("invalid ambient journal")
    return row

def save(row):
    assets.atomic(STATE,assets.canonical(row),0o600)

def approve(fetch,resource,refresh,lock):
    if status()["phase"] not in ("new","rolled_back") or assets.pending():
        raise ValueError("Existing ambient transaction or unfinished asset journal; inspect status")
    if not core_api.version_ready("1.2.4"):
        raise ValueError("Expected running Camera Reliability 1.2.4")
    plan=assets.plan(ASSET,resource)
    old={"url":"/local/horus/horus-security-kiosk.js?v="+PRIOR[:16],"type":"module"}
    if plan[0]["before"]!=PRIOR or not assets.same(plan[0]["old"],old):
        raise ValueError("Expected exact Living Gallery 0.3.36 resource; no changes made")
    assets.fetch_bytes(ASSET["files"][0],ASSET["ref"],fetch)
    core_api.verify_config()
    row={"phase":"preparing"}
    save(row)
    try:
        row["asset_backup"]=assets.install(ASSET,assets.digest(assets.canonical(plan)),fetch,resource,{"operation":"ambient_intelligence"})
        save(row)
        assets.finish(row["asset_backup"])
        assets.verify(ASSET,resource)
    except Exception:
        row["phase"]="activation_blocked";save(row);raise
    row["phase"]="restart_requested"
    row["restart_requested_at"]=time.time()
    save(row)
    try:
        core_api.core("services/homeassistant/restart","POST")
        row["restart_acknowledged"]=True
    except Exception:
        row["restart_acknowledged"]=False
        LOG.warning("Core restart acknowledgement unavailable; never repeat automatically")
    save(row)
    return resume(resource,refresh,lock)

def wait_ready(resource,refresh,lock):
    time.sleep(15)
    until=time.monotonic()+240
    while time.monotonic()<until:
        if core_api.version_ready("1.2.4"):
            with lock:
                row=status()
                if row["phase"]!="restart_requested": return
                try:
                    assets.verify(ASSET,resource)
                except Exception:
                    row["phase"]="verification_blocked";save(row);return
                row["phase"]="installed"
                row["runtime_verified_at"]=time.time()
                try: row["kiosk_refresh_accepted"]=bool(refresh())
                except Exception: row["kiosk_refresh_accepted"]=False
                save(row)
            return
        time.sleep(3)
    LOG.warning("Ambient runtime verification pending; Resume verification does not restart")

def resume(resource,refresh,lock):
    global _worker
    if status()["phase"]!="restart_requested": raise ValueError("No pending ambient restart verification")
    if _worker is None or not _worker.is_alive():
        _worker=threading.Thread(target=wait_ready,args=(resource,refresh,lock),name="ambient-verify",daemon=True)
        _worker.start()
    return "Verified asset installed; checking Core readiness. Restart is not repeated."

def rollback(resource):
    row=status()
    if row["phase"] not in ("installed","verification_blocked","activation_blocked") or not row.get("asset_backup") or assets.pending():
        raise ValueError("No safe rollback; inspect current asset journal")
    if _worker is not None and _worker.is_alive(): raise ValueError("Verification active")
    assets.check_restore(row["asset_backup"],resource)
    assets.restore(row["asset_backup"],resource)
    row["phase"]="rolled_back";save(row)
    return "Previous Living Gallery resource restored."
