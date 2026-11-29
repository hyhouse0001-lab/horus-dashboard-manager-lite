"""Owner-approved fixed HA automations for five family devices; no arbitrary targets."""
DEVICES = (
    ("mom_iphone", "Mom iPhone", "device_tracker.moms_iphone", ["sensor.moms_iphone_battery_level"], "notify.mobile_app_moms_iphone"),
    ("dad_phone", "Dad Phone", "device_tracker.dads_phone", ["sensor.dads_phone_battery_level"], "notify.mobile_app_dads_phone"),
    ("mom_ipad", "Mom iPad", "device_tracker.mom_s_ipad", ["sensor.mom_s_ipad_battery_level"], "notify.mobile_app_mom_s_ipad"),
    ("dad_ipad", "Dad iPad", "device_tracker.dads_ipad", ["sensor.dads_ipad_battery_level"], "notify.mobile_app_dads_ipad"),
    ("family_kiosk", "Family Kiosk", "device_tracker.fuller_family_kiosk", ["sensor.entryway_fuller_family_kiosk_battery", "sensor.fuller_family_kiosk_battery_level"], "notify.mobile_app_fuller_family_kiosk"),
)
def config(device):
    key, name, tracker, power, service = device
    template = """{% set now_ts = as_timestamp(now()) %}
{% set notified = as_timestamp(this.attributes.last_triggered | default(none), 0) %}
{% set location = states[TRACKER] %}
{% set battery = namespace(ts=0) %}
{% for id in POWER %}
  {% if states[id] is defined and is_number(states(id)) and 0 <= states(id)|float <= 100 %}
    {% set battery.ts = [battery.ts, as_timestamp(states[id].last_reported, 0)]|max %}
  {% endif %}
{% endfor %}
{% set location_ts = as_timestamp(location.last_reported,0) if location is defined and location.state not in ['unknown','unavailable'] else 0 %}
{{ (location_ts > notified and now_ts - location_ts > 3600) or (battery.ts > notified and now_ts - battery.ts > 3600) }}
""".replace("TRACKER", repr(tracker)).replace("POWER", repr(power))
    return {"alias":"HORUS Device Reporting "+name,
            "description":"Check location OR battery report age independently. One push per stale report epoch; no location data included.",
            "mode":"single","max_exceeded":"silent",
            "triggers":[{"trigger":"time_pattern","minutes":"/1"}],
            "conditions":[{"condition":"template","value_template":template}],
            "actions":[{"action":service,"data":{"title":"HORUS Home Assistant","message":"Hey, please open Home Assistant.","data":{"tag":"horus-device-report-stale"}}}]}

def identity(device):
    key = "horus_device_reporting_"+device[0]
    return key, "automation."+key

def existing(api, device, error):
    key, entity = identity(device)
    current = api("config/automation/config/"+key, missing=True)
    state = api("states/"+entity, missing=True)
    if current is not None:
        current = current.get("config",current)
        if {k:v for k,v in current.items() if k!="id"} != config(device):
            raise error("Existing watchdog automation differs; preserved: "+key)
    if state is not None and state.get("attributes",{}).get("id") != key:
        raise error("Automation entity collision: "+entity)
    if current is None and state is not None:
        raise error("Unexpected automation state: "+entity)
    return current, state

def set_enabled(api, enabled, error, sleep):
    # Validate all targets before changing any. Never overwrite an existing automation.
    for device in DEVICES:
        existing(api, device, error)
    count=0
    for device in DEVICES:
        key, entity=identity(device)
        current, state=existing(api,device,error)
        if current is None:
            if not enabled:
                continue
            api("config/automation/config/"+key,"POST",config(device))
        for _ in range(8):
            current,state=existing(api,device,error)
            if current is not None and state is not None and state.get("state") in ("on","off"):
                break
            sleep(1)
        else:
            raise error("Watchdog installation incomplete; verify "+entity)
        desired="on" if enabled else "off"
        if state["state"]!=desired:
            api("services/automation/turn_"+desired,"POST",{"entity_id":entity})
        _,state=existing(api,device,error)
        if state is None or state.get("state")!=desired:
            raise error("Watchdog state not verified: "+entity)
        count+=1
    return count

def migrate_dad_ipad(api, error, sleep):
    """Update only the exact enabled v0.3.17 automation, never recreate or enable a disabled one."""
    device = DEVICES[3]
    key, entity = identity(device)
    path = "config/automation/config/"+key
    old_device = (*device[:3], [], device[4])
    raw = api(path, missing=True)
    state = api("states/"+entity, missing=True)
    if raw is None or state is None:
        return "not installed"
    if state.get("attributes",{}).get("id") != key:
        raise error("Dad iPad automation entity collision")
    actual = {k:v for k,v in raw.get("config",raw).items() if k!="id"}
    if actual == config(device):
        return "already current"
    if actual != config(old_device):
        raise error("Dad iPad custom automation preserved")
    if state.get("state") != "on":
        return "not enabled; preserved"
    # The existing owner-approved automation stays enabled. Only the battery sensor changes.
    api(path, "POST", config(device))
    for _ in range(8):
        current, observed = existing(api, device, error)
        if current is not None and observed is not None and observed.get("state") == "on":
            return "updated and enabled"
        sleep(1)
    raise error("Dad iPad watchdog migration not verified")
