"""Pair Blink Live View cameras with standard Blink cameras via device identifiers.

Pure function over plain registry snapshots so it is unit tested without HA.
A pair is accepted only when exactly one standard Blink camera matches. The
static production mapping (policy.CAMERAS) is cross-checked: a disagreement
excludes the camera from battery recovery instead of guessing.
"""


def _ids(device):
    return {str(v).lower() for d, v in (device or {}).get("identifiers", ()) if v not in (None, "")}


def pair_cameras(entities, devices, static=None):
    """entities: iterable of dicts {entity_id, domain, platform, device_id, device_class}
    devices: {device_id: {"identifiers": [(domain, id), ...]}}
    Returns (pairs, problems). pairs: {live: {"base": id, "battery_sensor": id|None}}
    """
    static = static or {}
    entities = [e for e in entities if isinstance(e, dict) and isinstance(e.get("entity_id"), str)]
    live = [e for e in entities if e.get("domain") == "camera" and e.get("platform") == "blink_live"]
    base = [e for e in entities if e.get("domain") == "camera" and e.get("platform") == "blink"]
    batteries = [e for e in entities if e.get("domain") == "binary_sensor" and e.get("platform") == "blink"
                 and e.get("device_class") == "battery"]
    pairs, problems = {}, {}
    used = {}
    for entry in sorted(live, key=lambda e: e["entity_id"]):
        camera = entry["entity_id"]
        live_ids = _ids(devices.get(entry.get("device_id")))
        matches = []
        for cand in base:
            if entry.get("device_id") and cand.get("device_id") == entry.get("device_id"):
                matches.append(cand)
            elif live_ids and live_ids & _ids(devices.get(cand.get("device_id"))):
                matches.append(cand)
        unique = {m["entity_id"]: m for m in matches}
        if len(unique) != 1:
            problems[camera] = "no_verified_pair" if not unique else "ambiguous_pair"
            continue
        match = next(iter(unique.values()))
        if camera in static and static[camera] != match["entity_id"]:
            problems[camera] = "conflicts_with_static_mapping"
            continue
        if match["entity_id"] in used:
            problems[camera] = problems[used[match["entity_id"]]] = "base_camera_shared"
            pairs.pop(used[match["entity_id"]], None)
            continue
        used[match["entity_id"]] = camera
        sensors = [b["entity_id"] for b in batteries if b.get("device_id") and b.get("device_id") == match.get("device_id")]
        pairs[camera] = {"base": match["entity_id"], "battery_sensor": sensors[0] if len(sensors) == 1 else None}
    return pairs, problems
