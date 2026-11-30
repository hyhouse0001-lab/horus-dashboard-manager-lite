"""Fixed camera reliability transaction. No restart on import, resume, or polling."""
import json
import os
import time
import threading
import logging
from pathlib import Path
from urllib.request import Request, urlopen
import asset_manager as assets
import camera_reliability_install as native

STATE = Path("/data/horus-camera-reliability-124.json")
ASSET = {"ref":"8531be8aff71ea2901b523d52da341e63a65c02c","files":[{"path":"horus-security-kiosk.js","size":312147,"sha256":"34d4febe4aa1855bd9383664b5a72dce1ae9e2273e5b32337715cdbfb6a19163","register":True}]}
PRIOR = "4cb487fdc373c36e089e6ddb37217649a215bdcf65e9b057fb894bda79538586"
SENSOR = "states/sensor.horus_watchdog_blink_recovery"
LOG = logging.getLogger(__name__)
_worker = None

def status():
    if STATE.is_symlink():
        raise ValueError("Unsafe camera transaction state path")
    if not STATE.exists():
        return {"phase":"new"}
    obj = json.loads(STATE.read_text())
    if not isinstance(obj,dict) or "phase" not in obj:
        raise ValueError("Invalid camera transaction journal")
    return obj

def save(record):
    assets.atomic(STATE, assets.canonical(record), 0o600)

def core(path, method="GET"):
    if (path, method) not in {(SENSOR,"GET"),("config","GET"),("config/core/check_config","POST"),("services/homeassistant/restart","POST")}:
        raise ValueError("Unsupported Core operation")
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        raise ValueError("Supervisor token unavailable")
    req = Request("http://supervisor/core/api/"+path, method=method,
                  data=b"{}" if method=="POST" else None,
                  headers={"Authorization":"Bearer "+token,"Content-Type":"application/json"})
    with urlopen(req, timeout=15 if method=="GET" else 45) as response:
        return json.loads(response.read(100000))

def version_ready(version):
    try:
        cfg, sensor = core("config"), core(SENSOR)
        return (cfg.get("state")=="RUNNING" and sensor.get("state") not in (None,"unknown","unavailable")
                and sensor.get("attributes",{}).get("component_version")==version)
    except Exception:
        return False

def prior_plan(resource):
    plan = assets.plan(ASSET,resource)
    entry = plan[0]
    expected = {"url":"/local/horus/horus-security-kiosk.js?v="+PRIOR[:16],"type":"module"}
    if entry["before"]!=PRIOR or not assets.same(entry["old"],expected):
        raise ValueError("Expected exact previous dashboard asset and versioned resource")
    return assets.digest(assets.canonical(plan))

def verify_config():
    if core("config/core/check_config","POST").get("result")!="valid":
        raise ValueError("Core configuration did not validate; restart not requested")

def wait_and_activate(fetch, resource, refresh, lock):
    deadline = time.monotonic()+240
    while time.monotonic()<deadline:
        with lock:
            record = status()
            phase = record["phase"]
            if phase not in ("restart_requested","rollback_requested"):
                return
            target = "1.2.4" if phase=="restart_requested" else "1.2.3"
            if version_ready(target):
                try:
                    if phase=="restart_requested":
                        # The native running version must match before touching any frontend asset.
                        if assets.plan_hash(ASSET,resource)!=record["plan"]:
                            raise ValueError("Dashboard asset changed since approval")
                        journal = assets.install(ASSET,record["plan"],fetch,resource,
                                                 {"operation":"camera_reliability_124"})
                        record["asset_backup"] = journal
                        save(record)
                        assets.finish(journal)
                        assets.verify(ASSET,resource)
                    elif record.get("asset_backup"):
                        assets.restore(record["asset_backup"],resource)
                    record["phase"] = "installed" if phase=="restart_requested" else "rolled_back"
                    save(record)
                    try:
                        record["kiosk_refresh_accepted"] = bool(refresh())
                    except Exception:
                        record["kiosk_refresh_accepted"] = False
                    save(record)
                except Exception:
                    LOG.exception("Camera asset activation blocked; inspect transaction and backup")
                    record["phase"] = "activation_blocked"
                    save(record)
                return
        time.sleep(3)
    LOG.warning("Camera transaction awaiting exact runtime version; use Resume verification; no additional restart sent")

def resume(fetch, resource, refresh, lock):
    global _worker
    if status()["phase"] not in ("restart_requested","rollback_requested"):
        raise ValueError("No resumable restart verification")
    if _worker is None or not _worker.is_alive():
        _worker=threading.Thread(target=wait_and_activate,args=(fetch,resource,refresh,lock),
                                 name="camera-reliability-verify",daemon=True)
        _worker.start()
    return "Verification running; no new restart requested."

def request_restart(record, fetch, resource, refresh, lock):
    # Record the intent BEFORE sending the fixed action. Never repeat it on resume.
    save(record)
    try:
        core("services/homeassistant/restart","POST")
    except Exception:
        LOG.warning("Core restart acknowledgement unavailable; verification still required")
    return resume(fetch,resource,refresh,lock)

def approve(fetch,resource,refresh,lock):
    if status()["phase"]!="new":
        raise ValueError("Camera update already started; use status/resume or rollback")
    if not version_ready("1.2.3") or assets.pending():
        raise ValueError("Expected running native 1.2.3 and no unfinished asset transaction")
    plan=prior_plan(resource)
    assets.fetch_bytes(ASSET["files"][0],ASSET["ref"],fetch)
    record={"phase":"preparing","plan":plan}
    save(record)
    try:
        native.stage(fetch)
        verify_config()
    except Exception:
        record["phase"]="staging_blocked"
        save(record)
        raise
    record["phase"]="restart_requested"
    return request_restart(record,fetch,resource,refresh,lock)

def rollback(fetch,resource,refresh,lock):
    record=status()
    if record["phase"] not in ("installed","staging_blocked","activation_blocked","restart_requested","preparing"):
        raise ValueError("No rollback available")
    if _worker is not None and _worker.is_alive():
        raise ValueError("Verification is active; no concurrent rollback")
    if assets.pending():
        raise ValueError("Unfinished asset journal requires inspection before rollback")
    if record.get("asset_backup"):
        assets.check_restore(record["asset_backup"],resource)
    # Native unstage validates exact bytes and refuses concurrent edits.
    native.unstage()
    verify_config()
    record["phase"]="rollback_requested"
    return request_restart(record,fetch,resource,refresh,lock)
