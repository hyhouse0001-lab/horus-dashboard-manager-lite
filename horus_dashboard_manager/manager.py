"""HORUS Dashboard Manager: single-dashboard, human-approved GitHub bridge.

Allowed target: storage-mode Lovelace dashboard fuller-family-test ONLY.
GitHub repository is private. No tokens are returned to HTTP clients or logs.
Requires an administrator to click Apply; no remote command execution.
"""
import base64
import datetime
import difflib
import hashlib
import hmac
import html
import json
import logging
import os
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote, unquote, urlsplit
import re
import sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import asset_manager as assets
import asset_bridge
import simple_home
import gallery_import
import manual_gallery
import gallery_curator
import nanit_ownership_guard
import gallery_observations
import gallery_upgrade
import ambient_upgrade
import nanit_install
import nanit_latency_upgrade
import blink_recovery_install
import household_watchdogs_install
import playback_recovery_install
import playback_dot_install
import reolink_isolation_install
import camera_reliability_workflow
import camera_continuity_workflow
import aureus_upgrade
import frontend_efficiency_upgrade
import gallery_image_recovery
import guardian_camera_upgrade
import manual_gallery_upgrade
import nanit_motion_install
import reflex_install
import reflex_suite_install
import sentinel_install
import guardian_reflow_upgrade
import veritas_install
import camera_presentation_upgrade
import background_activity as background
import client_enrollment
import dashboard_experience_upgrade
import remote_upgrade
import remote_refine_upgrade
import ac_verified_upgrade
import ac_startup_upgrade
import standby_lock_upgrade
import ac_instant_upgrade
import page_idle_upgrade
import tv_local_upgrade
import tv_home_upgrade
import ac_power_upgrade
import ac_cool_on_upgrade
import living_volume_upgrade
import page_way_out_upgrade
import household_mode_upgrade
import camera_count_upgrade
import trash_calendar
import trash_calendar_upgrade
from household_climate_presets import HELPERS as HOUSEHOLD_HELPERS, created as household_mode_created
from living_volume_presets import replaced as living_volume_replaced
from ac_cool_on_presets import created as ac_cool_on_created
from tv_home_presets import created as tv_home_created, replaced as tv_home_replaced
from tv_local_presets import created as tv_local_created, replaced as tv_local_replaced
from ac_verified_presets import presets as ac_verified_presets
from living_remote_presets import HELPERS as KIOSK_HELPERS, presets as living_remote_presets
from tv_power_presets import presets as tv_power_presets
import stabilization_install
import veritas_nanit_install
import nursery_authority
import promotion_test_install as promotion_install
import velocity_hotfix
import ipad_immersive_upgrade
import ipad_polish_upgrade
import security_center_upgrade
import fullpage_upgrade
import nursery_upgrade
import nursery_polish_upgrade
import hatch_player_upgrade
import nursery_paired_upgrade
import nursery_no_tv_upgrade
import gallery_ingest_install
import sports_record_upgrade
import nanit_watchdog_frontend
import gallery_ready_upgrade
import nanit_watchdog_install
import final_enhancements
import illuminated_install
import illuminated_progress
import illuminated_title_gate
import illuminated_eye_only
import illuminated_renderer_guard
import illuminated_standby_tv
import illuminated_readiness
import illuminated_continuous
import illuminated_early_progress
import illuminated_mystery
import device_reporting
from urllib.request import Request, urlopen

PATH = "fuller-family-test"
PRIVATE_REPO = "hyhouse0001-lab/horus-home-os"
BRANCH = "main"
SNAPSHOT_PATH = "dashboard_sync/fuller-family-test.current.json"
PROPOSAL_PATH = "dashboard_sync/fuller-family-test.proposal.json"
BACKUPS_DIR = "/data/horus_dashboard_backups"
STATE_PATH = "/data/horus_dashboard_state.json"
MAX_CONFIG_BYTES = 850_000
MAX_RESPONSE = 1_200_000
# Separate GitHub document limit; never raise the HA WebSocket limit implicitly.
GITHUB_DOCUMENT_LIMIT = 2_000_000
GITHUB_JSON_RESPONSE_LIMIT = 3_000_000
CSRF = secrets.token_urlsafe(32)
LOCK = threading.RLock()
APPLYING = threading.Lock()     # held for one whole dashboard approval; extra taps are answered at once, never queued
LOG = logging.getLogger("horus-dashboard-manager")


class BridgeError(Exception):
    """Safe, short error suitable for an authenticated ingress page."""


class NothingWaiting(BridgeError):
    """There is no update to approve. Not a failure."""


class DashboardMoved(BridgeError):
    """The live dashboard is no longer the one the update was prepared for."""


class MissingControls(BridgeError):
    """Owner must approve installation of the required fixed device scripts."""


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


def check_config(config, restoring=False):
    if not isinstance(config, dict) or not isinstance(config.get("views"), list) or not config["views"]:
        raise BridgeError("Configuration must contain at least one dashboard view")
    if len(canonical(config).encode("utf-8")) > MAX_CONFIG_BYTES:
        raise BridgeError("Dashboard configuration is too large")
    # Allow confirmed unlocks for exactly the two registered Fuller Family door locks.
    # Never permit an unconfirmed unlock, arbitrary lock target, or alarm disarm shortcut.
    allowed_unlock_entities = frozenset((
        "lock.front_of_house_front_door",
        "lock.back_door",
    ))
    def walk(node):
        if isinstance(node, dict):
            for key, value in node.items():
                if not restoring and key in ("service", "perform_action") and isinstance(value, str):
                    if value in ("alarm_control_panel.alarm_disarm",
                                 "alarm_control_panel.alarm_arm_home",
                                 "alarm_control_panel.alarm_arm_away"):
                        allowed_ring = (
                            key == "perform_action"
                            and node.get("action") == "perform-action"
                            and node.get("target") == {"entity_id": "alarm_control_panel.home_alarm"}
                            and node.get("data") in (None, {})
                        )
                        if value == "alarm_control_panel.alarm_disarm":
                            allowed_ring = allowed_ring and (
                                isinstance(node.get("confirmation"), dict)
                                and bool(str(node["confirmation"].get("text", "")).strip())
                            )
                        if not allowed_ring:
                            raise BridgeError("Ring alarm action requires the exact MQTT alarm entity; disarm requires confirmation")
                    if value == "lock.unlock":
                        allowed = (
                            key == "perform_action"
                            and node.get("action") == "perform-action"
                            and node.get("target") in ({"entity_id": entity} for entity in allowed_unlock_entities)
                            and isinstance(node.get("confirmation"), dict)
                            and bool(str(node["confirmation"].get("text", "")).strip())
                            and node.get("data") in (None, {})
                        )
                        if not allowed:
                            raise BridgeError("Unlock requires confirmation and the exact front-door or back-door entity")
                    if value == "climate.set_hvac_mode":
                        entity_id = node.get("target", {}).get("entity_id")
                        allowed_hvac = (
                            {"heat", "off"} if entity_id == NEST else
                            {"cool", "off"} if entity_id in AC_UNITS.values() else set()
                        )
                        if not (
                            key == "perform_action"
                            and node.get("action") == "perform-action"
                            and node.get("data") in (
                                {"hvac_mode": mode} for mode in allowed_hvac
                            )
                        ):
                            raise BridgeError("HVAC on/off action is not allowed for this device or mode")
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)
    walk(config)
    return config


def ha_call(command, *, restore_original=False, **args):
    if command not in ("lovelace/config", "lovelace/config/save"):
        raise BridgeError("Unsupported Home Assistant operation")
    if args.get("url_path") != PATH:
        raise BridgeError("Only Fuller Family may be accessed")
    if command == "lovelace/config" and set(args) != {"url_path"}:
        raise BridgeError("Invalid dashboard read request")
    if command == "lovelace/config/save" and set(args) != {"url_path", "config"}:
        raise BridgeError("Invalid dashboard save request")
    if command == "lovelace/config/save":
        check_config(args["config"], restoring=restore_original)
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        raise BridgeError("Supervisor token unavailable")
    from websockets.sync.client import connect
    with connect("ws://supervisor/core/websocket",
                 open_timeout=8, close_timeout=3, max_size=MAX_RESPONSE) as ws:
        greeting = json.loads(ws.recv(timeout=8))
        if greeting.get("type") != "auth_required":
            raise BridgeError("Unexpected authentication challenge")
        ws.send(json.dumps({"type": "auth", "access_token": token}))
        if json.loads(ws.recv(timeout=8)).get("type") != "auth_ok":
            raise BridgeError("Home Assistant authentication rejected")
        ws.send(json.dumps({"id": 1, "type": command, **args}))
        response = json.loads(ws.recv(timeout=20))
        if response.get("type") != "result" or response.get("id") != 1 or not response.get("success"):
            raise BridgeError("Home Assistant rejected the dashboard operation")
        return response.get("result")


def read_dashboard():
    result = ha_call("lovelace/config", url_path=PATH)
    if not isinstance(result, dict) or not isinstance(result.get("views"), list):
        raise BridgeError("Home Assistant returned an unexpected dashboard format")
    return result


def save_dashboard(config, restoring=False):
    ha_call("lovelace/config/save", restore_original=restoring,
            url_path=PATH, config=check_config(config, restoring=restoring))


def github_token():
    try:
        with open("/data/options.json", encoding="utf-8") as handle:
            value = json.load(handle).get("github_token", "")
        if isinstance(value, str) and value.strip():
            return value.strip()
    except (OSError, ValueError):
        pass
    raise BridgeError("Configure a GitHub token in the add-on Configuration tab first")


def github_request(path, method="GET", payload=None, *, ref=None, blob_sha=None):
    token = github_token()
    api = "https://api.github.com/repos/" + PRIVATE_REPO
    if blob_sha is not None:
        if method != "GET" or payload is not None or path not in (PROPOSAL_PATH, SNAPSHOT_PATH) or not re.fullmatch(r"[0-9a-f]{40}", blob_sha):
            raise BridgeError("Invalid pinned GitHub document blob request")
        api += "/git/blobs/" + blob_sha
    else:
        api += "/contents/" + quote(path, safe="/")
        if method == "GET":
            api += "?ref=" + (ref or BRANCH)
    body = None
    if payload is not None:
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    req = Request(api, data=body, method=method, headers={
        "Accept": "application/vnd.github+json",
        "Authorization": "Bearer " + token,
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "HORUS-Dashboard-Manager/0.2",
        "Content-Type": "application/json",
    })
    try:
        with urlopen(req, timeout=15) as response:
            raw = response.read(GITHUB_JSON_RESPONSE_LIMIT + 1)
            if len(raw) > GITHUB_JSON_RESPONSE_LIMIT:
                raise BridgeError("GitHub response exceeds limit")
            return json.loads(raw)
    except HTTPError as exc:
        if exc.code == 404 and method == "GET":
            return None
        raise BridgeError("GitHub request failed (HTTP " + str(exc.code) + ")") from None
    except (URLError, TimeoutError):
        raise BridgeError("GitHub is unreachable from this add-on") from None


