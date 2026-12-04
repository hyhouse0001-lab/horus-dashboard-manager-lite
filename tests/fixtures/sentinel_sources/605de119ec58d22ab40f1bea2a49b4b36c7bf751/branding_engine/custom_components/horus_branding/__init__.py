"""HORUS Branding Engine — Project ILLUMINATED.

Gives HORUS HOME OS its own visual identity without modifying Home Assistant core
or frontend files:

* serves branding assets locally under /horus_branding/ (no external requests)
* loads the awakening module with frontend.add_extra_js_url (official API)
* shadows a validated set of /static icon URLs (favicon, PWA/login icon, launch
  logo) with HORUS artwork — only when the installed frontend proves they exist
* sets PWA manifest name/icons with frontend.add_manifest_json_key
* exposes read-only, authenticated websocket config: horus_branding/config

Enable in configuration.yaml:

    horus_branding:

Roll back completely: delete the `horus_branding:` key (or the folder) and restart.
Safe mode and recovery mode never load custom integrations, so HA always starts.
The integration never raises during setup: any failure logs a warning and leaves
Home Assistant untouched.
"""
from __future__ import annotations

import inspect
from datetime import datetime, timezone
import logging
from pathlib import Path
from typing import Any

from .compat import validate
from .const import AWAKEN_MODES, DEFAULT_UI, DOMAIN, ENTITY_GROUPS, URL_BASE, VERSION

_LOGGER = logging.getLogger(__name__)
FRONTEND_DIR = Path(__file__).parent / "frontend"

try:  # Home Assistant imports are optional so pure logic stays testable offline.
    import voluptuous as vol

    CONFIG_SCHEMA = vol.Schema({vol.Optional(DOMAIN): vol.Any(None, dict)}, extra=vol.ALLOW_EXTRA)
except Exception:  # pragma: no cover
    CONFIG_SCHEMA = None


def normalize_config(raw: Any) -> dict:
    """Validate user options; unknown or invalid values fall back to defaults (never raise)."""
    raw = raw if isinstance(raw, dict) else {}
    cfg: dict[str, Any] = {
        "enabled": bool(raw.get("enabled", True)),
        "shadow_static_icons": bool(raw.get("shadow_static_icons", True)),
        "manifest": bool(raw.get("manifest", True)),
        "ui": dict(DEFAULT_UI),
        "entities": {},
        "problems": [],
    }
    for key in ("title", "tagline", "household"):
        if key in raw:
            if isinstance(raw[key], str) and 0 < len(raw[key]) <= 60:
                cfg["ui"][key] = raw[key]
            else:
                cfg["problems"].append(f"{key}: must be text of 1–60 characters")
    for key, lo, hi in (("disconnect_grace_ms", 500, 60000), ("settle_timeout_ms", 2000, 120000), ("max_overlay_ms", 3000, 120000)):
        if key in raw:
            v = raw[key]
            if isinstance(v, int) and lo <= v <= hi:
                cfg["ui"][key] = v
            else:
                cfg["problems"].append(f"{key}: integer between {lo} and {hi}")
    aol = raw.get("awaken_on_load")
    if aol is not None:
        merged = dict(DEFAULT_UI["awaken_on_load"])
        if isinstance(aol, dict):
            for dev, mode in aol.items():
                if dev in merged and mode in AWAKEN_MODES:
                    merged[dev] = mode
                else:
                    cfg["problems"].append(f"awaken_on_load.{dev}: one of {', '.join(AWAKEN_MODES)}")
        cfg["ui"]["awaken_on_load"] = merged
    ents = raw.get("entities")
    if isinstance(ents, dict):
        for group, ids in ents.items():
            if group not in ENTITY_GROUPS:
                cfg["problems"].append(f"entities.{group}: unknown group")
                continue
            if isinstance(ids, list) and all(isinstance(i, str) and "." in i for i in ids):
                cfg["entities"][group] = ids
            else:
                cfg["problems"].append(f"entities.{group}: list of entity ids")
    return cfg


