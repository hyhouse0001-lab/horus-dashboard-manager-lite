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

Pure functions; no Home Assistant imports.
"""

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


def produced_states(domain, service, data):
    if (domain, service) in PRODUCES:
        return PRODUCES[(domain, service)]
    if (domain, service) == ("climate", "set_hvac_mode"):
        mode = (data or {}).get("hvac_mode")
        return (mode,) if isinstance(mode, str) else ()
    return ()                                  # volume_set / set_temperature do not change the state


def explained(effects, entity, state, now, window):
    """effects: iterable of (entity, states, at). True if a HORUS command within `window`
    seconds could have produced `state` on `entity` (a delayed acknowledgment)."""
    return any(e == entity and state in states and now - at <= window for e, states, at in effects)


def classify(device, step, new_state, entity, effects, now, window):
    """Classify one unattributed state change of a managed device during a transition.

    Returns "ack" (moved to the intended state), "horus_echo" (a state some recent HORUS
    command produces), "external" (newer intent from outside HORUS) or "ignore"."""
    if step is None or new_state in (None, "unknown", "unavailable"):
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
