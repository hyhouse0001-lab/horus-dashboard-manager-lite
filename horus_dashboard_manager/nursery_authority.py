"""STABILIZATION review R2 §8: one nursery device-command authority, reversibly.

The DBM 0.3.76 automation `horus_nursery_nanit_awake_shutdown` does two things on a verified
Nanit awake transition: (1) turns the sleep helper off — the *automatic awake transition* —
and (2) commands the Hatch and AC itself. With horus_nursery installed, (2) duplicates the
backend controller, which acts on every helper change.

Migration keeps (1) byte-for-byte (same trigger, same verified-only condition, same helper
action) and removes only (2), making horus_nursery the single device authority:

  snapshot()  during the approved stabilization apply: records the exact current automation
              config in the release snapshot; nothing is changed yet.
  complete()  after the restart, only once horus_nursery reports itself running: replaces the
              config with the helper-only form and verifies it. Gap-free: until this runs the
              old automation keeps working.
  restore()   on rollback: puts the exact recorded config back and verifies it.

Never touches an automation the owner has edited (any difference from the recorded config
is preserved and reported), and never disables or deletes it.
"""
import copy
import json
from pathlib import Path

AUTOMATION_ID = "horus_nursery_nanit_awake_shutdown"
ENTITY = "automation.horus_nursery_automatic_awake_shutdown"
HELPER = "input_boolean.horus_heru_sleeping"
NURSERY_SENSOR = "sensor.horus_nursery_transition"
SNAPSHOT = "nursery_awake_automation.json"
DONE = "nursery_awake_automation.migrated"
PATH = "config/automation/config/" + AUTOMATION_ID


class AuthorityError(ValueError):
    pass


def _config(raw):
    if not isinstance(raw, dict):
        return None
    value = raw.get("config", raw)
    return {k: v for k, v in value.items() if k != "id"} if isinstance(value, dict) else None


def helper_only(original):
    """Same trigger and verified condition; the only action is the automatic helper transition."""
    cfg = copy.deepcopy(original)
    cfg["description"] = ("Verified Nanit awake -> Heru awake (helper only). Hatch and AC are commanded by "
                          "horus_nursery for every awake transition (PROJECT STABILIZATION).")
    cfg["actions"] = [{"action": "input_boolean.turn_off", "target": {"entity_id": HELPER}}]
    return cfg


def _helper_action_present(cfg):
    """The original must contain the helper transition we are preserving."""
    text = json.dumps(cfg.get("actions", []), sort_keys=True)
    return '"input_boolean.turn_off"' in text and HELPER in text


def snapshot(api, backup, expected):
    """Record the exact current config. Returns 'recorded', 'absent' or 'owner_modified'."""
    backup = Path(backup)
    current = _config(api(PATH, missing=True))
    if current is None:
        state = "absent"
    elif current != expected or not _helper_action_present(current):
        state = "owner_modified"
    else:
        state = "recorded"
    with (backup / SNAPSHOT).open("x", encoding="utf-8") as handle:
        json.dump({"state": state, "config": current}, handle, sort_keys=True)
    return state


def _load(backup):
    try:
        return json.loads((Path(backup) / SNAPSHOT).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def status(api, backup):
    rec = _load(backup)
    if rec is None:
        return "no_snapshot"
    if rec.get("state") != "recorded":
        return rec.get("state")
    current = _config(api(PATH, missing=True))
    if current == helper_only(rec["config"]):
        return "migrated"
    if current == rec["config"]:
        return "pending"
    return "owner_modified"


def complete(api, backup):
    """Post-restart step. Converts only when horus_nursery is running and nothing was edited."""
    rec = _load(backup)
    if rec is None or rec.get("state") != "recorded":
        return "skipped_" + (rec or {}).get("state", "no_snapshot")
    sensor = api("states/" + NURSERY_SENSOR, missing=True)
    if not isinstance(sensor, dict) or not isinstance((sensor.get("attributes") or {}).get("component_version"), str):
        return "waiting_for_horus_nursery"
    now = status(api, backup)
    if now == "migrated":
        return "migrated"
    if now != "pending":
        return "skipped_owner_modified"
    target = helper_only(rec["config"])
    api(PATH, "POST", target)
    if _config(api(PATH, missing=True)) != target:
        raise AuthorityError("Helper-only nursery automation not verified")
    live = api("states/" + ENTITY, missing=True)
    if not isinstance(live, dict) or live.get("state") != "on":
        raise AuthorityError("Nursery awake automation is not enabled; preserved as found")
    (Path(backup) / DONE).write_text(AUTOMATION_ID, encoding="utf-8")
    return "migrated"


def restore(api, backup):
    """Rollback: put the exact recorded automation back (only if it is the helper-only form)."""
    rec = _load(backup)
    if rec is None or rec.get("state") != "recorded":
        return "nothing_to_restore"
    current = _config(api(PATH, missing=True))
    if current == rec["config"]:
        return "already_original"
    if current != helper_only(rec["config"]):
        raise AuthorityError("Nursery awake automation was edited after migration; restore it manually "
                             "(recorded original kept in the stabilization snapshot)")
    api(PATH, "POST", rec["config"])
    if _config(api(PATH, missing=True)) != rec["config"]:
        raise AuthorityError("Original nursery automation not verified after rollback")
    try:
        (Path(backup) / DONE).unlink()
    except FileNotFoundError:
        pass
    return "restored"