# Required integration domains were checked against the live security entities.
CRITICAL_DOMAINS = {"mqtt", "ring", "ring_mqtt", "blink", "blink_live", "reolink", "schlage", "frontend", "lovelace", "http", "websocket_api", "homeassistant", "auth", "horus_branding"}
OPTIONAL_CHECKS = [["Fios internet",["binary_sensor.living_room_fios_router_wan_status"],"on"],["Living room AC link",["binary_sensor.living_room_living_room_ac_connectivity"],"on"],["Dining room AC link",["binary_sensor.dining_room_dining_room_ac_connectivity"],"on"],["Bedroom AC link",["binary_sensor.bedroom_my_bedroom_ac_connectivity"],"on"],["Nursery AC link",["binary_sensor.herus_room_herus_ac_connectivity"],"on"],["Guest AC link",["binary_sensor.guest_bedroom_guest_room_ac_connectivity"],"on"],["Basement dehumidifier",["humidifier.basement_dehumidifier"],"available"],["Nursery humidity",["sensor.herus_room_herus_nanit_humidity"],"available"],["Washer",["sensor.basement_washer_machine_current_status"],"available"],["Dryer",["sensor.basement_dryer_current_status"],"available"],["Nanit camera",["camera.herus_room_herus_nanit_camera"],"available"],["Nanit sleep reporting",["sensor.horus_nanit_sleep_status"],"available"],["Master bedroom Alexa",["binary_sensor.bedroom_master_bdrm_spot_connectivity"],"on"],["Nursery Alexa",["binary_sensor.herus_room_heru_s_room_echo_dot_connectivity"],"on"],["Kitchen Alexa",["binary_sensor.kitchen_kitchen_dot_connectivity"],"on"],["Living room Alexa",["binary_sensor.living_room_living_room_dot_connectivity"],"on"],["Bathroom Alexa",["binary_sensor.half_bathroom_half_bathroom_dot_connectivity"],"on"],["Guest Alexa",["binary_sensor.guest_bedroom_guest_bdrm_spot_connectivity"],"on"],["Living room Apple TV",["remote.living_room_the_tv_in_the_living_room"],"available"],["Family kiosk",["sensor.entryway_fuller_family_kiosk_battery"],"available"],["Living room HomePods",["remote.living_room_the_homepods_in_the_living_room","remote.living_room_2_the_homepods_in_the_living_room"],"available"],["Knicks feed",["sensor.new_york_knicks"],"available"],["Nets feed",["sensor.brooklyn_nets"],"available"],["Yankees feed",["sensor.new_york_yankees"],"available"],["Mets feed",["sensor.new_york_mets"],"available"],["Giants calendar",["calendar.ny_giants"],"available"],["Jets calendar",["calendar.ny_jets"],"available"],["Nanit sound machine",["media_player.herus_room_herus_nanit_sound_machine"],"available"]]
OPTIONAL_DEFAULT_ENTITIES = ["weather.home","climate.nest_learning_thermostat_4th_gen","climate.living_room_living_room_ac","climate.dining_room_dining_room_ac","climate.bedroom_my_bedroom_ac","climate.guest_bedroom_guest_room_ac","climate.herus_room_herus_ac","sensor.basement_dehumidifier_humidity","sensor.herus_room_herus_nanit_temperature"]
BAD_STATES = {"unknown", "unavailable", "offline", "disconnected", ""}
RECUR_S = 900   # optional-device warning that returns within 15 min of clearing: INFO, still recorded


