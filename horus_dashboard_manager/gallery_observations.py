"""Bounded passive gallery observations. Never sends commands to HA."""
import json
import logging
import os
import re
import time
import threading
from pathlib import Path
import asset_manager as assets
import gallery_import

PATH=Path("/data/horus-gallery-display-ledger.json")
LOCK=threading.Lock()
LOG=logging.getLogger("horus-gallery-observations")
EVENT="horus_gallery_observation"
ORIGINALS={"/local/"+name:sha[:10] for name,sha in gallery_import.EXPECTED.items()}

def valid_key(key):
    if not isinstance(key,str) or len(key)>250: return False
    base,sep,version=key.partition("?v=")
    if base in ORIGINALS: return sep=="?v=" and version==ORIGINALS[base]
    return bool(re.fullmatch(r"/local/horus/curated-gallery/(?:aic|cma|met)-[0-9]{1,20}\.jpg",key) or re.fullmatch(r"/local/living-gallery/manual/[a-f0-9]{64}\.webp",key))

def read():
    if PATH.is_symlink(): raise ValueError("unsafe gallery ledger")
    if not PATH.exists(): return {}
    if PATH.stat().st_size>250000: raise ValueError("gallery ledger exceeds bound")
    data=json.loads(PATH.read_text())
    if not isinstance(data,dict): raise ValueError("invalid gallery ledger")
    return data

def record(data):
    """Count one showing per exposure. Version 2 events carry an exposure id (artwork key + the time
    that showing began) and are queued by the kiosk until acknowledged, so the same showing may arrive
    more than once (kiosk refresh, reconnect, retry): duplicates are acknowledged without counting."""
    key, outcome, at, version = data.get("key"),data.get("outcome"),data.get("at"),data.get("version")
    exposure=data.get("exposure")
    if version not in (1,2) or not valid_key(key) or outcome not in ("displayed","failed") or type(at) is not int:
        return False
    nowms=time.time()*1000
    if at>nowms+300000 or nowms-at>(7*86400000 if version==2 else 300000): return False
    if version==2 and not (isinstance(exposure,str) and exposure.startswith(key+"@") and len(exposure)<=280): return False
    with LOCK:
        rows=read()
        if key not in rows and len(rows)>=250: return False
        row=rows.get(key,{"displays":0,"failures":0})
        if version==2:
            seen=row.setdefault("exposures",[])
            if outcome=="displayed" and exposure in seen: return True
        elif at<=row.get("last_observed",0): return False
        row["last_observed"]=max(at,row.get("last_observed",0))
        if outcome=="displayed":
            row["displays"]+=1;row["last_displayed"]=max(at,row.get("last_displayed",0));row["retry_pending"]=False
            if version==2: row["exposures"]=(row["exposures"]+[exposure])[-6:]
        else:
            row["failures"]+=1;row["last_failure"]=at;row["retry_pending"]=True
        rows[key]=row
        assets.atomic(PATH,json.dumps(rows,sort_keys=True).encode(),0o600)
    return True

def forget(keys):
    """Drop retired works from the ledger so its 250-key bound never blocks their replacements."""
    keys=set(keys)
    with LOCK:
        rows=read()
        if not keys.intersection(rows): return 0
        n=0
        for k in list(rows):
            if k in keys: del rows[k];n+=1
        assets.atomic(PATH,json.dumps(rows,sort_keys=True).encode(),0o600)
    return n

def prune(active):
    """Drop rows for curated works no longer in the catalog (retired history keeps their counts).
    Originals are never pruned."""
    with LOCK:
        rows=read()
        drop=[k for k in rows if k.startswith("/local/horus/curated-gallery/") and k not in active]
        if not drop: return 0
        for k in drop: del rows[k]
        assets.atomic(PATH,json.dumps(rows,sort_keys=True).encode(),0o600)
    return len(drop)

def backoff(failures):
    """Reconnect delay: 10 s doubling to five minutes."""
    return min(300, 10 * 2 ** max(0, min(5, failures - 1)))

class Reporter:
    """First failure and state transitions are logged; repeats are counted and summarised."""
    def __init__(self, window=600, clock=time.monotonic, log=None):
        self.window, self.clock, self.rows, self.log = window, clock, {}, log or LOG
    def report(self, key, message, *args):
        now = self.clock()
        row = self.rows.get(key)
        if row is None or now - row[0] >= self.window:
            suppressed = row[1] if row else 0
            self.rows[key] = [now, 0]
            self.log.warning(message + (" (%d similar suppressed)" % suppressed if suppressed else ""), *args)
            return True
        row[1] += 1
        return False
    def clear(self, key, message):
        if self.rows.pop(key, None) is not None:
            self.log.info(message)

def worker():
    from websockets.sync.client import connect
    reporter = Reporter()
    failures = 0
    while True:
        try:
            token=os.environ.get("SUPERVISOR_TOKEN")
            if not token: raise ValueError("supervisor token unavailable")
            with connect("ws://supervisor/core/websocket",additional_headers={"Authorization":"Bearer "+token},open_timeout=8,close_timeout=3,max_size=100000) as ws:
                if json.loads(ws.recv(timeout=8)).get("type")!="auth_required": raise ValueError("unexpected challenge")
                ws.send(json.dumps({"type":"auth","access_token":token}))
                if json.loads(ws.recv(timeout=8)).get("type")!="auth_ok": raise ValueError("auth failed")
                ws.send(json.dumps({"id":1,"type":"subscribe_events","event_type":EVENT}))
                if not json.loads(ws.recv(timeout=8)).get("success"): raise ValueError("subscription failed")
                failures = 0
                reporter.clear("listener", "Gallery observation listener reconnected")
                while True:
                    try: message=json.loads(ws.recv(timeout=30))
                    except TimeoutError: continue
                    event=message.get("event",{})
                    if event.get("event_type")==EVENT:
                        try: record(event.get("data",{}))
                        except (ValueError,TypeError,OSError,KeyError): reporter.report("record", "Gallery observation not recorded")
        except Exception as exc:
            failures += 1
            reporter.report("listener", "Gallery observation listener unavailable: %s", type(exc).__name__)
            time.sleep(backoff(failures))

def start():
    threading.Thread(target=worker,name="horus-gallery-observations",daemon=True).start()
