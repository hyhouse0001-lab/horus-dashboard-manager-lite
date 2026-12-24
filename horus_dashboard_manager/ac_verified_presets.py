"""The five guarded AC setpoint scripts that act on a verified cloud read (issue #92).

They keep the IDs of the DBM 0.3.79 scripts in tv_power_presets.py, which stays exactly as released. They need the
horus_ac_read component: without it they stop before sending anything.
"""

ACS = {'living_room': 'climate.living_room_living_room_ac', 'dining_room': 'climate.dining_room_dining_room_ac',
       'my_bedroom': 'climate.bedroom_my_bedroom_ac', 'heru_room': 'climate.herus_room_herus_ac',
       'guest_room': 'climate.guest_bedroom_guest_room_ac'}


def _template(expression):
    return {'condition': 'template', 'value_template': '{{ ' + expression + ' }}'}


def _ac(room, entity):
    def on(text):
        return text.replace("'E'", "'" + entity + "'")
    low, high = "([60,state_attr('E','min_temp')|float(60)]|max)", "([90,state_attr('E','max_temp')|float(90)]|min)"
    relative = "(after is not defined and delta is defined and delta is number and delta != 0 and delta|abs <= 30)"
    # Only `read` counts: the setpoint in the snapshot just fetched (horus_ac_read). The entity's own temperature
    # may be a commanded value the cloud has not confirmed.
    # The first press of a selection carries `delta`: "one lower than the real target", whatever the dashboard showed.
    # Later ones are absolute and carry `after`, the id of the command they follow: allowed only while the cloud
    # reports exactly that command. Any other report may be a late echo or a change at the unit, so it refuses.
    wanted = on("{{ [" + low + ", [" + high + ", read.target + delta]|min]|max "
                "if " + relative + " and read.target is number else temperature }}")
    conditions = [_template(on(
        # last_changed moves on every mode change, so an off/on cycle since this request began refuses too.
        "read.ok is true and read.target is number and states['E'] is not none and states['E'].last_changed < as_datetime(asked) and "
        "states('E') == expected_mode and expected_mode not in ['off','unknown','unavailable','heat_cool'] and "
        "read.settled is true and ((read.confirmed is true) if after is defined else (read.target == expected or " + relative + ")) "
        "and wanted is number and wanted >= " + low + " and wanted <= " + high))]
    if room == 'heru_room':
        # horus_nursery owns the AC only while a transition or an approved cooling is executing. Every other
        # state (including an unanswered cooling prompt and a caregiver override) is a person's to change;
        # the controller records the change as a manual override. Unknown/unavailable ownership refuses.
        s = 'sensor.horus_nursery_transition'
        conditions.append(_template(
            "states('" + s + "') not in ['unknown','unavailable','in_progress'] and "
            "((state_attr('" + s + "','steps') or {}).get('ac') or {}).get('outcome') not in ['pending','in_progress']"))
    rejected = {'variables': {'receipt': {'outcome': 'rejected', 'reason': 'state_limits_or_nursery_ownership_changed'}}}
    return {
        'alias': 'HORUS ' + room + ' absolute setpoint', 'mode': 'restart',
        'fields': {key: {'required': True, 'selector': ({'text': {}} if key == 'expected_mode' else {'number': {'min': 60, 'max': 90, 'step': 1}})}
                   for key in ('temperature', 'expected', 'expected_mode')} | {
                       'delta': {'required': False, 'selector': {'number': {'min': -30, 'max': 30, 'step': 1}}},
                       'after': {'required': False, 'selector': {'text': {}}}},
        'sequence': [
            rejected,
            {'variables': {'asked': '{{ now().isoformat() }}'}},
            # Fetch before comparing. If horus_ac_read is not installed the script fails here and sends nothing.
            {'action': 'horus_ac_read.read', 'data': {'entity_id': entity, 'after': "{{ after|string if after is defined else '' }}"},
             'response_variable': 'read'},
            {'variables': {'wanted': wanted}},
            {'choose': [{'conditions': conditions, 'sequence': [
                # Recorded first: if sending then fails halfway, the AC may still have taken it.
                {'action': 'horus_ac_read.record', 'data': {'entity_id': entity, 'temperature': '{{ wanted }}'}, 'response_variable': 'sent'},
                {'action': 'climate.set_temperature', 'target': {'entity_id': entity}, 'data': {'temperature': '{{ wanted }}'}},
                {'variables': {'receipt': {'outcome': 'submitted', 'temperature': '{{ wanted }}', 'target': '{{ read.target }}',
                                           'command': '{{ sent.command }}'}}}]}],
             'default': [{'variables': {'receipt': {'outcome': 'rejected', 'reason': "{{ 'guard' if read.settled is true else read.reason }}"}}}]},
            {'stop': 'Setpoint request processed', 'response_variable': 'receipt'}]}


def presets():
    return {'horus_ac_' + room + '_set': _ac(room, entity) for room, entity in ACS.items()}