def integration_readiness(hass) -> dict:
    """Report required entry health separately from optional warnings."""
    blockers, warnings = [], {}
    total = loaded = 0
    try:
        for entry in hass.config_entries.async_entries():
            if getattr(entry, "disabled_by", None) is not None:
                continue
            domain = entry.domain
            state = getattr(entry.state, "value", str(entry.state))
            critical = domain in CRITICAL_DOMAINS
            if critical:
                total += 1
                if state == "loaded":
                    loaded += 1
                else:
                    blockers.append(f"{domain} integration ({state})")
            elif state != "loaded":
                warnings[f"integration:{entry.entry_id}"] = {"system": domain, "reason": f"Integration state: {state}", "kind": "integration"}
    except Exception:
        blockers.append("Integration registry unverified")
        total = loaded = 0
    data = hass.data.get(DOMAIN, {})
    configured = data.get("cfg", {}).get("entities", {})
    checks = list(OPTIONAL_CHECKS)
    for entity_id in set(OPTIONAL_DEFAULT_ENTITIES + [e for group in ("weather", "climate", "sensors") for e in configured.get(group, [])]):
        checks.append([entity_id, [entity_id], "available"])
    # Include actual entertainment entities without guessing their IDs.
    for st in hass.states.async_all("media_player"):
        checks.append([st.entity_id, [st.entity_id], "available"])
    for label, ids, rule in checks:
        values = []
        for entity_id in ids:
            st = hass.states.get(entity_id)
            state = st.state if st else "not reported"
            values.append(f"{entity_id}={state}")
            if st and state not in BAD_STATES and (rule != "on" or state == "on"):
                break
        else:
            warnings["device:" + ids[0]] = {"system": label, "reason": "; ".join(values), "kind": "device"}
    previous = data.get("warning_snapshot", {})
    history = data.get("warning_history", [])
    changes = []
    now = datetime.now(timezone.utc)
    for key, value in warnings.items():
        # SENTINEL ledger (113 optional readiness warnings): a device that merely moves between
        # bad states (unavailable -> unknown -> not reported) is the same open warning; the
        # snapshot keeps the latest detail but it is not logged or recorded again.
        if key not in previous or previous[key].get("kind") != value.get("kind") or previous[key].get("system") != value.get("system"):
            changes.append(dict(value, key=key, outcome="warning"))
    for key, value in previous.items():
        if key not in warnings:
            changes.append(dict(value, key=key, outcome="cleared", reason="Previously reported warning no longer present"))
    for item in changes:
        item["at"] = now.isoformat()
        level = logging.WARNING if item["outcome"] == "warning" else logging.INFO
        if item["outcome"] == "warning":
            # A warning that recurs within RECUR_S of clearing is a flapping optional device:
            # still recorded in history and in the readiness report, logged once at INFO.
            last = next((h for h in reversed(history) if h.get("key") == item["key"] and h.get("outcome") == "cleared"), None)
            try:
                recent = last is not None and (now - datetime.fromisoformat(last["at"])).total_seconds() < RECUR_S
            except (KeyError, TypeError, ValueError):
                recent = False
            if recent:
                item["recurring"] = True
                level = logging.INFO
        history.append(item)
        _LOGGER.log(level, "HORUS readiness optional %s%s: %s — %s", item["outcome"],
                    " (recurring)" if item.get("recurring") else "", item["system"], item["reason"])
    data["warning_snapshot"] = warnings
    data["warning_history"] = history[-500:]
    if changes and data.get("warning_store"):
        data["warning_store"].async_delay_save(lambda: {"history": data["warning_history"], "active": data["warning_snapshot"]}, 1)
    return {"policy": 2, "blockers": sorted(set(blockers)), "total": total, "loaded": loaded,
            "warnings": list(warnings.values()), "warning_history_count": len(data["warning_history"])}


def _hass_frontend_dir() -> tuple[Path | None, str]:
    try:
        import hass_frontend  # type: ignore

        version = "unknown"
        try:
            from importlib.metadata import version as _v

            version = _v("home-assistant-frontend")
        except Exception:  # noqa: BLE001
            pass
        return Path(hass_frontend.where()), version
    except Exception:  # noqa: BLE001
        return None, "unknown"


async def async_setup(hass, config) -> bool:
    """Set up branding. Always returns True so a branding fault can never block startup."""
    if DOMAIN not in config:
        return True
    try:
        await _async_setup(hass, config)
    except Exception:  # noqa: BLE001 — fail open, never break HA
        _LOGGER.exception("HORUS Branding Engine failed to start; Home Assistant continues unbranded")
    return True


