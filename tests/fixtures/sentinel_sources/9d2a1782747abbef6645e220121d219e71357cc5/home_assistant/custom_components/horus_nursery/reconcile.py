"""HORUS nursery — external-change reconciliation (STABILIZATION final round, finding 1).

Two kinds of caregiver intent reach the nursery devices:

  Attributed   A Home Assistant service call carrying a person's context: the Fuller Family
               dashboard, the native HA app, Developer Tools, HA-cloud Alexa, a generic
               homeassistant.turn_on/off/toggle, a scene a person activated. The controller
               records these as `manual_override` (see Controller.on_service_call).
  Unattributed A device state change with no HA command behind it: the native Hatch app,
               the Hatch's own Alexa skill, a physical button, the Frigidaire app. Home
               Assistant only sees the new state, so its origin is unknown.

For unattributed changes this module applies a conservative rule. A change *away* from the
intent HORUS is pursuing for a device is newer external intent, unless some HORUS command
sent recently (by this or an earlier transition) could have produced exactly that state, in
which case it is a delayed acknowledgment of HORUS. External intent stops HORUS retries for
that device and is reported as `external_change`, never as a verified manual command.

Only *unacknowledged* HORUS commands explain a state: once the device has been seen in the state
a command produces, that command can no longer account for a later change to it (so a caregiver's
app change shortly after an acknowledged HORUS command is still recognised as theirs). A candidate
external change must also persist for the settle time before it is acted on (controller), so a
brief cloud bounce or transient state is not mistaken for intent.

Pure functions; no Home Assistant imports.
"""

# Generic services that change a device the way a person would. Anything else in these domains
# (homeassistant.update_entity / reload_config_entry, scene.create / delete) changes nothing.
ATTRIBUTED = {"homeassistant": ("turn_on", "turn_off", "toggle"), "scene": ("turn_on", "apply")}

# Momentary states that are never intent.
TRANSIENT = ("buffering",)


def attributed(domain, service, device_domain):
    """True if a person's call of domain.service can change a device of device_domain."""
    return domain == device_domain or service in ATTRIBUTED.get(domain, ())

# States each HORUS step is trying to reach. None = HORUS is not driving the device (the AC
# during an asleep transition is untouched until a caregiver approves cooling).
INTENDED = {
    ("hatch", "stopped"): ("idle", "off", "standby"),
    ("hatch", "playing"): ("playing",),
    ("ac", "off"): ("off",),
    ("ac", "cool_65"): ("cool",),
    ("ac", "unchanged_until_approved"): None,
}

# States a HORUS command can produce, used to recognise delayed acknowledgments.
PRODUCES = {
    ("media_player", "media_stop"): ("idle", "off", "standby"),
    ("media_player", "media_play"): ("playing",),
    ("media_player", "select_sound_mode"): ("playing",),
}


SETPOINT_ATTRS = ("temperature", "target_temp_low", "target_temp_high")


def setpoint(attrs):
    """The caregiver-settable target of a climate entity, normalised, or None if not reported.
    Telemetry (current_temperature, humidity, fan speed reports) is deliberately excluded."""
    vals = []
    for key in SETPOINT_ATTRS:
        v = (attrs or {}).get(key)
        vals.append(round(float(v), 1) if isinstance(v, (int, float)) and not isinstance(v, bool) else None)
    return None if all(v is None for v in vals) else tuple(vals)


def setpoint_token(target):
    return "setpoint:%s" % (target,)


def produced_states(domain, service, data):
    if (domain, service) in PRODUCES:
        return PRODUCES[(domain, service)]
    if (domain, service) == ("climate", "set_hvac_mode"):
        mode = (data or {}).get("hvac_mode")
        return (mode,) if isinstance(mode, str) else ()
    if (domain, service) == ("climate", "set_temperature"):
        # Not a state: recorded so HORUS's own setpoint change is recognised as its acknowledgment.
        return (setpoint_token(setpoint(data)),) if setpoint(data) is not None else ()
    return ()                                  # volume_set does not change the state


def classify_setpoint(step, target, entity, effects, now, window, cool_target):
    """An attribute-only change of the AC's setpoint (mode unchanged), e.g. from the Frigidaire app.
    "ack" if it is HORUS's own cooling target, "horus_echo" if an unacknowledged HORUS command set
    exactly it, otherwise "external": a newer caregiver decision that HORUS must not overwrite."""
    if step is None or target is None:
        return "ignore"
    if step.get("intended") == "cool_65" and target[0] == round(float(cool_target), 1):
        return "ack"
    if explained(effects, entity, setpoint_token(target), now, window):
        return "horus_echo"
    return "external"


def explained(effects, entity, state, now, window):
    """effects: iterable of [entity, states, at, acked]. True if an unacknowledged HORUS command
    within `window` seconds could have produced `state` on `entity` (a delayed acknowledgment)."""
    return any(e == entity and state in states and now - at <= window and not acked
               for e, states, at, acked in effects)


def conflicting(effects, entity, intended, now, window):
    """True while an unacknowledged HORUS command (e.g. a superseded transition's) that produces a
    state outside `intended` may still land on `entity`: success cannot be claimed yet."""
    return any(e == entity and states and not set(states) & set(intended or ()) and now - at <= window and not acked
               and not all(str(x).startswith("setpoint:") for x in states)      # setpoints are not states
               for e, states, at, acked in effects)


def observe(effects, entity, state):
    """The device was seen in `state`: every HORUS command that produces it is now acknowledged, and so
    is every older HORUS command to that device — once a newer command is seen applied, an older one
    can no longer excuse a later change (a caregiver's vendor-app change is then theirs, never a
    "delayed HORUS acknowledgment" to be reversed)."""
    hits = [eff for eff in effects if eff[0] == entity and state in eff[1]]
    if not hits:
        return
    newest = max(eff[2] for eff in hits)
    for eff in effects:
        if eff[0] == entity and eff[2] <= newest:
            eff[3] = True


def classify(device, step, new_state, entity, effects, now, window):
    """Classify one unattributed state change of a managed device during a transition.

    Returns "ack" (moved to the intended state), "horus_echo" (a state some recent HORUS
    command produces), "external" (newer intent from outside HORUS) or "ignore"."""
    if step is None or new_state in (None, "unknown", "unavailable") or new_state in TRANSIENT:
        return "ignore"
    intended = INTENDED.get((device, step.get("intended")), ())
    if intended is None:
        # HORUS is not driving this device: any change is someone else's decision.
        return "horus_echo" if explained(effects, entity, new_state, now, window) else "external"
    if new_state in intended:
        return "ack"
    if explained(effects, entity, new_state, now, window):
        return "horus_echo"
    return "external"
