"""HORUS nursery transition model (split from controller.py for reviewability).

Pure data: the Transition record and service-target resolution. No Home Assistant imports.
"""
import uuid


def resolve_targets(service_data, device_entities, area_entities):
    """Entity ids a service call touches, whichever target selector it used.

    device_entities(device_id) / area_entities(area_id) -> iterable of entity ids
    (area lookup must include entities of devices in that area). HA's "all" (entity_id, device_id or
    area_id) is returned as the literal "all", which the controller treats as matching every device."""
    out = set()
    sd = service_data if isinstance(service_data, dict) else {}

    def items(key):
        v = sd.get(key)
        if v is None:
            return []
        if isinstance(v, str):
            return [x.strip() for x in v.split(",") if x.strip()]
        return [x for x in v if isinstance(x, str)] if isinstance(v, (list, tuple, set)) else []
    for e in items("entity_id"):
        out.add(e)
    for d in items("device_id"):
        out.update(("all",) if d == "all" else device_entities(d) or ())
    for a in items("area_id"):
        out.update(("all",) if a == "all" else area_entities(a) or ())
    return out


class Transition:
    def __init__(self, generation, direction, source, user_id, now, helper_context=None):
        self.generation = generation
        self.id = uuid.uuid4().hex[:16]
        self.direction = direction            # "asleep" | "awake"
        self.source = source                  # "manual" | "automatic"
        self.user_id = user_id
        self.helper_context = helper_context
        self.started = now
        self.finished = None
        self.steps = {}
        self.overrides = {}                   # device -> (time, service): attributed person commands
        self.external = {}                    # device -> (time, state): unattributed external changes
        self.candidates = {}                  # device -> (state, since): external change not yet persistent
        self.superseded = False
        self.outcome = "in_progress"
        self.seq = 0

    def step(self, device, intended, outcome="pending", **extra):
        self.steps[device] = {"intended": intended, "outcome": outcome, "attempts": 0, "observed": None,
                              "verified_by": None, "evidence": None, **extra}
        return self.steps[device]

    def snapshot(self):
        return {"generation": self.generation, "seq": self.seq, "transition_id": self.id, "direction": self.direction,
                "source": self.source, "user_id": self.user_id, "requested_at": self.started,
                "finished_at": self.finished, "outcome": self.outcome,
                "steps": {k: dict(v) for k, v in self.steps.items()}, "overrides": sorted(self.overrides),
                "external": {k: v[1] for k, v in self.external.items()}}
