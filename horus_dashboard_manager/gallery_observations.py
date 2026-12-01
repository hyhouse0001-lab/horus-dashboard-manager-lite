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
    return bool(re.fullmatch(r"/local/horus/curated-gallery/(?:aic|cma|met)-[0-9]{1,20}\.jpg",key))

def read():
    if PATH.is_symlink(): raise ValueError("unsafe gallery ledger")
    if not PATH.exists(): return {}
    if PATH.stat().st_size>250000: raise ValueError("gallery ledger exceeds bound")
    data=json.loads(PATH.read_text())
    if not isinstance(data,dict): raise ValueError("invalid gallery ledger")
    return data

def record(data):
    key, outcome, at = data.get("key"),data.get("outcome"),data.get("at")
    if data.get("version")!=1 or not valid_key(key) or outcome not in ("displayed","failed") or type(at) is not int or abs(time.time()*1000-at)>300000:
        return False
    with LOCK:
        rows=read()
        if key not in rows and len(rows)>=250: return False
        row=rows.get(key,{"displays":0,"failures":0})
        if at<=row.get("last_observed",0): return False
        row["last_observed"]=at
        if outcome=="displayed":
            row["displays"]+=1;row["last_displayed"]=at;row["retry_pending"]=False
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

def worker():
    from websockets.sync.client import connect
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
                while True:
                    try: message=json.loads(ws.recv(timeout=30))
                    except TimeoutError: continue
                    event=message.get("event",{})
                    if event.get("event_type")==EVENT:
                        try: record(event.get("data",{}))
                        except (ValueError,TypeError,OSError,KeyError): LOG.warning("Gallery observation not recorded")
        except Exception as exc:
            LOG.warning("Gallery observation listener unavailable: %s",type(exc).__name__)
            time.sleep(10)

def start():
    threading.Thread(target=worker,name="horus-gallery-observations",daemon=True).start()
