"""Opt-in, single-owner Nanit configuration guard; no camera commands or relay restart loop."""
import json
import logging
import os
import threading
import time
from pathlib import Path

LOG = logging.getLogger("horus.nanit_ownership")
ORIGINAL = "camera.herus_room_herus_nanit_camera"
RELAY = "camera.bedroom_heru_trial"
INTERVAL = 300
OPTIONS = Path("/data/options.json")

def enabled():
    try:
        return json.loads(OPTIONS.read_text()).get("nanit_ownership_guard") is True
    except (OSError, ValueError, AttributeError):
        return False

def enforce(request):
    """Check ownership before touching the exact original camera. Never enable an entity."""
    original = request("config/entity_registry/get", ORIGINAL)
    relay = request("config/entity_registry/get", RELAY)
    if (not isinstance(original, dict) or original.get("entity_id") != ORIGINAL
            or original.get("platform") != "nanit" or "disabled_by" not in original
            or not isinstance(relay, dict) or relay.get("entity_id") != RELAY
            or relay.get("platform") != "generic" or "disabled_by" not in relay
            or relay["disabled_by"] is not None):
        return "blocked_identity"
    # The manually proven sensor-only state is sufficient even if Core cannot return
    # preferences for a disabled entity. Do not re-enable it just to read prefs.
    if original["disabled_by"] is not None:
        return "already_disabled"
    prefs = request("camera/get_prefs", ORIGINAL)
    if not isinstance(prefs, dict) or type(prefs.get("preload_stream")) is not bool:
        return "blocked_preferences"
    if prefs["preload_stream"]:
        request("camera/update_prefs", ORIGINAL, preload_stream=False)
        if request("camera/get_prefs", ORIGINAL).get("preload_stream") is not False:
            return "blocked_preload_verification"
    request("config/entity_registry/update", ORIGINAL, disabled_by="user")
    verified = request("config/entity_registry/get", ORIGINAL)
    if verified.get("entity_id") != ORIGINAL or verified.get("disabled_by") != "user":
        return "blocked_disable_verification"
    return "corrected"

def check_once():
    from websockets.sync.client import connect
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        raise RuntimeError("Supervisor token unavailable")
    with connect("ws://supervisor/core/websocket", open_timeout=8, close_timeout=3, max_size=1200000) as ws:
        if json.loads(ws.recv(timeout=8)).get("type") != "auth_required":
            raise RuntimeError("Unexpected authentication challenge")
        ws.send(json.dumps({"type":"auth","access_token":token}))
        if json.loads(ws.recv(timeout=8)).get("type") != "auth_ok":
            raise RuntimeError("Authentication failed")
        seq = 0
        def request(kind, entity_id, **fields):
            nonlocal seq
            seq += 1
            ws.send(json.dumps({"id":seq,"type":kind,"entity_id":entity_id,**fields}))
            answer = json.loads(ws.recv(timeout=15))
            if answer.get("id") != seq or answer.get("type") != "result" or answer.get("success") is not True:
                raise RuntimeError("Ownership request rejected: " + kind)
            return answer.get("result")
        return enforce(request)

def run():
    last = None
    while enabled():
        try:
            status = check_once()
            if status != last or status == "corrected":
                LOG.warning("HORUS_NANIT_OWNERSHIP %s", status)
            last = status
        except Exception as exc:
            status = "deferred_" + type(exc).__name__
            if status != last:
                LOG.warning("HORUS_NANIT_OWNERSHIP %s", status)
            last = status
        time.sleep(INTERVAL)

def start():
    if enabled():
        threading.Thread(target=run, name="horus-nanit-ownership", daemon=True).start()