def github_get(path):
    record = github_request(path)
    if record is None:
        return None, None
    if not isinstance(record, dict):
        raise BridgeError("GitHub document metadata is not a file")
    sha = record.get("sha")
    if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise BridgeError("GitHub document revision is invalid")
    size = record.get("size")
    if size is not None and (type(size) is not int or not 0 <= size <= GITHUB_DOCUMENT_LIMIT):
        raise BridgeError("GitHub document exceeds safe size limit or has invalid metadata; compact or split the proposal")
    # Contents API omits inline data for files above 1 MiB. Read the exact
    # immutable blob by its SHA, never a mutable branch or a download URL.
    if record.get("encoding") == "none" and record.get("content") in ("", None):
        record = github_request(path, blob_sha=sha)
        if not isinstance(record, dict) or record.get("sha") != sha:
            raise BridgeError("Pinned GitHub document blob unavailable; no changes applied")
    if record.get("encoding") != "base64" or not isinstance(record.get("content"), str):
        raise BridgeError("GitHub document content unavailable; no changes applied")
    try:
        encoded = "".join(record["content"].split())
        if len(encoded) > 4 * ((GITHUB_DOCUMENT_LIMIT + 2) // 3):
            raise BridgeError("GitHub document exceeds safe size limit; compact or split the proposal")
        raw = base64.b64decode(encoded, validate=True)
        if len(raw) > GITHUB_DOCUMENT_LIMIT or (size is not None and len(raw) != size):
            raise BridgeError("GitHub document size mismatch or exceeds safe limit")
        actual = hashlib.sha1(b"blob " + str(len(raw)).encode("ascii") + b"\0" + raw).hexdigest()
        if not hmac.compare_digest(actual, sha):
            raise BridgeError("GitHub document revision integrity check failed")
        return json.loads(raw.decode("utf-8")), sha
    except (KeyError, ValueError, UnicodeDecodeError):
        raise BridgeError("GitHub file is not valid JSON") from None


def github_put(path, document, message):
    raw = (json.dumps(document, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    if len(raw) > GITHUB_DOCUMENT_LIMIT:
        raise BridgeError("Dashboard document exceeds safe GitHub size limit; compact or split before publishing")
    record = github_request(path)
    sha = None
    if record is not None:
        if not isinstance(record, dict) or not record.get("sha"):
            raise BridgeError("Missing GitHub file revision")
        sha = record["sha"]
    payload = {
        "message": message,
        "branch": BRANCH,
        "content": base64.b64encode(raw).decode("ascii"),
    }
    if sha:
        payload["sha"] = sha
    return github_request(path, "PUT", payload)


def snapshot_document(config):
    return {
        "schema_version": 1,
        "dashboard": PATH,
        "base_sha256": digest(config),
        "synced_at_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "config": config,
    }


def sync_to_github():
    live = read_dashboard()
    github_put(SNAPSHOT_PATH, snapshot_document(live),
               "Sync live Fuller Family Test dashboard for HORUS review")
    return {"views": len(live["views"]), "hash": digest(live)}


def load_proposal():
    document, sha = github_get(PROPOSAL_PATH)
    if document is None:
        raise NothingWaiting("No proposal in the private GitHub repository yet")
    if not isinstance(document, dict):
        raise BridgeError("Invalid proposal structure")
    if document.get("schema_version") != 1 or document.get("dashboard") != PATH:
        raise BridgeError("Proposal targets the wrong dashboard or version")
    base = document.get("base_sha256", "")
    summary = document.get("summary", "")
    if not isinstance(base, str) or len(base) != 64 or any(ch not in "0123456789abcdef" for ch in base):
        raise BridgeError("Proposal has an invalid base hash")
    if not isinstance(summary, str) or not (1 <= len(summary) <= 500):
        raise BridgeError("Proposal requires a short change summary")
    check_config(document.get("config"))
    if "assets" in document:
        assets.manifest(document["assets"])
    validate_required_controls(document["config"])
    return document, sha


def require_fresh(proposal, live):
    if not hmac.compare_digest(proposal["base_sha256"], digest(live)):
        raise DashboardMoved("Dashboard changed since sync. Sync again before applying.")
    if digest(proposal["config"]) == digest(live) and not proposal.get("assets"):
        raise NothingWaiting("Proposal is identical to the current dashboard")


def already_applied(proposal, sha, live):
    """This exact proposal was applied and not restored since.

    It may be offered again when the dashboard is back on the version it was prepared for, or when its
    files are no longer installed, for example after a restore in Home Assistant. An interrupted update
    is never "applied": the ordinary checks then ask for recovery.
    """
    state = state_read()
    if state.get("proposal_sha") != sha or state.get("rolled_back") or assets.pending():
        return False
    current = digest(live)
    if current != state.get("after_sha256"):
        return current != proposal["base_sha256"]
    if proposal.get("assets"):
        try:
            assets.verify(proposal["assets"], asset_bridge.resource)
        except assets.AssetError:
            # Its files were replaced by a system update made for them: still applied, so it is not offered again over that update.
            return page_way_out_upgrade.on_top_of(proposal["assets"]) or household_mode_upgrade.on_top_of(proposal["assets"]) or trash_calendar_upgrade.on_top_of(proposal["assets"])
    return True


def backup(config):
    os.makedirs(BACKUPS_DIR, mode=0o700, exist_ok=True)
    timestamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    name = timestamp + "-" + digest(config)[:12] + ".json"
    file_path = os.path.join(BACKUPS_DIR, name)
    encoded = (json.dumps(config, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    fd = os.open(file_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(encoded)
        handle.flush()
        os.fsync(handle.fileno())
    return name


def state_read():
    try:
        with open(STATE_PATH, encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def state_write(info):
    os.makedirs(os.path.dirname(STATE_PATH), mode=0o700, exist_ok=True)
    temporary = STATE_PATH + ".tmp"
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(info, handle, indent=2)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, STATE_PATH)


def apply_proposal(requested_sha, requested_assets=None):
    proposal, sha = load_proposal()
    if not isinstance(requested_sha, str) or not hmac.compare_digest(sha, requested_sha):
        raise BridgeError("Proposal changed since preview. Review the new version first.")
    before = read_dashboard()
    require_fresh(proposal, before)
    plan_hash, _ = asset_bridge.prepare(proposal, before)
    if plan_hash and (not isinstance(requested_assets, str) or not hmac.compare_digest(plan_hash, requested_assets)):
        raise BridgeError("Asset state changed since preview; review again")
    prior_hash = digest(before)
    name = backup(before)
    target = proposal["config"]
    asset_backup = None
    context = {"backup": name, "before_sha256": prior_hash, "after_sha256": digest(target), "proposal_sha": sha}
    save_attempted = False
    try:
        if plan_hash:
            asset_backup = assets.install(proposal["assets"], plan_hash, github_request, asset_bridge.resource, context)
        require_fresh(proposal, read_dashboard())
        if digest(target) != prior_hash:
            save_attempted = True
            save_dashboard(target)
        actual = read_dashboard()
        if digest(actual) != digest(target):
            raise BridgeError("Saved dashboard did not match the proposed version")
    except Exception:
        # Never overwrite an unrelated live edit, including during asset download.
        try:
            live_hash = digest(read_dashboard())
            if save_attempted and live_hash == digest(target):
                save_dashboard(before, restoring=True)
                live_hash = digest(read_dashboard())
            if asset_backup is not None and (live_hash == prior_hash or not save_attempted):
                assets.restore(asset_backup, asset_bridge.resource)
            if save_attempted and live_hash != prior_hash:
                LOG.error("Dashboard changed unexpectedly; automatic rollback refused")
        except Exception:
            LOG.exception("Automatic rollback failed; use recovery")
        raise
    state_write({
        "asset_backup": asset_backup,
        "backup": name,
        "before_sha256": prior_hash,
        "after_sha256": digest(actual),
        "proposal_sha": sha,
        "summary": proposal["summary"],
        "applied_at_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "rolled_back": False,
    })
    if asset_backup is not None:
        assets.finish(asset_backup)
    try:
        github_put(SNAPSHOT_PATH, snapshot_document(actual),
                   "Record applied Fuller Family Test dashboard revision")
        synced = True
    except Exception:
        LOG.warning("Dashboard saved, but post-apply GitHub sync failed")
        synced = False
    return {"views": len(actual["views"]), "backup": name, "synced": synced}


def recover_assets():
    ids = assets.pending()
    if len(ids) != 1:
        raise BridgeError("Expected exactly one interrupted asset transaction")
    transaction = ids[0]
    context = assets.load(transaction).get("context", {})
    name = context.get("backup")
    if not isinstance(name, str) or os.path.basename(name) != name or not name.endswith(".json"):
        raise BridgeError("Recovery dashboard backup reference invalid")
    with open(os.path.join(BACKUPS_DIR, name), encoding="utf-8") as handle:
        previous = json.load(handle)
    before = context.get("before_sha256")
    if digest(previous) != before:
        raise BridgeError("Recovery dashboard backup hash mismatch")
    live = read_dashboard()
    actual = digest(live)
    if actual not in (before, context.get("after_sha256")):
        raise BridgeError("Dashboard changed independently; recovery refused")
    assets.check_restore(transaction, asset_bridge.resource)
    if actual != before:
        backup(live)
        save_dashboard(previous, restoring=True)
        if digest(read_dashboard()) != before:
            raise BridgeError("Dashboard recovery did not verify")
    assets.restore(transaction, asset_bridge.resource)
    state = state_read()
    if state.get("asset_backup") == transaction:
        state["rolled_back"] = True
        state_write(state)
    try:
        github_put(SNAPSHOT_PATH, snapshot_document(previous), "Record interrupted HORUS asset recovery")
    except Exception:
        LOG.warning("Recovered dashboard; GitHub snapshot sync failed")
    return len(previous["views"])


def rollback_last():
    if assets.pending():
        raise BridgeError("Recover interrupted asset transaction first")
    state = state_read()
    name = state.get("backup", "")
    if state.get("rolled_back") or not isinstance(name, str) or not name.endswith(".json"):
        raise BridgeError("There is no active deployment to roll back")
    if os.path.basename(name) != name:
        raise BridgeError("Invalid backup record")
    live = read_dashboard()
    if digest(live) != state.get("after_sha256"):
        raise BridgeError("Dashboard changed after deployment; refusing to overwrite it")
    try:
        with open(os.path.join(BACKUPS_DIR, name), encoding="utf-8") as handle:
            previous = json.load(handle)
    except (OSError, ValueError):
        raise BridgeError("Backup is unavailable or damaged") from None
    if digest(previous) != state.get("before_sha256"):
        raise BridgeError("Backup hash verification failed")
    if state.get("asset_backup"):
        assets.check_restore(state["asset_backup"], asset_bridge.resource)
        assets.mark_pending(state["asset_backup"])
    backup(live)
    save_dashboard(previous, restoring=True)
    if digest(read_dashboard()) != digest(previous):
        raise BridgeError("Restored configuration did not verify")
    if state.get("asset_backup"):
        assets.restore(state["asset_backup"], asset_bridge.resource)
    state["rolled_back"] = True
    state_write(state)
    try:
        github_put(SNAPSHOT_PATH, snapshot_document(previous),
                   "Record rollback of Fuller Family Test dashboard")
    except Exception:
        LOG.warning("Rollback succeeded, but GitHub snapshot sync failed")
    return {"views": len(previous["views"])}



# Explicit, fixed-scope setup for Heru sleep and humidity actions. This is NOT
# a generic scripting endpoint; a human must click Install Family Controls.
SLEEP_HELPER = "input_boolean.horus_heru_sleeping"
SPOT = "media_player.bedroom_master_bdrm_spot"
HUMIDIFIER = "humidifier.basement_dehumidifier"
AC_UNITS = {
    "living_room": "climate.living_room_living_room_ac",
    "my_bedroom": "climate.bedroom_my_bedroom_ac",
    "dining_room": "climate.dining_room_dining_room_ac",
    "heru_room": "climate.herus_room_herus_ac",
    "guest_room": "climate.guest_bedroom_guest_room_ac",
}
NEST = "climate.nest_learning_thermostat_4th_gen"


def preset_scripts():
    def step(action, entity_id, data=None):
        out = {"action": action, "target": {"entity_id": entity_id}}
        if data is not None:
            out["data"] = data
        return out
    presets = {
        "horus_heru_sleep": {
            "alias": "HORUS - Heru Sleeping", "mode": "single",
            "sequence": [
                step("media_player.volume_set", SPOT, {"volume_level": 0.1}),
                step("input_boolean.turn_on", SLEEP_HELPER),
            ],
        },
        "horus_heru_awake": {
            "alias": "HORUS - Heru Awake", "mode": "single",
            "sequence": [
                step("media_player.volume_set", SPOT, {"volume_level": 0.7}),
                step("input_boolean.turn_off", SLEEP_HELPER),
            ],
        },
        "horus_basement_humidity_up": {
            "alias": "HORUS - Raise Basement Humidity Target", "mode": "single",
            "sequence": [
                step("humidifier.set_humidity", HUMIDIFIER, {
                    "humidity": "{{ [85, ((state_attr('humidifier.basement_dehumidifier','humidity') | float(45)) + 5)] | min | int }}"
                }),
            ],
        },
        "horus_basement_humidity_down": {
            "alias": "HORUS - Lower Basement Humidity Target", "mode": "single",
            "sequence": [
                step("humidifier.set_humidity", HUMIDIFIER, {
                    "humidity": "{{ [35, ((state_attr('humidifier.basement_dehumidifier','humidity') | float(45)) - 5)] | max | int }}"
                }),
            ],
        },
        "horus_nest_temp_up": {
            "alias": "HORUS - Nest Increase Temperature", "mode": "single",
            "sequence": [
                step("climate.set_temperature", "climate.nest_learning_thermostat_4th_gen", {
                    "temperature": "{{ [90, ((state_attr('climate.nest_learning_thermostat_4th_gen', 'temperature') | float(74)) + 1)] | min | int }}"
                }),
            ],
        },
        "horus_nest_temp_down": {
            "alias": "HORUS - Nest Decrease Temperature", "mode": "single",
            "sequence": [
                step("climate.set_temperature", "climate.nest_learning_thermostat_4th_gen", {
                    "temperature": "{{ [50, ((state_attr('climate.nest_learning_thermostat_4th_gen', 'temperature') | float(74)) - 1)] | max | int }}"
                }),
            ],
        },
    }
    for room, entity in AC_UNITS.items():
        for direction, sign in (("up", "+"), ("down", "-")):
            template = (
                "{{ [90, [60, ((state_attr('" + entity +
                "', 'temperature') | float(72)) " + sign + " 1)] | max] | min | int }}"
            )
            presets["horus_ac_" + room + "_" + direction] = {
                "alias": "HORUS - " + room.replace("_", " ").title() +
                         " AC Temperature " + direction.title(),
                "mode": "single",
                "sequence": [step(
                    "climate.set_temperature", entity, {"temperature": template}
                )],
            }
    presets.update({
    "horus_watch_netflix": {
        "alias": "HORUS - Watch Netflix",
        "mode": "restart",
        "sequence": [
            {
                "if": [
                    {
                        "condition": "state",
                        "entity_id": "media_player.living_room_the_tv_in_the_living_room_3",
                        "state": "off"
                    }
                ],
                "then": [
                    {
                        "action": "media_player.turn_on",
                        "target": {
                            "entity_id": "media_player.living_room_the_tv_in_the_living_room_3"
                        }
                    }
                ]
            },
            {
                "if": [
                    {
                        "condition": "state",
                        "entity_id": "media_player.living_room_the_tv_in_the_living_room",
                        "state": "off"
                    }
                ],
                "then": [
                    {
                        "action": "remote.turn_on",
                        "target": {
                            "entity_id": "remote.living_room_the_tv_in_the_living_room"
                        }
                    }
                ]
            },
            {
                "wait_template": "{{ states('media_player.living_room_the_tv_in_the_living_room') not in ['off','unavailable','unknown'] and 'Netflix' in (state_attr('media_player.living_room_the_tv_in_the_living_room', 'source_list') or []) }}",
                "timeout": "00:00:30",
                "continue_on_timeout": False
            },
            {
                "action": "media_player.select_source",
                "target": {
                    "entity_id": "media_player.living_room_the_tv_in_the_living_room"
                },
                "data": {
                    "source": "Netflix"
                }
            }
        ]
    },
    "horus_watch_prime": {
        "alias": "HORUS - Watch Prime Video",
        "mode": "restart",
        "sequence": [
            {
                "if": [
                    {
                        "condition": "state",
                        "entity_id": "media_player.living_room_the_tv_in_the_living_room_3",
                        "state": "off"
                    }
                ],
                "then": [
                    {
                        "action": "media_player.turn_on",
                        "target": {
                            "entity_id": "media_player.living_room_the_tv_in_the_living_room_3"
                        }
                    }
                ]
            },
            {
                "if": [
                    {
                        "condition": "state",
                        "entity_id": "media_player.living_room_the_tv_in_the_living_room",
                        "state": "off"
                    }
                ],
                "then": [
                    {
                        "action": "remote.turn_on",
                        "target": {
                            "entity_id": "remote.living_room_the_tv_in_the_living_room"
                        }
                    }
                ]
            },
            {
                "wait_template": "{{ states('media_player.living_room_the_tv_in_the_living_room') not in ['off','unavailable','unknown'] and 'Prime Video' in (state_attr('media_player.living_room_the_tv_in_the_living_room', 'source_list') or []) }}",
                "timeout": "00:00:30",
                "continue_on_timeout": False
            },
            {
                "action": "media_player.select_source",
                "target": {
                    "entity_id": "media_player.living_room_the_tv_in_the_living_room"
                },
                "data": {
                    "source": "Prime Video"
                }
            }
        ]
    },
    "horus_watch_hbo": {
        "alias": "HORUS - Watch HBO Max",
        "mode": "restart",
        "sequence": [
            {
                "if": [
                    {
                        "condition": "state",
                        "entity_id": "media_player.living_room_the_tv_in_the_living_room_3",
                        "state": "off"
                    }
                ],
                "then": [
                    {
                        "action": "media_player.turn_on",
                        "target": {
                            "entity_id": "media_player.living_room_the_tv_in_the_living_room_3"
                        }
                    }
                ]
            },
            {
                "if": [
                    {
                        "condition": "state",
                        "entity_id": "media_player.living_room_the_tv_in_the_living_room",
                        "state": "off"
                    }
                ],
                "then": [
                    {
                        "action": "remote.turn_on",
                        "target": {
                            "entity_id": "remote.living_room_the_tv_in_the_living_room"
                        }
                    }
                ]
            },
            {
                "wait_template": "{{ states('media_player.living_room_the_tv_in_the_living_room') not in ['off','unavailable','unknown'] and 'HBO Max' in (state_attr('media_player.living_room_the_tv_in_the_living_room', 'source_list') or []) }}",
                "timeout": "00:00:30",
                "continue_on_timeout": False
            },
            {
                "action": "media_player.select_source",
                "target": {
                    "entity_id": "media_player.living_room_the_tv_in_the_living_room"
                },
                "data": {
                    "source": "HBO Max"
                }
            }
        ]
    }
})
    presets["horus_doorbell_live_view"] = {"alias":"HORUS Doorbell Live View","mode":"single","max_exceeded":"silent","sequence":[{"if":[{"condition":"state","entity_id":"switch.entryway_fuller_family_kiosk_screen","state":"off"}],"then":[{"action":"switch.turn_on","target":{"entity_id":"switch.entryway_fuller_family_kiosk_screen"}}]},{"delay":"00:00:05"}]}
    return presets


def helper_command(command, **args):
    if command in ("input_boolean/list", "input_text/list", "input_select/list"):
        if args:
            raise BridgeError("Invalid helper list")
    elif command == "input_boolean/create":
        if args not in ({"name": "HORUS Heru Sleeping", "icon": "mdi:sleep"},
                        {"name": "HORUS Household Sleeping", "icon": "mdi:sleep"},
                        {"name": "HORUS Living Room Streaming", "icon": "mdi:television-play"},
                        {"name": "HORUS Bedroom Streaming", "icon": "mdi:television-play"}):
            raise BridgeError("Unapproved helper create")
    elif command == "input_text/create":
        if args not in [{"name": name, "icon": remote_refine_upgrade.ICON} for name in KIOSK_HELPERS.values()] + [trash_calendar_upgrade.HELPER]:
            raise BridgeError("Unapproved helper create")
    elif command == "input_select/create":
        if args not in HOUSEHOLD_HELPERS.values():
            raise BridgeError("Unapproved helper create")
    elif command == "input_select/delete":
        # As below: our two helpers, or the numbered copy just made.
        if set(args) != {"input_select_id"} or not re.fullmatch("(" + "|".join(HOUSEHOLD_HELPERS) + r")(_\d{1,3})?", str(args["input_select_id"])):
            raise BridgeError("Unapproved helper delete")
    elif command == "input_text/delete":
        # Only our helpers, or the numbered copy Home Assistant just made because an ID was taken.
        if set(args) != {"input_text_id"} or not re.fullmatch("(" + "|".join([*KIOSK_HELPERS, trash_calendar_upgrade.NAME]) + r")(_\d{1,3})?", str(args["input_text_id"])):
            raise BridgeError("Unapproved helper delete")
    else:
        raise BridgeError("Unapproved helper command")
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        raise BridgeError("Supervisor token unavailable")
    from websockets.sync.client import connect
    with connect("ws://supervisor/core/websocket", open_timeout=8, close_timeout=3,
                 max_size=MAX_RESPONSE) as ws:
        if json.loads(ws.recv(timeout=8)).get("type") != "auth_required":
            raise BridgeError("Unexpected helper challenge")
        ws.send(json.dumps({"type": "auth", "access_token": token}))
        if json.loads(ws.recv(timeout=8)).get("type") != "auth_ok":
            raise BridgeError("Home Assistant helper authorization failed")
        ws.send(json.dumps({"id": 1, "type": command, **args}))
        result = json.loads(ws.recv(timeout=15))
        if result.get("type") != "result" or not result.get("success"):
            raise BridgeError("Home Assistant helper request failed")
        return result.get("result")


KIOSK_DEVICE = "e8969f67449f17aa9e2c94db1e099018"
KIOSK_URL = "http://192.168.1.208/fuller-family-test/kiosk-security?horus_kiosk=1&hide_sidebar&kiosk"


SCHLAGE_POLL_ID = "horus_schlage_fast_polling"
SCHLAGE_POLL_ENTITY = "automation.horus_schlage_fast_polling"


def schlage_poll_config():
    # One front-door refresh updates the shared Schlage account coordinator.
    # Leave native polling enabled as a fallback; do not send lock commands.
    return {"alias": "HORUS Schlage Fast Polling",
            "description": "Owner-approved 10-second Schlage state refresh trial; native polling remains enabled.",
            "mode": "single", "max_exceeded": "silent",
            "triggers": [{"trigger": "time_pattern", "seconds": "/10"}],
            "conditions": [{"condition": "template", "value_template": "{{ states('lock.front_of_house_front_door') not in ['unknown','unavailable'] and states('lock.back_door') not in ['unknown','unavailable'] }}"}],
            "actions": [{"action": "homeassistant.update_entity",
                         "target": {"entity_id": "lock.front_of_house_front_door"}}]}


def schlage_api(path, method="GET", document=None, missing=False):
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        raise BridgeError("Supervisor token unavailable")
    req = Request("http://supervisor/core/api/" + path, method=method,
                  headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
                  data=None if document is None else json.dumps(document).encode("utf-8"))
    try:
        with urlopen(req, timeout=20) as response:
            return json.loads(response.read(100000))
    except HTTPError as exc:
        if missing and exc.code == 404:
            return None
        raise BridgeError("Schlage trial request failed") from None


def wake_integration(action, entry_id=None):
    """Home Assistant's Wake on LAN entries: list them, add the one with the placeholder address, or remove one."""
    if action == "list":
        rows = schlage_api("config/config_entries/entry?domain=wake_on_lan")
        if not isinstance(rows, list):
            raise BridgeError("Unexpected Wake on LAN answer")
        return rows
    if action == "create":
        flow = schlage_api("config/config_entries/flow", "POST", {"handler": "wake_on_lan"})
        if not isinstance(flow, dict) or flow.get("type") != "form" or not re.fullmatch(r"[0-9A-Za-z]{1,64}", str(flow.get("flow_id"))):
            raise BridgeError("Wake on LAN could not be added")
        made = schlage_api("config/config_entries/flow/" + flow["flow_id"], "POST", {"mac": tv_local_upgrade.PLACEHOLDER})
        entry = made.get("result") if isinstance(made, dict) and made.get("type") == "create_entry" else None
        if not isinstance(entry, dict) or not entry.get("entry_id"):
            raise BridgeError("Wake on LAN could not be added")
        return entry["entry_id"]
    if action != "delete" or not re.fullmatch(r"[0-9A-Za-z]{1,64}", str(entry_id)) or entry_id not in [e.get("entry_id") for e in wake_integration("list")]:
        raise BridgeError("Unapproved Wake on LAN change")
    schlage_api("config/config_entries/entry/" + entry_id, "DELETE")


def schlage_poll_existing():
    result = schlage_api("config/automation/config/" + SCHLAGE_POLL_ID, missing=True)
    if result is not None:
        result = result.get("config", result)
        # HA may add the ID to the returned document.
        result = {k:v for k,v in result.items() if k != "id"}
        if result != schlage_poll_config():
            raise BridgeError("Existing polling automation differs; preserved")
    return result


def schlage_poll_state():
    result = schlage_api("states/" + SCHLAGE_POLL_ENTITY, missing=True)
    if result is not None and result.get("attributes", {}).get("id") != SCHLAGE_POLL_ID:
        raise BridgeError("Automation entity collision; no changes made")
    return result.get("state", "unknown") if result else "not installed"


def set_schlage_polling(enabled):
    existing = schlage_poll_existing()
    current = schlage_poll_state()
    if not enabled and existing is None:
        return "not installed"
    if existing is None:
        if current != "not installed":
            raise BridgeError("Automation entity collision; no changes made")
        schlage_api("config/automation/config/" + SCHLAGE_POLL_ID, "POST", schlage_poll_config())
        if schlage_poll_existing() is None:
            raise BridgeError("Polling automation creation not verified")
    for _ in range(5):
        current = schlage_poll_state()
        if current in ("on", "off"):
            break
        time.sleep(1)
    if current not in ("on", "off"):
        raise BridgeError("Polling automation state unavailable; inspect Home Assistant")
    desired = "on" if enabled else "off"
    if current != desired:
        schlage_api("services/automation/turn_" + desired, "POST", {"entity_id": SCHLAGE_POLL_ENTITY})
    if schlage_poll_state() != desired:
        raise BridgeError("Polling automation state not verified")
    return desired


WATCHDOG_PATH = "/data/horus_kiosk_watchdog.enabled"
WATCHDOG_EVENT = "horus_kiosk_heartbeat"
WATCHDOG_PHASES = frozenset(("healthy", "protected", "main_stale", "render_stale", "camera_stale"))
WATCHDOG_LEDGER = "/data/horus_kiosk_watchdog_recovery.json"
WATCHDOG_STATUS = {"connected": False, "phase": "waiting", "last_heartbeat": None,
                   "last_recovery": None, "recoveries": 0}
WATCHDOG_STATE_LOCK = threading.Lock()


class KioskWatchdog:
    def __init__(self):
        self.last = None
        self.phase = "waiting"
        self.bad = 0
        self.last_recovery = None
        self.attempts = []

    def beat(self, phase, now):
        if phase not in WATCHDOG_PHASES:
            return False
        if self.last is not None and now - self.last < 2:
            return False
        self.last = now
        self.phase = phase
        self.bad = self.bad + 1 if phase in ("main_stale", "render_stale", "camera_stale") else 0
        return True

    def reason(self, now):
        # Require a real heartbeat before arming; no false recovery of old clients.
        if self.last is None or self.phase == "protected":
            return None
        if self.last_recovery is not None and now - self.last_recovery < 300:
            return None
        self.attempts = [t for t in self.attempts if now - t < 3600]
        if len(self.attempts) >= 3:
            return None
        if now - self.last >= 15:
            return "missing heartbeat"
        # The frontend already requires ten continuous seconds of measured failure.
        if self.phase == "camera_stale" and now - self.last <= 5:
            return self.phase
        if self.bad >= 2:
            return self.phase
        return None

    def recovered(self, now):
        self.last_recovery = now
        self.attempts.append(now)
        self.bad = 0


def watchdog_enabled():
    return os.path.isfile(WATCHDOG_PATH)


def set_watchdog(enabled):
    if enabled:
        with WATCHDOG_STATE_LOCK:
            if not WATCHDOG_STATUS["connected"] or not WATCHDOG_STATUS["last_heartbeat"]:
                raise BridgeError("Apply the watchdog dashboard first and wait for a live kiosk heartbeat")
        with open(WATCHDOG_PATH, "w", encoding="utf-8") as handle:
            handle.write("owner approved\n")
    elif os.path.exists(WATCHDOG_PATH):
        os.unlink(WATCHDOG_PATH)


def watchdog_reserve_recovery():
    """Persist the shared cooldown before issuing any refresh, including across reconnects."""
    now = time.time()
    try:
        with open(WATCHDOG_LEDGER, encoding="utf-8") as handle:
            data = json.load(handle)
        if not isinstance(data, list) or any(type(t) not in (int, float) or not 0 <= t <= now for t in data):
            return False
    except FileNotFoundError:
        data = []
    except (OSError, ValueError):
        return False
    data = [t for t in data if now - t < 3600]
    if len(data) >= 3 or (data and now - max(data) < 300):
        return False
    try:
        assets.atomic(__import__("pathlib").Path(WATCHDOG_LEDGER), json.dumps(data + [now]).encode("utf-8"), mode=0o600)
    except (OSError, ValueError):
        return False
    return True


def watchdog_guard():
    # Never interrupt the alarm, doorbell, sleep, maintenance, or a different page.
    def state(entity):
        return schlage_api("states/" + entity)
    prefix = "entryway_fuller_family_kiosk_"
    if state("switch."+prefix+"screen").get("state") != "on":
        return False
    if state("switch."+prefix+"screensaver").get("state") != "off":
        return False
    if state("switch."+prefix+"maintenance_mode").get("state") != "off":
        return False
    url = state("sensor."+prefix+"current_page").get("state")
    actual = urlsplit(url or "")
    expected = urlsplit(KIOSK_URL)
    if (actual.scheme, actual.netloc, actual.path) != (expected.scheme, expected.netloc, expected.path) or parse_qs(actual.query).get("horus_kiosk") != ["1"]:
        return False
    if state("alarm_control_panel.home_alarm").get("state") not in ("disarmed","armed_home","armed_away","armed_night","armed_vacation","armed_custom_bypass"):
        return False
    doorbell = state("script.horus_doorbell_live_view")
    if doorbell.get("state") != "off":
        return False
    stamp = doorbell.get("attributes",{}).get("last_triggered")
    cache = state("button."+prefix+"clear_browser_cache").get("state")
    for value in (stamp,cache):
        if value and value not in ("unknown","unavailable"):
            age = (datetime.datetime.now(datetime.timezone.utc)-datetime.datetime.fromisoformat(value.replace("Z","+00:00"))).total_seconds()
            if age < 60:
                return False
    return True


def watchdog_backoff(failures):
    """Kiosk watchdog reconnect delay: 5 s doubling to 60 s (prompt, but bounded during Core restarts)."""
    return min(60, 5 * 2 ** max(0, min(4, failures - 1)))


def watchdog_worker():
    from websockets.sync.client import connect
    reporter = gallery_observations.Reporter(log=LOG)
    failures = 0
    while True:
        try:
            token = os.environ.get("SUPERVISOR_TOKEN")
            if not token:
                raise BridgeError("Supervisor token unavailable")
            with connect("ws://supervisor/core/websocket",open_timeout=8,close_timeout=3,max_size=MAX_RESPONSE) as ws:
                if json.loads(ws.recv(timeout=8)).get("type") != "auth_required":
                    raise BridgeError("Watchdog challenge failed")
                ws.send(json.dumps({"type":"auth","access_token":token}))
                if json.loads(ws.recv(timeout=8)).get("type") != "auth_ok":
                    raise BridgeError("Watchdog authorization failed")
                ws.send(json.dumps({"id":1,"type":"subscribe_events","event_type":WATCHDOG_EVENT}))
                if not json.loads(ws.recv(timeout=8)).get("success"):
                    raise BridgeError("Watchdog subscription failed")
                monitor = KioskWatchdog()
                failures = 0
                reporter.clear("watchdog", "Kiosk watchdog connection restored")
                with WATCHDOG_STATE_LOCK:
                    WATCHDOG_STATUS.update(connected=True,phase="waiting",last_heartbeat=None)
                next_check = time.monotonic()
                while True:
                    try:
                        msg = json.loads(ws.recv(timeout=max(.05,min(5,next_check-time.monotonic()))))
                        event = msg.get("event",{})
                        data = event.get("data",{})
                        if event.get("event_type") == WATCHDOG_EVENT and data.get("version") == 1 and monitor.beat(data.get("phase"),time.monotonic()):
                            with WATCHDOG_STATE_LOCK:
                                WATCHDOG_STATUS.update(phase=monitor.phase,last_heartbeat=datetime.datetime.now(datetime.timezone.utc).isoformat())
                    except TimeoutError:
                        pass
                    now = time.monotonic()
                    if now < next_check:
                        continue
                    next_check = now + 2
                    reason = monitor.reason(now)
                    if reason and watchdog_enabled() and LOCK.acquire(blocking=False):
                        try:
                            if watchdog_enabled() and watchdog_guard() and watchdog_reserve_recovery():
                                monitor.recovered(now)
                                ok = refresh_kiosk_after_apply()
                                with WATCHDOG_STATE_LOCK:
                                    WATCHDOG_STATUS["last_recovery"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
                                    WATCHDOG_STATUS["recoveries"] += 1
                                LOG.warning("Kiosk watchdog recovery: %s; commands accepted=%s",reason,ok)
                        except Exception:
                            LOG.warning("Kiosk watchdog recovery guard failed; no further action")
                        finally:
                            LOCK.release()
        except Exception as exc:
            with WATCHDOG_STATE_LOCK:
                WATCHDOG_STATUS.update(connected=False,phase="disconnected",last_heartbeat=None)
            failures += 1
            reporter.report("watchdog", "Kiosk watchdog connection unavailable: %s", type(exc).__name__)
            time.sleep(watchdog_backoff(failures))


def promotion_test_markup():
    """Eight real-stream synthetic tests; Heru uses the existing REFLEX test."""
    token = os.environ.get("SUPERVISOR_TOKEN")
    attrs = {}
    if token:
        try:
            req = Request("http://supervisor/core/api/states/sensor.horus_blink_motion", headers={"Authorization":"Bearer "+token})
            with urlopen(req, timeout=4) as response:
                attrs = json.loads(response.read(100000)).get("attributes", {})
        except Exception:
            pass
    out = '<div class="module"><h2>Test a camera on the wall tablet</h2><p>Shows that camera full screen for up to 45 seconds, as if it saw motion. Open Home on the tablet first. Real motion wins.</p>'
    state = attrs.get("promotion_test")
    if attrs.get("component_version") == "1.5.2" and isinstance(state, dict):
        if state.get("active"):
            out += '<p>Test active. No second test may start.</p>' + form_button("/promotion-test-cancel", "Cancel test", danger=True)
        else:
            out += '<div class="actions">'
            for key in background.CAMERAS[:8]:
                hidden = '<input type="hidden" name="camera" value="' + html.escape(key, quote=True) + '">'
                out += form_button("/promotion-test-start", "Test " + background.CAMERA_NAMES[key], hidden)
            out += '</div>'
        for key, label in (("active", "Active"), ("last", "Last result")):
            if isinstance(state.get(key), dict):
                out += '<h3>' + label + '</h3><pre style="white-space:pre-wrap">' + html.escape(json.dumps(state[key], indent=2)) + '</pre>'
        out += action_link("operational", "Refresh test results", secondary=True)
    else:
        out += '<p class="muted">Not available with the camera version installed now.</p>'
    return out + '</div>'


def reflex_diagnostics_markup():
    token = os.environ.get("SUPERVISOR_TOKEN")
    attrs = {}
    if token:
        try:
            req = Request("http://supervisor/core/api/states/sensor.horus_reflex_motion_diagnostics", headers={"Authorization":"Bearer "+token})
            with urlopen(req, timeout=4) as response:
                attrs = json.loads(response.read(100000)).get("attributes", {})
        except Exception:
            pass
    result = '<div class="module"><h2>Test Heru\'s camera on the wall tablet</h2><p>Shows the nursery as if there was motion. Sends no phone notification.</p>'
    if attrs.get("source") == "reflex_timing_v1":
        result += form_button("/reflex-test-motion", "Test Heru Motion")
        for key, label in (("latest_test","Latest test"),("latest_real","Latest real motion")):
            row = attrs.get(key)
            if isinstance(row, dict):
                result += '<h3>'+label+'</h3><pre style="white-space:pre-wrap">'+html.escape(json.dumps(row, indent=2))+'</pre>'
        result += action_link("operational", "Refresh timing results")
    else:
        result += '<p class="muted">Not available right now.</p>'
    return result+'</div>'

def sentinel_health_markup():
    """Read-only SENTINEL camera health (no service calls, no camera wake-ups)."""
    token = os.environ.get("SUPERVISOR_TOKEN")
    data = {}
    if token:
        try:
            req = Request("http://supervisor/core/api/states/sensor.horus_blink_camera_health", headers={"Authorization":"Bearer "+token})
            with urlopen(req, timeout=4) as response:
                data = json.loads(response.read(400000))
        except Exception:
            data = {}
    attrs = data.get("attributes", {}) if isinstance(data, dict) else {}
    result = '<div class="module"><h2>Camera health</h2>'
    cams = attrs.get("cameras")
    if not isinstance(cams, dict):
        return result + '<p>Camera health service not installed or unavailable.</p></div>'
    budget = attrs.get("reload_budget") or {}
    result += ('<p>Overall: <strong>' + html.escape(str(data.get("state"))) + '</strong> | Automatic reloads: '
               + html.escape(str(budget.get("hour"))) + '/' + html.escape(str(budget.get("hour_limit"))) + ' this hour, '
               + html.escape(str(budget.get("day"))) + '/' + html.escape(str(budget.get("day_limit"))) + ' today | Vendor throttle: '
               + ("active" if attrs.get("api_throttled_until") else "none") + '</p><table class="health"><tr><th>Camera</th><th>Health</th><th>Live</th><th>Circuit</th><th>Last verified playback</th><th>Stream errors (5 min)</th></tr>')
    for camera in sorted(cams):
        row = cams[camera] if isinstance(cams[camera], dict) else {}
        verified = row.get("last_verified_playback")
        verified = time.strftime("%H:%M:%S", time.localtime(verified)) if isinstance(verified, (int, float)) else "not verified"
        result += ('<tr><td>' + html.escape(camera.split(".", 1)[-1]) + '</td><td>' + html.escape(str(row.get("state")).replace("_", " ")) + '</td><td>'
                   + ("paused" if row.get("suspend_playback") else "allowed") + '</td><td>' + html.escape(str(row.get("circuit"))) + '</td><td>'
                   + html.escape(verified) + '</td><td>' + html.escape(str(row.get("recent_stream_errors"))) + '</td></tr>')
    result += '</table>'
    motion = {}
    if token:
        try:
            req = Request("http://supervisor/core/api/states/sensor.horus_blink_motion", headers={"Authorization":"Bearer "+token})
            with urlopen(req, timeout=4) as response:
                motion = json.loads(response.read(200000))
        except Exception:
            motion = {}
    mattrs = motion.get("attributes", {}) if isinstance(motion, dict) else {}
    if isinstance(mattrs.get("cameras"), dict):
        counts = mattrs.get("counts") if isinstance(mattrs.get("counts"), dict) else {}
        result += ('<p>Standby motion: mode <strong>' + html.escape(str(mattrs.get("mode"))) + '</strong> | active: '
                   + html.escape(", ".join(sorted(mattrs["cameras"])) or "none") + ' | accepted ' + html.escape(str(counts.get("accepted", 0)))
                   + ', duplicates ' + html.escape(str(counts.get("duplicate", 0))) + ', stale ' + html.escape(str(counts.get("stale", 0)))
                   + ', released ' + html.escape(str(counts.get("cleared", 0))) + '</p>')
    if attrs.get("suppressed_duplicate_logs"):
        result += '<p class="muted">Duplicate errors collapsed: ' + html.escape(json.dumps(attrs["suppressed_duplicate_logs"])) + '</p>'
    return result + '</div>'

def reflex_test_motion():
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        raise BridgeError("Core authorization unavailable")
    req = Request("http://supervisor/core/api/services/horus_nanit_motion/test_motion?return_response", method="POST", data=b"{}", headers={"Authorization":"Bearer "+token,"Content-Type":"application/json"})
    try:
        with urlopen(req, timeout=10) as response:
            result = json.loads(response.read(100000)).get("service_response", {})
        if not result.get("event_id"):
            raise ValueError("Missing event ID")
        return result
    except Exception as exc:
        raise BridgeError("Test motion not confirmed by Core") from exc

def refresh_kiosk_after_apply():
    """Owner-tested full webpage navigation; never exit Fully Kiosk or reboot."""
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        return False
    headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}
    def service(action, data):
        for attempt in range(2):
            try:
                req = Request("http://supervisor/core/api/services/" + action,
                              method="POST", data=json.dumps(data).encode("utf-8"),
                              headers=headers)
                with urlopen(req, timeout=15) as response:
                    response.read(100000)
                return True
            except Exception:
                LOG.warning("Post-apply kiosk refresh failed: %s attempt %d", action, attempt+1)
                if attempt == 0:
                    time.sleep(2)
        return False
    cleared = service("button/press", {"entity_id": "button.entryway_fuller_family_kiosk_clear_browser_cache"})
    time.sleep(2)
    blanked = False
    returned = False
    try:
        blanked = service("fully_kiosk/load_url", {"device_id": KIOSK_DEVICE, "url": "about:blank"})
        time.sleep(2)
    finally:
        returned = service("fully_kiosk/load_url", {"device_id": KIOSK_DEVICE, "url": KIOSK_URL})
        if not returned:
            returned = service("button/press", {"entity_id": "button.entryway_fuller_family_kiosk_load_start_url"})
    return cleared and blanked and returned


def validate_reflex_suite_config():
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        raise BridgeError("Core configuration validation authorization unavailable")
    req = Request("http://supervisor/core/api/config/core/check_config", method="POST", data=b"{}", headers={"Authorization":"Bearer "+token,"Content-Type":"application/json"})
    try:
        with urlopen(req, timeout=45) as response:
            result = json.loads(response.read(100000))
    except Exception as exc:
        raise BridgeError("Core configuration validation unavailable") from exc
    if result.get("result") != "valid":
        raise BridgeError("Core configuration did not validate")
    return True

def validate_and_restart_eye(clear_kiosk_cache=True):
    """Fixed, owner-approved restart only, after a successful Core config check.
    clear_kiosk_cache=False for native-only releases: no browser cache clear is needed."""
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        raise BridgeError("Staged but restart not requested: supervisor token unavailable")
    headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}
    def post(path):
        req = Request("http://supervisor/core/api/" + path, method="POST",
                      data=b"{}", headers=headers)
        with urlopen(req, timeout=45) as response:
            return json.loads(response.read(100000))
    try:
        result = post("config/core/check_config")
    except Exception as exc:
        raise BridgeError("Staged but restart not requested: Core validation unavailable") from exc
    if not isinstance(result, dict) or result.get("result") != "valid":
        raise BridgeError("Staged but restart blocked: Core configuration did not validate")
    # Clear browser cache first; versioned assets protect against old JS. Native-only releases skip it.
    if clear_kiosk_cache:
        try:
            req = Request("http://supervisor/core/api/services/button/press", method="POST",
                          data=json.dumps({"entity_id":"button.entryway_fuller_family_kiosk_clear_browser_cache"}).encode(),
                          headers=headers)
            with urlopen(req, timeout=15) as response:
                response.read(100000)
        except Exception:
            LOG.warning("Pre-restart kiosk cache clear unavailable")
    # The old frontend stays loaded across a websocket reconnect. Explicitly
    # reload once Core has actually gone away and returned, without blanking.
    def reload_after_restart():
        down = False
        deadline = time.monotonic() + 240
        while time.monotonic() < deadline:
            try:
                req = Request("http://supervisor/core/api/config", headers=headers)
                with urlopen(req, timeout=5) as response:
                    config = json.loads(response.read(100000))
                running = config.get("state") == "RUNNING"
                if not running:
                    down = True
                elif down:
                    req = Request("http://supervisor/core/api/services/fully_kiosk/load_url",
                                  method="POST",
                                  data=json.dumps({"device_id":KIOSK_DEVICE,"url":KIOSK_URL}).encode(),
                                  headers=headers)
                    try:
                        with urlopen(req, timeout=15) as response:
                            response.read(100000)
                        LOG.info("ILLUMINATED post-restart kiosk reload accepted")
                        return
                    except Exception:
                        pass
            except Exception:
                down = True
            time.sleep(2)
        LOG.warning("ILLUMINATED post-restart kiosk reload not confirmed")
    worker = threading.Thread(target=reload_after_restart, name="illuminated-eye-reload", daemon=True)
    # Start observing before the request so a fast restart cannot be missed.
    worker.start()
    try:
        post("services/homeassistant/restart")
    except Exception:
        return "Configuration valid; restart requested, acknowledgement unavailable. Kiosk reload will be attempted only after Core returns."
    return "Configuration valid; Core restart accepted; kiosk reload armed."


def script_request(script_id, method="GET", document=None):
    removable = {**tv_power_presets(), **living_remote_presets(), **tv_local_created(), **tv_home_created(), **ac_cool_on_created(), **household_mode_created()}
    allowed = {**preset_scripts(), **removable}
    if script_id not in allowed or method not in ("GET", "POST", "DELETE") or (method == "DELETE" and script_id not in removable):
        raise BridgeError("Unapproved script operation")
    # The five AC IDs have two approved forms: the released one and the verified one that replaces it.
    # Four TV IDs too: the released form, the one that works without SmartThings, and for two of them the one that shows the Apple TV home screen.
    if method == "POST" and document not in (allowed[script_id], ac_verified_presets().get(script_id, allowed[script_id]), tv_local_replaced().get(script_id, allowed[script_id]), tv_home_replaced().get(script_id, allowed[script_id]), living_volume_replaced().get(script_id, allowed[script_id])):
        raise BridgeError("Script differs from approved fixed preset")
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        raise BridgeError("Supervisor token unavailable")
    req = Request("http://supervisor/core/api/config/script/config/" + script_id,
                  method=method,
                  data=None if document is None else json.dumps(document).encode("utf-8"),
                  headers={"Authorization": "Bearer " + token,
                           "Content-Type": "application/json"})
    try:
        with urlopen(req, timeout=20) as response:
            body = response.read(100_000)
            return json.loads(body) if body else {}
    except HTTPError as exc:
        if method == "GET" and exc.code == 404:
            return None
        raise BridgeError("Home Assistant script API HTTP " + str(exc.code)) from None
    except (URLError, TimeoutError):
        raise BridgeError("Home Assistant script API unreachable") from None


def install_household_sleep_helper():
    result = helper_command("input_boolean/list")
    rows = result if isinstance(result, list) else result.get("items", []) if isinstance(result, dict) else None
    if not isinstance(rows, list):
        raise BridgeError("Unexpected helper list")
    existing = next((row for row in rows if isinstance(row, dict) and row.get("id") == "horus_household_sleeping"), None)
    if existing is not None:
        if existing.get("name") != "HORUS Household Sleeping":
            raise BridgeError("Household sleep helper ID belongs to another control")
        return False
    added = helper_command("input_boolean/create", name="HORUS Household Sleeping", icon="mdi:sleep")
    if not isinstance(added, dict) or added.get("id") != "horus_household_sleeping":
        raise BridgeError("Household sleep helper ID did not match")
    return True


def install_family_controls():
    current = helper_command("input_boolean/list")
    entries = current if isinstance(current, list) else (
        current.get("items", []) if isinstance(current, dict) else []
    )
    if not isinstance(entries, list):
        raise BridgeError("Unexpected helpers response")
    helper = next((item for item in entries if isinstance(item, dict)
                   and item.get("id") == "horus_heru_sleeping"), None)
    if helper is not None and helper.get("name") != "HORUS Heru Sleeping":
        raise BridgeError("Existing helper ID belongs to something else")
    if helper is None:
        added = helper_command("input_boolean/create",
                               name="HORUS Heru Sleeping", icon="mdi:sleep")
        if not isinstance(added, dict) or added.get("id") != "horus_heru_sleeping":
            raise BridgeError("Helper ID did not match expected value")
    # Optional, independently toggled streaming-library sections. Exact IDs only.
    for helper_id, helper_name in (
        ("horus_living_room_streaming", "HORUS Living Room Streaming"),
        ("horus_bedroom_streaming", "HORUS Bedroom Streaming"),
    ):
        existing = next((item for item in entries if isinstance(item, dict)
                         and item.get("id") == helper_id), None)
        if existing is not None and existing.get("name") != helper_name:
            raise BridgeError("Existing helper ID belongs to something else: " + helper_id)
        if existing is None:
            added = helper_command("input_boolean/create",
                                   name=helper_name, icon="mdi:television-play")
            if not isinstance(added, dict) or added.get("id") != helper_id:
                raise BridgeError("Streaming helper ID did not match expected value")
    for key, preset in preset_scripts().items():
        existing = script_request(key)
        if existing is not None:
            # Never silently reuse someone else's script with the same ID.
            config = existing.get("config", existing) if isinstance(existing, dict) else {}
            if not isinstance(config, dict) or any(
                config.get(field) != preset[field] for field in ("alias", "sequence", "mode")
            ):
                raise BridgeError("Existing script conflicts with " + key)
            continue
        script_request(key, "POST", preset)
    return len(preset_scripts())


def required_preset_ids(config):
    presets = preset_scripts()
    found = set()
    def inspect(node):
        if isinstance(node, list):
            for item in node:
                inspect(item)
        elif isinstance(node, dict):
            if node.get("perform_action") == "script.turn_on":
                ids = node.get("target", {}).get("entity_id")
                if isinstance(ids, str) and ids.startswith("script.horus_"):
                    ident = ids.removeprefix("script.")
                    if ident not in presets:
                        raise BridgeError("Unknown HORUS family control in proposal: " + ident)
                    found.add(ident)
            for value in node.values():
                inspect(value)
    inspect(config)
    return found


def validate_required_controls(config):
    requested = required_preset_ids(config)
    if "horus_heru_sleep" in requested or "horus_heru_awake" in requested:
        entries = helper_command("input_boolean/list")
        items = entries if isinstance(entries, list) else (
            entries.get("items", []) if isinstance(entries, dict) else []
        )
        if not any(isinstance(row, dict) and row.get("id") == "horus_heru_sleeping"
                   for row in items):
            raise MissingControls("Heru sleep helper is not installed")
    # Streaming menus are hidden unless their exact, separately owned helper exists.
    helper_ids = {"horus_living_room_streaming", "horus_bedroom_streaming", "horus_household_sleeping"}
    serialized = canonical(config)
    needed = {ident for ident in helper_ids if "input_boolean." + ident in serialized}
    if needed:
        rows = helper_command("input_boolean/list")
        entries = rows if isinstance(rows, list) else (
            rows.get("items", []) if isinstance(rows, dict) else []
        )
        present = {item.get("id") for item in entries if isinstance(item, dict)}
        if not needed.issubset(present):
            raise MissingControls("Required dashboard helpers need installation: " +
                                  ", ".join(sorted(needed - present)))
    presets = preset_scripts()
    missing = []
    for script_id in sorted(requested):
        expected = presets[script_id]
        current = script_request(script_id)
        actual = current.get("config", current) if isinstance(current, dict) else {}
        if not isinstance(actual, dict) or any(
            actual.get(field) != expected[field] for field in ("alias", "sequence", "mode")
        ):
            missing.append(script_id)
    if missing:
        raise MissingControls(
            "Required controls need installation or updating: " + ", ".join(missing[:8]) +
            (" (and more)" if len(missing) > 8 else "")
        )


def review_representation(config):
    """Display data-image payloads by content hash, not a wall of URI-encoded SVG.

    The exact unabridged diff is available separately. This is never the
    configuration submitted to Home Assistant.
    """
    def walk(node):
        if isinstance(node, list):
            return [walk(item) for item in node]
        if isinstance(node, dict):
            return {key: walk(value) for key, value in node.items()}
        if isinstance(node, str) and node.startswith("data:image/svg+xml,"):
            if len(node) > 2_000_000:
                raise BridgeError("SVG image exceeds preview limit")
            raw = unquote(node.partition(",")[2])
            fingerprint = hashlib.sha256(node.encode("utf-8")).hexdigest()
            labels = [html.unescape(value).strip()[:75] for value in
                      re.findall(r"<text\b[^>]*>([^<]*)</text>", raw, flags=re.I)]
            label_text = "; ".join(x for x in labels[:12] if x)
            return ("[SVG image: SHA256 " + fingerprint +
                    ", " + str(len(node)) + " chars" +
                    (", visible labels: " + label_text if label_text else "") + "]")
        return node
    return walk(config)


def removed_views(before, after):
    """Pages of the live dashboard whose path no longer exists in the proposal.

    A page counts only when its path identifies it: a non-empty string used once.
    Anything else stays in the ordinary line-by-line diff.
    """
    old = [v for v in before.get("views", []) if isinstance(v, dict)]
    paths = [v.get("path") for v in old]
    kept = [v.get("path") for v in after.get("views", []) if isinstance(v, dict)]
    return [v for v in old if isinstance(v.get("path"), str) and v["path"]
            and paths.count(v["path"]) == 1 and v["path"] not in kept]


def summarize_removed_views(before, after):
    """Compact preview only: one fingerprinted entry for each page deleted as a whole.

    Changed, added and moved content is never summarized, the size limit still applies,
    and the unabridged diff keeps every line of a deleted page.
    """
    removed = {v["path"] for v in removed_views(before, after)}
    if not removed:
        return before

    def entry(view):
        if not isinstance(view, dict) or view.get("path") not in removed:
            return view
        size = len(canonical(view).encode("utf-8"))
        return {"path": view["path"], "title": view.get("title", ""),
                "whole_page_deleted": "SHA256 " + digest(view) + ", " + str(size) + " bytes"}
    return {**before, "views": [entry(view) for view in before["views"]]}


def removed_views_notice(before, after):
    """Names every page the approval deletes, above the diff."""
    views = removed_views(before, after)
    if not views:
        return ""
    rows = "".join("<li>" + html.escape(str(v.get("title") or v["path"])) + " (" + html.escape(v["path"]) + ")</li>"
                   for v in views)
    return ('<div class="module alert"><h2>Pages this deletes: ' + str(len(views)) + '</h2><ul>' + rows +
            '</ul><p>A backup is saved first. Restore previous dashboard brings them back.</p></div>')


def compare_dashboard_configs(before, after, compact=True):
    if compact:
        before = summarize_removed_views(before, after)
    old = review_representation(before) if compact else before
    new = review_representation(after) if compact else after
    prior = json.dumps(old, ensure_ascii=False, indent=2, sort_keys=True).splitlines()
    proposed = json.dumps(new, ensure_ascii=False, indent=2, sort_keys=True).splitlines()
    return "\n".join(difflib.unified_diff(
        prior, proposed, fromfile="CURRENT", tofile="PROPOSED", lineterm=""))


def page(title, content):
    # CSP-compatible Home Assistant ingress interface. The only script is ONE_TAP, nonce-locked by Handler.show.
    style = """*{box-sizing:border-box}
    :root{color-scheme:dark;--iron:#000;--batten:#eee9e1;--limestone:#b9afa0;
    --slate:#9a9084;--lantern:#f3b55c;--boxwood:#9dbb97;--signal:#ff927c;
    --hair:rgba(238,233,225,.15);--serif:"Cardo","Iowan Old Style",Georgia,serif;
    --sans:"Fira Sans",system-ui,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}
    html{min-height:100%;background:var(--iron)}
    body{isolation:isolate;position:relative;margin:0;min-height:100vh;min-height:100dvh;
    padding:clamp(20px,6vw,64px) clamp(16px,4vw,44px);font:16px/1.55 var(--sans);
    color:var(--batten);background:radial-gradient(ellipse at 82% 0%,#10100e 0%,transparent 55%),#000}
    body:before,body:after{content:"";position:fixed;inset:0;z-index:-1;pointer-events:none}
    body:before{background:radial-gradient(ellipse at 16% 78%,rgba(169,193,201,.065),transparent 40%),radial-gradient(ellipse at 80% 12%,rgba(243,181,92,.10),transparent 36%);animation:atmosphere 22s ease-in-out infinite alternate}
    body:after{background:radial-gradient(ellipse at 62% 15%,rgba(243,181,92,.10),transparent 46%),radial-gradient(ellipse at 32% 90%,rgba(194,184,228,.04),transparent 40%);
    animation:lantern-drift 18s ease-in-out infinite alternate}
    main{max-width:860px;margin:0 auto;position:relative;isolation:isolate;overflow:hidden;
    padding:clamp(22px,4vw,44px);border:1px solid var(--hair);border-radius:26px;
    background:linear-gradient(145deg,rgba(11,11,11,.90),rgba(1,1,1,.96) 62%);
    box-shadow:0 28px 100px #0009,inset 0 1px 0 rgba(238,233,225,.09);
    animation:arrival .48s cubic-bezier(.2,.75,.25,1) both}
    main:before{content:"";position:absolute;inset:0 12% auto;height:1px;
    background:linear-gradient(90deg,transparent,var(--lantern),transparent);opacity:.65;pointer-events:none;animation:edge-breathe 7s ease-in-out infinite alternate}
    .brand{display:flex;align-items:center;gap:20px;margin-bottom:26px;padding-bottom:24px;
    border-bottom:1px solid var(--hair)}
    .mark{position:relative;flex:0 0 68px;width:68px;height:68px;display:grid;place-items:center;
    border-radius:50%;color:var(--lantern);background:radial-gradient(circle,#15110c,#030303 72%);
    border:1px solid rgba(243,181,92,.48);box-shadow:0 0 38px rgba(243,181,92,.12);
    font:400 33px/1 var(--serif);letter-spacing:-.06em}
    .mark:before,.mark:after{content:"";position:absolute;border-radius:50%;pointer-events:none}
    .mark:before{inset:5px;border:1px solid rgba(243,181,92,.23)}
    .mark:after{inset:-5px;border:1px solid transparent;border-top-color:var(--lantern);
    border-right-color:rgba(243,181,92,.17);animation:orbit 18s linear infinite}
    .brand>div:last-child{min-width:0}
    .eyebrow{margin:0 0 5px;color:var(--lantern);letter-spacing:.19em;font-size:10px;font-weight:650}
    h1{font:400 clamp(29px,5vw,44px)/1.08 var(--serif);margin:0;color:var(--batten);
    letter-spacing:-.025em;overflow-wrap:anywhere}
    h2{font:400 21px/1.3 var(--serif);color:var(--batten);margin:0 0 12px}
    p{margin:12px 0;color:var(--limestone);overflow-wrap:anywhere}
    .muted{color:var(--slate);font-size:13px;line-height:1.55}
    strong{color:var(--batten);font-weight:650}
    .status{display:inline-flex;align-items:center;gap:7px;border:1px solid rgba(157,187,151,.25);
    color:var(--boxwood);background:rgba(157,187,151,.06);border-radius:99px;padding:5px 10px;
    font-size:10px;font-weight:700;letter-spacing:.12em}
    .status:before{content:"";width:6px;height:6px;border-radius:50%;background:currentColor;
    box-shadow:0 0 10px currentColor}
    .module{padding:18px 20px;margin:16px 0;border-radius:16px;border:1px solid var(--hair);
    background:linear-gradient(145deg,rgba(238,233,225,.055),rgba(238,233,225,.018))}
    .module.good{border-left:2px solid var(--boxwood)}
    .module.good p:last-child{margin-bottom:0}
    .module.alert{border-color:rgba(255,146,124,.4);border-left:2px solid var(--signal)}
    .module.alert .status{color:var(--signal);border-color:rgba(255,146,124,.3);background:rgba(255,146,124,.06)}
    .actions{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px;margin:18px 0}
    .actions:has(> :only-child){grid-template-columns:1fr}
    form{margin:0;min-width:0}.actions form{display:block}
    .control,button{display:flex;align-items:center;justify-content:center;text-align:center;
    position:relative;gap:12px;min-height:64px;width:100%;padding:16px 14px;border-radius:12px;
    text-decoration:none;font:600 15px/1.35 var(--sans);letter-spacing:.01em;cursor:pointer;
    border:1px solid var(--hair);background:rgba(238,233,225,.055);color:var(--batten);
    box-shadow:inset 0 1px 0 rgba(238,233,225,.07);overflow-wrap:anywhere;
    transition:background .2s,border-color .2s,box-shadow .2s,transform .16s}
    .control:before,button:before{content:"";width:8px;height:8px;border-radius:50%;
    flex:0 0 8px;background:var(--lantern);box-shadow:0 0 12px rgba(243,181,92,.45)}
    .primary{background:linear-gradient(130deg,#16120d,#080807 80%);
    border-color:rgba(243,181,92,.42);color:#f6ead7}
    .secondary{background:linear-gradient(130deg,#151515,#070707);border-color:rgba(238,233,225,.19)}
    .secondary:before{background:var(--limestone);box-shadow:none}
    .danger{background:linear-gradient(130deg,#1b100e,#080605);border-color:rgba(255,146,124,.46);color:#ffe1d8}
    .danger:before{background:var(--signal);box-shadow:0 0 12px rgba(255,146,124,.25)}
    @media(hover:hover){.control:hover,button:not(:disabled):hover{transform:translateY(-2px);
    background:#211b12;border-color:var(--lantern);box-shadow:0 9px 26px #0006}
    .danger:not(:disabled):hover{background:#2b1814;border-color:var(--signal)}}
    .control:active,button:not(:disabled):active{transform:scale(.985)}
    .control:focus-visible,button:focus-visible,summary:focus-visible{outline:2px solid var(--lantern);outline-offset:4px}
    button:disabled{opacity:.42;cursor:not-allowed;box-shadow:none}
    button:disabled:before{box-shadow:none}
    .module input{color:inherit}
    details{margin:17px 0;border:1px solid var(--hair);border-radius:12px;background:#080808}
    summary{padding:16px 18px;cursor:pointer;color:var(--lantern);font-weight:600}
    details:not(.control-disclosure)[open] summary{border-bottom:1px solid var(--hair)}details pre{margin:12px}
    /* Every home control uses the same box, regardless of native element. */
    .home-actions{--home-control-height:64px;align-items:start}
    .home-actions > .control,.home-actions > form > .control,
    .home-actions > .control-disclosure > .control{
    height:var(--home-control-height);min-height:var(--home-control-height);
    padding:8px 14px}
    .home-actions > .control-disclosure{min-width:0;margin:0;padding:0;border:0;
    border-radius:0;background:transparent}
    .control-disclosure > summary.control{list-style:none}
    .control-disclosure > summary.control::-webkit-details-marker{display:none}
    .control-disclosure > summary.control::marker{content:""}
    .control-disclosure > summary.control{padding-inline:28px}
    .control-disclosure > summary.control:after{content:"";position:absolute;right:14px;top:50%;width:8px;height:8px;border-right:2px solid var(--lantern);border-bottom:2px solid var(--lantern);transform:translateY(-70%) rotate(45deg);transition:transform .16s}
    .control-disclosure[open] > summary.control:after{transform:translateY(-30%) rotate(225deg)}
    .control-disclosure > .disclosure-body{padding:0;min-width:0}
    .control-disclosure > .disclosure-body .actions{grid-template-columns:1fr}
    @media(max-width:520px){.home-actions{--home-control-height:58px}}
    .gallery-upload{position:relative}
    .gallery-upload .gallery-picker{overflow:hidden}
    .gallery-upload input[type=file]{position:absolute;top:0;left:0;width:100%;height:var(--home-control-height);opacity:0;cursor:pointer}
    .gallery-upload:has(input[type=file]:focus-visible) .gallery-picker{outline:2px solid var(--lantern);outline-offset:4px}
    .gallery-upload .gallery-confirm{display:none;margin-top:10px}
    .gallery-upload:has(input[type=file]:valid) .gallery-confirm{display:block}
    .gallery-upload:has(input[type=file]:valid) input[type=file]{position:static;opacity:1;width:100%;height:auto;min-width:0;margin-top:10px;color:inherit}


    pre{white-space:pre-wrap;overflow-wrap:anywhere;max-height:55vh;overflow:auto;
    font:12px/1.55 ui-monospace,SFMono-Regular,Consolas,monospace;background:#000;
    color:#ded5c6;border:1px solid var(--hair);padding:16px;border-radius:12px;tab-size:2}
    code{color:#f0c990}a:not(.control){color:var(--lantern)}
    @keyframes arrival{from{opacity:0;transform:translateY(9px)}to{opacity:1;transform:translateY(0)}}
    @keyframes orbit{to{transform:rotate(360deg)}}
    @keyframes lantern-drift{from{opacity:.3;transform:translate3d(-3%,0,0) scale(1)}to{opacity:.9;transform:translate3d(4%,2%,0) scale(1.14)}}
    @keyframes atmosphere{from{opacity:.3;transform:translate3d(-4%,2%,0) scale(1.04)}to{opacity:.85;transform:translate3d(5%,-2%,0) scale(1.16)}}
    @keyframes edge-breathe{from{opacity:.25}to{opacity:.85}}
    @keyframes control-arrival{from{opacity:0;transform:translateY(6px)}to{opacity:1;transform:translateY(0)}}
    .actions>*{animation:control-arrival .46s ease-out backwards}
    .actions>*:nth-child(2){animation-delay:65ms}.actions>*:nth-child(3){animation-delay:130ms}.actions>*:nth-child(4){animation-delay:195ms}
    @media(max-width:520px){.actions{grid-template-columns:1fr;gap:10px}.brand{gap:15px;padding-bottom:19px;margin-bottom:19px}
    .mark{width:54px;height:54px;flex-basis:54px;font-size:28px}
    .control,button{min-height:58px}.module{padding:15px 16px}}
    @media(prefers-reduced-motion:reduce){*,*::before,*::after{animation:none!important;transition:none!important;scroll-behavior:auto!important}}
    """ + simple_home.CSS
    body = ('<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1">'
            '<meta charset="utf-8"><title>' + html.escape(title) + '</title>'
            '<style>' + style + '</style></head><body><main><header class="brand">'
            '<div class="mark">H</div><div><p class="eyebrow">' + ("FULLER FAMILY" if title == "Horus" else "HORUS / FULLER FAMILY") + '</p><h1>' +
            html.escape(title) + '</h1></div></header>' + content + '</main></body></html>')
    return body.encode("utf-8")


def form_button(action, label, extra="", danger=False):
    if action not in ("/trash-calendar-apply", "/trash-calendar-rollback", "/camera-count-apply", "/camera-count-rollback", "/household-mode-apply", "/household-mode-rollback", "/page-way-out-apply", "/page-way-out-rollback", "/living-volume-apply", "/living-volume-rollback", "/ac-cool-on-apply", "/ac-cool-on-rollback", "/ac-power-apply", "/ac-power-rollback", "/tv-home-apply", "/tv-home-rollback", "/tv-local-apply", "/tv-local-rollback", "/page-idle-apply", "/page-idle-rollback", "/ac-instant-apply", "/ac-instant-rollback", "/standby-lock-apply", "/standby-lock-rollback", "/ac-startup-apply", "/ac-startup-complete", "/ac-startup-rollback", "/ac-verified-apply", "/ac-verified-complete", "/ac-verified-rollback", "/remote-refine-apply", "/remote-refine-rollback", "/remote-apply", "/remote-rollback", "/dashboard-experience-apply", "/dashboard-experience-rollback", "/veritas-nanit-apply", "/veritas-nanit-rollback", "/stabilization-apply", "/stabilization-rollback", "/nursery-no-tv-apply", "/nursery-no-tv-rollback", "/nursery-paired-apply", "/nursery-paired-rollback", "/hatch-player-apply", "/hatch-player-rollback", "/nursery-polish-apply", "/nursery-polish-rollback", "/nursery-apply", "/nursery-rollback", "/fullpage-apply", "/fullpage-rollback", "/security-center-apply", "/security-center-rollback", "/ipad-polish-apply", "/ipad-polish-rollback", "/ipad-immersive-apply", "/ipad-immersive-rollback", "/velocity-refinement-apply", "/velocity-refinement-rollback", "/promotion-install", "/promotion-rollback", "/promotion-test-start", "/promotion-test-cancel", "/veritas-apply", "/veritas-rollback", "/veritas-reconcile", "/camera-presentation-apply", "/camera-presentation-rollback", "/guardian-reflow-apply", "/guardian-reflow-rollback", "/sentinel-apply", "/sentinel-rollback", "/reflex-test-motion", "/reflex-suite-apply", "/reflex-suite-rollback", "/reflex-stage", "/reflex-rollback", "/sync", "/apply", "/kiosk-reload", "/rollback", "/setup-household", "/setup-household-sleep", "/recover-assets", "/schlage-enable", "/schlage-disable", "/watchdog-enable", "/watchdog-disable", "/nanit-stage", "/nanit-latency-stage", "/nanit-latency-rollback", "/blink-recovery-stage", "/blink-recovery-rollback", "/household-watchdogs-stage", "/household-watchdogs-rollback", "/playback-recovery-stage", "/playback-recovery-rollback", "/playback-dot-stage", "/playback-dot-rollback", "/reolink-isolation-stage", "/reolink-isolation-rollback", "/camera-continuity-apply", "/camera-continuity-resume", "/camera-continuity-rollback", "/camera-reliability-apply", "/camera-reliability-resume", "/camera-reliability-rollback", "/gallery-upgrade-apply", "/gallery-upgrade-rollback", "/ambient-intelligence-apply", "/ambient-intelligence-resume", "/ambient-intelligence-rollback", "/illuminated-stage", "/illuminated-rollback", "/illuminated-progress-stage", "/illuminated-progress-rollback", "/illuminated-title-stage", "/illuminated-title-rollback", "/illuminated-eye-stage", "/illuminated-eye-rollback", "/illuminated-guard-stage", "/illuminated-guard-rollback", "/illuminated-standby-stage", "/illuminated-standby-rollback", "/illuminated-readiness-stage", "/illuminated-readiness-rollback", "/illuminated-continuous-stage", "/illuminated-continuous-rollback", "/illuminated-early-stage", "/illuminated-early-rollback", "/illuminated-mystery-stage", "/illuminated-mystery-rollback", "/reporting-enable", "/reporting-disable", "/aureus-apply", "/aureus-rollback", "/frontend-efficiency-apply", "/frontend-efficiency-rollback", "/gallery-image-recovery-apply", "/gallery-image-recovery-rollback", "/guardian-camera-apply", "/guardian-camera-rollback", "/manual-gallery-apply", "/manual-gallery-rollback", "/nanit-motion-stage", "/nanit-motion-rollback", "/gallery-ingest-stage", "/gallery-ingest-rollback", "/final-enhancements-stage", "/sports-record-rollback", "/nanit-watchdog-stage", "/nanit-watchdog-rollback", "/gallery-ready-rollback"):
        raise ValueError("Invalid form action")
    return ('<form action="' + html.escape(action.lstrip("/"), quote=True) + '" method="post">'
            '<input type="hidden" name="csrf" value="' + html.escape(CSRF, quote=True) + '">'
            + extra + '<button class="control ' + ("danger" if danger else "primary") +
            '" type="submit">' + html.escape(label) + '</button></form>')


def home_gallery_upload():
    return ('<form class="gallery-upload" method="post" action="manual-gallery-import" enctype="multipart/form-data">'
            '<input type="hidden" name="csrf" value="' + html.escape(CSRF, quote=True) + '">'
            '<label class="control plain gallery-picker" for="home-gallery-file">Add artwork</label>'
            '<input required type="file" name="artwork" accept=".zip,application/zip,application/x-zip-compressed" id="home-gallery-file" aria-label="Add artwork">'
            '<div class="gallery-confirm"><button class="control primary" type="submit">Import selected artwork</button></div></form>')


def action_link(path, label, secondary=False):
    if path not in ("test", "preview", "full-diff", "gallery", "operational", "./", "clients", "advanced", "archive", "undo"):
        raise ValueError("Invalid navigation target")
    return ('<a class="control ' + ("secondary" if secondary else "primary") +
            '" href="' + html.escape(path, quote=True) + '">' +
            html.escape(label) + '</a>')


# Exactly one explicitly declared release, or None for a DBM-only release.
# See docs/advanced-release-archive.md for the publication and recovery contract.
# A release supplies id, actions (tuple), render (callable), and applied
# (read-only callable: True only on verified application, False if pending).
def camera_continuity_applied():
    row = camera_continuity_workflow.status()
    if row["phase"] != "installed":
        return False
    if not camera_continuity_workflow.version_ready("1.2.5"):
        return None
    assets.verify(camera_continuity_workflow.ASSET, asset_bridge.resource)
    return True

def camera_continuity_card():
    phase = camera_continuity_workflow.status()["phase"]
    content = ('<h3>Continuous Camera Intelligence</h3><p>Eight Blink thumbnails, persistent Reolink and Heru preload; existing recovery timing preserved. Motion switching remains disabled pending physical event qualification. Heru source IP verification is separate.</p><p>Transaction: ' + html.escape(phase) + '</p>')
    if phase == "new":
        content += form_button("/camera-continuity-apply", "Approve & Apply")
    if phase in ("restart_requested", "rollback_requested"):
        content += form_button("/camera-continuity-resume", "Resume verification")
    if phase in ("installed", "staging_blocked", "activation_blocked", "restart_requested", "preparing"):
        content += form_button("/camera-continuity-rollback", "Restore prior version", danger=True)
    return '<section class="card">' + content + '</section>'

# Project AUREUS (DBM 0.3.46). It follows Continuous Camera Intelligence 1.2.5 and never
# displaces an unfinished camera transaction. The prerequisite is the Continuous Camera
# *transaction* (journal installed + native 1.2.5 running), not its frontend fingerprint,
# because AUREUS itself replaces that fingerprint. AUREUS checks the exact prior asset on apply.
def aureus_prerequisite():
    try:
        return (camera_continuity_workflow.status()["phase"] == "installed"
                and camera_continuity_workflow.version_ready("1.2.5") is True)
    except Exception:
        return False

def aureus_phase():
    try:
        return aureus_upgrade.effective(asset_bridge.resource)[0]
    except Exception:
        return None

def aureus_card():
    try:
        stored = aureus_upgrade.status()["phase"]
    except Exception:
        stored = None
    if stored in ("new", "rolled_back", None) and not aureus_prerequisite():
        return (camera_continuity_card() + '<section class="card"><h3>Next: Project AUREUS · Security &amp; visual precision</h3>'
                '<p>Waiting for Continuous Camera Intelligence to finish and verify. No AUREUS change can be applied until then.</p></section>')
    if aureus_phase() == "recovering":
        return ('<section class="card"><h3>Project AUREUS</h3><p>An asset transaction is unfinished. Use <b>Recover assets</b> on the main page, '
                'then reopen. Nothing will be applied until recovery completes.</p></section>')
    return ('<section class="card"><h3>Project AUREUS · Security &amp; visual precision</h3>'
            '<p>Renames Ring security to <b>Security</b> and reorganizes it (Ring Alarm, Doors, Sensors, and consolidated camera '
            '<b>Lights</b> and <b>Sirens</b> shown only for cameras Home Assistant verifies — currently the Reolink front camera). '
            'Aligns comparable controls and cards on Home and page headers across kiosk, iPhone and iPad. Restores the full-screen Gallery: '
            'cameras keep streaming in the background but are no longer shown on the Gallery. Keeps every Continuous Camera '
            'behaviour. Frontend only: one pinned module (sha256 ' + aureus_upgrade.ASSET["files"][0]["sha256"][:16] + ', source '
            + aureus_upgrade.ASSET["ref"][:12] + '). <b>No Home Assistant restart.</b> The kiosk browser is refreshed once after verification.</p>'
            '<div class="actions">' + form_button("/aureus-apply", "Approve & Apply") + '</div></section>')

def aureus_applied():
    # Waiting on Continuous Camera: decided from AUREUS's own journal, never from the
    # Continuous Camera frontend fingerprint (which AUREUS replaces once installed).
    if aureus_upgrade.status()["phase"] in ("new", "rolled_back") and not aureus_prerequisite():
        return False
    return aureus_upgrade.applied(asset_bridge.resource)

AUREUS_ADVANCED_RELEASE = {"id": aureus_upgrade.RELEASE_ID, "actions": ("/aureus-apply",), "render": aureus_card, "applied": aureus_applied}
# Retain AUREUS as the fallback descriptor for an installation which skipped 0.3.46.
ACTIVE_ADVANCED_RELEASE = AUREUS_ADVANCED_RELEASE

def efficiency_prerequisite():
    try:
        return aureus_upgrade.applied(asset_bridge.resource) is True
    except Exception:
        return False

def efficiency_phase():
    try:
        return frontend_efficiency_upgrade.effective(asset_bridge.resource)[0]
    except Exception:
        return None

def efficiency_card():
    if efficiency_phase() != "new" or not efficiency_prerequisite():
        return '<section class="card"><h3>Frontend efficiency</h3><p>Verify the prior AUREUS release or recover the unfinished asset transaction. No changes can be applied.</p></section>'
    return ('<section class="card"><h3>HORUS frontend efficiency</h3><p>Reduces unnecessary Blink log scans and retires obsolete Nanit frontend paths. '
            'The existing streams and controls remain. No Home Assistant restart. '
            'Pinned asset ' + frontend_efficiency_upgrade.ASSET["files"][0]["sha256"][:16] + '.</p><div class="actions">'
            + form_button("/frontend-efficiency-apply", "Approve & Apply") + '</div></section>')

def efficiency_applied():
    return frontend_efficiency_upgrade.applied(asset_bridge.resource)

EFFICIENCY_ADVANCED_RELEASE = {"id": frontend_efficiency_upgrade.RELEASE_ID, "actions": ("/frontend-efficiency-apply",),
                               "render": efficiency_card, "applied": efficiency_applied}

def gallery_recovery_phase():
    try:
        return gallery_image_recovery.effective(asset_bridge.resource)[0]
    except Exception:
        return None

def gallery_recovery_prerequisite():
    try:
        return frontend_efficiency_upgrade.applied(asset_bridge.resource) is True
    except Exception:
        return False

def gallery_recovery_card():
    if gallery_recovery_phase() != "new" or not gallery_recovery_prerequisite():
        return '<section class="card"><h3>Gallery image recovery</h3><p>Verify the exact efficiency predecessor or recover the unfinished asset transaction.</p></section>'
    return ('<section class="card"><h3>Gallery image recovery</h3><p>Bind the artwork source once per selection; preserve camera parking and layouts. No Core restart. '
            'Pinned asset ' + gallery_image_recovery.ASSET["files"][0]["sha256"][:16] + '.</p><div class="actions">'
            + form_button("/gallery-image-recovery-apply", "Approve & Apply") + '</div></section>')

def gallery_recovery_applied():
    return gallery_image_recovery.applied(asset_bridge.resource)

GALLERY_RECOVERY_ADVANCED_RELEASE = {"id": gallery_image_recovery.RELEASE_ID, "actions": ("/gallery-image-recovery-apply",),
                                     "render": gallery_recovery_card, "applied": gallery_recovery_applied}

def guardian_phase():
    try:
        return guardian_camera_upgrade.effective(asset_bridge.resource)[0]
    except Exception:
        return None

def guardian_prerequisite():
    try:
        return gallery_image_recovery.applied(asset_bridge.resource) is True
    except Exception:
        return False

def guardian_card():
    if guardian_phase() != "new" or not guardian_prerequisite():
        return '<section class="card"><h3>Project GUARDIAN</h3><p>Verify the exact Gallery predecessor or recover the unfinished asset transaction.</p></section>'
    return ('<section class="card"><h3>Project GUARDIAN</h3><p>Newest fresh Nanit/Reolink motion wins; nursery only while asleep, hard 15-second limit. '
            'Red feeds fade out, survivors expand, verified live feeds return in original order. Faster individual Blink checks. No Core restart. '
            'Pinned asset ' + guardian_camera_upgrade.ASSET["files"][0]["sha256"][:16] + '.</p><div class="actions">'
            + form_button("/guardian-camera-apply", "Approve & Apply") + '</div></section>')

def guardian_applied():
    return guardian_camera_upgrade.applied(asset_bridge.resource)

GUARDIAN_ADVANCED_RELEASE = {"id": guardian_camera_upgrade.RELEASE_ID, "actions": ("/guardian-camera-apply",),
                             "render": guardian_card, "applied": guardian_applied}

def manual_gallery_phase():
    try:
        phase = manual_gallery_upgrade.effective(asset_bridge.resource)[0]
        if phase == "waiting" and (nanit_watchdog_frontend.applied(asset_bridge.resource) or gallery_ready_upgrade.applied(asset_bridge.resource)):
            return "installed"
        return phase
    except Exception:
        return None

def manual_gallery_prerequisite():
    try:
        return guardian_camera_upgrade.applied(asset_bridge.resource) is True
    except Exception:
        return False

def manual_gallery_card():
    if manual_gallery_phase() != "new" or not manual_gallery_prerequisite():
        return '<section class="card"><h3>The Fuller Collection &amp; Nanit motion</h3><p>Verify exact GUARDIAN predecessor or recover assets.</p></section>'
    return ('<section class="card"><h3>The Fuller Collection &amp; Nanit motion</h3><p>Manual artwork, interpretive placards, individual motion report support. '
            'Activate the native motion observer separately in Finished projects. No Core restart for frontend.</p><div class="actions">'
            + form_button("/manual-gallery-apply", "Approve & Apply") + '</div></section>')

def manual_gallery_applied():
    return (manual_gallery_upgrade.applied(asset_bridge.resource) or nanit_watchdog_frontend.applied(asset_bridge.resource) or gallery_ready_upgrade.applied(asset_bridge.resource))

MANUAL_GALLERY_ADVANCED_RELEASE = {"id":manual_gallery_upgrade.RELEASE_ID,"actions":("/manual-gallery-apply",),"render":manual_gallery_card,"applied":manual_gallery_applied}

def reflex_suite_phase():
    try:
        return reflex_suite_install.phase(asset_bridge.resource)
    except Exception:
        return "unverified"

def reflex_suite_card():
    return ('<section class="card"><h3>REFLEX — consolidated camera update</h3><p>Test motion and timing, nursery background on Gallery exit, shared Blink live pause, retained stills and manual Blink refresh. Core configuration validation and restart required. Ensure alternate nursery monitoring before approval.</p><div class="actions">'
            + form_button("/reflex-suite-apply", "Approve & Apply") + '</div></section>')

REFLEX_SUITE_ADVANCED_RELEASE = {"id":"reflex-suite@"+reflex_suite_install.REF,"actions":("/reflex-suite-apply",),"render":reflex_suite_card,"applied":lambda:reflex_suite_phase()=="installed"}

def sentinel_phase():
    try:
        return sentinel_install.phase(asset_bridge.resource)
    except Exception:
        return "unverified"

def sentinel_started():
    """A SENTINEL snapshot exists: a partial or damaged SENTINEL state must stay visible (review M2)."""
    try:
        return sentinel_install.BACKUP.exists() or sentinel_install.illuminated.BACKUP.exists()
    except Exception:
        return False

def sentinel_recovery_card():
    return ('<section class="card"><h3>Project SENTINEL — recovery required</h3><p>The installed files do not match either the '
            'pinned REFLEX suite predecessor or the pinned SENTINEL candidate, and a SENTINEL snapshot exists. No action is offered '
            'automatically. Do not restart Home Assistant. Compare the files with the snapshots in /data/horus-sentinel.before and '
            '/data/horus-sentinel-illuminated.before and restore them by hand following the handoff\'s rollback procedure.</p></section>')

def sentinel_card():
    if sentinel_phase() == "recovery_required":
        return sentinel_recovery_card()
    return ('<section class="card"><h3>Project SENTINEL — Standby cameras, motion backdrop &amp; battery-aware recovery</h3><p>Blink Live Cameras '
            'Off / Standby / On with Standby as the default (On shown but disabled), last known stills with orange/white/red indicators and the existing '
            'offline drop-off, one shared Blink motion record that promotes only the moving camera to the Home backdrop (newest motion across Heru, Blink '
            'and Reolink wins; released when motion ends), an independent Reolink front playback watchdog, Blink camera health classification, targeted '
            'single-camera recovery, per-camera circuit breakers and a reload budget, bounded ILLUMINATED startup with quieter optional warnings, gallery '
            'artwork quarantine and the missing Nanit motion services description. Nanit relay untouched. Core configuration validation and one Core restart '
            'are included in Approve &amp; Apply. Ensure alternate nursery monitoring before approval.</p><div class="actions">'
            + form_button("/sentinel-apply", "Approve & Apply") + '</div></section>')

SENTINEL_ADVANCED_RELEASE = {"id":"sentinel@"+sentinel_install.REF,"actions":("/sentinel-apply",),"render":sentinel_card,"applied":lambda:sentinel_phase()=="installed"}

def guardian_reflow_phase():
    try:
        return guardian_reflow_upgrade.effective(asset_bridge.resource)[0]
    except Exception:
        return "unverified"

def guardian_reflow_prerequisite():
    return sentinel_phase() == "installed"

def guardian_reflow_applied():
    phase = guardian_reflow_phase()
    if phase == "installed":
        return True
    if phase == "new" and guardian_reflow_prerequisite():
        return False
    raise ValueError("Exact SENTINEL predecessor or verified reflow journal required")

def guardian_reflow_card():
    return ('<section class="card"><h3>GUARDIAN Reflow — smooth camera animations</h3><p>Offline tiles slide down, remaining tiles resize, and returning tiles rise into their original slot. Frontend only; no Core restart. Existing SENTINEL safeguards remain intact.</p>'
            + form_button("/guardian-reflow-apply", "Approve & Apply") + '</section>')

GUARDIAN_REFLOW_ADVANCED_RELEASE = {"id":guardian_reflow_upgrade.RELEASE_ID,"actions":("/guardian-reflow-apply",),"render":guardian_reflow_card,"applied":guardian_reflow_applied}

# ---------------------------------------------------------------- PROJECT VERITAS
def veritas_phase():
    try:
        phase = veritas_install.phase(asset_bridge.resource)
        # Its frontend-only successor replaces the veritas.1 frontend; VERITAS native files and
        # snapshot must still verify exactly, otherwise recovery stays required.
        if (phase == "recovery_required" and camera_presentation_phase() == "installed"
                and camera_presentation_upgrade.veritas_native_intact()):
            return "superseded"
        return phase
    except Exception:
        return "unverified"

def veritas_applicable():
    # Successor of the verified GUARDIAN Reflow release only.
    return (guardian_reflow_phase() == "installed" or veritas_phase() in ("installed", "superseded")
            or (veritas_phase() == "recovery_required" and veritas_install.BACKUP.exists()))

def veritas_card():
    if veritas_phase() == "recovery_required":
        return ('<section class="card"><h3>PROJECT VERITAS — recovery required</h3><p>The installed files do not match the pinned VERITAS '
                'release or its predecessor. No changes will be made automatically; review the add-on log and use Technical tools.</p></section>')
    return ('<section class="card"><h3>PROJECT VERITAS — verified background activity</h3><p>A persistent 30-day ledger that confirms what actually '
            'appeared as the Home background: independent provider records (Blink cloud clip history, Nanit cloud events, Reolink recordings when '
            'available), Home Assistant receipt, the HORUS decision with its exact reason, and each device\'s first advancing video frame. Hourly '
            'reconciliation with deduplicated incidents, read-only actions for ChatGPT, and a Background Activity page here. Observation only: no '
            'camera wake-ups, no extra streams, promotion never delayed. Native horus_blink_recovery 1.4.0 → 1.5.0 plus the new horus_background '
            'actions (no configuration.yaml change) and the veritas.1 frontend. Core configuration validation and one Core restart are included in '
            'Approve &amp; Apply.</p><div class="actions">' + form_button("/veritas-apply", "Approve & Apply") + '</div></section>')

VERITAS_ADVANCED_RELEASE = {"id":"veritas@"+veritas_install.REF,"actions":("/veritas-apply",),"render":veritas_card,
                            "applied":lambda:veritas_phase()=="installed"}

# ------------------------------------------------- Camera presentation (camui.1)
def camera_presentation_phase():
    try:
        return camera_presentation_upgrade.effective(asset_bridge.resource)[0]
    except Exception:
        return "unverified"

def camera_presentation_prerequisite():
    # Exact VERITAS release (native files, snapshot and veritas.1 frontend journal) only.
    try:
        return veritas_install.phase(asset_bridge.resource) == "installed"
    except Exception:
        return False

def camera_presentation_applied():
    phase = camera_presentation_phase()
    if phase == "installed":
        return True
    if phase == "new" and camera_presentation_prerequisite():
        return False
    raise ValueError("Exact VERITAS predecessor or verified camera presentation journal required")

def camera_presentation_card():
    return ('<section class="card"><h3>Camera presentation — clean thumbnails &amp; aligned controls</h3><p>Compact camera thumbnails show only '
            'the top-left status dot (white = verified live footage, orange = reachable but not streaming, red = confirmed offline, grey = unknown); '
            'camera names stay centred under their footage through offline drop-off and restoration; the Blink Live Cameras Off / Standby / On '
            'control matches the Ring and Routine controls (On stays disabled). Frontend only: no native files, streams or Core restart. '
            'VERITAS telemetry and all camera, motion and recovery behaviour are unchanged.</p>'
            + form_button("/camera-presentation-apply", "Approve & Apply") + '</section>')

CAMERA_PRESENTATION_ADVANCED_RELEASE = {"id": camera_presentation_upgrade.RELEASE_ID, "actions": ("/camera-presentation-apply",),
                                        "render": camera_presentation_card, "applied": camera_presentation_applied}

def velocity_refinement_phase():
    try:
        if ipad_immersive_phase() == "installed":
            return "installed"
        return velocity_hotfix.phase(asset_bridge.resource)
    except Exception:
        return "recovery_required" if promotion_install.BACKUP.exists() else "waiting"


def promotion_phase():
    try:
        if velocity_refinement_phase() == "installed":
            return "installed"
        return promotion_install.phase(asset_bridge.resource)
    except Exception:
        return "recovery_required" if promotion_install.BACKUP.exists() else "waiting"


def promotion_applied():
    phase = promotion_phase()
    if phase == "installed":
        return True
    if phase == "new":
        return False
    raise ValueError("Exact promotion-test predecessor or rollback required")


def promotion_card():
    return ('<section class="card"><h3>PROJECT VELOCITY — immediate iOS camera popups</h3><p>One bounded synthetic test at a time, '
            'immediate foreground iPhone/iPad popup, newest motion priority, fast frame checks, corrected battery units and separate test history. Native 1.5.2 / 1.0.1; '
            'pinned VELOCITY frontend; security configuration unchanged. Core validation and one restart required.</p>'
            + form_button("/promotion-install", "Approve & Apply") + '</section>')


PROMOTION_ADVANCED_RELEASE = {"id": promotion_install.RELEASE_ID, "actions": ("/promotion-install",),
                              "render": promotion_card, "applied": promotion_applied}


def veritas_nanit_phase():
    if camera_count_owns():
        return "installed"       # its files were replaced by the release above, which goes back first
    try:
        return veritas_nanit_install.phase(asset_bridge.resource)
    except Exception:
        return "recovery_required" if veritas_nanit_install.BACKUP.exists() else "waiting"

def veritas_nanit_applied():
    phase = veritas_nanit_phase()
    if phase == "installed":
        return True
    if phase in ("new", "rolled_back"):
        return False
    raise ValueError("VERITAS Nanit status unverified")

def veritas_nanit_card():
    return ('<section class="card"><h3>VERITAS Nanit coverage fix — horus_blink_recovery 1.5.4</h3><p>'
            'VERITAS could not find the Nanit cloud event history because the installed Nanit integration keeps it '
            'per camera. This release reads it where it actually is (read-only; no extra Nanit requests). '
            'Four native files change; no dashboard, enrollment, nursery or configuration change. '
            'Verified rollback snapshot first, Core configuration check, then one Core restart.</p>'
            + form_button("/veritas-nanit-apply", "Approve & Apply") + '</section>')

VERITAS_NANIT_ADVANCED_RELEASE = {"id": veritas_nanit_install.RELEASE_ID, "actions": ("/veritas-nanit-apply",),
                                  "render": veritas_nanit_card, "applied": veritas_nanit_applied}

def stabilization_phase():
    try:
        return stabilization_install.phase(asset_bridge.resource)
    except Exception:
        return "recovery_required" if stabilization_install.BACKUP.exists() else "waiting"

def stabilization_applied():
    phase = stabilization_phase()
    if phase == "installed":
        return True
    if phase in ("new", "rolled_back"):
        return False
    raise ValueError("Stabilization status unverified")

def stabilization_card():
    return ('<section class="card"><h3>PROJECT STABILIZATION — telemetry enrollment, kiosk playback health, nursery transitions</h3><p>'
            'VERITAS device enrollment (nothing is approved automatically; approve each device under Telemetry devices), '
            'kiosk playback health reported even when no camera is streaming, and Heru sleep/awake handled by Home Assistant '
            'itself: awake stops the Hatch and AC whichever screen or voice assistant was used; cooling still needs your '
            'confirmation. After the restart the existing Nanit awake automation keeps detecting verified awake and '
            'switching Heru to awake, but stops commanding the Hatch and AC itself (horus_nursery becomes the one '
            'authority; restored on rollback). Native 1.5.3 / 1.0.2 + horus_nursery 1.0.1 (own configuration entry); '
            'frontend nursery.5-enroll.1-playhealth.1-nurseryctl.1. '
            'Core validation and one restart required. Full rollback snapshot first.</p>'
            + form_button("/stabilization-apply", "Approve & Apply") + '</section>')

STABILIZATION_ADVANCED_RELEASE = {"id": stabilization_install.RELEASE_ID, "actions": ("/stabilization-apply",),
                                  "render": stabilization_card, "applied": stabilization_applied}

def nursery_no_tv_phase():
    try:
        return nursery_no_tv_upgrade.phase(asset_bridge.resource)
    except Exception:
        return "waiting"

def nursery_no_tv_applied():
    phase = nursery_no_tv_phase()
    if phase == "installed":
        return True
    if phase == "new":
        return False
    raise ValueError("Nursery TV removal status unverified")

def nursery_no_tv_card():
    return ('<section class="card"><h3>Heru nursery — remove TV prompt</h3><p>'
            'Remove the unrelated bedroom TV prompt and control from Heru’s page. No Core restart.</p>'
            + form_button("/nursery-no-tv-apply", "Approve & Apply") + '</section>')

NURSERY_NO_TV_ADVANCED_RELEASE = {"id": nursery_no_tv_upgrade.RELEASE_ID, "actions": ("/nursery-no-tv-apply",),
                                   "render": nursery_no_tv_card, "applied": nursery_no_tv_applied}

def nursery_paired_phase():
    try:
        return nursery_paired_upgrade.phase(asset_bridge.resource)
    except Exception:
        return "waiting"

def nursery_paired_applied():
    phase = nursery_paired_phase()
    if phase == "installed":
        return True
    if phase == "new":
        return False
    raise ValueError("Paired nursery status unverified")

def nursery_paired_card():
    return ('<section class="card"><h3>Heru nursery — paired AC and Hatch routines</h3><p>'
            'Matching AC controls; confirmed automatic Hatch sleep playback and both devices off on Awake. No Core restart.</p>'
            + form_button("/nursery-paired-apply", "Approve & Apply") + '</section>')

NURSERY_PAIRED_ADVANCED_RELEASE = {"id": nursery_paired_upgrade.RELEASE_ID, "actions": ("/nursery-paired-apply",),
                                   "render": nursery_paired_card, "applied": nursery_paired_applied}

def hatch_player_phase():
    try:
        return hatch_player_upgrade.phase(asset_bridge.resource)
    except Exception:
        return "waiting"

def hatch_player_applied():
    phase = hatch_player_phase()
    if phase == "installed":
        return True
    if phase == "new":
        return False
    raise ValueError("Hatch player status unverified")

def hatch_player_card():
    return ('<section class="card"><h3>Heru nursery — Hatch media player</h3><p>'
            'Circular playback, direct volume slider and compact sound picker. No Core restart.</p>'
            + form_button("/hatch-player-apply", "Approve & Apply") + '</section>')

HATCH_PLAYER_ADVANCED_RELEASE = {"id": hatch_player_upgrade.RELEASE_ID, "actions": ("/hatch-player-apply",),
                                   "render": hatch_player_card, "applied": hatch_player_applied}

def nursery_polish_phase():
    try:
        return nursery_polish_upgrade.phase(asset_bridge.resource)
    except Exception:
        return "waiting"

def nursery_polish_applied():
    phase = nursery_polish_phase()
    if phase == "installed":
        return True
    if phase == "new":
        return False
    raise ValueError("Nursery polish status unverified")

def nursery_polish_card():
    return ('<section class="card"><h3>Heru nursery — refined controls and confirmed AC cooling</h3><p>'
            'Icon-led Hatch and climate controls. Cooling waits for reported Cool mode and 65°F. No Core restart.</p>'
            + form_button("/nursery-polish-apply", "Approve & Apply") + '</section>')

NURSERY_POLISH_ADVANCED_RELEASE = {"id": nursery_polish_upgrade.RELEASE_ID, "actions": ("/nursery-polish-apply",),
                                   "render": nursery_polish_card, "applied": nursery_polish_applied}

def nursery_phase():
    try:
        return nursery_upgrade.phase(asset_bridge.resource)
    except Exception:
        return "waiting"

def nursery_applied():
    phase = nursery_phase()
    if phase == "installed":
        return True
    if phase == "new":
        return False
    raise ValueError("Nursery frontend status unverified")

def nursery_card():
    return ('<section class="card"><h3>Heru nursery — Hatch and cooling controls</h3><p>'
            'Manual Hatch controls, opt-in 65°F Cool, and Awake-only camera display suppression. No Core restart.</p>'
            + form_button("/nursery-apply", "Approve & Apply") + '</section>')

NURSERY_ADVANCED_RELEASE = {"id": nursery_upgrade.RELEASE_ID, "actions": ("/nursery-apply",),
                            "render": nursery_card, "applied": nursery_applied}

def fullpage_phase():
    try:
        return fullpage_upgrade.phase(asset_bridge.resource)
    except Exception:
        return "waiting"

def fullpage_applied():
    phase = fullpage_phase()
    if phase == "installed":
        return True
    if phase == "new":
        return False
    raise ValueError("Full-screen frontend status unverified")

def fullpage_card():
    return ('<section class="card"><h3>Full-screen pages and Sports theme</h3><p>'
            'Two verified frontend assets. Consistent X to Home, iPad display controls and Sports appearance. No Core restart.</p>'
            + form_button("/fullpage-apply", "Approve & Apply") + '</section>')

FULLPAGE_ADVANCED_RELEASE = {"id": fullpage_upgrade.RELEASE_ID, "actions": ("/fullpage-apply",),
                             "render": fullpage_card, "applied": fullpage_applied}

def security_center_phase():
    try:
        return security_center_upgrade.phase(asset_bridge.resource)
    except Exception:
        return "waiting"


def security_center_applied():
    phase = security_center_phase()
    if phase == "installed":
        return True
    if phase == "new":
        return False
    raise ValueError("Security command center status unverified")


def security_center_card():
    return ('<section class="card"><h3>Security command center — single-screen layout</h3><p>'
            'Compact Ring and Doors, five sensor tiles per row, three equal camera modules and paged selectors. Existing confirmations remain. No Core restart.</p>'
            + form_button("/security-center-apply", "Approve & Apply") + '</section>')


SECURITY_CENTER_ADVANCED_RELEASE = {"id": security_center_upgrade.RELEASE_ID, "actions": ("/security-center-apply",),
                                    "render": security_center_card, "applied": security_center_applied}


def ipad_polish_phase():
    try:
        if security_center_phase() == "installed":
            return "installed"
        return ipad_polish_upgrade.phase(asset_bridge.resource)
    except Exception:
        return "waiting"


def ipad_polish_applied():
    phase = ipad_polish_phase()
    if phase == "installed":
        return True
    if phase == "new":
        return False
    raise ValueError("iPad polish status unverified")


def ipad_polish_card():
    return ('<section class="card"><h3>iPad display polish — dark canvas and balanced cards</h3><p>'
            'Equal Heru, Laundry and Basement cards; black immersive web background. Native iPadOS status bar may remain. No Core restart. Reload iPad after application.</p>'
            + form_button("/ipad-polish-apply", "Approve & Apply") + '</section>')


IPAD_POLISH_ADVANCED_RELEASE = {"id": ipad_polish_upgrade.RELEASE_ID, "actions": ("/ipad-polish-apply",),
                               "render": ipad_polish_card, "applied": ipad_polish_applied}


def ipad_immersive_phase():
    try:
        if ipad_polish_phase() == "installed":
            return "installed"
        return ipad_immersive_upgrade.phase(asset_bridge.resource)
    except Exception:
        return "waiting"


def ipad_immersive_applied():
    phase = ipad_immersive_phase()
    if phase == "installed":
        return True
    if phase == "new":
        return False
    raise ValueError("iPad immersive status unverified")


def ipad_immersive_card():
    return ('<section class="card"><h3>iPad immersive display — full-screen and camera strip</h3><p>'
            'Fuller Family iPad: reversible expand/exit toggle and local preference; camera strip fits within the left panel. '
            'Frontend only, no Core restart. Reload the iPad once after applying. iPadOS status bar may remain.</p>'
            + form_button("/ipad-immersive-apply", "Approve & Apply") + '</section>')


IPAD_IMMERSIVE_ADVANCED_RELEASE = {"id": ipad_immersive_upgrade.RELEASE_ID,
                                 "actions": ("/ipad-immersive-apply",),
                                 "render": ipad_immersive_card, "applied": ipad_immersive_applied}


def velocity_refinement_applied():
    phase = velocity_refinement_phase()
    if phase == "installed":
        return True
    if phase == "new":
        return False
    raise ValueError("VELOCITY refinement status unverified")


def velocity_refinement_card():
    return ('<section class="card"><h3>VELOCITY refinement — immediate camera presentation</h3><p>'
            'Mobile Home aliases, labelled retained image on kiosk while live connects, priority for newest motion, fewer competing automatic streams. '
            'Frontend only. No Core restart; reload iPhone and iPad after application.</p>'
            + form_button("/velocity-refinement-apply", "Approve & Apply") + '</section>')


VELOCITY_REFINEMENT_ADVANCED_RELEASE = {"id": velocity_hotfix.RELEASE_ID, "actions": ("/velocity-refinement-apply",),
                                        "render": velocity_refinement_card, "applied": velocity_refinement_applied}


def ha_service(domain, service, data, timeout=20):
    """Call a Home Assistant action through the Supervisor proxy and return its response data."""
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        raise BridgeError("Home Assistant connection unavailable")
    req = Request("http://supervisor/core/api/services/%s/%s?return_response" % (domain, service), method="POST",
                  data=json.dumps(data).encode("utf-8"), headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
    try:
        with urlopen(req, timeout=timeout) as response:
            body = json.loads(response.read(8_000_000))
    except Exception as exc:
        raise BridgeError("VERITAS actions unavailable (%s)" % type(exc).__name__) from exc
    return body.get("service_response", body) if isinstance(body, dict) else {}

def background_page(win, cam, client):
    data = background.query(win, cam, client)
    try:
        summary = ha_service("horus_background", "get_summary", data)
        history = ha_service("horus_background", "get_history", {**data, "limit": 200})
        if history.get("next_offset") is not None and history.get("total"):
            last = max(0, int(history["total"]) - 200)
            history = {**ha_service("horus_background", "get_history", {**data, "limit": 200, "offset": last}), "next_offset": 0}
        rec = ha_service("horus_background", "get_reconciliation", {"limit": 100})
    except BridgeError as exc:
        return ('<div class="module alert"><h2>Background Activity unavailable</h2><p>' + html.escape(str(exc))
                + '. PROJECT VERITAS must be installed and Home Assistant running.</p></div>')
    button = ('<div class="actions">' + form_button("/veritas-reconcile", "Run reconciliation now")
              + action_link("clients", "Telemetry devices", secondary=True) + '</div>')
    return background.render(summary, history, rec, win, cam, client, button)

def background_export(win, cam, client, fmt):
    data = background.query(win, cam, client)
    events, backgrounds, offset = [], [], 0
    for _ in range(40):                       # bounded: at most 40 x 500 events
        page_data = ha_service("horus_background", "get_history", {**data, "limit": 500, "offset": offset,
                                                                    "include_backgrounds": offset == 0})
        events.extend(page_data.get("events") or [])
        if offset == 0:
            backgrounds = page_data.get("backgrounds") or []
        if page_data.get("next_offset") is None:
            break
        offset = page_data["next_offset"]
    meta = {"exported_by": "HORUS Dashboard Manager", "window": win, "camera": cam, "client": client,
            "schema": "horus_veritas_export_v1"}
    return background.export(events, backgrounds, fmt, meta)

def experience_phase():
    try:
        return dashboard_experience_upgrade.phase(asset_bridge.resource, script_request, schlage_api)
    except (ValueError, OSError, assets.AssetError, BridgeError):
        try:        # an outage after a clean rollback is not a recovery
            record = dashboard_experience_upgrade.record()
        except (ValueError, OSError):
            return "recovery_required"
        return "recovery_required" if record and record.get("status") != "rolled_back" else "waiting"

def experience_card():
    return ('<section class="card"><h3>Dashboard experience and device reliability</h3><p>'
            'Instant AC setpoints, individual Alexa restart icons, premium More cards and verified TV power. '
            'Stops the Hatch whenever Nanit or a caregiver reports Heru awake. '
            'Installs seven fixed device scripts, updates the existing nursery awake automation and one exact frontend asset. No Core restart. '
            'Installation does not restart Alexa devices or change TV/AC power. Verified backup and rollback retained.</p>'
            + form_button('/dashboard-experience-apply', 'Approve & Apply') + '</section>')

EXPERIENCE_RELEASE = {'id':dashboard_experience_upgrade.RELEASE_ID,
    'actions':('/dashboard-experience-apply',), 'render':experience_card,
    'applied':lambda: experience_phase() == 'installed'}

def remote_phase():
    try:
        return remote_upgrade.phase(asset_bridge.resource, script_request, schlage_api)
    except (ValueError, OSError, KeyError, assets.AssetError, BridgeError):
        try:        # while Home Assistant cannot be read, an installed remote still guards the releases below it
            return "recovery_required" if remote_upgrade.live_and_ours() else "waiting"
        except (ValueError, OSError, KeyError, assets.AssetError):
            return "waiting"

def remote_card():
    return ('<section class="card"><h3>Entertainment remote</h3><p>'
            'A new room remote: a lit ring with Select in the middle, large power and Wake + Home buttons, volume beside the ring, '
            'and every streaming app on the same page. Also repairs Wake + Home. One exact frontend asset; scripts and automations are not touched. '
            'No Core restart and no TV command; the wall kiosk browser reloads once. Verified backup and rollback retained.</p>'
            + form_button('/remote-apply', 'Approve & Apply') + '</section>')

REMOTE_RELEASE = {'id':remote_upgrade.RELEASE_ID, 'actions':('/remote-apply',), 'render':remote_card,
    'applied':lambda: remote_phase() == 'installed'}

def refine_phase():
    try:
        return remote_refine_upgrade.phase(asset_bridge.resource, script_request, schlage_api, helper_command)
    except (ValueError, OSError, KeyError, assets.AssetError, BridgeError):
        try:        # while Home Assistant cannot be read, an installed release still guards the ones below it
            return "recovery_required" if remote_refine_upgrade.unfinished_or_live() else "waiting"
        except (ValueError, OSError, KeyError, assets.AssetError):
            return "recovery_required"

def refine_card():
    return ('<section class="card"><h3>Simpler remote and remote kiosk dismissal</h3><p>'
            'Wake + Home is gone: On, Home and the streaming apps wake the Apple TV when it is asleep. '
            'Volume moves one step from the level the HomePods report, and never from a guess. '
            'Heru’s page on the phones shows Dismiss Kiosk Pop-up while a crying pop-up is open. '
            'Installs six fixed scripts, two text helpers and one exact frontend asset; existing scripts and automations are not touched. '
            'No Core restart and no TV, speaker or nursery command; the wall kiosk browser cache is cleared and its page reloaded once through Fully Kiosk. Verified backup and rollback retained.</p>'
            + form_button('/remote-refine-apply', 'Approve & Apply') + '</section>')

REFINE_RELEASE = {'id':remote_refine_upgrade.RELEASE_ID, 'actions':('/remote-refine-apply',), 'render':refine_card,
    'applied':lambda: refine_phase() == 'installed'}

def ac_verified_phase():
    try:
        return ac_verified_upgrade.phase(asset_bridge.resource, script_request, schlage_api, helper_command)
    except (ValueError, OSError, KeyError, assets.AssetError, BridgeError):
        try:        # while Home Assistant restarts or cannot be read, our release still guards the ones below it
            if (ac_verified_upgrade.record() or {}).get("status") == "staged":
                return "staged"
            return "recovery_required" if ac_verified_upgrade.unfinished_or_live() else "waiting"
        except (ValueError, OSError, KeyError, assets.AssetError):
            return "recovery_required"

def ac_verified_card(approve=True):
    return ('<section class="card"><h3>Verified AC setpoints</h3><p>'
            'Plus and minus work from the setpoint Frigidaire reports at that moment, never from an old value on the screen. '
            'When a report cannot be verified, nothing is sent and the screen says so. '
            '<b>One Home Assistant restart.</b> First the new horus_ac_read component; after the restart, and only once it has verified your ACs, '
            'the five AC scripts and the dashboard file. The wall kiosk browser reloads. No AC is commanded. '
            'Verified backup and rollback retained.</p><p class="muted">' + html.escape(ac_verified_upgrade.frigidaire()[1]) + '</p>'
            + (form_button('/ac-verified-apply', 'Approve & Apply') if approve else '<p>Not available for this Frigidaire version. Nothing was changed.</p>') + '</section>')

def ac_verified_status():
    try:
        halted = (ac_verified_upgrade.record() or {}).get('halted')
        return halted or ac_verified_upgrade.not_loaded(schlage_api) or 'The component is ready. Activation runs within a minute.'
    except Exception:
        return 'Home Assistant is restarting or cannot be reached.'

AC_VERIFIED_RELEASE = {'id':ac_verified_upgrade.RELEASE_ID, 'actions':('/ac-verified-apply',), 'render':ac_verified_card,
    'applied':lambda: ac_verified_phase() == 'installed'}

def ac_verified_complete(retry=False):
    with LOCK:
        return ac_verified_upgrade.complete(github_request, asset_bridge.resource, script_request, schlage_api, helper_command, refresh_kiosk_after_apply, retry)

AC_VERIFIED_WORKING = threading.Lock()

def ac_verified_worker(sleep=time.sleep, attempts=1440):
    """Core restarts independently of this add-on, which may restart too: finish the approved release once the
    component is verified. Once a minute for at most 24 hours; the page offers the same step by hand."""
    if not AC_VERIFIED_WORKING.acquire(blocking=False):
        return 'already running'
    try:
        for _ in range(attempts):
            try:
                finished, text = ac_verified_complete()
                if finished:
                    LOG.info("Verified AC setpoints: %s", text)
                    return text
            except Exception as exc:
                LOG.warning("Verified AC setpoints not activated yet: %s", type(exc).__name__)
            sleep(60)
        return 'gave_up'
    finally:
        AC_VERIFIED_WORKING.release()

def ac_startup_phase():
    try:
        return ac_startup_upgrade.phase(asset_bridge.resource, script_request, schlage_api, helper_command)
    except (ValueError, OSError, KeyError, assets.AssetError, BridgeError):
        try:        # as for the release below: a restarting Core is not a recovery, and this one still guards it
            if (ac_startup_upgrade.record() or {}).get("status") == "staged":
                return "staged"
            return "recovery_required" if ac_startup_upgrade.unfinished_or_live() else "waiting"
        except (ValueError, OSError, KeyError, assets.AssetError):
            return "recovery_required"

def ac_startup_card(approve=True):
    return ('<section class="card"><h3>AC target sync at power-on</h3><p>'
            'Switching an AC on opens its controls at once and reads the real target, without sending a temperature. '
            'The first plus or minus then starts from that target. '
            '<b>One Home Assistant restart.</b> First horus_ac_read ' + ac_startup_upgrade.VERSION + '; after the restart, and only once it reports ready, '
            'the dashboard file. The wall kiosk browser reloads. The AC scripts do not change. No AC is commanded. '
            'Verified backup and rollback retained.</p><p class="muted">' + html.escape(ac_verified_upgrade.frigidaire()[1]) + '</p>'
            + (form_button('/ac-startup-apply', 'Approve & Apply') if approve else '<p>Not available for this Frigidaire version. Nothing was changed.</p>') + '</section>')

def ac_startup_status():
    try:
        halted = (ac_startup_upgrade.record() or {}).get('halted')
        return halted or ac_startup_upgrade.not_ready(schlage_api) or 'The component is ready. Activation runs within a minute.'
    except Exception:
        return 'Home Assistant is restarting or cannot be reached.'

AC_STARTUP_RELEASE = {'id':ac_startup_upgrade.RELEASE_ID, 'actions':('/ac-startup-apply',), 'render':ac_startup_card,
    'applied':lambda: ac_startup_phase() == 'installed'}

def ac_startup_complete(retry=False):
    with LOCK:
        return ac_startup_upgrade.complete(github_request, asset_bridge.resource, script_request, schlage_api, helper_command, refresh_kiosk_after_apply, retry)

AC_STARTUP_WORKING = threading.Lock()

def ac_startup_worker(sleep=time.sleep, attempts=1440):
    """Finish the approved release after the Core restart: once a minute for at most 24 hours, without asking Frigidaire."""
    if not AC_STARTUP_WORKING.acquire(blocking=False):
        return 'already running'
    try:
        for _ in range(attempts):
            try:
                finished, text = ac_startup_complete()
                if finished:
                    LOG.info("AC target sync: %s", text)
                    return text
            except Exception as exc:
                LOG.warning("AC target sync not activated yet: %s", type(exc).__name__)
            sleep(60)
        return 'gave_up'
    finally:
        AC_STARTUP_WORKING.release()

def standby_lock_phase():
    try:
        return standby_lock_upgrade.phase(asset_bridge.resource, script_request, schlage_api, helper_command)
    except (ValueError, OSError, KeyError, assets.AssetError, BridgeError):
        try:        # while Home Assistant restarts or cannot be read, our release still guards the ones below it
            return "recovery_required" if standby_lock_upgrade.unfinished_or_live() else "waiting"
        except (ValueError, OSError, KeyError, assets.AssetError):
            return "recovery_required"

def standby_lock_guards():
    try:        # also while an unrelated asset transaction is pending
        return standby_lock_upgrade.unfinished_or_live()
    except (ValueError, OSError, KeyError, assets.AssetError):
        return True

def standby_lock_card():
    return ('<section class="card"><h3>Centred lock on the standby screen</h3><p>'
            'The lock sits in the exact middle of its circle on the artwork and standby screens, whatever Ring reports and whether the doors are locked or open. '
            'One dashboard file. No Home Assistant restart and no device command; the wall kiosk browser reloads once. '
            'Verified backup and rollback retained.</p>'
            + form_button('/standby-lock-apply', 'Approve & Apply') + '</section>')

STANDBY_LOCK_RELEASE = {'id':standby_lock_upgrade.RELEASE_ID, 'actions':('/standby-lock-apply',), 'render':standby_lock_card,
    'applied':lambda: standby_lock_phase() == 'installed'}

def ac_instant_phase():
    try:
        return ac_instant_upgrade.phase(asset_bridge.resource, script_request, schlage_api, helper_command)
    except Exception as exc:
        LOG.warning("Instant AC controls status unavailable: %s", type(exc).__name__)
        try:
            if ac_instant_upgrade.journal()[0]:
                return 'recovery_required'
        except Exception:
            # A malformed or unreadable journal must not unlock older destructive rollback.
            return 'recovery_required'
        try:
            if assets.hash_or_none(assets.read(ac_instant_upgrade.ASSET['files'][0]['path'])) == ac_instant_upgrade.ASSET['files'][0]['sha256']:
                return 'unowned'
        except (OSError, ValueError, assets.AssetError):
            # No own journal, and the asset mount is unavailable. Preserve the predecessor's own gates.
            pass
        return 'waiting'

def ac_instant_card():
    state = ac_instant_phase()
    text = '<section class="card"><h3>Instant AC controls</h3><p>Plus and minus move locally, with one final request after 500 ms of quiet. Power-on opens the room controls immediately. During startup, queued steps are shown until the real temperature is verified. No Core restart, AC command, or backend change during installation. Exact dashboard rollback retained.</p>'
    return text + (form_button('/ac-instant-apply', 'Approve & Apply') if state == 'new' else '<p>Not ready for approval. Apply the centred standby lock dashboard and verify the AC backend first.</p>') + '</section>'

AC_INSTANT_RELEASE = {'id':ac_instant_upgrade.RELEASE_ID, 'actions':('/ac-instant-apply',), 'render':ac_instant_card,
    'applied':lambda: ac_instant_phase() == 'installed'}

def page_idle_phase():
    try:
        phase = page_idle_upgrade.phase(asset_bridge.resource, script_request, schlage_api, helper_command)
        # Both are offered on the same file. An Instant AC journal that is still open comes first, also after a manual file change.
        return 'waiting' if phase == 'new' and ac_instant_phase() in ('installed','recovery_required','superseded','unowned') else phase
    except Exception as exc:        # never an error page: while Home Assistant cannot be read, our release still guards the ones below it
        LOG.warning("Return to Home status unavailable: %s", type(exc).__name__)
        return "recovery_required" if page_idle_guards() else "waiting"

def page_idle_guards():
    try:        # local files only; also while an unrelated asset transaction is pending
        return page_idle_upgrade.unfinished_or_live()
    except Exception:               # one of our journals exists but cannot be checked
        return True

def page_idle_card():
    return ('<section class="card"><h3>Untouched pages return to Home</h3><p>'
            'On the wall tablet, every dashboard page opened on top of Home closes after 30 seconds without a touch, exactly as its X does. '
            'Heru’s automatic crying pop-up stays up, and motion pop-ups on Home do not change. Phones and iPads are not affected. '
            'An unanswered question closes with its page and sends nothing. '
            'One dashboard file. No Home Assistant restart and no device command; the wall kiosk browser reloads once. '
            'Verified backup and rollback retained.</p>'
            + form_button('/page-idle-apply', 'Approve & Apply') + '</section>')

PAGE_IDLE_RELEASE = {'id':page_idle_upgrade.RELEASE_ID, 'actions':('/page-idle-apply',), 'render':page_idle_card,
    'applied':lambda: page_idle_phase() == 'installed'}

def tv_local_phase():
    try:
        return tv_local_upgrade.phase(script_request, schlage_api, wake_integration)
    except Exception as exc:        # never an error page. An outage is not a recovery: only an unfinished step is.
        LOG.warning("TV over the home network: status unavailable: %s", type(exc).__name__)
        try:
            record = tv_local_upgrade.record() or {}
            return {"staging": "recovery_required", "installed": "unknown"}.get(record.get("status"), "waiting")
        except Exception:
            return "recovery_required"

def tv_local_card():
    return ('<section class="card"><h3>TV buttons without SmartThings</h3><p>'
            'SmartThings now needs a paid plan, so On and Off did nothing. Off now goes straight to the living room TV over the home network. '
            'On wakes a TV over the network, and for the living room also through the Apple TV. '
            'The bedroom TV can be switched on this way, but off only after it is paired once with Home Assistant. '
            'For this, On needs "Power On with Mobile" (or the same under another name) in the TV\'s network settings. '
            'Adds Home Assistant\'s own Wake on LAN and four small scripts, and replaces four TV scripts. No restart, and no TV is switched now. You can go back, but the old buttons need SmartThings.</p>'
            + form_button('/tv-local-apply', 'Approve & Apply') + '</section>')

TV_LOCAL_RELEASE = {'id':tv_local_upgrade.RELEASE_ID, 'actions':('/tv-local-apply',), 'render':tv_local_card,
    'applied':lambda: {'installed': True, 'new': False}.get(tv_local_phase())}

def tv_home_phase():
    try:
        return tv_home_upgrade.phase(script_request, tv_local_phase())
    except Exception as exc:        # as above: an outage is not a recovery
        LOG.warning("Apple TV home screen: status unavailable: %s", type(exc).__name__)
        try:
            record = tv_home_upgrade.record() or {}
            return {"staging": "recovery_required", "installed": "unknown"}.get(record.get("status"), "waiting")
        except Exception:
            return "recovery_required"

def tv_home_card():
    return ('<section class="card"><h3>Living room On shows the Apple TV home screen</h3><p>'
            'On wakes the TV and the Apple TV together and goes to the Apple TV home screen, even if something was left paused. '
            'If the TV is already on and something is playing, On leaves it alone. The button looks the same. '
            'Adds two small scripts and replaces two. No restart, and nothing is switched now. You can go back.</p>'
            + form_button('/tv-home-apply', 'Approve & Apply') + '</section>')

TV_HOME_RELEASE = {'id':tv_home_upgrade.RELEASE_ID, 'actions':('/tv-home-apply',), 'render':tv_home_card,
    'applied':lambda: {'installed': True, 'new': False}.get(tv_home_phase())}

def ac_power_phase():
    try:
        return ac_power_upgrade.phase(schlage_api)
    except Exception as exc:        # as above: an outage, also the restart itself, is not a recovery
        LOG.warning("AC power: status unavailable: %s", type(exc).__name__)
        try:
            record = ac_power_upgrade.record() or {}
            return {"staging": "recovery_required", "installed": "unknown"}.get(record.get("status"), "waiting")
        except Exception:
            return "recovery_required"

def ac_power_card(approve=True):
    return ('<section class="card"><h3>On only turns the AC on</h3><p>'
            'Until now, On also sent Cool and your last temperature. With this, it sends power and nothing else, and the dashboard shows what the AC reports. '
            'An AC may come on at 72° or in the mode it was last in. Heru’s automatic cooling does not change. '
            '<b>Home Assistant restarts once.</b> The dashboard is gone for a few minutes. No AC is switched now. You can go back, with one more restart.</p>'
            '<p class="muted">' + html.escape(ac_verified_upgrade.frigidaire()[1]) + '</p>'
            + (form_button('/ac-power-apply', 'Approve & Apply') if approve else '<p>Not available for this Frigidaire version. Nothing was changed.</p>') + '</section>')

AC_POWER_RELEASE = {'id':ac_power_upgrade.RELEASE_ID, 'actions':('/ac-power-apply',), 'render':ac_power_card,
    'applied':lambda: {'installed': True, 'new': False}.get(ac_power_phase())}

def ac_cool_on_phase():
    try:
        return ac_cool_on_upgrade.phase(script_request)
    except Exception as exc:        # as above: an outage is not a recovery
        LOG.warning("AC on, Cool at 70: status unavailable: %s", type(exc).__name__)
        try:
            record = ac_cool_on_upgrade.record() or {}
            return {"staging": "recovery_required", "installed": "unknown"}.get(record.get("status"), "waiting")
        except Exception:
            return "recovery_required"

def ac_cool_on_card():
    return ('<section class="card"><h3>On puts every AC in Cool at 70°</h3><p>'
            'On sends power, Cool and 70, so it no longer waits to hear what the AC came on with. '
            'Heru’s Asleep and Awake routine does not change; his AC’s own On button also goes to 70. '
            'The dashboard uses this once its own update is applied too. '
            'Off right after On stops it. Adds one small script per AC. No restart, and no AC is switched now. You can go back.</p>'
            + form_button('/ac-cool-on-apply', 'Approve & Apply') + '</section>')

AC_COOL_ON_RELEASE = {'id':ac_cool_on_upgrade.RELEASE_ID, 'actions':('/ac-cool-on-apply',), 'render':ac_cool_on_card,
    'applied':lambda: {'installed': True, 'new': False}.get(ac_cool_on_phase())}

def living_volume_phase():
    try:
        return living_volume_upgrade.phase(script_request, schlage_api)
    except Exception as exc:        # as above: an outage, also the restart itself, is not a recovery
        LOG.warning("Living room volume: status unavailable: %s", type(exc).__name__)
        try:
            record = living_volume_upgrade.record() or {}
            return {"staging": "recovery_required", "installed": "unknown"}.get(record.get("status"), "waiting")
        except Exception:
            return "recovery_required"

def living_volume_card():
    return ('<section class="card"><h3>Living room Volume works again</h3><p>'
            'Volume + and − did nothing because the HomePods don’t report their volume. They now move one step from the volume the Apple TV reports, also after you used its remote. '
            'If the Apple TV has not reported one yet, Horus finds it with one quick press up and back down, by itself when the Apple TV wakes. '
            'The buttons look the same. The sound is not changed now. You can go back.</p>'
            '<p><b>Home Assistant restarts once, but only if Heru’s and the household’s sleep switches are both off.</b> '
            'Otherwise the buttons work right away, and the search starts with Home Assistant’s next restart.</p>'
            + form_button('/living-volume-apply', 'Approve & Apply') + '</section>')

LIVING_VOLUME_RELEASE = {'id':living_volume_upgrade.RELEASE_ID, 'actions':('/living-volume-apply',), 'render':living_volume_card,
    'applied':lambda: {'installed': True, 'restart': True, 'new': False}.get(living_volume_phase())}

def restart_unless_asleep():
    if not living_volume_upgrade.everyone_awake(schlage_api):
        return 'Home Assistant was not restarted, because someone may be asleep. The rest follows with its next restart.'
    return validate_and_restart_eye(clear_kiosk_cache=False)

def page_way_out_phase():
    try:
        return page_way_out_upgrade.phase(asset_bridge.resource)
    except Exception as exc:        # never an error page; an outage is not a recovery
        LOG.warning("Pages and their way out: status unavailable: %s", type(exc).__name__)
        try:
            if page_way_out_upgrade.own_pending():
                return "recovery_required"
            return "unknown" if page_way_out_upgrade.journal('installed') and page_way_out_upgrade.files_are(page_way_out_upgrade.ASSET['files']) else "waiting"
        except Exception:
            return "recovery_required"

def page_way_out_card():
    return ('<section class="card"><h3>Every page: full screen, a way out, buttons that answer</h3><p>'
            'iPad: buttons on pages other than Home work again outside full screen, and a camera opens when you tap it. '
            'iPhone: the X no longer hides under the clock and battery. Cameras: the X always stays on top of the pictures. '
            'Sports fills the screen, text no longer runs under the X, and small buttons are easier to hit. '
            'What the buttons do, and what they ask first, stays the same. '
            'Two dashboard files. No restart, and no device is switched; the wall tablet reloads once. You can go back.</p>'
            + form_button('/page-way-out-apply', 'Approve & Apply') + '</section>')

PAGE_WAY_OUT_RELEASE = {'id':page_way_out_upgrade.RELEASE_ID, 'actions':('/page-way-out-apply',), 'render':page_way_out_card,
    'applied':lambda: {'installed': True, 'new': False}.get(page_way_out_phase())}

def household_mode_phase():
    try:
        return household_mode_upgrade.phase(script_request, helper_command, asset_bridge.resource)
    except Exception as exc:        # never an error page; an outage is not a recovery
        LOG.warning("Household modes: status unavailable: %s", type(exc).__name__)
        try:
            record = household_mode_upgrade.record() or {}
            return {"staging": "recovery_required", "installed": "recovery_required" if household_mode_upgrade.own_pending() else "unknown"}.get(record.get("status"), "waiting")
        except Exception:
            return "recovery_required"

def household_mode_card():
    return ('<section class="card"><h3>Home, Sleep and Away set the heat</h3><p>'
            'The Routine row on the first page and on Security becomes Home 70°, Sleep 65° and Away 55°, and the Climate page gets the same three buttons. '
            'A mode stays until you press another one. It shows as set only after the thermostat confirms it. '
            'If you change the temperature yourself, that stays, and the button says so. '
            'Every mode switches the heat on, also if it was off. Sleep still quiets the house as before; Home and Away do what Awake did. The Ring buttons do not change.</p>'
            '<p><b>Away keeps the heat on at 55° against freezing. By approving, you confirm 55° for Away.</b></p>'
            '<p>A schedule, Eco or Home/Away Assist in the Google Home app can still change the temperature. Turn them off there if a mode should hold for days.</p>'
            '<p>Two helpers, two scripts and one dashboard file. No restart, and the heat is not changed now; the wall tablet reloads once. On phones and iPads, close and reopen the app. You can go back.</p>'
            + form_button('/household-mode-apply', 'Approve & Apply') + '</section>')

HOUSEHOLD_MODE_RELEASE = {'id':household_mode_upgrade.RELEASE_ID, 'actions':('/household-mode-apply',), 'render':household_mode_card,
    'applied':lambda: {'installed': True, 'new': False}.get(household_mode_phase())}

def camera_count_owns():
    """The release above VERITAS Nanit has its files in place, or an open step. Reads files only."""
    try:
        return camera_count_upgrade.applied()
    except Exception:
        return False

def camera_count_phase():
    try:
        return camera_count_upgrade.phase(schlage_api)
    except Exception as exc:        # never an error page; an outage is not a recovery
        LOG.warning("Camera history count: status unavailable: %s", type(exc).__name__)
        return "unknown" if camera_count_owns() else "waiting"

def camera_count_card():
    return ('<section class="card"><h3>The wall tablet’s camera reports arrive on time</h3><p>'
            'The wall tablet tells Horus which cameras really show a moving picture. Every 5 minutes Horus counts its camera history, and reports that came in meanwhile waited too long and were thrown away. '
            'This update makes that count much faster.</p>'
            '<p>Nothing looks different. Cameras, recordings, motion alerts, locks, the alarm and Heru’s room work as before.</p>'
            '<p><b>Home Assistant restarts once.</b> If the house or Heru is marked asleep, it does not restart now and the change starts with the next restart. You can go back.</p>'
            + form_button('/camera-count-apply', 'Approve & Apply') + '</section>')

CAMERA_COUNT_RELEASE = {'id':camera_count_upgrade.RELEASE_ID, 'actions':('/camera-count-apply',), 'render':camera_count_card,
    'applied':lambda: {'installed': True, 'restart': True, 'new': False}.get(camera_count_phase())}

def trash_calendar_phase():
    try:
        return trash_calendar_upgrade.phase(helper_command, asset_bridge.resource)
    except Exception as exc:        # never an error page; an outage is not a recovery
        LOG.warning("Trash calendar: status unavailable: %s", type(exc).__name__)
        try:
            record = trash_calendar_upgrade.record() or {}
            return {"staging": "recovery_required", "installed": "recovery_required" if trash_calendar_upgrade.own_pending() else "unknown"}.get(record.get("status"), "waiting")
        except Exception:
            return "recovery_required"

def trash_calendar_card():
    return ('<section class="card"><h3>The trash line follows the city’s calendar</h3><p>'
            'The line on the wall tablet’s first page says what to do: put it out, or don’t put it out because pickup is canceled, why, and when the next pickup is. '
            'After a cancellation it also says when everything is taken. A small glowing bin is amber for out and red for don’t.</p>'
            '<p>Horus reads the city’s calendar every half hour. If that has not worked for a day, the line shows the usual days and says it couldn’t check.</p>'
            '<p><b>Dad’s phone and Mom’s phone get one alert when a trash day is canceled,</b> between noon and 10 PM the day before. If the city says so only on the day itself, between 6 AM and 3 PM.</p>'
            '<p>It cannot know about a truck that just doesn’t come. One helper and one dashboard file. No restart; the wall tablet reloads once. You can go back.</p>'
            + form_button('/trash-calendar-apply', 'Approve & Apply') + '</section>')

TRASH_CALENDAR_RELEASE = {'id':trash_calendar_upgrade.RELEASE_ID, 'actions':('/trash-calendar-apply',), 'render':trash_calendar_card,
    'applied':lambda: {'installed': True, 'new': False}.get(trash_calendar_phase())}

def current_advanced_release():
    if trash_calendar_phase() in ('new','installed','recovery_required','unknown'):
        return TRASH_CALENDAR_RELEASE
    if camera_count_phase() in ('new','restart','installed','recovery_required','unknown'):
        return CAMERA_COUNT_RELEASE
    if household_mode_phase() in ('new','installed','recovery_required','unknown'):
        return HOUSEHOLD_MODE_RELEASE
    if page_way_out_phase() in ('new','installed','recovery_required','unknown'):
        return PAGE_WAY_OUT_RELEASE
    if living_volume_phase() in ('new','restart','installed','recovery_required','unknown'):
        return LIVING_VOLUME_RELEASE
    if ac_cool_on_phase() in ('new','installed','recovery_required','unknown'):
        return AC_COOL_ON_RELEASE
    if ac_power_phase() in ('new','restart','installed','recovery_required','unknown'):
        return AC_POWER_RELEASE
    if tv_home_phase() in ('new','installed','recovery_required','unknown'):
        return TV_HOME_RELEASE
    if tv_local_phase() in ('new','installed','recovery_required','unknown'):
        return TV_LOCAL_RELEASE
    if page_idle_phase() in ('new','installed','recovery_required'):
        return PAGE_IDLE_RELEASE
    if ac_instant_phase() in ('new','blocked','installed','recovery_required','superseded','unowned'):
        return AC_INSTANT_RELEASE
    if standby_lock_phase() in ('new','installed','recovery_required'):
        return STANDBY_LOCK_RELEASE
    if ac_startup_phase() in ('new','staged','installed','recovery_required'):
        return AC_STARTUP_RELEASE
    if ac_verified_phase() in ('new','staged','installed','recovery_required'):
        return AC_VERIFIED_RELEASE
    if refine_phase() in ('new','installed','recovery_required'):
        return REFINE_RELEASE
    if remote_phase() in ('new','installed','recovery_required'):
        return REMOTE_RELEASE
    if experience_phase() in ('new','installed','recovery_required'):
        return EXPERIENCE_RELEASE
    if veritas_nanit_phase() in ("new", "installed", "recovering", "recovery_required"):
        return VERITAS_NANIT_ADVANCED_RELEASE
    if stabilization_phase() in ("new", "installed", "recovering", "recovery_required"):
        return STABILIZATION_ADVANCED_RELEASE
    if nursery_no_tv_phase() in ("new", "installed", "recovering", "recovery_required"):
        return NURSERY_NO_TV_ADVANCED_RELEASE
    if nursery_paired_phase() in ("new", "installed", "recovering", "recovery_required"):
        return NURSERY_PAIRED_ADVANCED_RELEASE
    if hatch_player_phase() in ("new", "installed", "recovering", "recovery_required"):
        return HATCH_PLAYER_ADVANCED_RELEASE
    if nursery_polish_phase() in ("new", "installed", "recovering", "recovery_required"):
        return NURSERY_POLISH_ADVANCED_RELEASE
    if nursery_phase() in ("new", "installed", "recovering", "recovery_required"):
        return NURSERY_ADVANCED_RELEASE
    if fullpage_phase() in ("new", "installed", "recovering", "recovery_required"):
        return FULLPAGE_ADVANCED_RELEASE
    if security_center_phase() in ("new", "installed", "recovering", "recovery_required"):
        return SECURITY_CENTER_ADVANCED_RELEASE
    if ipad_polish_phase() in ("new", "installed", "recovering", "recovery_required"):
        return IPAD_POLISH_ADVANCED_RELEASE
    if ipad_immersive_phase() in ("new", "installed", "recovering", "recovery_required"):
        return IPAD_IMMERSIVE_ADVANCED_RELEASE
    if velocity_refinement_phase() in ("new", "installed", "recovering", "recovery_required"):
        return VELOCITY_REFINEMENT_ADVANCED_RELEASE
    if promotion_phase() in ("new", "installed", "recovery_required"):
        return PROMOTION_ADVANCED_RELEASE
    # Frontend-only successor of an exactly verified VERITAS installation.
    if camera_presentation_phase() == "installed" or (camera_presentation_phase() == "new" and veritas_phase() == "installed"):
        return CAMERA_PRESENTATION_ADVANCED_RELEASE
    if veritas_applicable() and veritas_phase() in ("new", "installed", "recovery_required"):
        return VERITAS_ADVANCED_RELEASE
    if guardian_reflow_phase() in ("new", "installed", "recovering"):
        return GUARDIAN_REFLOW_ADVANCED_RELEASE
    # The completed REFLEX suite is not shown once its successor is staged.
    if sentinel_phase() in ("new","installed") or (sentinel_phase() == "recovery_required" and sentinel_started()):
        return SENTINEL_ADVANCED_RELEASE
    if reflex_suite_phase() in ("new","installed"):
        return REFLEX_SUITE_ADVANCED_RELEASE
    # Only one visible release. AUREUS must be verified before this independent successor.
    if ACTIVE_ADVANCED_RELEASE is not AUREUS_ADVANCED_RELEASE:
        return ACTIVE_ADVANCED_RELEASE
    try:
        if aureus_upgrade.status()["phase"] not in ("installed", "preparing", "activation_blocked"):
            return AUREUS_ADVANCED_RELEASE
    except Exception:
        return AUREUS_ADVANCED_RELEASE
    manual = manual_gallery_phase()
    if manual in ("installed","recovering") or (manual=="new" and manual_gallery_prerequisite()):
        return MANUAL_GALLERY_ADVANCED_RELEASE
    guardian = guardian_phase()
    if guardian in ("installed", "recovering") or (guardian == "new" and guardian_prerequisite()):
        return GUARDIAN_ADVANCED_RELEASE
    gallery_phase = gallery_recovery_phase()
    if gallery_phase in ("installed", "recovering") or (gallery_phase == "new" and gallery_recovery_prerequisite()):
        return GALLERY_RECOVERY_ADVANCED_RELEASE
    phase = efficiency_phase()
    if phase in ("installed", "recovering") or (phase == "new" and efficiency_prerequisite()):
        return EFFICIENCY_ADVANCED_RELEASE
    return AUREUS_ADVANCED_RELEASE
ADVANCED_RECEIPTS_PATH = "/data/horus_advanced_release_receipts.json"
ARCHIVED_ADVANCED_ACTIONS = frozenset((
    "/ambient-intelligence-apply",
    "/ambient-intelligence-resume",
    "/ambient-intelligence-rollback",
    "/blink-recovery-rollback",
    "/blink-recovery-stage",
    "/camera-reliability-apply",
    "/camera-reliability-resume",
    "/camera-reliability-rollback",
    "/gallery-upgrade-apply",
    "/gallery-upgrade-rollback",
    "/household-watchdogs-rollback",
    "/household-watchdogs-stage",
    "/illuminated-continuous-rollback",
    "/illuminated-continuous-stage",
    "/illuminated-early-rollback",
    "/illuminated-early-stage",
    "/illuminated-eye-rollback",
    "/illuminated-eye-stage",
    "/illuminated-guard-rollback",
    "/illuminated-guard-stage",
    "/illuminated-mystery-rollback",
    "/illuminated-mystery-stage",
    "/illuminated-progress-rollback",
    "/illuminated-progress-stage",
    "/illuminated-readiness-rollback",
    "/illuminated-readiness-stage",
    "/illuminated-rollback",
    "/illuminated-stage",
    "/illuminated-standby-rollback",
    "/illuminated-standby-stage",
    "/illuminated-title-rollback",
    "/illuminated-title-stage",
    "/nanit-latency-rollback",
    "/nanit-latency-stage",
    "/nanit-stage",
    "/playback-dot-rollback",
    "/playback-dot-stage",
    "/playback-recovery-rollback",
    "/playback-recovery-stage",
    "/reolink-isolation-rollback",
    "/reolink-isolation-stage",
    "/setup-household-sleep",
))

def advanced_release_state():
    release = current_advanced_release()
    if release is None:
        return "empty"
    with LOCK:
        try:
            try:
                with open(ADVANCED_RECEIPTS_PATH, encoding="utf-8") as handle:
                    receipts = json.load(handle)
            except FileNotFoundError:
                receipts = {}
            if not isinstance(receipts, dict):
                raise ValueError("Invalid release receipt ledger")
            release_id = release["id"]
            # Gallery uses its verified asset journal even after rollback; a historical receipt cannot mask a pending reapply.
            if release_id in receipts and release not in (TRASH_CALENDAR_RELEASE, CAMERA_COUNT_RELEASE, HOUSEHOLD_MODE_RELEASE, LIVING_VOLUME_RELEASE, AC_POWER_RELEASE, TV_HOME_RELEASE, TV_LOCAL_RELEASE, PAGE_IDLE_RELEASE, AC_INSTANT_RELEASE, STANDBY_LOCK_RELEASE, AC_STARTUP_RELEASE, AC_VERIFIED_RELEASE, REFINE_RELEASE, REMOTE_RELEASE, EXPERIENCE_RELEASE, VERITAS_NANIT_ADVANCED_RELEASE, STABILIZATION_ADVANCED_RELEASE, NURSERY_NO_TV_ADVANCED_RELEASE, NURSERY_PAIRED_ADVANCED_RELEASE, HATCH_PLAYER_ADVANCED_RELEASE, NURSERY_POLISH_ADVANCED_RELEASE, NURSERY_ADVANCED_RELEASE, FULLPAGE_ADVANCED_RELEASE, GALLERY_RECOVERY_ADVANCED_RELEASE, GUARDIAN_ADVANCED_RELEASE, MANUAL_GALLERY_ADVANCED_RELEASE, GUARDIAN_REFLOW_ADVANCED_RELEASE, PROMOTION_ADVANCED_RELEASE, VELOCITY_REFINEMENT_ADVANCED_RELEASE, IPAD_IMMERSIVE_ADVANCED_RELEASE):
                return "complete"
            result = release["applied"]()
            if result is True:
                receipts[release_id] = {"verified_at": datetime.datetime.now(datetime.timezone.utc).isoformat()}
                os.makedirs(os.path.dirname(ADVANCED_RECEIPTS_PATH), mode=0o700, exist_ok=True)
                temporary = ADVANCED_RECEIPTS_PATH + ".tmp"
                fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    json.dump(receipts, handle, indent=2)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temporary, ADVANCED_RECEIPTS_PATH)
                return "complete"
            if result is False:
                return "pending"
        except Exception as exc:
            LOG.warning("Advanced release verification unavailable: %s", type(exc).__name__)
        return "unverified"


def advanced_install_cards():
    if advanced_release_state() != "pending":
        return []
    return [current_advanced_release()["render"]()]

def advanced_install_markup():
    trash = trash_calendar_phase()
    if trash == 'new':
        return trash_calendar_card() + _camera_count_markup()
    if trash in ('installed','recovery_required','unknown'):
        note = {'installed': 'The trash line follows the city’s calendar: installed and verified.',
                'recovery_required': 'The trash calendar needs attention: the update was not finished, or its helper, settings or file were changed.',
                'unknown': 'The trash line follows the city’s calendar: installed. Home Assistant cannot be reached to check it.'}[trash]
        return ('<p class="muted">' + note + '</p>' + ('' if trash == 'unknown' else form_button('/trash-calendar-rollback','Go back to the trash line without the city calendar',danger=True))
                + _camera_count_markup())
    return _camera_count_markup()


def _camera_count_markup():
    count = camera_count_phase()
    if count == 'new':
        return camera_count_card() + _household_mode_markup()
    if count in ('restart','installed','recovery_required','unknown'):
        note = {'restart': 'Faster camera history count: installed. It starts with Home Assistant’s next restart.',
                'installed': 'Faster camera history count: installed and verified.',
                'recovery_required': 'The camera history count needs attention: the update was not finished, or its files were changed. Go back before Home Assistant restarts.',
                'unknown': 'Faster camera history count: installed. Home Assistant cannot be reached to check it.'}[count]
        return ('<p class="muted">' + note + '</p>' + ('' if count == 'unknown' else form_button('/camera-count-rollback','Go back to the slower camera count (one restart)',danger=True))
                + _household_mode_markup())
    return _household_mode_markup()


def _household_mode_markup():
    modes = household_mode_phase()
    if modes == 'new':
        return household_mode_card() + _page_way_out_markup()
    if modes in ('installed','recovery_required','unknown'):
        note = {'installed': 'Home, Sleep and Away set the heat: installed and verified.',
                'recovery_required': 'The household modes need attention: the update was not finished, or its scripts, helpers or file were changed.',
                'unknown': 'Home, Sleep and Away set the heat: installed. Home Assistant cannot be reached to check it.'}[modes]
        return ('<p class="muted">' + note + '</p>' + ('' if modes == 'unknown' else form_button('/household-mode-rollback','Go back to Awake and Sleep without heating',danger=True))
                + _page_way_out_markup())
    return _page_way_out_markup()


def _page_way_out_markup():
    way = page_way_out_phase()
    if way == 'new':
        return page_way_out_card() + _living_volume_markup()
    if way in ('installed','recovery_required','unknown'):
        note = {'installed': 'Every page: full screen, a way out, buttons that answer: installed and verified.',
                'recovery_required': 'The pages update needs attention: it was not finished, or one of its files is registered differently.',
                'unknown': 'Every page: full screen, a way out, buttons that answer: installed. Home Assistant cannot be reached to check it.'}[way]
        return ('<p class="muted">' + note + '</p>' + ('' if way == 'unknown' else form_button('/page-way-out-rollback','Go back to the pages from before',danger=True))
                + _living_volume_markup())
    return _living_volume_markup()


def _living_volume_markup():
    volume = living_volume_phase()
    if volume == 'new':
        return living_volume_card() + _ac_cool_on_markup()
    if volume in ('restart','installed','recovery_required','unknown'):
        note = {'restart': 'Living room Volume follows the Apple TV: installed. Finding an unknown volume by itself starts with Home Assistant’s next restart. If it did restart and this stays, look in Home Assistant under Settings, System, Logs for horus_living_volume.',
                'installed': 'Living room Volume follows the Apple TV: installed and verified.',
                'recovery_required': 'The living room Volume update needs attention: it was not finished, or its script, its files or its line in configuration.yaml were edited.',
                'unknown': 'Living room Volume follows the Apple TV: installed. Home Assistant cannot be reached to check it.'}[volume]
        return ('<p class="muted">' + note + '</p>' + ('' if volume == 'unknown' else form_button('/living-volume-rollback','Go back to Volume from the HomePods only',danger=True))
                + _ac_cool_on_markup())
    return _ac_cool_on_markup()


def _ac_cool_on_markup():
    cool = ac_cool_on_phase()
    if cool == 'new':
        return ac_cool_on_card() + _ac_power_markup()
    if cool in ('installed','recovery_required','unknown'):
        note = {'installed': 'On puts every AC in Cool at 70°: installed and verified.',
                'recovery_required': 'The AC On button needs attention: the update was not finished, or one of its scripts was edited.',
                'unknown': 'On puts every AC in Cool at 70°: installed. Home Assistant cannot be reached to check it.'}[cool]
        return ('<p class="muted">' + note + '</p>' + ('' if cool == 'unknown' else form_button('/ac-cool-on-rollback','Go back to On without Cool at 70',danger=True))
                + _ac_power_markup())
    return _ac_power_markup()


def _ac_power_markup():
    power = ac_power_phase()
    if power in ('new','blocked'):
        return ac_power_card(power == 'new') + _tv_home_markup()
    if power in ('restart','installed','recovery_required','unknown'):
        note = {'restart': 'On only turns the AC on: in place. It works once Home Assistant has restarted. If it did restart and this stays, look in Home Assistant under Settings, System, Logs for horus_ac_power.',
                'installed': 'On only turns the AC on: installed and verified. Used while Cool at 70 is not installed.',
                'recovery_required': 'The AC power part needs attention: the installation was not finished, or its files or its line in configuration.yaml were edited.',
                'unknown': 'On only turns the AC on: installed. Home Assistant cannot be reached to check it.'}[power]
        return ('<p class="muted">' + note + '</p>' + ('' if power == 'unknown' else form_button('/ac-power-rollback','Go back to On with Cool and the last temperature (one restart)',danger=True))
                + _tv_home_markup())
    return _tv_home_markup()


def _tv_home_markup():
    home = tv_home_phase()
    if home == 'new':
        return tv_home_card() + _tv_local_markup()
    if home in ('installed','recovery_required','unknown'):
        note = {'installed': 'Living room On shows the Apple TV home screen: installed and verified.',
                'recovery_required': 'The living room On button needs attention: the update was not finished, or its script was edited.',
                'unknown': 'Living room On shows the Apple TV home screen: installed. Home Assistant cannot be reached to check it.'}[home]
        return ('<p class="muted">' + note + '</p>' + ('' if home == 'unknown' else form_button('/tv-home-rollback','Go back to On without the Apple TV home screen',danger=True))
                + _tv_local_markup(covered=True))
    return _tv_local_markup()


def _tv_local_markup(covered=False):
    """`covered`: the release above must go back first, so this one offers no way back."""
    tv = tv_local_phase()
    if tv == 'new':
        return tv_local_card()
    if tv in ('installed','recovery_required','unknown'):
        note = {'installed': 'TV buttons over the home network: installed and verified.',
                'recovery_required': 'The TV buttons need attention: the update was not finished, a TV script was edited, or Wake on LAN is switched off in Home Assistant.',
                'unknown': 'TV buttons over the home network: installed. Home Assistant cannot be reached to check them.'}[tv]
        return ('<p class="muted">' + note + '</p>' + ('' if covered or tv == 'unknown' else form_button('/tv-local-rollback','Go back to the SmartThings TV buttons',danger=True))
                + _older_install_markup())
    return _older_install_markup()


def _older_install_markup():
    idle = page_idle_phase()
    if idle == 'new':
        return (page_idle_card() + '<p class="muted">Centred standby lock installed and verified.</p>'
                + form_button('/standby-lock-rollback','Restore the previous standby screen',danger=True))
    if idle in ('installed','recovery_required'):
        return ('<p class="muted">' + ('Untouched pages return to Home: installed and verified.' if idle == 'installed' else 'The return to Home needs recovery, or Home Assistant cannot be reached.')
                + '</p>' + form_button('/page-idle-rollback','Restore pages that stay open',danger=True))
    if page_idle_guards():
        return '<p class="muted">The return to Home is installed. Another dashboard update was interrupted: recover it first.</p>'
    instant = ac_instant_phase()
    if instant in ('new','blocked'):
        return ac_instant_card() + '<p class="muted">Restoring the standby screen does not restart Home Assistant.</p>' + form_button('/standby-lock-rollback','Restore the previous standby screen',danger=True)
    if instant in ('installed','recovery_required'):
        return ('<p class="muted">' + ('Instant AC controls installed and verified.' if instant == 'installed' else 'Instant AC controls needs recovery.')
                + ' Restoring does not restart Home Assistant.</p>' + form_button('/ac-instant-rollback','Restore the centred standby dashboard',danger=True))
    if instant == 'unowned':
        return '<p>Instant AC controls: the matching dashboard has no verified rollback journal. No restore is available. Use a completed Home Assistant backup containing the prior dashboard, resource and DBM data, or contact the owner before changing files. Older asset writes are blocked.</p>'
    if instant == 'superseded':
        return '<p>Instant AC controls: the dashboard changed outside this release. Restore the matching pinned asset and resource entry from a verified backup before rolling back; no files will be overwritten. If the journal is missing, use a full Home Assistant backup or contact the owner.</p>'
    lock = standby_lock_phase()
    if lock == 'new':
        return (standby_lock_card() + '<p class="muted">AC target sync installed and verified. Restoring includes one Home Assistant restart.</p>'
                + form_button('/ac-startup-rollback','Restore the previous AC dashboard',danger=True))
    if lock in ('installed','recovery_required'):
        return ('<p class="muted">' + ('Centred standby lock installed and verified.' if lock == 'installed' else 'Centred standby lock needs recovery, or Home Assistant cannot be reached.')
                + '</p>' + form_button('/standby-lock-rollback','Restore the previous standby screen',danger=True))
    if standby_lock_guards():
        return '<p class="muted">Centred standby lock is installed. Another dashboard update was interrupted: recover it first.</p>'
    startup = ac_startup_phase()
    if startup in ('new','blocked'):
        return (ac_startup_card(startup == 'new') + '<p class="muted">Verified AC setpoints installed and verified. Restoring includes one Home Assistant restart.</p>'
                + form_button('/ac-verified-rollback','Restore the previous AC buttons',danger=True))
    if startup == 'staged':
        return ('<p>AC target sync: the component is installed, the dashboard still works as before. ' + html.escape(ac_startup_status()) + '</p>'
                + form_button('/ac-startup-complete','Check again now') + form_button('/ac-startup-rollback','Restore the previous component',danger=True))
    if startup in ('installed','recovery_required'):
        return ('<p class="muted">' + ('AC target sync installed and verified.' if startup == 'installed' else 'AC target sync needs recovery.')
                + ' Restoring includes one Home Assistant restart.</p>' + form_button('/ac-startup-rollback','Restore the previous AC dashboard',danger=True))
    if startup == 'waiting':
        try:
            blocker = ac_startup_upgrade.popupstate_blocker(asset_bridge.resource, script_request, schlage_api, helper_command)
        except (ValueError, OSError, KeyError, assets.AssetError, BridgeError):
            blocker = None
        if blocker:
            return '<p>AC target sync at power-on is waiting. ' + html.escape(blocker) + '</p>' + _legacy_advanced_install_markup()
    return _legacy_advanced_install_markup()


def _legacy_advanced_install_markup():
    verified = ac_verified_phase()
    if verified in ('new','blocked'):
        return (ac_verified_card(verified == 'new') + '<p class="muted">Simpler remote and kiosk dismissal installed and verified.</p>'
                + form_button('/remote-refine-rollback','Restore the previous remote and Heru page',danger=True))
    if verified == 'staged':
        return ('<p>Verified AC setpoints: the component is installed, the AC buttons still work as before. ' + html.escape(ac_verified_status()) + '</p>'
                + form_button('/ac-verified-complete','Check again now') + form_button('/ac-verified-rollback','Remove the component',danger=True))
    if verified in ('installed','recovery_required'):
        return ('<p class="muted">' + ('Verified AC setpoints installed and verified.' if verified == 'installed' else 'Verified AC setpoints needs recovery.')
                + ' Restoring includes one Home Assistant restart.</p>' + form_button('/ac-verified-rollback','Restore the previous AC buttons',danger=True))
    refine = refine_phase()
    if refine == 'new':
        return (refine_card() + '<p class="muted">Entertainment remote installed and verified.</p>'
                + form_button('/remote-rollback','Restore previous Entertainment remote',danger=True))
    if refine in ('installed','recovery_required'):
        return ('<p class="muted">' + ('Simpler remote and kiosk dismissal installed and verified.' if refine == 'installed' else 'Simpler remote and kiosk dismissal needs recovery.')
                + '</p>' + form_button('/remote-refine-rollback','Restore the previous remote and Heru page',danger=True))
    if remote_phase() == 'new':
        return (remote_card() + '<p class="muted">Dashboard experience installed and verified.</p>'
                + form_button('/dashboard-experience-rollback','Restore previous dashboard experience',danger=True))
    if remote_phase() in ('installed','recovery_required'):
        return ('<p class="muted">' + ('Entertainment remote installed and verified.' if remote_phase() == 'installed' else 'Entertainment remote needs recovery.')
                + '</p>' + form_button('/remote-rollback','Restore previous Entertainment remote',danger=True))
    if experience_phase() == 'installed':
        return '<p class="muted">Dashboard experience installed and verified.</p>' + form_button('/dashboard-experience-rollback','Restore previous dashboard experience',danger=True)
    if experience_phase() == 'recovery_required':
        return '<p>Dashboard experience needs recovery. Restoring returns the previous dashboard, scripts and automation. If it reports an item changed outside this release, put that item back in Home Assistant (Settings, Automations &amp; scenes) and restore again; nothing is overwritten.</p>' + form_button('/dashboard-experience-rollback','Restore previous dashboard experience',danger=True)
    state = advanced_release_state()
    if state == "pending":
        release = current_advanced_release()
        # These two put their own card at the top of the page, with everything older below it: not a second time here.
        return "" if release in (TRASH_CALENDAR_RELEASE, CAMERA_COUNT_RELEASE, HOUSEHOLD_MODE_RELEASE, PAGE_WAY_OUT_RELEASE, LIVING_VOLUME_RELEASE, AC_COOL_ON_RELEASE, AC_POWER_RELEASE, TV_HOME_RELEASE) else release["render"]()
    if state == "unverified":
        return '<p class="muted">Release status unavailable. Refresh before approving.</p>'
    return '<p class="muted">No pending updates.</p>'

def require_current_advanced_action(action):
    if action == '/sync':
        return          # copies the live dashboard to GitHub; no release step below ever refuses it
    if action in ('/apply', '/rollback'):
        # Dashboard proposals and their restore. Of everything below, only an open Instant AC journal refuses them.
        # Asking Home Assistant about every other release took about 25 seconds and could not change the answer.
        if ac_instant_phase() in ('installed','recovery_required','superseded','unowned'):
            raise BridgeError('Restore instant AC controls first')
        return
    if action in ('/trash-calendar-apply','/trash-calendar-rollback'):
        if action.endswith('-apply') and ac_instant_phase() in ('installed','recovery_required','superseded','unowned'):
            raise BridgeError('Restore instant AC controls first')       # as for a dashboard update: the same file
        if trash_calendar_phase() not in (('new',) if action.endswith('-apply') else ('installed','recovery_required')):
            raise BridgeError('Trash calendar: this step is not available now')
        return
    if action == '/recover-assets' and trash_calendar_upgrade.own_pending():
        raise BridgeError('Go back to the trash line without the city calendar first, with its own button')
    if action in ('/camera-count-apply','/camera-count-rollback'):
        if camera_count_phase() not in (('new',) if action.endswith('-apply') else ('restart','installed','recovery_required')):
            raise BridgeError('Camera history count: this step is not available now')
        return
    if action.startswith('/veritas-nanit-') and camera_count_owns():
        raise BridgeError('Go back to the slower camera count first')       # its files were replaced by that release
    if action in ('/household-mode-apply','/household-mode-rollback'):
        if action.endswith('-apply') and ac_instant_phase() in ('installed','recovery_required','superseded','unowned'):
            raise BridgeError('Restore instant AC controls first')       # as for a dashboard update: the same file
        if trash_calendar_phase() == 'recovery_required':
            raise BridgeError('Go back to the trash line without the city calendar first')       # its last steps are still open
        if household_mode_phase() not in (('new',) if action.endswith('-apply') else ('installed','recovery_required')):
            raise BridgeError('Household modes: this step is not available now')
        return
    if action == '/recover-assets' and household_mode_upgrade.own_pending():
        raise BridgeError('Go back to Awake and Sleep without heating first, with its own button')
    if action in ('/page-way-out-apply','/page-way-out-rollback'):
        if action.endswith('-apply') and ac_instant_phase() in ('installed','recovery_required','superseded','unowned'):
            raise BridgeError('Restore instant AC controls first')       # as for a dashboard update: the same file
        if household_mode_phase() == 'recovery_required':
            raise BridgeError('Go back to Awake and Sleep without heating first')       # its last steps are still open
        if page_way_out_phase() not in (('new',) if action.endswith('-apply') else ('installed','recovery_required')):
            raise BridgeError('Pages and their way out: this step is not available now')
        return
    if action == '/recover-assets' and page_way_out_upgrade.own_pending():
        raise BridgeError('Go back to the pages from before first, with its own button')
    if action in ('/living-volume-apply','/living-volume-rollback'):
        if living_volume_phase() not in (('new',) if action.endswith('-apply') else ('restart','installed','recovery_required')):
            raise BridgeError('Living room Volume: this step is not available now')
        return
    if action.startswith('/remote-refine-') and living_volume_phase() in ('restart','installed','recovery_required','unknown'):
        raise BridgeError('Go back to Volume from the HomePods only first')       # that release owns the script this one replaced
    if action in ('/ac-cool-on-apply','/ac-cool-on-rollback'):
        if ac_cool_on_phase() not in (('new',) if action.endswith('-apply') else ('installed','recovery_required')):
            raise BridgeError('AC On button: this step is not available now')
        return
    if action.startswith('/ac-verified-') and ac_cool_on_phase() in ('installed','recovery_required','unknown'):
        raise BridgeError('Go back to On without Cool at 70 first')       # its scripts use the component that release owns
    if action in ('/ac-power-apply','/ac-power-rollback'):
        if ac_power_phase() not in (('new',) if action.endswith('-apply') else ('restart','installed','recovery_required')):
            raise BridgeError('AC power: this step is not available now')
        return
    home = tv_home_phase()
    if action in ('/tv-home-apply','/tv-home-rollback'):
        if home not in (('new',) if action.endswith('-apply') else ('installed','recovery_required')):
            raise BridgeError('Living room On: this step is not available now')
        return
    if action == '/tv-local-rollback' and home in ('installed','recovery_required','unknown'):
        raise BridgeError('Go back to On without the Apple TV home screen first')
    tv = tv_local_phase()
    if action in ('/tv-local-apply','/tv-local-rollback'):
        if tv not in (('new',) if action.endswith('-apply') else ('installed','recovery_required')):
            raise BridgeError('TV buttons: this step is not available now')
        return
    if tv in ('installed','recovery_required','unknown') and action.startswith(('/remote-refine-','/dashboard-experience-')):
        raise BridgeError('Go back to the SmartThings TV buttons first')       # those releases own the scripts this one replaced
    idle = page_idle_phase()
    if action in ('/page-idle-apply','/page-idle-rollback'):
        if idle in (('new',) if action.endswith('-apply') else ('installed','recovery_required')):
            return
        if ac_instant_phase() not in ('installed','recovery_required','superseded','unowned'):      # those refuse it below
            raise BridgeError('Untouched pages: this step is not available now')
    if (idle in ('installed','recovery_required') or page_idle_guards()) and (
            action.endswith(('-apply','-rollback','-stage','-install','-resume','-complete'))):
        # Every other release step, old or new. Sync, dashboard proposals and operational controls are not release steps.
        raise BridgeError('Restore the pages that stay open first')
    if action == '/recover-assets' and page_idle_upgrade.own_pending():
        raise BridgeError('Restore the pages that stay open first, with its own button')
    instant = ac_instant_phase()
    if action in ('/ac-instant-apply','/ac-instant-rollback'):
        allowed = ('new',) if action.endswith('-apply') else ('installed','recovery_required')
        if instant not in allowed:
            raise BridgeError('Instant AC controls: this step is not available now')
        return
    if instant in ('installed','recovery_required','superseded','unowned'):
        # Default deny: new/legacy POST routes may not silently bypass the owned dashboard journal.
        # Sync copies the current dashboard to GitHub; polling/reporting alter only their native automations;
        # watchdog enable/disable only writes its own approval file. None writes the kiosk asset or resource.
        safe = ('/sync', '/schlage-enable', '/schlage-disable', '/reporting-enable', '/reporting-disable',
                '/watchdog-enable', '/watchdog-disable')
        if action == '/recover-assets':
            # Generic recovery may recover one unrelated transaction, never an owned kiosk asset.
            try:
                pending = assets.pending()
                unrelated = len(pending) == 1 and all(
                    e['item']['path'] != ac_instant_upgrade.ASSET['files'][0]['path']
                    for e in assets.load(pending[0])['entries'])
            except (ValueError, KeyError, TypeError, OSError, assets.AssetError):
                unrelated = False
            if not unrelated:
                raise BridgeError('Restore instant AC controls first, using its own recovery button')
        elif action not in safe:
            raise BridgeError('Restore instant AC controls first')
    lock = standby_lock_phase()
    if action in ('/standby-lock-apply','/standby-lock-rollback'):
        if lock not in (('new',) if action.endswith('-apply') else ('installed','recovery_required')):
            raise BridgeError('Centred standby lock: this step is not available now')
        return
    if (lock in ('installed','recovery_required') or standby_lock_guards()) and (action.endswith('-rollback') or action.startswith(('/ac-startup-','/ac-verified-'))):
        raise BridgeError('Restore the previous standby screen first')
    startup = ac_startup_phase()
    if action in ('/ac-startup-apply','/ac-startup-complete','/ac-startup-rollback'):
        if startup not in {'/ac-startup-apply': ('new',), '/ac-startup-complete': ('staged',)}.get(action, ('staged','installed','recovery_required')):
            raise BridgeError('AC target sync: this step is not available now')
        return
    if startup in ('staged','installed','recovery_required','superseded') and (action.endswith('-rollback') or action.startswith('/ac-verified-')):
        raise BridgeError('Restore the AC target sync first')
    verified = ac_verified_phase()
    if action in ('/ac-verified-apply','/ac-verified-complete','/ac-verified-rollback'):
        if verified not in {'/ac-verified-apply': ('new',), '/ac-verified-complete': ('staged',)}.get(action, ('staged','installed','recovery_required')):
            raise BridgeError('Verified AC setpoints: this step is not available now')
        return
    if verified in ('staged','installed','recovery_required','superseded') and action.endswith('-rollback'):
        raise BridgeError('Restore the verified AC setpoints first')
    refine = refine_phase()
    if action in ('/remote-refine-apply','/remote-refine-rollback'):
        if refine not in (('new',) if action.endswith('-apply') else ('installed','recovery_required')):
            raise BridgeError('Simpler remote: this step is not available now')
        return
    if refine in ('installed','recovery_required','superseded') and action.endswith('-rollback'):        # its scripts call the ones below
        raise BridgeError('Restore the simpler remote release first')
    if action in ('/remote-apply','/remote-rollback'):
        if remote_phase() not in (('new',) if action.endswith('-apply') else ('installed','recovery_required')):
            raise BridgeError('Entertainment remote: this step is not available now')
        return
    if remote_phase() in ('installed','recovery_required') and action.endswith('-rollback'):
        raise BridgeError('Restore the Entertainment remote first')
    if action in ('/dashboard-experience-apply','/dashboard-experience-rollback'):
        if action.endswith('-apply') and experience_phase() != 'new':
            raise BridgeError('Dashboard experience predecessor is not ready')
        if action.endswith('-rollback') and experience_phase() not in ('installed','recovery_required'):
            raise BridgeError('Dashboard experience is not the current release; nothing to restore')
        return
    if experience_phase() == 'superseded' and action == '/stabilization-rollback':
        raise BridgeError('Restore the later dashboard release first')     # the shared awake stop is still in use
    if experience_phase() in ('installed','recovery_required') and action.endswith('-rollback'):
        raise BridgeError('Restore dashboard experience first')
    if (veritas_nanit_phase() in ("installed", "recovery_required") and action.endswith("-rollback")
            and action != "/veritas-nanit-rollback"):
        raise BridgeError("Restore or recover the VERITAS Nanit release first.")
    if (stabilization_phase() in ("installed", "recovering", "recovery_required") and action.endswith("-rollback")
            and action != "/stabilization-rollback"):
        raise BridgeError("Restore or recover PROJECT STABILIZATION first.")
    if nursery_no_tv_phase() in ("installed", "recovering", "recovery_required") and action in ("/nursery-paired-rollback", "/hatch-player-rollback", "/nursery-polish-rollback", "/nursery-rollback", "/fullpage-rollback", "/security-center-rollback", "/ipad-polish-rollback", "/ipad-immersive-rollback", "/velocity-refinement-rollback", "/promotion-rollback", "/camera-presentation-rollback", "/veritas-rollback", "/guardian-reflow-rollback", "/sentinel-rollback", "/reflex-suite-rollback", "/sports-record-rollback", "/final-enhancements-stage", "/gallery-ready-rollback", "/nanit-watchdog-rollback", "/nanit-watchdog-stage"):
        raise BridgeError("Restore or recover nursery.5 first.")
    if nursery_paired_phase() in ("installed", "recovering", "recovery_required") and action in ("/hatch-player-rollback", "/nursery-polish-rollback", "/nursery-rollback", "/fullpage-rollback", "/security-center-rollback", "/ipad-polish-rollback", "/ipad-immersive-rollback", "/velocity-refinement-rollback", "/promotion-rollback", "/camera-presentation-rollback", "/veritas-rollback", "/guardian-reflow-rollback", "/sentinel-rollback", "/reflex-suite-rollback", "/sports-record-rollback", "/final-enhancements-stage", "/gallery-ready-rollback", "/nanit-watchdog-rollback", "/nanit-watchdog-stage"):
        raise BridgeError("Restore or recover nursery.4 first.")
    if hatch_player_phase() in ("installed", "recovering", "recovery_required") and action in ("/nursery-polish-rollback", "/nursery-rollback", "/fullpage-rollback", "/security-center-rollback", "/ipad-polish-rollback", "/ipad-immersive-rollback", "/velocity-refinement-rollback", "/promotion-rollback", "/camera-presentation-rollback", "/veritas-rollback", "/guardian-reflow-rollback", "/sentinel-rollback", "/reflex-suite-rollback", "/sports-record-rollback", "/final-enhancements-stage", "/gallery-ready-rollback", "/nanit-watchdog-rollback", "/nanit-watchdog-stage"):
        raise BridgeError("Restore or recover nursery.3 first.")
    if nursery_polish_phase() in ("installed", "recovering", "recovery_required") and action in ("/nursery-rollback", "/fullpage-rollback", "/security-center-rollback", "/ipad-polish-rollback", "/ipad-immersive-rollback", "/velocity-refinement-rollback", "/promotion-rollback", "/camera-presentation-rollback", "/veritas-rollback", "/guardian-reflow-rollback", "/sentinel-rollback", "/reflex-suite-rollback", "/sports-record-rollback", "/final-enhancements-stage", "/gallery-ready-rollback", "/nanit-watchdog-rollback", "/nanit-watchdog-stage"):
        raise BridgeError("Restore or recover nursery.2 first.")
    if nursery_phase() in ("installed", "recovering", "recovery_required") and action in (
        "/fullpage-rollback", "/security-center-rollback", "/ipad-polish-rollback", "/ipad-immersive-rollback",
        "/velocity-refinement-rollback", "/promotion-rollback", "/camera-presentation-rollback", "/veritas-rollback",
        "/guardian-reflow-rollback", "/sentinel-rollback", "/reflex-suite-rollback", "/sports-record-rollback",
        "/final-enhancements-stage", "/gallery-ready-rollback", "/nanit-watchdog-rollback", "/nanit-watchdog-stage"):
        raise BridgeError("Restore or recover the nursery frontend first.")
    if fullpage_phase() in ("installed", "recovering", "recovery_required") and action in (
        "/security-center-rollback", "/ipad-polish-rollback", "/ipad-immersive-rollback",
        "/velocity-refinement-rollback", "/promotion-rollback", "/camera-presentation-rollback",
        "/veritas-rollback", "/guardian-reflow-rollback", "/sentinel-rollback", "/reflex-suite-rollback",
        "/sports-record-rollback", "/final-enhancements-stage", "/gallery-ready-rollback", "/nanit-watchdog-rollback",
        "/nanit-watchdog-stage"):
        raise BridgeError("Restore or recover the full-screen frontend first.")
    if security_center_phase() in ("installed", "recovering", "recovery_required") and action in (
        "/ipad-polish-rollback", "/ipad-immersive-rollback", "/velocity-refinement-rollback", "/promotion-rollback", "/camera-presentation-rollback",
        "/veritas-rollback", "/guardian-reflow-rollback", "/sentinel-rollback", "/reflex-suite-rollback"):
        raise BridgeError("Restore or recover the Security command center frontend first.")
    if ipad_polish_phase() in ("installed", "recovering", "recovery_required") and action in (
        "/ipad-immersive-rollback", "/velocity-refinement-rollback", "/promotion-rollback", "/camera-presentation-rollback",
        "/veritas-rollback", "/guardian-reflow-rollback", "/sentinel-rollback", "/reflex-suite-rollback"):
        raise BridgeError("Restore or recover the iPad polish frontend first.")
    if ipad_immersive_phase() in ("installed", "recovering", "recovery_required") and action in (
        "/velocity-refinement-rollback", "/promotion-rollback", "/camera-presentation-rollback",
        "/veritas-rollback", "/guardian-reflow-rollback", "/sentinel-rollback", "/reflex-suite-rollback"):
        raise BridgeError("Restore or recover the iPad immersive frontend first.")
    if velocity_refinement_phase() in ("installed", "recovering", "recovery_required") and action in ("/promotion-rollback", "/camera-presentation-rollback", "/veritas-rollback", "/guardian-reflow-rollback", "/sentinel-rollback", "/reflex-suite-rollback"):
        raise BridgeError("Restore or recover the VELOCITY refinement first.")
    if promotion_phase() in ("installed", "recovery_required") and action in ("/camera-presentation-rollback", "/veritas-rollback", "/guardian-reflow-rollback", "/sentinel-rollback", "/reflex-suite-rollback"):
        raise BridgeError("Restore the camera promotion test native predecessor first.")
    release = current_advanced_release()
    if release is not None and action in release["actions"]:
        if advanced_release_state() != "pending":
            raise BridgeError("This release is already applied or its status is unverified. Reopen the manager.")
        return
    if action in ("/nursery-no-tv-apply", "/nursery-paired-apply", "/hatch-player-apply", "/nursery-polish-apply", "/nursery-apply", "/fullpage-apply", "/security-center-apply", "/ipad-polish-apply", "/ipad-immersive-apply", "/velocity-refinement-apply", "/promotion-install", "/camera-presentation-apply", "/guardian-reflow-apply", "/aureus-apply", "/frontend-efficiency-apply", "/gallery-image-recovery-apply", "/guardian-camera-apply", "/manual-gallery-apply"):
        raise BridgeError("Verify and apply the current predecessor first. Reopen the manager.")
    if action in ARCHIVED_ADVANCED_ACTIONS:
        raise BridgeError("This project is archived in GitHub. Reopen the manager for the current release.")


ADVANCED = {"state": None}      # pending, complete or empty; None while it is not known
ADVANCED_CHECK = threading.Event()


def advanced_worker():
    """The full check of older system releases takes about 25 seconds, so it does not run when a page opens.

    It runs at start, after each action, and again later. While Home Assistant is away the releases protect
    themselves by answering "recovery required", so an answer counts only if Home Assistant was there before and after.
    """
    failures = 0
    while True:
        ADVANCED_CHECK.clear()
        result = advanced_release_state() if home_assistant_answers() else None
        if result not in ("pending", "complete", "empty") or not home_assistant_answers():
            result = None
        failures = 0 if result else failures + 1
        if ADVANCED_CHECK.is_set():
            continue            # something was pressed meanwhile
        if ADVANCED["state"] != result:
            ADVANCED["state"] = result
            HOME.changed()
        # A staged release can finish by itself, so "pending" is looked at again soon.
        ADVANCED_CHECK.wait({"pending": 300, None: min(900, 60 * 2 ** min(failures - 1, 4))}.get(result, 21600))


def home_assistant_answers():
    try:
        read_dashboard()
        return True
    except Exception:
        return False


def another_step_runs():
    if APPLYING.locked() or not LOCK.acquire(blocking=False):
        return True
    LOCK.release()
    return False


def interrupted_state():
    """Only a dashboard update can be put back from here. A system update has its own button on its own page."""
    ids = assets.pending()
    try:
        ours = len(ids) == 1 and isinstance(assets.load(ids[0]).get("context", {}).get("backup"), str)
    except Exception:
        ours = False
    if ours:
        return simple_home.state("alert", "An update was interrupted", "Horus can put the last working version back.",
                                 form_button("/recover-assets", "Put it back"))
    return simple_home.state("alert", "A system update was interrupted", "The next page says what to do.",
                             simple_home.link("advanced", "See what to do", gold=True))


def dashboard_is_synced(live):
    snapshot, _ = github_get(SNAPSHOT_PATH)
    return isinstance(snapshot, dict) and snapshot.get("base_sha256") == digest(live)


def home_status():
    """One sentence about now and at most one button. Reads only."""
    if another_step_runs():
        return simple_home.state("wait", "Horus is working", "A step is still running. This page updates by itself.")
    if assets.pending():
        return interrupted_state()
    try:
        live = read_dashboard()
    except Exception:
        return simple_home.state("alert", "Can't reach Home Assistant", "It may be restarting. Wait a minute, then check again.",
                                 simple_home.link("test", "Check again"))
    if ADVANCED["state"] == "pending":
        return simple_home.state("update", "A system update needs you", "The next page says what it is and if anything restarts.",
                                 simple_home.link("advanced", "See what it is", gold=True))
    state = state_read()
    when = "" if state.get("rolled_back") else simple_home.ago(state.get("applied_at_utc"))
    last = "Last updated " + when + ". " if when else ""
    working = "The dashboard is working"
    try:
        github_token()
    except BridgeError:
        return simple_home.state("good", working, "Updates are off. To turn them on, add the GitHub token in this app's Configuration tab.")
    try:
        try:
            proposal, sha = load_proposal()
            if not already_applied(proposal, sha, live):
                require_fresh(proposal, live)
                asset_bridge.prepare(proposal, live)
                return simple_home.state("update", "An update is ready", proposal["summary"], simple_home.link("preview", "See what's new", gold=True))
        except (NothingWaiting, DashboardMoved, asset_bridge.AlreadyInstalled):
            pass
        if not dashboard_is_synced(live):
            return simple_home.state("good", working, "It changed since Horus last saved a copy. Save one so the next update fits.",
                                     form_button("/sync", "Save a copy"))
    except MissingControls:
        return simple_home.state("update", "An update is ready", "It needs a few controls installed first. The next page does that.",
                                 simple_home.link("preview", "See what's new", gold=True))
    except Exception:
        return simple_home.state("good", working, last + "Horus could not check for updates just now.")
    return simple_home.state("good", working, last + ("No updates waiting." if ADVANCED["state"] else "Still checking for updates."))


HOME = simple_home.Status(lambda: home_status())
RELOADING = threading.Lock()
RELOADED = {"at": None}


def entity_on(entity):
    """True, False, or None when Home Assistant cannot say."""
    try:
        row = schlage_api("states/" + entity, missing=True)
    except Exception:
        return None
    return False if row is None else {"on": True, "off": False}.get(row.get("state"))


def reporting_on():
    values = {entity_on(device_reporting.identity(device)[1]) for device in device_reporting.DEVICES}
    return values.pop() if len(values) == 1 else None


LAST_FAILURE = {}   # why the last approval stopped, by proposal; shown in Preview, also when its own page was lost
LOCK_WAIT = 10      # seconds a page waits for another step before it says so
# First tap: the button says "Working…" and later taps on it do nothing. It recovers after a lost connection
# or a return with the Back button; repeating is safe, because the server never runs one approval twice.
ONE_TAP = ("(()=>{const all=[];"
           "const say=el=>el.querySelector('[data-busy-label]')||el;"
           "const busy=(el,label)=>{if(el.dataset.busy)return false;el.dataset.busy=say(el).textContent;say(el).textContent=label;"
           "el.setAttribute('aria-busy','true');el.style.opacity='.6';all.push(el);setTimeout(()=>free(el),180000);return true;};"
           "const free=el=>{if(!el.dataset.busy)return;say(el).textContent=el.dataset.busy;delete el.dataset.busy;"
           "el.removeAttribute('aria-busy');el.style.opacity='';};"
           "addEventListener('submit',e=>{const b=e.target.querySelector('button[type=submit]');"
           "if(b&&!busy(b,'Working\u2026'))e.preventDefault();});"
           "addEventListener('click',e=>{const a=e.target.closest('a.control:is([href=preview],[href=advanced],[href=operational],[href=archive],[href=undo],[href=test])');"
           "if(a&&!e.defaultPrevented&&!busy(a,'Opening\u2026'))e.preventDefault();});"
           "addEventListener('pageshow',e=>{if(e.persisted)all.splice(0).forEach(free);});})()")


class Handler(BaseHTTPRequestHandler):
    def allowed(self):
        # Requests must pass through Home Assistant's admin-only ingress proxy.
        if self.client_address[0] != "172.30.32.2":
            self.respond(403, json.dumps({"error": "ingress_required"}).encode("utf-8"), "application/json")
            return False
        return True

    def respond(self, status, body, media="text/html; charset=utf-8", headers=None, csp=None):
        self.send_response(status)
        self.send_header("Content-Type", media)
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy",
                         csp or "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def show(self, status, title, content):
        nonce = client_enrollment.nonce()
        self.respond(status, page(title, content + '<script nonce="' + html.escape(nonce, quote=True) + '">' + ONE_TAP + '</script>'),
                     csp="default-src 'none'; style-src 'unsafe-inline'; script-src 'nonce-" + nonce +
                         "'; form-action 'self'; base-uri 'none'")

    def show_working(self):
        """Answers at once while another step runs, and opens the result by itself."""
        self.show(200, "Still working", '<meta http-equiv="refresh" content="4;url=preview">'
                  '<div class="module"><p><strong>Horus is still working on the last step.</strong></p>'
                  '<p>You do not need to tap again. This page updates by itself.</p></div>'
                  '<div class="actions">' + action_link("preview", "Check now", secondary=True) + '</div>')

    def show_not_waiting(self, applied):
        text = ("<p><strong>Already applied. Nothing to do.</strong></p><p>This update has already been approved and applied.</p>" if applied else
                "<p><strong>No update is waiting.</strong></p><p>Your dashboard is up to date.</p>")
        self.show(200, "Already applied" if applied else "Nothing to update", '<div class="module good">' + text +
                  '</div><div class="actions">' + action_link("./", "Back to Horus", secondary=True) + '</div>')

    def show_moved(self):
        self.show(409, "Dashboard changed", '<div class="module alert"><p>Your dashboard changed after this update was prepared, '
                  'so it cannot be applied.</p><p>Save a copy, then ask for the update to be '
                  'prepared again.</p></div><div class="actions">' + form_button("/sync", "Save a copy") +
                  action_link("./", "Back", secondary=True) + '</div>')

    def show_undo(self):
        """Says exactly what going back undoes, then asks once."""
        back = action_link("./", "Back to Horus", secondary=True)
        def nothing(text):
            self.show(200, "Go back", simple_home.state("wait", "Nothing to undo", text) + '<div class="actions">' + back + '</div>')
        if another_step_runs():
            return self.show(200, "Go back", simple_home.state("wait", "Horus is working", "A step is still running. Try again in a minute.")
                             + '<div class="actions">' + back + '</div>')
        if assets.pending():
            return self.show(200, "Go back", interrupted_state() + '<div class="actions">' + back + '</div>')
        state = state_read()
        if not state.get("backup") or state.get("rolled_back"):
            return nothing("The dashboard is already on the last saved version.")
        try:
            live = read_dashboard()
        except Exception:
            return self.show(503, "Go back", simple_home.state("alert", "Can't reach Home Assistant", "Nothing was changed. Wait a minute, then try again.")
                             + '<div class="actions">' + back + '</div>')
        if digest(live) != state.get("after_sha256"):
            return nothing("The dashboard was changed by hand after the last update, so Horus will not overwrite it.")
        try:            # the same conditions as the button itself, so it is never offered in vain
            require_current_advanced_action("/rollback")
            with open(os.path.join(BACKUPS_DIR, os.path.basename(str(state["backup"]))), encoding="utf-8") as handle:
                if digest(json.load(handle)) != state.get("before_sha256"):
                    raise BridgeError("Backup hash verification failed")
            if state.get("asset_backup"):
                assets.check_restore(state["asset_backup"], asset_bridge.resource)
        except Exception as exc:
            LOG.warning("Going back is not available: %s", type(exc).__name__)
            return nothing("Horus itself changed after that update, or the saved version cannot be used. See Technical tools, Updates, System updates.")
        when = simple_home.ago(state.get("applied_at_utc"))
        self.show(200, "Go back", simple_home.state("alert", "Go back to the last version?", "This undoes the update from " + (when or "last time") + ". "
                  "Your devices and settings stay as they are.")
                  + ("<p><strong>What it undoes:</strong> " + html.escape(str(state["summary"])) + "</p>" if state.get("summary") else "")
                  + '<div class="actions">' + form_button("/rollback", "Yes, go back", danger=True) + action_link("./", "Cancel", secondary=True) + '</div>')

    def reload_tablet(self):
        """The same reload that follows every update. Changes nothing in Home Assistant."""
        back = '<div class="actions">' + action_link("./", "Back to Horus", secondary=True) + '</div>'
        later = "<p>Still frozen after a minute? Check that it is plugged in and on Wi-Fi, then hold its power button to restart it.</p>"
        sent = simple_home.state("good", "Reload sent", "The wall tablet should be back in about 10 seconds.") + later + back
        if not RELOADING.acquire(blocking=False):
            return self.show(200, "Wall tablet", simple_home.state("wait", "Already reloading", "Give the wall tablet about 10 seconds.") + later + back)
        try:
            if RELOADED["at"] is not None and time.monotonic() - RELOADED["at"] < 20:
                return self.show(200, "Wall tablet", sent)
            if not LOCK.acquire(timeout=LOCK_WAIT):
                raise BridgeError("Horus is busy with another step. Try again in a minute.")
            try:
                accepted = refresh_kiosk_after_apply()
            finally:
                LOCK.release()
            if accepted:
                RELOADED["at"] = time.monotonic()
            LOG.info("Wall tablet reload requested: %s", "accepted" if accepted else "not accepted")
        finally:
            RELOADING.release()
        if accepted:
            return self.show(200, "Wall tablet", sent)
        self.show(503, "Wall tablet", (simple_home.state("alert", "The tablet did not answer", "It may be off or not on Wi-Fi.") + later
                  if home_assistant_answers() else simple_home.state("alert", "Can't reach Home Assistant", "It may be restarting. Wait a minute, then try again.")) + back)

    def approve_update(self, data):
        """One approval, one run. A second tap never starts, queues or repeats it."""
        if not APPLYING.acquire(blocking=False):
            return self.show_working()
        LAST_FAILURE.clear()
        sha = None
        try:
            if not LOCK.acquire(timeout=LOCK_WAIT):
                raise BridgeError("Another step is still running. Nothing was changed. Try again in a minute.")
            try:
                proposal, sha = load_proposal()
                if already_applied(proposal, sha, read_dashboard()):
                    return self.show_not_waiting(True)
                require_current_advanced_action("/apply")
                result = apply_proposal(data.get("proposal_sha", [""])[0], data.get("asset_hash", [""])[0])
                refreshed = refresh_kiosk_after_apply()
            finally:
                LOCK.release()
        except NothingWaiting:
            return self.show_not_waiting(False)
        except DashboardMoved:
            LOG.warning("Action /apply refused (HTTP 409): dashboard changed since the proposal was prepared")
            return self.show_moved()
        except Exception as exc:
            if sha:
                LAST_FAILURE[sha] = (str(exc) if isinstance(exc, (BridgeError, assets.AssetError))
                                     else "Unexpected operation failure; inspect add-on logs")
            raise
        finally:
            APPLYING.release()
        message = "<p>The update is on your dashboard. The version before it is saved, so you can go back.</p>"
        message += ("<p>The wall tablet is reloading now.</p>" if refreshed else
                    "<p>The wall tablet did not answer. Check that it is on, then reload it from the first page.</p>")
        if not result["synced"]:
            message += "<p>The copy for the next update was not saved. The first page will offer it.</p>"
        message += "<p>Close and reopen the dashboard on phones and iPads.</p>"
        LOG.info("/apply succeeded (Fuller Family Test only)")
        try:
            self.show(200, "Dashboard updated", message + '<div class="actions">' + action_link("./", "Back to Horus", secondary=True) + '</div>')
        except (BrokenPipeError, ConnectionResetError):
            LOG.info("The page was closed before the result was shown; the update is applied")

    def show_clients(self, notice=None, status=200):
        script_nonce = client_enrollment.nonce()
        try:
            data = ha_service("horus_background", "get_client_requests", {})
            content = client_enrollment.render(data, CSRF, script_nonce, notice)
        except BridgeError as exc:
            content = ('<div class="module alert"><h2>Telemetry devices unavailable</h2><p>' + html.escape(str(exc)) +
                       '. VERITAS 1.0.2 (horus_background) must be installed and Home Assistant running.</p></div>')
        content += '<div class="actions">' + action_link("./", "Back to Horus", secondary=True) + '</div>'
        self.respond(status, page("Telemetry devices", content), csp=client_enrollment.csp(script_nonce))

    def client_decision(self, path):
        """Administrator approve / revoke / remove. Never automatic; CSRF and ownership checked."""
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if size < 1 or size > 4096:
                raise BridgeError("Invalid request length")
            data = parse_qs(self.rfile.read(size).decode("utf-8"), keep_blank_values=True)
            if not hmac.compare_digest(CSRF, data.get("csrf", [""])[0]):
                raise BridgeError("Approval form expired. Reopen the manager.")
            service, payload = client_enrollment.parse(path, data)
            payload["actor"] = client_enrollment.actor(self.headers)
            with LOCK:
                ha_service("horus_background", service, payload)
            verb = {"/client-approve": "approved", "/client-revoke": "revoked", "/client-forget": "removed"}[path]
            LOG.info("VERITAS client %s %s by %s", payload["client_id"], verb, payload["actor"])
            self.show_clients("Client " + payload["client_id"] + " " + verb + ".")
        except (BridgeError, client_enrollment.EnrollmentError) as exc:
            self.show_clients("Not changed: " + str(exc), status=409)

    def do_GET(self):
        if not self.allowed():
            return
        url = urlsplit(self.path)
        if url.query or url.fragment:
            self.show(400, "Invalid request", "<p>Query parameters are not supported.</p>")
            return
        if url.path == "/health":
            info = {"status": "running", "mode": "single-dashboard", "target": PATH, "version": "0.3.15"}
            self.respond(200, json.dumps(info).encode("utf-8"), "application/json")
        elif url.path == "/test":
            back = action_link("./", "Back to Horus", secondary=True)
            try:
                current = read_dashboard()
                self.show(200, "Connection", simple_home.state("good", "Connected", "Horus can reach Home Assistant, and the dashboard is there with "
                          + str(len(current["views"])) + " pages.") + "<p>If one device is not responding, check its power and Wi-Fi. "
                          "If the wall tablet is stuck, go back and reload it.</p>" + '<div class="actions">' + back + '</div>')
            except Exception as exc:
                self.show(503, "Connection", simple_home.state("alert", "Can't reach Home Assistant", "It may be restarting. Wait two minutes, then check again. "
                          "If it still fails, check that the Home Assistant box has power and is plugged into the network.")
                          + '<p class="muted">' + html.escape(str(exc)) + '</p><div class="actions">' + action_link("test", "Check again") + back + '</div>')
        elif url.path == "/":
            self.show(200, "Horus", simple_home.home(HOME.get(), CSRF, home_gallery_upload()))
        elif url.path == "/advanced":
            self.show(200, "System updates", "<p>These change Horus itself. Read the card before you approve anything.</p>"
                      + advanced_install_markup() + '<div class="actions">' + action_link("./", "Back to Horus", secondary=True) + "</div>")
        elif url.path == "/undo":
            self.show_undo()
        elif url.path == "/clients":
            self.show_clients()
        elif url.path == "/background":
            self.show(200, "Background Activity", background_page("24h", None, None))
        elif background.parse_route(url.path) is not None:
            win, cam, client = background.parse_route(url.path)
            self.show(200, "Background Activity", background_page(win, cam, client))
        elif background.parse_export(url.path) is not None:
            win, cam, client, fmt = background.parse_export(url.path)
            try:
                body, media = background_export(win, cam, client, fmt)
            except BridgeError as exc:
                self.show(503, "Export unavailable", "<p>" + html.escape(str(exc)) + "</p>")
                return
            name = "horus-background-%s-%s-%s.%s" % (win, cam or "all", client or "all", fmt)
            self.respond(200, body, media, {"Content-Disposition": 'attachment; filename="%s"' % name})
        elif url.path == "/operational":
            with WATCHDOG_STATE_LOCK:
                wd = dict(WATCHDOG_STATUS)
            content = '<p>For whoever maintains Horus. You do not need these day to day.</p>'
            content += simple_home.group("Updates", '<p>Save a copy of the dashboard, so the next update fits it.</p>'
                        + form_button("/sync", "Save a copy") + '<p>See or undo changes to Horus itself.</p>' + action_link("advanced", "System updates", secondary=True))
            content += simple_home.group("Automatic checks",
                simple_home.switch("Door lock status", "Refreshes locked or unlocked every 10 seconds. Never moves a lock.", entity_on(SCHLAGE_POLL_ENTITY),
                                   form_button("/schlage-enable", "Turn on"), form_button("/schlage-disable", "Turn off", danger=True))
                + simple_home.switch("Wall tablet repair", "Reloads the tablet if its cameras stay stuck. Last signal: " + str(wd["last_heartbeat"] or "none")
                                     + ". Last repair: " + str(wd["last_recovery"] or "none") + ".", watchdog_enabled(),
                                     form_button("/watchdog-enable", "Turn on"), form_button("/watchdog-disable", "Turn off", danger=True))
                + simple_home.switch("Phone and tablet reminders", "Tells you when one stops reporting its location or battery.", reporting_on(),
                                     form_button("/reporting-enable", "Turn on"), form_button("/reporting-disable", "Turn off", danger=True)))
            content += simple_home.group("Cameras", sentinel_health_markup() + promotion_test_markup() + reflex_diagnostics_markup()
                + '<div class="module"><h2>Camera history</h2><p>When each camera saw motion and what the tablet showed.</p><div class="actions">'
                  '<a class="control primary" href="background">Open history</a><a class="control secondary" href="clients">Devices that report</a></div></div>')
            content += simple_home.group("Artwork", '<p>What is in the gallery and what has been shown.</p>' + action_link("gallery", "Open gallery details", secondary=True))
            content += '<div class="actions">' + action_link("archive", "Finished projects", secondary=True) + action_link("./", "Back to Horus", secondary=True) + "</div>"
            self.show(200, "Technical tools", content)
        elif url.path == "/archive":
            content = ('<div class="module alert"><p><strong>Leave these alone unless you know the project.</strong></p><p>They install or remove parts of '
                       'finished work. Some restart Home Assistant.</p></div>')
            if camera_count_owns():
                content += '<p class="muted">Parts of the camera history can be restored here after going back to the slower camera count, under System updates.</p>'
            elif veritas_nanit_phase() == "installed":
                content += ('<div class="module"><h2>VERITAS Nanit release rollback</h2><p>Restore exact horus_blink_recovery '
                            '1.5.3 from the verified snapshot. Core restart follows.</p>'
                            + form_button("/veritas-nanit-rollback", "Restore 1.5.3", danger=True) + "</div>")
            elif veritas_nanit_phase() == "recovery_required":
                content += '<div class="module alert"><h2>VERITAS Nanit release recovery required</h2><p>Resolve the snapshot before any rollback.</p></div>'
            elif stabilization_phase() == "installed":
                content += ('<div class="module"><h2>PROJECT STABILIZATION rollback</h2><p>Restore exact VELOCITY native files, '
                            'remove horus_nursery and its configuration entry, and restore the nursery.5 frontend. Refuses if '
                            'configuration.yaml was edited after staging. Core restart follows.</p>'
                            + form_button("/stabilization-rollback", "Restore pre-stabilization", danger=True) + "</div>")
            elif stabilization_phase() in ("recovering", "recovery_required"):
                content += '<div class="module alert"><h2>PROJECT STABILIZATION recovery required</h2><p>Resolve the snapshot or asset journal before any rollback.</p></div>'
            elif nursery_no_tv_phase() == "installed":
                content += '<div class="module"><h2>Nursery TV removal rollback</h2><p>Restore exact nursery.4 frontend.</p>' + form_button("/nursery-no-tv-rollback", "Restore nursery.4", danger=True) + "</div>"
            elif nursery_no_tv_phase() in ("recovering", "recovery_required"):
                content += '<div class="module alert"><h2>Nursery TV removal recovery required</h2><p>Resolve asset journal before rollback.</p></div>'
            elif nursery_paired_phase() == "installed":
                content += '<div class="module"><h2>Paired nursery rollback</h2><p>Restore exact nursery.3 frontend.</p>' + form_button("/nursery-paired-rollback", "Restore nursery.3", danger=True) + "</div>"
            elif nursery_paired_phase() in ("recovering", "recovery_required"):
                content += '<div class="module alert"><h2>Paired nursery recovery required</h2><p>Resolve asset journal before rollback.</p></div>'
            elif hatch_player_phase() == "installed":
                content += '<div class="module"><h2>Hatch player rollback</h2><p>Restore exact nursery.2 frontend.</p>' + form_button("/hatch-player-rollback", "Restore nursery.2", danger=True) + "</div>"
            elif hatch_player_phase() in ("recovering", "recovery_required"):
                content += '<div class="module alert"><h2>Hatch player recovery required</h2><p>Resolve asset journal before rollback.</p></div>'
            elif nursery_polish_phase() == "installed":
                content += '<div class="module"><h2>Nursery polish rollback</h2><p>Restore exact nursery.1 frontend.</p>' + form_button("/nursery-polish-rollback", "Restore nursery.1", danger=True) + "</div>"
            elif nursery_polish_phase() in ("recovering", "recovery_required"):
                content += '<div class="module alert"><h2>Nursery polish recovery required</h2><p>Resolve asset journal before rollback.</p></div>'
            elif nursery_phase() == "installed":
                content += '<div class="module"><h2>Nursery frontend rollback</h2><p>Restore the exact Fullpage frontend. No Core restart.</p>' + form_button("/nursery-rollback", "Restore Fullpage frontend", danger=True) + "</div>"
            elif nursery_phase() in ("recovering", "recovery_required"):
                content += '<div class="module alert"><h2>Nursery recovery required</h2><p>Resolve the asset journal before earlier rollback.</p></div>'
            elif fullpage_phase() == "installed":
                content += '<div class="module"><h2>Full-screen frontend rollback</h2><p>Restore both exact predecessor assets; no Core restart.</p>' + form_button("/fullpage-rollback", "Restore Security and Sports frontend", danger=True) + "</div>"
            elif fullpage_phase() in ("recovering", "recovery_required"):
                content += '<div class="module alert"><h2>Full-screen recovery required</h2><p>Resolve the asset journal before earlier rollback.</p></div>'
            elif security_center_phase() == "installed":
                content += '<div class="module"><h2>Security command center rollback</h2><p>Restore exact iPad polish.1 frontend; no Core restart.</p>' + form_button("/security-center-rollback", "Restore iPad polish.1", danger=True) + "</div>"
            elif security_center_phase() in ("recovering", "recovery_required"):
                content += '<div class="module alert"><h2>Security command center recovery required</h2><p>Resolve the asset journal before earlier rollback.</p></div>'
            elif ipad_polish_phase() == "installed":
                content += '<div class="module"><h2>iPad polish rollback</h2><p>Restore exact iPad immersive.2 frontend; no Core restart.</p>' + form_button("/ipad-polish-rollback", "Restore iPad immersive.2", danger=True) + "</div>"
            elif ipad_polish_phase() in ("recovering", "recovery_required"):
                content += '<div class="module alert"><h2>iPad polish recovery required</h2><p>Resolve the asset journal before earlier rollback.</p></div>'
            elif ipad_immersive_phase() == "installed":
                content += '<div class="module"><h2>iPad immersive rollback</h2><p>Restore the exact VELOCITY refinement frontend; no Core restart.</p>' + form_button("/ipad-immersive-rollback", "Restore VELOCITY refinement", danger=True) + "</div>"
            elif ipad_immersive_phase() in ("recovering", "recovery_required"):
                content += '<div class="module alert"><h2>iPad immersive recovery required</h2><p>Resolve the asset journal before earlier rollback.</p></div>'
            elif velocity_refinement_phase() == "installed":
                content += '<div class="module"><h2>VELOCITY refinement rollback</h2><p>Restore previous verified frontend only; no Core restart.</p>' + form_button("/velocity-refinement-rollback", "Restore VELOCITY", danger=True) + "</div>"
            elif velocity_refinement_phase() in ("recovering", "recovery_required"):
                content += '<div class="module alert"><h2>VELOCITY refinement recovery required</h2><p>Resolve the asset journal before earlier rollback.</p></div>'
            elif promotion_phase() in ("installed", "recovery_required"):
                content += '<div class="module"><h2>Camera promotion tests rollback</h2><p>Restore exact VERITAS native files; Core validation and restart required.</p>' + form_button("/promotion-rollback", "Restore VERITAS native", danger=True) + "</div>"
            elif camera_presentation_phase() == "installed":
                content += '<div class="module"><h2>Camera presentation rollback</h2><p>Restores the PROJECT VERITAS frontend only. No Core restart. VERITAS rollback becomes available afterwards.</p>' + form_button("/camera-presentation-rollback", "Restore VERITAS frontend", danger=True) + "</div>"
            elif veritas_phase() == "installed":
                content += '<div class="module"><h2>VERITAS rollback</h2><p>Restores the GUARDIAN Reflow frontend and SENTINEL 1.4.0 native files, removes horus_background, then validates and restarts Core. The ledger file is kept (inert).</p>' + form_button("/veritas-rollback", "Restore SENTINEL + Reflow", danger=True) + "</div>"
            elif guardian_reflow_phase() == "installed":
                content += '<div class="module"><h2>GUARDIAN Reflow rollback</h2><p>Restores SENTINEL Standby.1 frontend only.</p>' + form_button("/guardian-reflow-rollback", "Restore SENTINEL frontend", danger=True) + "</div>"
            elif sentinel_phase() == "installed":
                content += '<div class="module"><h2>SENTINEL rollback</h2><p>Restores the pinned REFLEX suite native components and frontend, then validates and restarts Core.</p>' + form_button("/sentinel-rollback", "Restore REFLEX suite predecessor", danger=True) + "</div>"
            elif reflex_suite_phase() == "installed":
                content += '<div class="module"><h2>Combined REFLEX rollback</h2><p>Restores pinned native and frontend predecessors, then validates and restarts Core.</p>' + form_button("/reflex-suite-rollback", "Restore combined predecessor", danger=True) + "</div>"
            content += ('<div class="module"><h2>Nanit individual motion observer</h2><p>Uses the existing Nanit cloud coordinator, no additional camera stream or cloud poll. Requires Core validation and restart. '
                        'Do not restart while the monitor is needed.</p><div class="actions">'
                        + form_button("/nanit-motion-stage", "Stage motion observer") + form_button("/nanit-motion-rollback", "Restore observer configuration", danger=True) + '</div></div>')
            content += ('<div class="module"><h2>Project REFLEX — local nursery motion</h2><p>8 Hz local video samples, cloud fallback, bounded CPU and no extra direct camera connection. Explicit Core restart after staging.</p><div class="actions">' + form_button("/reflex-stage", "Approve & Stage REFLEX") + form_button("/reflex-rollback", "Restore cloud-only observer", danger=True) + '</div></div>')
            content += ('<div class="module"><h2>Private Gallery direct import</h2><p>One-time administrator-only transfer service. Stage once and validate/restart Core together with pending native changes. Manual upload remains a fallback.</p><div class="actions">'
                        + form_button("/gallery-ingest-stage", "Stage direct artwork import") + form_button("/gallery-ingest-rollback", "Disable direct artwork import", danger=True) + '</div></div>')
            content += ('<div class="module"><h2>Final enhancements — Gallery, Nanit &amp; Sports</h2><p>Apply the exact Sports correction, routine-independent nursery sound alerts and decoded artwork readiness; retain staged motion and import services for one Core restart. No restart is requested by this action. If a predecessor does not match, stop and review.</p><div class="actions">'
                        + form_button("/final-enhancements-stage", "Approve & Stage final enhancements") + form_button("/sports-record-rollback", "Restore Sports frontend", danger=True) + form_button("/gallery-ready-rollback", "Restore previous Gallery and nursery alert frontend", danger=True) + '</div></div>')
            content += ('<div class="module"><h2>Native Nanit playback watchdog</h2><p>Detect sustained visible playback stalls; verify the existing local relay and reload only Heru’s Generic Camera. No restart until staging is verified.</p><div class="actions">'
                        + form_button("/nanit-watchdog-stage", "Approve & Stage native Nanit watchdog") + form_button("/nanit-watchdog-rollback", "Restore previous Nanit watchdog", danger=True) + '</div></div>')
            if manual_gallery_phase() == "installed" and not (nanit_watchdog_frontend.applied(asset_bridge.resource) or gallery_ready_upgrade.applied(asset_bridge.resource)):
                content += ('<div class="module"><h2>Manual Gallery rollback</h2><p>Restore exact GUARDIAN frontend; private artwork files remain.</p><div class="actions">'
                            + form_button("/manual-gallery-rollback", "Restore GUARDIAN frontend", danger=True) + '</div></div>')
            elif guardian_phase() == "installed":
                content += ('<div class="module"><h2>Project GUARDIAN rollback</h2><p>Restore the exact prior Gallery frontend; no Core restart.</p><div class="actions">'
                            + form_button("/guardian-camera-rollback", "Restore Gallery frontend", danger=True) + '</div></div>')
            elif gallery_recovery_phase() == "installed":
                content += ('<div class="module"><h2>Gallery image recovery rollback</h2><p>Restore the exact prior efficiency frontend; no Core restart.</p><div class="actions">'
                            + form_button("/gallery-image-recovery-rollback", "Restore efficiency frontend", danger=True) + '</div></div>')
            elif efficiency_phase() == "installed":
                content += ('<div class="module"><h2>Frontend efficiency rollback</h2><p>Restore AUREUS 1.0.5; no Core restart.</p><div class="actions">'
                            + form_button("/frontend-efficiency-rollback", "Restore AUREUS frontend", danger=True) + '</div></div>')
            elif aureus_phase() == "installed":
                content += ('<div class="module"><h2>Project AUREUS rollback</h2><p>Restore the previous Continuous Camera frontend from the verified asset backup. '
                            'Frontend only; no Home Assistant restart. The kiosk browser is refreshed once.</p><div class="actions">'
                            + form_button("/aureus-rollback", "Restore previous Security page", danger=True) + '</div></div>')
            content += '<div class="actions">' + action_link("operational", "Back to Technical tools", secondary=True) + "</div>"
            self.show(200, "Finished projects", content)
        elif url.path == "/gallery":
            try:
                verified = gallery_import.count()
                curator = gallery_curator.read_status()
                originals = []
                for name, expected in gallery_import.EXPECTED.items():
                    try:
                        p = gallery_import.target(name)
                        valid = p.is_file() and p.stat().st_size <= 950000 and assets.digest(p.read_bytes()) == expected
                        originals.append(name.split("/")[-2] + ": " + ("verified" if valid else "missing or checksum mismatch"))
                    except (OSError, assets.AssetError):
                        originals.append(name.split("/")[-2] + ": unavailable")
                try:
                    observations = gallery_observations.read()
                except (ValueError,OSError):
                    observations = {"status":"ledger unavailable"}
                diagnostics = "<h2>Artwork display history</h2><p>Counts are observed kiosk displays since this upgrade, not historical totals.</p><pre>" + html.escape(json.dumps(observations,ensure_ascii=False,indent=2)) + "</pre>"
                diagnostics += "<h2>Gallery health</h2><pre>" + html.escape("\n".join(originals)) + "</pre><h2>Autonomous curator</h2><pre>" + html.escape(json.dumps(curator,ensure_ascii=False,indent=2)) + "</pre>"
                manual_count=len(manual_gallery.read_catalog())
                diagnostics += '<h2>The Fuller Collection</h2><p>Additional owner-approved works: '+str(manual_count)+'. Upload a private prepared artwork ZIP to append works; autonomous mode is off by default. The original five works remain separate.</p><form method="post" action="manual-gallery-import" enctype="multipart/form-data"><input type="hidden" name="csrf" value="'+html.escape(CSRF,quote=True)+'"><input required type="file" name="artwork" accept=".zip"><button type="submit">Add approved artwork</button></form>'
                self.show(200, "Private Living Gallery", "<p>Verified artwork: " + str(verified) + " / 5. Upload the approved Collection 001 ZIP. Images stay on your HA Green.</p>" + diagnostics + '<form method="post" action="gallery-import" enctype="multipart/form-data"><input type="hidden" name="csrf" value="' + html.escape(CSRF, quote=True) + '"><input required type="file" name="artwork" accept=".zip"><button type="submit">Install Collection 001</button></form><div class="actions">' + action_link("./", "Back") + "</div>")
            except assets.AssetError as exc:
                self.show(409, "Gallery unavailable", "<p>" + html.escape(str(exc)) + "</p>")
        elif url.path == "/preview":
            if APPLYING.locked() or not LOCK.acquire(timeout=LOCK_WAIT):
                return self.show_working()
            try:
                try:
                    proposed, sha = load_proposal()
                    live = read_dashboard()
                    if already_applied(proposed, sha, live):
                        return self.show_not_waiting(True)
                    require_fresh(proposed, live)
                    asset_hash, asset_text = asset_bridge.prepare(proposed, live)
                    asset_display = ("<div class=\'module\'><h2>Verified assets requested</h2><p>Frontend modules run in Home Assistant browsers and resources are global. Approve only reviewed code.</p><pre>" + html.escape(asset_text) + "</pre></div>") if asset_text else ""
                    display_diff = compare_dashboard_configs(live, proposed["config"], compact=True)
                    if len(display_diff) > 240_000:
                        raise BridgeError("Compact preview is too large; narrow the proposed update")
                    extra = ('<input type="hidden" name="proposal_sha" value="' +
                             html.escape(sha, quote=True) + '">')
                    extra += '<input type="hidden" name="asset_hash" value="' + html.escape(asset_hash, quote=True) + '">'
                    failure = LAST_FAILURE.get(sha)
                    content = (('<div class="module alert"><p><strong>The last approval did not finish:</strong> ' +
                                html.escape(failure) + '</p></div>' if failure else '') +
                               simple_home.state("update", "What changes", proposed["summary"])
                               + removed_views_notice(live, proposed["config"]) +
                               '<p>A copy of the current version is saved first. The wall tablet reloads; Home Assistant does not restart.</p>' +
                               ('<p>It also installs dashboard code, listed under Technical details. Approve it only if you asked for this update.</p>' if asset_text else '') +
                               '<div class="actions">' + form_button("/apply", "Approve & Apply", extra) + action_link("./", "Not now", secondary=True) + '</div>' +
                               '<details><summary>Technical details</summary><div style="padding:0 18px 12px"><p>Current pages: ' + str(len(live["views"])) +
                               ' | After the update: ' + str(len(proposed["config"]["views"])) + '</p>' + asset_display +
                               '<p class="muted">Embedded graphics are summarized by SHA-256 here. The unabridged diff lists every line.</p><pre>' +
                               html.escape(display_diff) + '</pre>' + action_link("full-diff", "View complete, unabridged diff", secondary=True) + '</div></details>')
                    self.show(200, "Update ready", content)
                except (NothingWaiting, asset_bridge.AlreadyInstalled):
                    self.show_not_waiting(False)
                except DashboardMoved:
                    self.show_moved()
                except MissingControls as exc:
                    self.show(409, "Install Required Controls",
                              "<div class='module alert'><p>" + html.escape(str(exc)) +
                              "</p><p>These scripts are not installed yet. Setting up controls does not "
                              "change an AC or thermostat until you press a dashboard control.</p></div>"
                              '<div class="actions">' +
                              form_button("/setup-household", "Install Required Controls") +
                              action_link("./", "Cancel", secondary=True) + '</div>')
                except Exception as exc:
                    self.show(409, "Not ready to apply",
                              "<p>" + html.escape(str(exc)) + '</p><div class="actions">' + action_link("./", "Back", secondary=True) + '</div>')
            finally:
                LOCK.release()
        elif url.path == "/full-diff":
            with LOCK:
                try:
                    proposed, sha = load_proposal()
                    live = read_dashboard()
                    require_fresh(proposed, live)
                    exact = compare_dashboard_configs(live, proposed["config"], compact=False)
                    if len(exact) > 2_500_000:
                        raise BridgeError("Full diff exceeds rendering limit")
                    content = ('<p>Unabridged comparison of the live dashboard and '
                               'the proposed GitHub revision. Nothing is omitted.</p>'
                               '<p class="muted">Proposal file SHA: ' +
                               html.escape(sha) + '</p><pre>' + html.escape(exact) +
                               '</pre><div class="actions">' +
                               action_link("preview", "Back to review", secondary=True) +
                               '</div>')
                    self.show(200, "Full Dashboard Diff", content)
                except Exception as exc:
                    self.show(409, "Full Diff Unavailable",
                              "<p>" + html.escape(str(exc)) +
                              '</p><div class="actions">' +
                              action_link("preview", "Back to review", secondary=True) +
                              '</div>')
        else:
            self.show(404, "Not found", "<p>That action is not available.</p>")

    def do_POST(self):
        if not self.allowed():
            return
        try:
            self.handle_post()
        finally:        # the first screen looks again after every action
            ADVANCED["state"] = None
            ADVANCED_CHECK.set()
            HOME.changed()

    def handle_post(self):
        route = urlsplit(self.path)
        if route.path in client_enrollment.ACTIONS and not route.query and not route.fragment:
            self.client_decision(route.path)
            return
        if route.path == "/manual-gallery-import" and not route.query and not route.fragment:
            try:
                size = int(self.headers.get("Content-Length","0"))
                if not 1 <= size <= manual_gallery.MAX_BYTES + 8192:
                    raise assets.AssetError("Invalid artwork upload size")
                self.connection.settimeout(30)
                raw = gallery_import.parse_form(self.headers.get("Content-Type",""),self.rfile.read(size),CSRF)
                with LOCK:
                    count=manual_gallery.install(raw)
                # The catalog is already committed; a refresh failure must not report an import failure.
                try:
                    with LOCK:
                        refreshed = refresh_kiosk_after_apply()
                except Exception:
                    LOG.warning("Artwork imported; kiosk refresh unconfirmed")
                    refreshed = False
                refresh_note = ("Kiosk refresh accepted." if refreshed else
                                "Artwork saved; kiosk refresh unconfirmed. Reload the kiosk manually.")
                self.show(200,"Private artwork added","<p>Verified "+str(count)+" submitted works in the local catalog. Existing originals are preserved.</p><p>"+refresh_note+"</p><div class='actions'>"+action_link("gallery","Back")+"</div>")
            except Exception as exc:
                detail=str(exc) if isinstance(exc,assets.AssetError) else "Private artwork import failed"
                self.show(409,"Gallery import failed","<p>"+html.escape(detail)+"</p><div class='actions'>"+action_link("gallery","Back")+"</div>")
            return
        if route.path == "/gallery-import" and not route.query and not route.fragment:
            try:
                size = int(self.headers.get("Content-Length","0"))
                if not 1 <= size <= gallery_import.MAX_BYTES + 8192:
                    raise assets.AssetError("Invalid artwork upload size")
                self.connection.settimeout(30)
                raw = gallery_import.parse_form(self.headers.get("Content-Type",""), self.rfile.read(size), CSRF)
                with LOCK:
                    count = gallery_import.install(raw)
                self.show(200,"Collection installed","<p>Verified " + str(count) + " / 5 paintings locally. Preview the gallery dashboard update.</p><div class='actions'>" + action_link("preview","Preview dashboard update") + "</div>")
            except Exception as exc:
                detail = str(exc) if isinstance(exc, assets.AssetError) else "Artwork import failed"
                self.show(409,"Gallery import failed","<p>"+html.escape(detail)+"</p><div class='actions'>"+action_link("gallery","Back")+"</div>")
            return
        if route.path not in ("/trash-calendar-apply", "/trash-calendar-rollback", "/camera-count-apply", "/camera-count-rollback", "/household-mode-apply", "/household-mode-rollback", "/page-way-out-apply", "/page-way-out-rollback", "/living-volume-apply", "/living-volume-rollback", "/ac-cool-on-apply", "/ac-cool-on-rollback", "/ac-power-apply", "/ac-power-rollback", "/tv-home-apply", "/tv-home-rollback", "/tv-local-apply", "/tv-local-rollback", "/page-idle-apply", "/page-idle-rollback", "/ac-instant-apply", "/ac-instant-rollback", "/standby-lock-apply", "/standby-lock-rollback", "/ac-startup-apply", "/ac-startup-complete", "/ac-startup-rollback", "/ac-verified-apply", "/ac-verified-complete", "/ac-verified-rollback", "/remote-refine-apply", "/remote-refine-rollback", "/remote-apply", "/remote-rollback", "/dashboard-experience-apply", "/dashboard-experience-rollback", "/veritas-nanit-apply", "/veritas-nanit-rollback", "/stabilization-apply", "/stabilization-rollback", "/nursery-no-tv-apply", "/nursery-no-tv-rollback", "/nursery-paired-apply", "/nursery-paired-rollback", "/hatch-player-apply", "/hatch-player-rollback", "/nursery-polish-apply", "/nursery-polish-rollback", "/nursery-apply", "/nursery-rollback", "/fullpage-apply", "/fullpage-rollback", "/security-center-apply", "/security-center-rollback", "/ipad-polish-apply", "/ipad-polish-rollback", "/ipad-immersive-apply", "/ipad-immersive-rollback", "/velocity-refinement-apply", "/velocity-refinement-rollback", "/promotion-install", "/promotion-rollback", "/promotion-test-start", "/promotion-test-cancel", "/veritas-apply", "/veritas-rollback", "/veritas-reconcile", "/camera-presentation-apply", "/camera-presentation-rollback", "/guardian-reflow-apply", "/guardian-reflow-rollback", "/sentinel-apply", "/sentinel-rollback", "/reflex-suite-apply", "/reflex-suite-rollback", "/reflex-test-motion", "/reflex-stage", "/reflex-rollback", "/sync", "/apply", "/kiosk-reload", "/rollback", "/setup-household", "/setup-household-sleep", "/recover-assets", "/schlage-enable", "/schlage-disable", "/watchdog-enable", "/watchdog-disable", "/nanit-stage", "/nanit-latency-stage", "/nanit-latency-rollback", "/blink-recovery-stage", "/blink-recovery-rollback", "/household-watchdogs-stage", "/household-watchdogs-rollback", "/playback-recovery-stage", "/playback-recovery-rollback", "/playback-dot-stage", "/playback-dot-rollback", "/reolink-isolation-stage", "/reolink-isolation-rollback", "/camera-continuity-apply", "/camera-continuity-resume", "/camera-continuity-rollback", "/camera-reliability-apply", "/camera-reliability-resume", "/camera-reliability-rollback", "/gallery-upgrade-apply", "/gallery-upgrade-rollback", "/ambient-intelligence-apply", "/ambient-intelligence-resume", "/ambient-intelligence-rollback", "/illuminated-stage", "/illuminated-rollback", "/illuminated-progress-stage", "/illuminated-progress-rollback", "/illuminated-title-stage", "/illuminated-title-rollback", "/illuminated-eye-stage", "/illuminated-eye-rollback", "/illuminated-guard-stage", "/illuminated-guard-rollback", "/illuminated-standby-stage", "/illuminated-standby-rollback", "/illuminated-readiness-stage", "/illuminated-readiness-rollback", "/illuminated-continuous-stage", "/illuminated-continuous-rollback", "/illuminated-early-stage", "/illuminated-early-rollback", "/illuminated-mystery-stage", "/illuminated-mystery-rollback", "/reporting-enable", "/reporting-disable", "/aureus-apply", "/aureus-rollback", "/frontend-efficiency-apply", "/frontend-efficiency-rollback", "/gallery-image-recovery-apply", "/gallery-image-recovery-rollback", "/guardian-camera-apply", "/guardian-camera-rollback", "/manual-gallery-apply", "/manual-gallery-rollback", "/nanit-motion-stage", "/nanit-motion-rollback", "/gallery-ingest-stage", "/gallery-ingest-rollback", "/final-enhancements-stage", "/sports-record-rollback", "/nanit-watchdog-stage", "/nanit-watchdog-rollback", "/gallery-ready-rollback") or route.query:
            self.show(405, "Not allowed", "<p>No other write operations are supported.</p>")
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if size < 1 or size > 4096:
                raise BridgeError("Invalid request length")
            data = parse_qs(self.rfile.read(size).decode("utf-8"), keep_blank_values=True)
            supplied = data.get("csrf", [""])[0]
            if not hmac.compare_digest(CSRF, supplied):
                raise BridgeError("Approval form expired. Reopen the manager.")
            if route.path == "/apply":
                self.approve_update(data)
                return
            if route.path == "/kiosk-reload":
                self.reload_tablet()
                return
            with LOCK:
                require_current_advanced_action(route.path)
                if route.path in ('/trash-calendar-apply','/trash-calendar-rollback'):
                    try:
                        status = (trash_calendar_upgrade.apply(github_request, helper_command, schlage_api, asset_bridge.resource, refresh_kiosk_after_apply)
                                  if route.path.endswith('-apply') else trash_calendar_upgrade.restore(helper_command, asset_bridge.resource, refresh_kiosk_after_apply))
                    except (ValueError, OSError, KeyError, assets.AssetError) as exc:
                        raise BridgeError(str(exc)) from exc
                    title = 'Trash calendar'
                    message = '<p>' + html.escape(status) + '</p>'
                elif route.path in ('/camera-count-apply','/camera-count-rollback'):
                    try:
                        status = (camera_count_upgrade.apply(github_request, schlage_api, validate_reflex_suite_config) if route.path.endswith('-apply')
                                  else camera_count_upgrade.restore())
                    except (ValueError, OSError, KeyError) as exc:
                        raise BridgeError(str(exc)) from exc
                    title = 'Camera history count'
                    message = '<p>' + html.escape(status + ' ' + restart_unless_asleep()) + '</p>'
                elif route.path in ('/household-mode-apply','/household-mode-rollback'):
                    try:
                        status = (household_mode_upgrade.apply(github_request, script_request, helper_command, schlage_api, asset_bridge.resource, refresh_kiosk_after_apply)
                                  if route.path.endswith('-apply') else household_mode_upgrade.restore(script_request, helper_command, asset_bridge.resource, refresh_kiosk_after_apply))
                    except (ValueError, OSError, KeyError, assets.AssetError) as exc:
                        raise BridgeError(str(exc)) from exc
                    title = 'Home, Sleep and Away'
                    message = '<p>' + html.escape(status) + '</p>'
                elif route.path in ('/page-way-out-apply','/page-way-out-rollback'):
                    try:
                        status = (page_way_out_upgrade.apply(github_request, asset_bridge.resource, refresh_kiosk_after_apply) if route.path.endswith('-apply')
                                  else page_way_out_upgrade.restore(asset_bridge.resource, refresh_kiosk_after_apply))
                    except (ValueError, OSError, KeyError, assets.AssetError) as exc:
                        raise BridgeError(str(exc)) from exc
                    title = 'Pages and their way out'
                    message = '<p>' + html.escape(status) + '</p>'
                elif route.path in ('/living-volume-apply','/living-volume-rollback'):
                    try:
                        status = (living_volume_upgrade.apply(github_request, script_request, schlage_api, validate_reflex_suite_config) if route.path.endswith('-apply')
                                  else living_volume_upgrade.restore(script_request))
                    except (ValueError, OSError, KeyError, assets.AssetError) as exc:
                        raise BridgeError(str(exc)) from exc
                    status += ' ' + restart_unless_asleep()
                    title = 'Living room Volume'
                    message = '<p>' + html.escape(status) + '</p>'
                elif route.path in ('/ac-cool-on-apply','/ac-cool-on-rollback'):
                    try:
                        status = (ac_cool_on_upgrade.apply if route.path.endswith('-apply') else ac_cool_on_upgrade.restore)(script_request)
                    except (ValueError, OSError, KeyError, assets.AssetError) as exc:
                        raise BridgeError(str(exc)) from exc
                    title = 'AC On button'
                    message = '<p>' + html.escape(status) + '</p>'
                elif route.path in ('/ac-power-apply','/ac-power-rollback'):
                    try:
                        status = (ac_power_upgrade.apply(github_request, schlage_api, validate_reflex_suite_config) if route.path.endswith('-apply')
                                  else ac_power_upgrade.restore())
                    except (ValueError, OSError, KeyError, assets.AssetError) as exc:
                        raise BridgeError(str(exc)) from exc
                    status += ' ' + validate_and_restart_eye(clear_kiosk_cache=False)
                    title = 'AC power'
                    message = '<p>' + html.escape(status) + '</p>'
                elif route.path in ('/tv-home-apply','/tv-home-rollback'):
                    try:
                        status = (tv_home_upgrade.apply(script_request, tv_local_phase()) if route.path.endswith('-apply')
                                  else tv_home_upgrade.restore(script_request))
                    except (ValueError, OSError, KeyError, assets.AssetError) as exc:
                        raise BridgeError(str(exc)) from exc
                    title = 'Living room On'
                    message = '<p>' + html.escape(status) + '</p>'
                elif route.path in ('/tv-local-apply','/tv-local-rollback'):
                    try:
                        status = (tv_local_upgrade.apply if route.path.endswith('-apply') else tv_local_upgrade.restore)(script_request, schlage_api, wake_integration)
                    except (ValueError, OSError, KeyError, assets.AssetError) as exc:
                        raise BridgeError(str(exc)) from exc
                    title = 'TV buttons'
                    message = '<p>' + html.escape(status) + '</p>'
                elif route.path in ('/page-idle-apply','/page-idle-rollback'):
                    try:
                        status = (page_idle_upgrade.apply(github_request, asset_bridge.resource, script_request, schlage_api, helper_command, refresh_kiosk_after_apply)
                                  if route.path == '/page-idle-apply' else page_idle_upgrade.restore(asset_bridge.resource, refresh_kiosk_after_apply))
                    except (ValueError, OSError, KeyError, assets.AssetError) as exc:
                        raise BridgeError(str(exc)) from exc
                    title = 'Untouched pages return to Home'
                    message = '<p>' + html.escape(status) + '</p>'
                elif route.path in ('/ac-instant-apply','/ac-instant-rollback'):
                    try:
                        status = (ac_instant_upgrade.apply(github_request, asset_bridge.resource, script_request, schlage_api, helper_command, refresh_kiosk_after_apply)
                                  if route.path.endswith('-apply') else ac_instant_upgrade.restore(asset_bridge.resource, refresh_kiosk_after_apply))
                    except (ValueError, OSError, KeyError, assets.AssetError) as exc:
                        raise BridgeError(str(exc)) from exc
                    title = 'Instant AC controls'
                    message = '<p>' + html.escape(status) + '</p>'
                elif route.path in ('/standby-lock-apply','/standby-lock-rollback'):
                    try:
                        status = (standby_lock_upgrade.apply(github_request, asset_bridge.resource, script_request, schlage_api, helper_command, refresh_kiosk_after_apply)
                                  if route.path == '/standby-lock-apply' else standby_lock_upgrade.restore(asset_bridge.resource, refresh_kiosk_after_apply))
                    except (ValueError, OSError, KeyError, assets.AssetError) as exc:
                        raise BridgeError(str(exc)) from exc
                    title = 'Centred standby lock'
                    message = '<p>' + html.escape(status) + '</p>'
                elif route.path in ('/ac-startup-apply','/ac-startup-complete','/ac-startup-rollback'):
                    try:
                        if route.path == '/ac-startup-apply':
                            status = ac_startup_upgrade.stage(github_request, asset_bridge.resource, script_request, schlage_api, helper_command, validate_reflex_suite_config)
                            # It waits for this request to finish, then for Core; also if the restart call fails below.
                            threading.Thread(target=ac_startup_worker, name='horus-ac-startup', daemon=True).start()
                            status += ' ' + validate_and_restart_eye(clear_kiosk_cache=False)
                        elif route.path == '/ac-startup-complete':
                            status = ac_startup_upgrade.complete(github_request, asset_bridge.resource, script_request, schlage_api, helper_command, refresh_kiosk_after_apply, True)[1]
                        else:
                            status = ac_startup_upgrade.restore(asset_bridge.resource, refresh_kiosk_after_apply)
                            status += ' ' + validate_and_restart_eye(clear_kiosk_cache=False)
                    except (ValueError, OSError, KeyError, assets.AssetError) as exc:
                        raise BridgeError(str(exc)) from exc
                    title = 'AC target sync'
                    message = '<p>' + html.escape(status) + '</p>'
                elif route.path in ('/ac-verified-apply','/ac-verified-complete','/ac-verified-rollback'):
                    try:
                        if route.path == '/ac-verified-apply':
                            status = ac_verified_upgrade.stage(github_request, asset_bridge.resource, script_request, schlage_api, helper_command, validate_reflex_suite_config)
                            # It waits for this request to finish, then for Core; also if the restart call fails below.
                            threading.Thread(target=ac_verified_worker, name='horus-ac-verified', daemon=True).start()
                            status += ' ' + validate_and_restart_eye(clear_kiosk_cache=False)
                        elif route.path == '/ac-verified-complete':
                            status = ac_verified_upgrade.complete(github_request, asset_bridge.resource, script_request, schlage_api, helper_command, refresh_kiosk_after_apply, True)[1]
                        else:
                            status = ac_verified_upgrade.restore(asset_bridge.resource, script_request, refresh_kiosk_after_apply)
                            status += ' ' + validate_and_restart_eye(clear_kiosk_cache=False)
                    except (ValueError, OSError, KeyError, assets.AssetError) as exc:
                        raise BridgeError(str(exc)) from exc
                    title = 'Verified AC setpoints'
                    message = '<p>' + html.escape(status) + '</p>'
                elif route.path in ('/remote-refine-apply','/remote-refine-rollback'):
                    try:
                        status = (remote_refine_upgrade.apply(github_request, asset_bridge.resource, script_request, schlage_api, refresh_kiosk_after_apply, helper_command)
                                  if route.path.endswith('-apply') else remote_refine_upgrade.restore(asset_bridge.resource, script_request, schlage_api, helper_command, refresh_kiosk_after_apply))
                    except (ValueError, OSError, KeyError, assets.AssetError) as exc:
                        raise BridgeError(str(exc)) from exc
                    title = 'Simpler remote and kiosk dismissal'
                    message = '<p>' + html.escape(status) + '</p>'
                elif route.path in ('/remote-apply','/remote-rollback'):
                    try:
                        status = (remote_upgrade.apply(github_request, asset_bridge.resource, script_request, schlage_api, refresh_kiosk_after_apply)
                                  if route.path == '/remote-apply' else remote_upgrade.restore(asset_bridge.resource, script_request, schlage_api, refresh_kiosk_after_apply))
                    except (ValueError, OSError, KeyError, assets.AssetError) as exc:
                        raise BridgeError(str(exc)) from exc
                    title = 'Entertainment remote'
                    message = '<p>' + html.escape(status) + '</p>'
                elif route.path in ('/dashboard-experience-apply','/dashboard-experience-rollback'):
                    try:
                        status = (dashboard_experience_upgrade.apply(github_request, asset_bridge.resource, script_request, schlage_api, refresh_kiosk_after_apply, nursery_awake_config())
                                  if route.path.endswith('-apply') else dashboard_experience_upgrade.restore(asset_bridge.resource, script_request, schlage_api, refresh_kiosk_after_apply))
                    except (ValueError, OSError, assets.AssetError) as exc:
                        raise BridgeError(str(exc)) from exc
                    title = 'Dashboard experience release'
                    message = '<p>' + html.escape(status) + '</p>'
                elif route.path in ("/veritas-nanit-apply", "/veritas-nanit-rollback"):
                    try:
                        status = (veritas_nanit_install.apply(github_request, asset_bridge.resource, validate_reflex_suite_config)
                                  if route.path == "/veritas-nanit-apply" else
                                  veritas_nanit_install.restore(asset_bridge.resource))
                    except (ValueError, OSError) as exc:
                        raise BridgeError(str(exc)) from exc
                    title = "VERITAS Nanit release " + ("staged" if route.path == "/veritas-nanit-apply" else "rolled back")
                    message = "<p>" + html.escape(status + " " + validate_and_restart_eye(clear_kiosk_cache=False)) + "</p>"
                elif route.path in ("/stabilization-apply", "/stabilization-rollback"):
                    try:
                        status = (stabilization_install.apply(github_request, asset_bridge.resource, validate_reflex_suite_config,
                                                              api=schlage_api, automation=nursery_awake_config())
                                  if route.path == "/stabilization-apply" else
                                  stabilization_install.restore(asset_bridge.resource, api=schlage_api))
                    except (ValueError, OSError, assets.AssetError) as exc:
                        raise BridgeError(str(exc)) from exc
                    title = "PROJECT STABILIZATION " + ("staged" if route.path == "/stabilization-apply" else "rolled back")
                    message = "<p>" + html.escape(status + " " + validate_and_restart_eye()) + "</p>"
                elif route.path in ("/nursery-no-tv-apply", "/nursery-no-tv-rollback"):
                    try:
                        status = (nursery_no_tv_upgrade.apply(github_request, asset_bridge.resource)
                                  if route.path == "/nursery-no-tv-apply" else nursery_no_tv_upgrade.restore(asset_bridge.resource))
                        status += " Kiosk refresh accepted." if refresh_kiosk_after_apply() else " Kiosk refresh unconfirmed."
                    except (ValueError, OSError, assets.AssetError) as exc:
                        raise BridgeError(str(exc)) from exc
                    title = "Heru nursery TV removal"
                    message = "<p>" + html.escape(status) + "</p>"
                elif route.path in ("/nursery-paired-apply", "/nursery-paired-rollback"):
                    try:
                        status = (nursery_paired_upgrade.apply(github_request, asset_bridge.resource)
                                  if route.path == "/nursery-paired-apply" else nursery_paired_upgrade.restore(asset_bridge.resource))
                        status += " Kiosk refresh accepted." if refresh_kiosk_after_apply() else " Kiosk refresh unconfirmed."
                    except (ValueError, OSError, assets.AssetError) as exc:
                        raise BridgeError(str(exc)) from exc
                    title = "Heru nursery paired controls"
                    message = "<p>" + html.escape(status) + "</p>"
                elif route.path in ("/hatch-player-apply", "/hatch-player-rollback"):
                    try:
                        status = (hatch_player_upgrade.apply(github_request, asset_bridge.resource)
                                  if route.path == "/hatch-player-apply" else hatch_player_upgrade.restore(asset_bridge.resource))
                        status += " Kiosk refresh accepted." if refresh_kiosk_after_apply() else " Kiosk refresh unconfirmed."
                    except (ValueError, OSError, assets.AssetError) as exc:
                        raise BridgeError(str(exc)) from exc
                    title = "Heru nursery Hatch media player"
                    message = "<p>" + html.escape(status) + "</p>"
                elif route.path in ("/nursery-polish-apply", "/nursery-polish-rollback"):
                    try:
                        status = (nursery_polish_upgrade.apply(github_request, asset_bridge.resource)
                                  if route.path == "/nursery-polish-apply" else nursery_polish_upgrade.restore(asset_bridge.resource))
                        status += " Kiosk refresh accepted." if refresh_kiosk_after_apply() else " Kiosk refresh unconfirmed."
                    except (ValueError, OSError, assets.AssetError) as exc:
                        raise BridgeError(str(exc)) from exc
                    title = "Heru nursery refined controls"
                    message = "<p>" + html.escape(status) + "</p>"
                elif route.path in ("/nursery-apply", "/nursery-rollback"):
                    try:
                        status = (nursery_upgrade.apply(github_request, asset_bridge.resource)
                                  if route.path == "/nursery-apply" else nursery_upgrade.restore(asset_bridge.resource))
                        status += " Kiosk refresh accepted." if refresh_kiosk_after_apply() else " Kiosk refresh unconfirmed."
                    except (ValueError, OSError, assets.AssetError) as exc:
                        raise BridgeError(str(exc)) from exc
                    title = "Heru nursery controls"
                    message = "<p>" + html.escape(status) + "</p>"
                elif route.path in ("/fullpage-apply", "/fullpage-rollback"):
                    try:
                        status = (fullpage_upgrade.apply(github_request, asset_bridge.resource)
                                  if route.path == "/fullpage-apply" else fullpage_upgrade.restore(asset_bridge.resource))
                        status += " Kiosk refresh accepted." if refresh_kiosk_after_apply() else " Kiosk refresh unconfirmed."
                    except (ValueError, OSError, assets.AssetError) as exc:
                        raise BridgeError(str(exc)) from exc
                    title = "Full-screen pages"
                    message = "<p>" + html.escape(status) + "</p>"
                elif route.path in ("/security-center-apply", "/security-center-rollback"):
                    try:
                        status = (security_center_upgrade.apply(github_request, asset_bridge.resource)
                                  if route.path == "/security-center-apply" else security_center_upgrade.restore(asset_bridge.resource))
                        status += " Kiosk refresh accepted." if refresh_kiosk_after_apply() else " Kiosk refresh unconfirmed."
                    except (ValueError, OSError, assets.AssetError) as exc:
                        raise BridgeError(str(exc)) from exc
                    title = "Security command center"
                    message = "<p>" + html.escape(status) + "</p>"
                elif route.path in ("/ipad-polish-apply", "/ipad-polish-rollback"):
                    try:
                        status = (ipad_polish_upgrade.apply(github_request, asset_bridge.resource)
                                  if route.path == "/ipad-polish-apply" else ipad_polish_upgrade.restore(asset_bridge.resource))
                        status += " Kiosk refresh accepted." if refresh_kiosk_after_apply() else " Kiosk refresh unconfirmed."
                    except (ValueError, OSError, assets.AssetError) as exc:
                        raise BridgeError(str(exc)) from exc
                    title = "iPad display polish"
                    message = "<p>" + html.escape(status) + "</p>"
                elif route.path in ("/ipad-immersive-apply", "/ipad-immersive-rollback"):
                    try:
                        status = (ipad_immersive_upgrade.apply(github_request, asset_bridge.resource)
                                  if route.path == "/ipad-immersive-apply" else ipad_immersive_upgrade.restore(asset_bridge.resource))
                        status += " Kiosk refresh accepted." if refresh_kiosk_after_apply() else " Kiosk refresh unconfirmed."
                    except (ValueError, OSError, assets.AssetError) as exc:
                        raise BridgeError(str(exc)) from exc
                    title = "iPad immersive display"
                    message = "<p>" + html.escape(status) + "</p>"
                elif route.path in ("/velocity-refinement-apply", "/velocity-refinement-rollback"):
                    try:
                        status = (velocity_hotfix.apply(github_request, asset_bridge.resource)
                                  if route.path == "/velocity-refinement-apply" else velocity_hotfix.restore(asset_bridge.resource))
                        status += " Kiosk refresh accepted." if refresh_kiosk_after_apply() else " Kiosk refresh unconfirmed."
                    except (ValueError, OSError, assets.AssetError) as exc:
                        raise BridgeError(str(exc)) from exc
                    title = "VELOCITY refinement"
                    message = "<p>" + html.escape(status) + "</p>"
                elif route.path == "/promotion-install":
                    try:
                        status = promotion_install.apply(github_request, asset_bridge.resource, validate_reflex_suite_config)
                    except (ValueError, OSError, assets.AssetError) as exc:
                        raise BridgeError(str(exc)) from exc
                    title = "PROJECT VELOCITY staged"
                    message = "<p>" + html.escape(status + " " + validate_and_restart_eye()) + "</p>"
                elif route.path == "/promotion-rollback":
                    try:
                        status = promotion_install.restore(asset_bridge.resource)
                    except (ValueError, OSError, assets.AssetError) as exc:
                        raise BridgeError(str(exc)) from exc
                    title = "VERITAS native restored"
                    message = "<p>" + html.escape(status + " " + validate_and_restart_eye()) + "</p>"
                elif route.path in ("/promotion-test-start", "/promotion-test-cancel"):
                    if promotion_phase() != "installed":
                        raise BridgeError("Verified native camera tests must be installed first")
                    if route.path == "/promotion-test-start":
                        camera = data.get("camera", [])
                        if len(camera) != 1 or camera[0] not in background.CAMERAS[:8]:
                            raise BridgeError("Select one registered Blink camera")
                        result = ha_service("horus_background", "promotion_test", {"camera": camera[0]})
                    else:
                        result = ha_service("horus_background", "promotion_test", {"cancel": True})
                    title = "Camera promotion test request"
                    message = "<p>Request accepted by Core. Advancing-frame confirmation is separate.</p><pre>" + html.escape(json.dumps(result, indent=2)) + "</pre>" + action_link("operational", "View test status")
                elif route.path == "/veritas-apply":
                    try:
                        veritas_install.apply(github_request, asset_bridge.resource, LOCK, validate_reflex_suite_config)
                    except (ValueError, OSError, assets.AssetError) as exc:
                        raise BridgeError(str(exc)) from exc
                    title = "PROJECT VERITAS applied"
                    message = ("<p>" + html.escape(validate_and_restart_eye()) + "</p><p>After Core returns, verify "
                               "sensor.horus_background_reconciliation and run horus_background.run_reconciliation.</p>")
                elif route.path == "/veritas-rollback":
                    try:
                        status = veritas_install.rollback_all(asset_bridge.resource, LOCK)
                    except (ValueError, OSError, assets.AssetError) as exc:
                        raise BridgeError(str(exc)) from exc
                    title = "SENTINEL + GUARDIAN Reflow restored"
                    message = "<p>" + html.escape(status + " " + validate_and_restart_eye()) + "</p>"
                elif route.path == "/veritas-reconcile":
                    result = ha_service("horus_background", "run_reconciliation", {}, timeout=120)
                    title = "Reconciliation complete"
                    message = ("<p>Status: " + html.escape(str(result.get("status"))) + "</p><p>" + html.escape(json.dumps(result.get("coverage") or {}))
                               + '</p><div class="actions"><a class="control primary" href="background">Open Background Activity</a></div>')
                elif route.path in ("/camera-presentation-apply", "/camera-presentation-rollback"):
                    try:
                        status = (camera_presentation_upgrade.approve(github_request, asset_bridge.resource, refresh_kiosk_after_apply, LOCK, camera_presentation_prerequisite)
                                  if route.path == "/camera-presentation-apply" else camera_presentation_upgrade.rollback(asset_bridge.resource))
                        if route.path == "/camera-presentation-rollback":
                            status += " Kiosk refresh accepted." if refresh_kiosk_after_apply() else " Kiosk refresh unconfirmed."
                    except (ValueError, OSError, assets.AssetError) as exc:
                        raise BridgeError(str(exc)) from exc
                    title = "Camera presentation"
                    message = "<p>" + html.escape(status) + "</p>"
                elif route.path in ("/guardian-reflow-apply", "/guardian-reflow-rollback"):
                    try:
                        status = (guardian_reflow_upgrade.approve(github_request, asset_bridge.resource, refresh_kiosk_after_apply, LOCK, guardian_reflow_prerequisite)
                                  if route.path == "/guardian-reflow-apply" else guardian_reflow_upgrade.rollback(asset_bridge.resource))
                        if route.path == "/guardian-reflow-rollback":
                            status += " Kiosk refresh accepted." if refresh_kiosk_after_apply() else " Kiosk refresh unconfirmed."
                    except (ValueError, OSError, assets.AssetError) as exc:
                        raise BridgeError(str(exc)) from exc
                    title = "GUARDIAN Reflow"
                    message = "<p>" + html.escape(status) + "</p>"
                elif route.path == "/sentinel-apply":
                    try:
                        sentinel_install.apply(github_request,asset_bridge.resource,LOCK,validate_reflex_suite_config)
                    except (ValueError,OSError) as exc:
                        raise BridgeError(str(exc)) from exc
                    title = "Project SENTINEL applied"
                    message = "<p>"+html.escape(validate_and_restart_eye())+"</p><p>After Core returns, verify sensor.horus_blink_camera_health and the camera acceptance checks.</p>"
                elif route.path == "/sentinel-rollback":
                    try:
                        status=sentinel_install.rollback_all(asset_bridge.resource,LOCK)
                    except (ValueError,OSError) as exc:
                        raise BridgeError(str(exc)) from exc
                    title="REFLEX suite predecessor restored"
                    message="<p>"+html.escape(status+" "+validate_and_restart_eye())+"</p>"
                elif route.path == "/reflex-suite-apply":
                    try:
                        reflex_suite_install.apply(github_request,asset_bridge.resource,LOCK,validate_reflex_suite_config)
                    except (ValueError,OSError) as exc:
                        raise BridgeError(str(exc)) from exc
                    title = "Combined REFLEX update applied"
                    message = "<p>"+html.escape(validate_and_restart_eye())+"</p><p>Verify live runtime and timing after Core returns.</p>"
                elif route.path == "/reflex-suite-rollback":
                    try:
                        status=reflex_suite_install.rollback_all(asset_bridge.resource,LOCK)
                    except (ValueError,OSError) as exc:
                        raise BridgeError(str(exc)) from exc
                    title="Combined REFLEX predecessor restored"
                    message="<p>"+html.escape(status+" "+validate_and_restart_eye())+"</p>"
                elif route.path == "/reflex-test-motion":
                    result = reflex_test_motion()
                    title = "REFLEX test published"
                    message = "<p>Correlation ID: "+html.escape(str(result["event_id"]))+". Display timing is pending until kiosk acknowledgement.</p>"+action_link("operational","View timing results")
                elif route.path == "/sync":
                    result = sync_to_github()
                    title = "Copy saved"
                    message = "<p>The current dashboard, with " + str(result["views"]) + " pages, is saved. The next update can start from it.</p>"
                elif route.path in ("/blink-recovery-stage", "/blink-recovery-rollback"):
                    try:
                        status = blink_recovery_install.stage(github_request) if route.path == "/blink-recovery-stage" else blink_recovery_install.unstage()
                    except ValueError as exc:
                        raise BridgeError(str(exc)) from exc
                    title = "Native Blink recovery configuration staged" if route.path == "/blink-recovery-stage" else "Native Blink configuration restored"
                    message = "<p>" + html.escape(status) + "</p>"
                elif route.path in ("/illuminated-mystery-stage", "/illuminated-mystery-rollback"):
                    try:
                        status = (illuminated_mystery.stage(github_request)
                                  if route.path == "/illuminated-mystery-stage" else illuminated_mystery.unstage())
                    except ValueError as exc:
                        raise BridgeError(str(exc)) from exc
                    title = "ILLUMINATED ceremonial awakening"
                    status = status + " " + validate_and_restart_eye()
                    message = "<p>" + html.escape(status) + "</p>"
                elif route.path in ("/illuminated-early-stage", "/illuminated-early-rollback"):
                    try:
                        status = (illuminated_early_progress.stage(github_request)
                                  if route.path == "/illuminated-early-stage" else illuminated_early_progress.unstage())
                    except ValueError as exc:
                        raise BridgeError(str(exc)) from exc
                    title = "ILLUMINATED early readiness"
                    status = status + " " + validate_and_restart_eye()
                    message = "<p>" + html.escape(status) + "</p>"
                elif route.path in ("/illuminated-continuous-stage", "/illuminated-continuous-rollback"):
                    try:
                        status = (illuminated_continuous.stage(github_request)
                                  if route.path == "/illuminated-continuous-stage" else illuminated_continuous.unstage())
                    except ValueError as exc:
                        raise BridgeError(str(exc)) from exc
                    title = "ILLUMINATED continuous readiness"
                    status = status + " " + validate_and_restart_eye()
                    message = "<p>" + html.escape(status) + "</p>"
                elif route.path in ("/illuminated-readiness-stage", "/illuminated-readiness-rollback"):
                    try:
                        status = (illuminated_readiness.stage(github_request)
                                  if route.path == "/illuminated-readiness-stage" else illuminated_readiness.unstage())
                    except ValueError as exc:
                        raise BridgeError(str(exc)) from exc
                    title = "ILLUMINATED priority readiness"
                    status = status + " " + validate_and_restart_eye()
                    message = "<p>" + html.escape(status) + "</p>"
                elif route.path in ("/illuminated-standby-stage", "/illuminated-standby-rollback"):
                    try:
                        status = (illuminated_standby_tv.stage(github_request)
                                  if route.path == "/illuminated-standby-stage" else illuminated_standby_tv.unstage())
                    except ValueError as exc:
                        raise BridgeError(str(exc)) from exc
                    title = "ILLUMINATED standby TV fix"
                    if route.path == "/illuminated-standby-stage":
                        status = status + " " + validate_and_restart_eye()
                    message = "<p>" + html.escape(status) + "</p>"
                elif route.path in ("/illuminated-guard-stage", "/illuminated-guard-rollback"):
                    try:
                        status = (illuminated_renderer_guard.stage(github_request)
                                  if route.path == "/illuminated-guard-stage" else illuminated_renderer_guard.unstage())
                    except ValueError as exc:
                        raise BridgeError(str(exc)) from exc
                    title = "ILLUMINATED renderer lock"
                    if route.path == "/illuminated-guard-stage":
                        status = status + " " + validate_and_restart_eye()
                    message = "<p>" + html.escape(status) + "</p>"
                elif route.path in ("/illuminated-eye-stage", "/illuminated-eye-rollback"):
                    try:
                        status = (illuminated_eye_only.stage(github_request)
                                  if route.path == "/illuminated-eye-stage" else illuminated_eye_only.unstage())
                    except ValueError as exc:
                        raise BridgeError(str(exc)) from exc
                    title = "ILLUMINATED continuous Eye"
                    if route.path == "/illuminated-eye-stage":
                        status = status + " " + validate_and_restart_eye()
                    message = "<p>" + html.escape(status) + "</p>"
                elif route.path in ("/illuminated-title-stage", "/illuminated-title-rollback"):
                    try:
                        status = (illuminated_title_gate.stage(github_request)
                                  if route.path == "/illuminated-title-stage" else illuminated_title_gate.unstage())
                    except ValueError as exc:
                        raise BridgeError(str(exc)) from exc
                    title = "ILLUMINATED strict completion"
                    message = "<p>" + html.escape(status) + "</p>"
                elif route.path in ("/illuminated-progress-stage", "/illuminated-progress-rollback"):
                    try:
                        status = (illuminated_progress.stage(github_request)
                                  if route.path == "/illuminated-progress-stage" else illuminated_progress.unstage())
                    except ValueError as exc:
                        raise BridgeError(str(exc)) from exc
                    title = "ILLUMINATED dynamic readiness"
                    message = "<p>" + html.escape(status) + "</p>"
                elif route.path in ("/illuminated-stage", "/illuminated-rollback"):
                    try:
                        status = (illuminated_install.stage(github_request)
                                  if route.path == "/illuminated-stage" else illuminated_install.unstage())
                    except ValueError as exc:
                        raise BridgeError(str(exc)) from exc
                    title = "ILLUMINATED configuration staged" if route.path == "/illuminated-stage" else "ILLUMINATED configuration restored"
                    message = "<p>" + html.escape(status) + "</p>"
                elif route.path in ("/ambient-intelligence-apply", "/ambient-intelligence-resume", "/ambient-intelligence-rollback"):
                    try:
                        if route.path=="/ambient-intelligence-apply":
                            status=ambient_upgrade.approve(github_request,asset_bridge.resource,refresh_kiosk_after_apply,LOCK)
                        elif route.path=="/ambient-intelligence-resume":
                            status=ambient_upgrade.resume(asset_bridge.resource,refresh_kiosk_after_apply,LOCK)
                        else:
                            status=ambient_upgrade.rollback(asset_bridge.resource)
                            status+=" Kiosk refresh accepted." if refresh_kiosk_after_apply() else " Kiosk refresh unconfirmed."
                    except ValueError as exc:
                        raise BridgeError(str(exc)) from exc
                    title="Living Gallery & Ambient Security Intelligence"
                    message="<p>"+html.escape(status)+"</p>"
                elif route.path in ("/gallery-upgrade-apply", "/gallery-upgrade-rollback"):
                    try:
                        status = (gallery_upgrade.apply(github_request,asset_bridge.resource,refresh_kiosk_after_apply,LOCK)
                                  if route.path=="/gallery-upgrade-apply" else gallery_upgrade.rollback(asset_bridge.resource))
                    except ValueError as exc:
                        raise BridgeError(str(exc)) from exc
                    title = "Living Gallery Intelligence"
                    message = "<p>"+html.escape(status)+"</p>"
                    if route.path=="/gallery-upgrade-rollback":
                        message += "<p>Kiosk refresh accepted.</p>" if refresh_kiosk_after_apply() else "<p>Kiosk refresh unconfirmed.</p>"
                elif route.path == "/nanit-watchdog-stage":
                    try:
                        status = "Nanit reporting retained by verified Gallery readiness successor." if gallery_ready_upgrade.applied(asset_bridge.resource) else nanit_watchdog_frontend.approve(github_request, asset_bridge.resource, refresh_kiosk_after_apply, LOCK, lambda: True)
                        status += " " + nanit_watchdog_install.stage()
                    except (ValueError, OSError) as exc:
                        raise BridgeError(str(exc)) from exc
                    title = "Nanit watchdog staged"
                    message = "<p>" + html.escape(status) + "</p>"
                elif route.path == "/nanit-watchdog-rollback":
                    try:
                        status = nanit_watchdog_frontend.rollback(asset_bridge.resource)
                        status += " " + nanit_watchdog_install.rollback()
                        refresh_kiosk_after_apply()
                    except (ValueError, OSError) as exc:
                        raise BridgeError(str(exc)) from exc
                    title = "Nanit watchdog rollback"
                    message = "<p>" + html.escape(status) + "</p>"
                elif route.path == "/gallery-ready-rollback":
                    try:
                        status = gallery_ready_upgrade.rollback(asset_bridge.resource)
                        refresh_kiosk_after_apply()
                    except (ValueError, OSError) as exc:
                        raise BridgeError(str(exc)) from exc
                    title = "Gallery readiness rollback"
                    message = "<p>" + html.escape(status) + "</p>"
                elif route.path == "/final-enhancements-stage":
                    try:
                        # Exact frontend and journal prerequisite before touching Sports.
                        if gallery_ready_upgrade.effective(asset_bridge.resource)[0] not in ("new","installed"):
                            raise ValueError("Verify the staged native Nanit watchdog frontend before final enhancements")
                        status = final_enhancements.stage(
                            lambda: sports_record_upgrade.approve(github_request, asset_bridge.resource, None, LOCK, lambda: True))
                        status += " " + gallery_ready_upgrade.approve(github_request, asset_bridge.resource, None, LOCK,
                            lambda: nanit_watchdog_frontend.applied(asset_bridge.resource))
                        status += " Kiosk refresh " + ("accepted." if refresh_kiosk_after_apply() else "unconfirmed.")
                    except (ValueError, OSError) as exc:
                        raise BridgeError(str(exc)) from exc
                    title = "Final enhancements staged"
                    message = "<p>" + html.escape(status) + "</p>"
                elif route.path == "/sports-record-rollback":
                    try:
                        status = sports_record_upgrade.rollback(asset_bridge.resource)
                        refresh_kiosk_after_apply()
                    except ValueError as exc:
                        raise BridgeError(str(exc)) from exc
                    title = "Sports rollback"
                    message = "<p>" + html.escape(status) + "</p>"
                elif route.path in ("/gallery-ingest-stage", "/gallery-ingest-rollback"):
                    try:
                        status = gallery_ingest_install.stage() if route.path == "/gallery-ingest-stage" else gallery_ingest_install.rollback()
                    except ValueError as exc:
                        raise BridgeError(str(exc)) from exc
                    title = "Private Gallery transfer"
                    message = "<p>" + html.escape(status) + "</p>"
                elif route.path in ("/reflex-stage", "/reflex-rollback"):
                    try:
                        with LOCK:
                            status=reflex_install.stage() if route.path=="/reflex-stage" else reflex_install.rollback()
                    except (ValueError, OSError) as exc:
                        raise BridgeError(str(exc)) from exc
                    title="Project REFLEX"
                    message="<p>"+html.escape(status)+"</p>"
                elif route.path in ("/nanit-motion-stage", "/nanit-motion-rollback"):
                    try:
                        status = nanit_motion_install.stage() if route.path == "/nanit-motion-stage" else nanit_motion_install.rollback()
                    except ValueError as exc:
                        raise BridgeError(str(exc)) from exc
                    title = "Nanit motion observer"
                    message = "<p>" + html.escape(status) + "</p>"
                elif route.path in ("/manual-gallery-apply", "/manual-gallery-rollback"):
                    try:
                        status = (manual_gallery_upgrade.approve(github_request, asset_bridge.resource, refresh_kiosk_after_apply, LOCK, manual_gallery_prerequisite)
                                  if route.path == "/manual-gallery-apply" else manual_gallery_upgrade.rollback(asset_bridge.resource))
                        if route.path == "/manual-gallery-rollback":
                            status += " Kiosk refresh accepted." if refresh_kiosk_after_apply() else " Kiosk refresh unconfirmed."
                    except ValueError as exc:
                        raise BridgeError(str(exc)) from exc
                    title = "Manual Gallery and Nanit motion frontend"
                    message = "<p>" + html.escape(status) + "</p>"
                elif route.path in ("/guardian-camera-apply", "/guardian-camera-rollback"):
                    try:
                        status = (guardian_camera_upgrade.approve(github_request, asset_bridge.resource, refresh_kiosk_after_apply, LOCK, guardian_prerequisite)
                                  if route.path == "/guardian-camera-apply" else guardian_camera_upgrade.rollback(asset_bridge.resource))
                        if route.path == "/guardian-camera-rollback":
                            status += " Kiosk refresh accepted." if refresh_kiosk_after_apply() else " Kiosk refresh unconfirmed."
                    except ValueError as exc:
                        raise BridgeError(str(exc)) from exc
                    title = "Project GUARDIAN"
                    message = "<p>" + html.escape(status) + "</p>"
                elif route.path in ("/gallery-image-recovery-apply", "/gallery-image-recovery-rollback"):
                    try:
                        status = (gallery_image_recovery.approve(github_request, asset_bridge.resource, refresh_kiosk_after_apply, LOCK, gallery_recovery_prerequisite)
                                  if route.path == "/gallery-image-recovery-apply" else gallery_image_recovery.rollback(asset_bridge.resource))
                        if route.path == "/gallery-image-recovery-rollback":
                            status += " Kiosk refresh accepted." if refresh_kiosk_after_apply() else " Kiosk refresh unconfirmed."
                    except ValueError as exc:
                        raise BridgeError(str(exc)) from exc
                    title = "Gallery image recovery"
                    message = "<p>" + html.escape(status) + "</p>"
                elif route.path in ("/frontend-efficiency-apply", "/frontend-efficiency-rollback"):
                    try:
                        status = (frontend_efficiency_upgrade.approve(github_request, asset_bridge.resource, refresh_kiosk_after_apply, LOCK, efficiency_prerequisite)
                                  if route.path == "/frontend-efficiency-apply" else frontend_efficiency_upgrade.rollback(asset_bridge.resource))
                        if route.path == "/frontend-efficiency-rollback":
                            status += " Kiosk refresh accepted." if refresh_kiosk_after_apply() else " Kiosk refresh unconfirmed."
                    except ValueError as exc:
                        raise BridgeError(str(exc)) from exc
                    title = "HORUS frontend efficiency"
                    message = "<p>" + html.escape(status) + "</p>"
                elif route.path in ("/aureus-apply", "/aureus-rollback"):
                    try:
                        status = (aureus_upgrade.approve(github_request, asset_bridge.resource, refresh_kiosk_after_apply, LOCK, aureus_prerequisite)
                                  if route.path == "/aureus-apply" else aureus_upgrade.rollback(asset_bridge.resource))
                        if route.path == "/aureus-rollback":
                            status += " Kiosk refresh accepted." if refresh_kiosk_after_apply() else " Kiosk refresh unconfirmed."
                    except ValueError as exc:
                        raise BridgeError(str(exc)) from exc
                    title = "Project AUREUS"
                    message = "<p>" + html.escape(status) + "</p>"
                elif route.path in ("/camera-continuity-apply", "/camera-continuity-resume", "/camera-continuity-rollback"):
                    action = {"/camera-continuity-apply":camera_continuity_workflow.approve,
                              "/camera-continuity-resume":camera_continuity_workflow.resume,
                              "/camera-continuity-rollback":camera_continuity_workflow.rollback}[route.path]
                    try:
                        status = action(github_request, asset_bridge.resource, refresh_kiosk_after_apply, LOCK)
                    except ValueError as exc:
                        raise BridgeError(str(exc)) from exc
                    title = "Continuous Camera Intelligence"
                    message = "<p>" + html.escape(status) + "</p><p>Check Advanced for the transaction result. Physical playback and motion tests are separate.</p>"
                elif route.path in ("/camera-reliability-apply", "/camera-reliability-resume", "/camera-reliability-rollback"):
                    action = {"/camera-reliability-apply":camera_reliability_workflow.approve,
                              "/camera-reliability-resume":camera_reliability_workflow.resume,
                              "/camera-reliability-rollback":camera_reliability_workflow.rollback}[route.path]
                    try:
                        status = action(github_request, asset_bridge.resource, refresh_kiosk_after_apply, LOCK)
                    except ValueError as exc:
                        raise BridgeError(str(exc)) from exc
                    title = "Camera Reliability 1.2.4"
                    message = "<p>" + html.escape(status) + "</p><p>Check the Advanced update card for the transaction result. Activation is not confirmed until the exact Core version and resource are verified.</p>"
                elif route.path in ("/reolink-isolation-stage", "/reolink-isolation-rollback"):
                    try:
                        status = (reolink_isolation_install.stage(github_request)
                                  if route.path == "/reolink-isolation-stage" else reolink_isolation_install.unstage())
                    except ValueError as exc:
                        raise BridgeError(str(exc)) from exc
                    title = "Reolink stream isolation"
                    message = "<p>" + html.escape(status) + "</p>"
                elif route.path in ("/playback-dot-stage", "/playback-dot-rollback"):
                    try:
                        status = (playback_dot_install.stage(github_request)
                                  if route.path == "/playback-dot-stage" else playback_dot_install.unstage())
                    except ValueError as exc:
                        raise BridgeError(str(exc)) from exc
                    title = "Camera white-dot telemetry"
                    message = "<p>" + html.escape(status) + "</p>"
                elif route.path in ("/playback-recovery-stage", "/playback-recovery-rollback"):
                    try:
                        status = (playback_recovery_install.stage(github_request)
                                  if route.path == "/playback-recovery-stage" else playback_recovery_install.unstage())
                    except ValueError as exc:
                        raise BridgeError(str(exc)) from exc
                    title = "10-second camera playback recovery"
                    message = "<p>" + html.escape(status) + "</p>"
                elif route.path in ("/household-watchdogs-stage", "/household-watchdogs-rollback"):
                    try:
                        status = (household_watchdogs_install.stage(github_request)
                                  if route.path == "/household-watchdogs-stage" else household_watchdogs_install.unstage())
                    except ValueError as exc:
                        raise BridgeError(str(exc)) from exc
                    title = ("Household watchdogs staged" if route.path == "/household-watchdogs-stage"
                             else "Household watchdogs rolled back")
                    message = "<p>" + html.escape(status) + "</p>"
                elif route.path in ("/nanit-latency-stage", "/nanit-latency-rollback"):
                    try:
                        status = (nanit_latency_upgrade.stage(github_request)
                                  if route.path == "/nanit-latency-stage" else nanit_latency_upgrade.unstage())
                    except ValueError as exc:
                        raise BridgeError(str(exc)) from exc
                    title = "Nanit latency candidate staged" if route.path == "/nanit-latency-stage" else "Nanit companion restored"
                    message = "<p>" + html.escape(status) + "</p>"
                elif route.path == "/nanit-stage":
                    status = nanit_install.stage(github_request)
                    title = "Nanit companion staged"
                    message = "<p>" + html.escape(status) + "</p>"
                elif route.path == "/setup-household-sleep":
                    created = install_household_sleep_helper()
                    title = "Household Awake/Sleep control ready"
                    message = "<p>Shared helper created (Awake by default).</p>" if created else "<p>Existing household mode preserved.</p>"
                elif route.path == "/setup-household":
                    count = install_family_controls()
                    title = "Family Controls Ready"
                    message = ("<p>Heru, Nest, humidity, and room AC controls are installed (" + str(count) +
                               " fixed scripts).</p><div class='actions'>" +
                               action_link("preview", "Preview Dashboard Update") + "</div>")
                elif route.path == "/recover-assets":
                    count = recover_assets()
                    title = "Interrupted update recovered"
                    message = "<p>Verified previous dashboard and assets restored. Views: " + str(count) + ".</p>"
                elif route.path in ("/schlage-enable", "/schlage-disable"):
                    status = set_schlage_polling(route.path == "/schlage-enable")
                    title = "Door lock status check"
                    message = "<p>Verified automation state: " + html.escape(status) + ". No lock was moved.</p>"
                elif route.path in ("/reporting-enable", "/reporting-disable"):
                    enabled = route.path == "/reporting-enable"
                    count = device_reporting.set_enabled(schlage_api, enabled, BridgeError, time.sleep)
                    title = "Phone and tablet reminders " + ("on" if enabled else "off")
                    message = "<p>Verified native automations: " + str(count) + " of 5. No dashboard or camera changes.</p>"
                elif route.path in ("/watchdog-enable", "/watchdog-disable"):
                    enabled = route.path == "/watchdog-enable"
                    set_watchdog(enabled)
                    title = "Wall tablet repair " + ("on" if enabled else "off")
                    message = "<p>Horus " + ("now reloads" if enabled else "no longer reloads") + " the tablet by itself when its cameras stay stuck.</p>"
                else:
                    result = rollback_last()
                    title = "Dashboard restored"
                    message = ("<p>You are back on the version before the last update, with " + str(result["views"]) + " pages.</p>"
                               "<p>Close and reopen the dashboard on phones and iPads. If the wall tablet still looks wrong, reload it from the first page.</p>")
            LOG.info("%s succeeded (Fuller Family Test only)", route.path)
            self.show(200, title, message + '<div class="actions">' + action_link("./", "Back to Horus", secondary=True) + '</div>')
        except Exception as exc:
            detail = str(exc) if isinstance(exc, (BridgeError, assets.AssetError)) else "Unexpected operation failure; inspect add-on logs"
            # SENTINEL ledger (HTTP 409 staging conflicts): the guarded refusal reason shown to the owner is
            # also logged, so a 409 is diagnosable from the add-on log; unexpected errors log only their type.
            LOG.warning("Action %s refused (HTTP 409): %s: %s", route.path, type(exc).__name__,
                        detail[:240] if isinstance(exc, (BridgeError, assets.AssetError)) else "unexpected")
            self.show(409, "Action failed", "<p>" + html.escape(detail) +
                      '</p><div class="actions">' + action_link("./", "Back to Horus", secondary=True) + '</div>')

    def do_PUT(self):
        self.show(405, "Not allowed", "<p>Only approved UI actions are supported.</p>")

    do_PATCH = do_PUT
    do_DELETE = do_PUT


QUIET_EXIT_ID = "horus_weekday_quiet_exit_0531"
QUIET_EXIT_MARKER = "/data/horus_weekday_quiet_exit_0531.installed"
QUIET_EXIT_VOICE = "event.bedroom_master_bdrm_spot_voice_event"


def quiet_exit_config():
    return {
        "alias": "HORUS Weekday Quiet Exit",
        "description": "Owner-approved: after the final 05:31 alarm, respond to a reported alarm snooze or dismissal only while Heru sleep mode is on.",
        "mode": "single",
        "triggers": [{"trigger": "state", "entity_id": QUIET_EXIT_VOICE, "to": None}],
        "conditions": [
            {"condition": "time", "after": "05:31:00", "before": "06:30:00",
             "weekday": ["mon", "tue", "wed", "thu", "fri"]},
            {"condition": "state", "entity_id": SLEEP_HELPER, "state": "on"},
            {"condition": "template", "value_template": """{% set v = state_attr('media_player.bedroom_master_bdrm_spot', 'volume_level') %}{{ is_number(v) and v | float > 0.1 }}"""},
            {"condition": "template", "value_template": """{% if trigger is defined and trigger.from_state is not none and trigger.to_state is not none and trigger.from_state.state != trigger.to_state.state and trigger.to_state.state not in ['unknown','unavailable'] %}
{% set a = trigger.to_state.attributes %}
{% set cmd = (a.get('voice_command') or '') | string | lower | trim | regex_replace('^alexa[ ,]+', '') | regex_replace('[.!?]+$', '') | trim %}
{% set intent = (a.get('intent') or '') | string | lower %}
{{ cmd in ['snooze','snooze alarm','snooze the alarm','snooze my alarm','stop alarm','stop the alarm','stop my alarm','dismiss alarm','dismiss the alarm','dismiss my alarm'] or (cmd == 'stop' and 'alarm' in intent) }}
{% else %}false{% endif %}"""}
        ],
        "actions": [{"action": "media_player.volume_set", "target": {"entity_id": SPOT},
                     "data": {"volume_level": 0.1}}],
    }


def install_quiet_exit_once():
    """Create one fixed owner-requested automation; never overwrite or re-create a removed one."""
    if os.path.exists(QUIET_EXIT_MARKER):
        return
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        return
    url = "http://supervisor/core/api/config/automation/config/" + QUIET_EXIT_ID
    headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}
    try:
        try:
            with urlopen(Request(url, headers=headers), timeout=15) as response:
                existing = json.loads(response.read(100000))
            if not isinstance(existing, dict):
                raise BridgeError("Unexpected automation config")
            # Preserve any existing automation with this ID, including owner edits.
        except HTTPError as exc:
            if exc.code != 404:
                raise
            req = Request(url, headers=headers, method="POST",
                          data=json.dumps(quiet_exit_config()).encode("utf-8"))
            with urlopen(req, timeout=20) as response:
                response.read(100000)
            with urlopen(Request(url, headers=headers), timeout=15) as response:
                verified = json.loads(response.read(100000))
            if verified.get("alias") != quiet_exit_config()["alias"]:
                raise BridgeError("Quiet exit verification failed")
        with open(QUIET_EXIT_MARKER, "w", encoding="utf-8") as marker:
            marker.write(QUIET_EXIT_ID)
        LOG.info("Owner-approved weekday quiet exit automation present")
    except Exception as exc:
        LOG.warning("Weekday quiet exit installation not verified: %s", type(exc).__name__)


DOORBELL_SCRIPT_ID = "horus_doorbell_live_view"
DOORBELL_MARKER = "/data/horus_doorbell_live_view.inplace.installed"
DOORBELL_OLD_MARKER = "/data/horus_doorbell_live_view.installed"


def previous_doorbell_config():
    return {"alias":"HORUS Doorbell Live View","mode":"single","max_exceeded":"silent","sequence":[{"variables":{"current_page":"{{ states('sensor.entryway_fuller_family_kiosk_current_page') }}","dashboard_prefix":"http://192.168.1.208/fuller-family-test/","doorbell_url":"http://192.168.1.208/fuller-family-test/camera-blink-doorbell-live?horus_kiosk=1&hide_sidebar&kiosk"}},{"condition":"template","value_template":"{{ current_page.startswith(dashboard_prefix) and current_page.split('?')[0] != doorbell_url.split('?')[0] }}"},{"if":[{"condition":"state","entity_id":"switch.entryway_fuller_family_kiosk_screen","state":"off"}],"then":[{"action":"switch.turn_on","target":{"entity_id":"switch.entryway_fuller_family_kiosk_screen"}}]},{"action":"fully_kiosk.load_url","data":{"device_id":"e8969f67449f17aa9e2c94db1e099018","url":"{{ doorbell_url }}"}},{"delay":"00:00:05"}]}


def install_doorbell_once():
    """Preserve the Alexa entity ID; migrate only the exact prior fixed script."""
    if os.path.exists(DOORBELL_MARKER):
        return
    try:
        current = script_request(DOORBELL_SCRIPT_ID)
        expected = preset_scripts()[DOORBELL_SCRIPT_ID]
        actual = current.get("config", current) if isinstance(current, dict) else current
        if current is None:
            if os.path.exists(DOORBELL_OLD_MARKER):
                return  # Owner removed it; do not recreate.
            script_request(DOORBELL_SCRIPT_ID, "POST", expected)
        elif actual == previous_doorbell_config():
            script_request(DOORBELL_SCRIPT_ID, "POST", expected)
        elif actual != expected:
            raise BridgeError("Existing doorbell script differs; preserved")
        verified = script_request(DOORBELL_SCRIPT_ID)
        actual = verified.get("config", verified) if isinstance(verified, dict) else None
        if actual != expected:
            raise BridgeError("Doorbell migration not verified")
        with open(DOORBELL_MARKER, "w", encoding="utf-8") as marker:
            marker.write(DOORBELL_SCRIPT_ID)
    except Exception as exc:
        LOG.warning("Doorbell script installation not verified: %s", type(exc).__name__)



NURSERY_AWAKE_ID = "horus_nursery_nanit_awake_shutdown"
NURSERY_AWAKE_ENTITY = "automation.horus_nursery_automatic_awake_shutdown"
NURSERY_AWAKE_MARKER = "/data/horus_nursery_nanit_awake_shutdown.installed"
NURSERY_STATUS = "sensor.horus_nanit_sleep_status"
NURSERY_HELPER = "input_boolean.horus_heru_sleeping"
NURSERY_AC = "climate.herus_room_herus_ac"
NURSERY_HATCH = "media_player.herus_room_hatch_media_player"


def nursery_awake_config():
    """Only verified awake transitions, independent of the browser."""
    def action(service, entity, data=None):
        item = {"action": service, "target": {"entity_id": entity}, "continue_on_error": True}
        if data is not None:
            item["data"] = data
        return item

    def state(entity, value):
        return {"condition": "state", "entity_id": entity, "state": value}

    hatch_stop = action("media_player.media_stop", NURSERY_HATCH)
    ac_off = action("climate.set_hvac_mode", NURSERY_AC, {"hvac_mode": "off"})
    return {
        "alias": "HORUS Nursery Automatic Awake Shutdown",
        "description": "Owner-requested nursery shutdown on a verified Nanit awake transition. Explicit Hatch stop even if idle.",
        "mode": "restart",
        "triggers": [{"trigger": "state", "entity_id": NURSERY_STATUS, "to": "awake"}],
        "conditions": [{"condition": "template", "value_template":
            "{{ trigger is defined and trigger.from_state is not none and trigger.to_state is not none "
            "and trigger.from_state.state not in ['unknown','unavailable','awake'] "
            "and trigger.to_state.attributes.get('live_state_verified') == true }}"}],
        "actions": [
            {"parallel": [action("input_boolean.turn_off", NURSERY_HELPER), ac_off, hatch_stop]},
            {"delay": "00:00:03"},
            state(NURSERY_STATUS, "awake"), state(NURSERY_HELPER, "off"),
            # Idle can be false telemetry. A second explicit stop is bounded to this transition.
            {"parallel": [hatch_stop, {"if": [{"condition": "template", "value_template":
                "{{ states('climate.herus_room_herus_ac') != 'off' }}"}], "then": [ac_off]}]},
            {"action": "homeassistant.update_entity", "data": {"entity_id": [NURSERY_AC, NURSERY_HATCH]},
             "continue_on_error": True},
        ],
    }


def install_nursery_awake_once():
    """Install only the fixed, requested automation; never overwrite edits or recreate deletion."""
    if os.path.exists(NURSERY_AWAKE_MARKER):
        return "already recorded"
    path = "config/automation/config/" + NURSERY_AWAKE_ID
    expected = nursery_awake_config()
    current = schlage_api(path, missing=True)
    def config(raw):
        if not isinstance(raw, dict):
            return None
        value = raw.get("config", raw)
        return {k: v for k, v in value.items() if k != "id"} if isinstance(value, dict) else None
    if current is None:
        if schlage_api("states/" + NURSERY_AWAKE_ENTITY, missing=True) is not None:
            raise BridgeError("Nursery automation entity collision; preserved")
        schlage_api(path, "POST", expected)
    elif config(current) != expected:
        raise BridgeError("Existing nursery automation differs; preserved")
    if config(schlage_api(path, missing=True)) != expected:
        raise BridgeError("Nursery automation configuration not verified")
    for _ in range(5):
        live = schlage_api("states/" + NURSERY_AWAKE_ENTITY, missing=True)
        if isinstance(live, dict) and live.get("attributes", {}).get("id") == NURSERY_AWAKE_ID:
            if live.get("state") != "on":
                raise BridgeError("Nursery automation not enabled; preserve owner state")
            with open(NURSERY_AWAKE_MARKER, "x", encoding="utf-8") as marker:
                marker.write(NURSERY_AWAKE_ID)
            return "installed and enabled"
        time.sleep(1)
    raise BridgeError("Nursery automation entity not verified")


def nursery_authority_worker(sleep=time.sleep, attempts=1440):
    """Core restarts independently of this add-on: retry the post-restart single-authority step
    once a minute until it has run (or was deliberately skipped), at most 24 hours."""
    for _ in range(attempts):
        try:
            if stabilization_phase() != "installed":
                return "not_installed"
            result = nursery_authority.complete(schlage_api, stabilization_install.BACKUP)
            if result != "waiting_for_horus_nursery":
                LOG.info("HORUS nursery single authority: %s", result)
                return result
        except Exception as exc:
            LOG.warning("HORUS nursery single authority not completed: %s", type(exc).__name__)
        sleep(60)
    return "gave_up"


if __name__ == "__main__":
    LOG.setLevel(logging.INFO)
    try:
        LOG.info("HORUS nursery awake automation: %s", install_nursery_awake_once())
    except Exception as exc:
        LOG.warning("HORUS nursery awake automation not verified: %s", type(exc).__name__)
    try:
        LOG.info("HORUS Dad iPad battery migration: %s", device_reporting.migrate_dad_ipad(schlage_api, BridgeError, time.sleep))
    except Exception as exc:
        LOG.warning("HORUS Dad iPad battery migration not verified: %s", type(exc).__name__)
    threading.Thread(target=nursery_authority_worker, name="horus-nursery-authority", daemon=True).start()
    threading.Thread(target=ac_verified_worker, name="horus-ac-verified", daemon=True).start()
    threading.Thread(target=ac_startup_worker, name="horus-ac-startup", daemon=True).start()
    threading.Thread(target=trash_calendar.worker, args=(schlage_api, trash_calendar_upgrade.running), name="horus-trash-calendar", daemon=True).start()
    install_quiet_exit_once()
    install_doorbell_once()
    # Owner prefers private manual collection. Preserve curator files and allow explicit future opt-in.
    try:
        with open("/data/options.json", encoding="utf-8") as handle:
            autonomous = json.load(handle).get("gallery_autonomous_enabled") is True
    except (OSError, ValueError, AttributeError):
        autonomous = False
    if autonomous:
        gallery_curator.start()
    nanit_ownership_guard.start()
    gallery_observations.start()
    threading.Thread(target=watchdog_worker,name='horus-kiosk-watchdog',daemon=True).start()
    threading.Thread(target=advanced_worker, name="horus-system-updates", daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", 8099), Handler).serve_forever()