async def _async_setup(hass, config) -> None:
    from homeassistant.const import __version__ as ha_version
    from homeassistant.components import frontend, websocket_api
    from homeassistant.components.http import StaticPathConfig
    from homeassistant.core import callback

    cfg = normalize_config(config.get(DOMAIN))
    for p in cfg["problems"]:
        _LOGGER.warning("horus_branding option ignored — %s", p)
    if not cfg["enabled"]:
        _LOGGER.info("HORUS Branding Engine disabled by configuration")
        return

    fe_dir, fe_version = await hass.async_add_executor_job(_hass_frontend_dir)
    report = await hass.async_add_executor_job(
        validate, ha_version, fe_dir, FRONTEND_DIR, fe_version, cfg["shadow_static_icons"])
    for w in report.warnings:
        _LOGGER.warning("HORUS Branding compatibility: %s", w)
    if not report.ha_supported:
        return

    paths = [StaticPathConfig(URL_BASE, str(FRONTEND_DIR), False)]
    shadowed_sizes = {}
    for url, file_path in report.shadow_ok.items():
        paths.append(StaticPathConfig(url, file_path, False))
        shadowed_sizes[url] = Path(file_path).stat().st_size
    await hass.http.async_register_static_paths(paths)

    frontend.add_extra_js_url(hass, f"{URL_BASE}/horus-awaken.js?v={VERSION}")

    if cfg["manifest"]:
        _add_manifest(hass, frontend, "name", cfg["ui"]["title"])
        _add_manifest(hass, frontend, "short_name", "HORUS")
        _add_manifest(hass, frontend, "background_color", "#050407")
        _add_manifest(hass, frontend, "icons", [
            {"src": f"{URL_BASE}/icons/icon-192.png?v={VERSION}", "sizes": "192x192", "type": "image/png"},
            {"src": f"{URL_BASE}/icons/icon-512.png?v={VERSION}", "sizes": "512x512", "type": "image/png"},
            {"src": f"{URL_BASE}/icons/icon-maskable-512.png?v={VERSION}", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
        ])

    from homeassistant.helpers.storage import Store
    warning_store = Store(hass, 1, "horus_branding.readiness_warnings")
    try:
        saved = await warning_store.async_load() or {}
    except Exception:
        _LOGGER.warning("HORUS readiness warning history could not be loaded")
        saved = {}
    hass.data[DOMAIN] = {"cfg": cfg, "compat": report.as_dict(), "shadowed_sizes": shadowed_sizes,
                         "warning_store": warning_store, "warning_history": saved.get("history", [])[-500:],
                         "warning_snapshot": saved.get("active", {})}

    # Keep monitoring after the kiosk has released the readiness overlay.
    from datetime import timedelta
    from homeassistant.helpers.event import async_track_time_interval

    @callback
    def audit_optional(_now):
        try:
            integration_readiness(hass)
        except Exception:
            _LOGGER.exception("HORUS readiness audit failed")

    hass.data[DOMAIN]["audit_unsubscribe"] = async_track_time_interval(hass, audit_optional, timedelta(seconds=30))

    @websocket_api.websocket_command(_ws_schema())
    @callback
    def ws_config(hass_, connection, msg):
        data = hass_.data.get(DOMAIN, {})
        c = data.get("cfg", {})
        connection.send_result(msg["id"], {
            "version": VERSION, "enabled": True, "ui": c.get("ui", {}), "entities": c.get("entities", {}),
            "compat": data.get("compat", {}), "shadowed_static": data.get("shadowed_sizes", {}),
            "readiness": integration_readiness(hass_),
        })

    websocket_api.async_register_command(hass, ws_config)
    _LOGGER.info("HORUS Branding Engine %s active (frontend %s; shadowed %d static URLs)",
                 VERSION, fe_version, len(report.shadow_ok))


def _ws_schema():
    import voluptuous as vol

    return {vol.Required("type"): "horus_branding/config"}


def _add_manifest(hass, frontend, key, val):
    fn = getattr(frontend, "add_manifest_json_key", None)
    if fn is None:
        _LOGGER.warning("frontend.add_manifest_json_key unavailable; PWA manifest not branded")
        return
    try:
        params = list(inspect.signature(fn).parameters)
        fn(key, val) if params[0] != "hass" else fn(hass, key, val)
    except Exception:  # noqa: BLE001
        _LOGGER.warning("Could not set PWA manifest key %s", key)
