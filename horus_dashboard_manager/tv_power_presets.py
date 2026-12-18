"""Fixed explicit-power and absolute-setpoint scripts, installed by the DBM dashboard-experience release.

Each physical TV has one restart-mode runner shared by every dashboard client.
No Apple TV, HomePod, keypress toggle or unverified wake path is used.
Byte-identical in horus-home-os (homeassistant_packages/) and horus-dashboard-manager-lite.
"""

ON = "['on','idle','playing','paused','buffering']"
OFF = "['off','standby']"
TVS = {
    # room: (the only power-confirmation source and primary command path, optional off-only fallback)
    'bedroom': ('media_player.bedroom_the_tv_in_my_bedroom', None),
    'living': ('media_player.living_room_the_tv_in_the_living_room_3',
               'remote.living_room_the_tv_in_the_living_room_3'),
}
ACS = {'living_room': 'climate.living_room_living_room_ac', 'dining_room': 'climate.dining_room_dining_room_ac',
       'my_bedroom': 'climate.bedroom_my_bedroom_ac', 'heru_room': 'climate.herus_room_herus_ac',
       'guest_room': 'climate.guest_bedroom_guest_room_ac'}


# The living-room key press is allowed only for a request that neither replaces a running one nor follows one
# within two minutes. A repeat from another screen restarts this script, and must not earn a second press.
# `this` is the script's own state as it was when the request arrived.
FIRST_REQUEST = """
{%- if this is not defined or this is none -%}true
{%- else -%}
{%- set last = (this.attributes or {}).get('last_triggered') -%}
{%- set last = as_datetime(last, none) if last is string else last -%}
{{ this.state != 'on' and (last is none or (now() - last).total_seconds() > 120) }}
{%- endif -%}
""".strip()


def _template(expression):
    return {'condition': 'template', 'value_template': '{{ ' + expression + ' }}'}


def _tv(room, source, remote):
    wanted = "states('%s') in (%s if desired == 'off' else %s)" % (source, OFF, ON)
    # Only a report that arrived after this request started can confirm power.
    confirmed = wanted + ' and states.%s.last_reported >= as_datetime(started)' % source
    bit = "(128 if desired == 'on' else 256)"
    audit = {'room': room, 'request_id': '{{ request_id }}', 'desired': '{{ desired }}'}
    primary = {
        'if': [_template("states('%s') not in ['unknown','unavailable'] and state_attr('%s','supported_features')|int(0)|bitwise_and(%s) != 0" % (source, source, bit))],
        'then': [{'action': 'media_player.turn_{{ desired }}', 'target': {'entity_id': source}, 'continue_on_error': True}]}
    attempt = [primary]
    if remote:
        # One discrete KEY_POWEROFF at most across all screens (FIRST_REQUEST): third attempt, at least 16 s after the first explicit off, and
        # only while the cloud and the local integration (polled every ~10 s) both still say the TV is on.
        # A set that is already shutting down has had time to report, so a toggle-like key cannot wake it.
        attempt = [{'choose': [{
            'conditions': [_template("repeat.index == 3 and first_request and desired == 'off' and states('%s') in %s and states('%s') == 'on'" % (source, ON, remote))],
            'sequence': [{'action': 'remote.send_command', 'target': {'entity_id': remote},
                          'data': {'command': 'KEY_POWEROFF', 'num_repeats': 1}, 'continue_on_error': True}]}],
            'default': [primary]}]
    outcome = "{{ 'confirmed' if (" + confirmed + ") else 'already_reported' if already and (" + wanted + ") else 'failed' }}"
    return {
        'alias': 'HORUS ' + room.title() + ' verified TV power',
        'description': 'Explicit power only; latest request cancels prior retries; bounded 60 second verification window.',
        'mode': 'restart', 'max_exceeded': 'silent',
        'trace': {'stored_traces': 20},
        'fields': {'request_id': {'required': True, 'selector': {'text': {}}},
                   'desired': {'required': True, 'selector': {'select': {'options': ['on', 'off']}}}},
        'sequence': [
            _template("desired in ['on','off']"),
            {'variables': {'started': '{{ now().isoformat() }}', **({'first_request': FIRST_REQUEST} if remote else {})}},
            # A TV already in the requested state sends no newer report: send the explicit command
            # twice at most, then say so, instead of retrying for a minute and reporting a failure.
            {'variables': {'already': '{{ ' + wanted + ' }}'}},
            {'repeat': {
                'while': [
                    _template("(now()-as_datetime(started)).total_seconds() < 60 and repeat.index <= 6 and not (already and repeat.index > 2)"),
                    _template('not (' + confirmed + ')'),
                ],
                'sequence': [
                    {'event': 'horus_tv_command_audit', 'event_data': {**audit, 'outcome': 'attempt', 'attempt': '{{ repeat.index }}'}},
                    *attempt,
                    {'wait_template': '{{ ' + confirmed + ' }}', 'timeout': {'seconds': '{{ [5+repeat.index*2, [0, 60-(now()-as_datetime(started)).total_seconds()]|max]|min }}'}, 'continue_on_timeout': True},
                ]}},
            {'variables': {'result': outcome}},
            {'event': 'horus_tv_command_audit', 'event_data': {**audit, 'outcome': '{{ result }}'}},
            {'variables': {'receipt': {'request_id': '{{ request_id }}', 'desired': '{{ desired }}', 'outcome': '{{ result }}'}}},
            {'stop': 'Power verification complete', 'response_variable': 'receipt'},
        ],
    }


def _ac(room, entity):
    conditions = [_template(
        "states('E') == expected_mode and expected_mode not in ['off','unknown','unavailable','heat_cool'] "
        "and state_attr('E','temperature') == expected and temperature is number "
        "and temperature >= [60,state_attr('E','min_temp')|float(60)]|max "
        "and temperature <= [90,state_attr('E','max_temp')|float(90)]|min".replace("'E'", "'" + entity + "'"))]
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
                   for key in ('temperature', 'expected', 'expected_mode')},
        'sequence': [
            rejected,
            {'choose': [{'conditions': conditions, 'sequence': [
                {'action': 'climate.set_temperature', 'target': {'entity_id': entity}, 'data': {'temperature': '{{ temperature }}'}},
                {'variables': {'receipt': {'outcome': 'submitted', 'temperature': '{{ temperature }}'}}}]}],
             'default': [rejected]},
            {'stop': 'Setpoint request processed', 'response_variable': 'receipt'}]}


def presets():
    result = {'horus_' + room + '_tv_power': _tv(room, *entities) for room, entities in TVS.items()}
    result.update({'horus_ac_' + room + '_set': _ac(room, entity) for room, entity in ACS.items()})
    return result
