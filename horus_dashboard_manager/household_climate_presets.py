"""Home, Sleep and Away as household heating modes (issue #112).

Two helpers keep what was asked and whether the thermostat confirmed it, two scripts do the work. A mode is only ever set by a press:
no schedule, no presence, and nothing is sent again after the thermostat was changed by hand.
Byte-identical in horus-home-os (homeassistant_packages/) and horus-dashboard-manager-lite.
"""

NEST = 'climate.nest_learning_thermostat_4th_gen'
SLEEPING = 'input_boolean.horus_household_sleeping'
MODES = {'Home': 70, 'Sleep': 65, 'Away': 55}
MODE, STATUS = 'input_select.horus_household_mode', 'input_select.horus_household_mode_status'
APPLY, SEND = 'horus_household_mode', 'horus_household_mode_send'
# No 'initial': Home Assistant restores the last choice after a restart. The first option is the one a new helper starts with.
HELPERS = {
    'horus_household_mode': {'name': 'HORUS Household Mode', 'icon': 'mdi:home-thermometer', 'options': ['Not set', *MODES]},
    'horus_household_mode_status': {'name': 'HORUS Household Mode Status', 'icon': 'mdi:thermostat-auto',
                                    'options': ['Not set', 'Applying', 'Applied', 'Changed by hand', 'Not confirmed']}}
ATTEMPTS, BACK_ONLINE, ANSWER, HOLD, REPORT = 3, 10, 12, 2, 8        # attempts, then seconds

NOW = "state_attr('" + NEST + "', 'temperature')"
REACHED = "(is_state('" + NEST + "', 'heat') and " + NOW + " is number and (" + NOW + " - target) | abs < 0.5)"
IDLE = "is_state('script." + SEND + "', 'off')"
HEAT = "is_state('" + NEST + "', 'heat')"
# Heat switched off after it was on, or a number that is neither the old one nor any preset: somebody used the thermostat meanwhile, and that counts.
# A preset can be the late report of the press before this one.
BY_HAND = ("((heated and is_state('" + NEST + "', 'off')) or (" + NOW + " is number and " + NOW + " | round(0) not in "
           + str(sorted(MODES.values())) + " and (before is not number or (" + NOW + " - before) | abs >= 0.5)))")


def _if(expression):
    return {'condition': 'template', 'value_template': '{{ ' + expression + ' }}'}


def _wait(expression, seconds):
    return {'wait_template': '{{ ' + expression + ' }}', 'timeout': {'seconds': seconds}, 'continue_on_timeout': True}


def _select(entity, option):
    return {'action': 'input_select.select_option', 'target': {'entity_id': entity}, 'data': {'option': option}}


def _finish(status):
    return [_select(STATUS, status), {'stop': status, 'response_variable': 'receipt'}]


def _apply():
    return {
        'alias': 'HORUS Household mode', 'mode': 'restart',
        'description': 'Home 70, Sleep 65, Away 55 degrees, always Heat. Called by the dashboard. The latest press wins; '
                       'Applied only after the thermostat reported it.',
        'fields': {'mode': {'required': True, 'selector': {'select': {'options': list(MODES)}}}},
        'sequence': [
            {'if': [_if('mode is not defined or mode not in ' + str(list(MODES)))], 'then': [{'stop': 'Not a household mode', 'error': True}]},
            {'variables': {
                'target': '{{ ' + str(MODES) + '[mode] }}', 'before': '{{ ' + NOW + ' }}', 'heated': '{{ ' + HEAT + ' }}',
                # Only then is the state it shows not the one from before a command that is still on its way.
                'settled': "{{ states('" + STATUS + "') in ['Applied', 'Changed by hand'] and " + IDLE + ' }}',
                'outcome': '', 'receipt': {'outcome': 'applied'}}},
            _select(STATUS, 'Applying'),
            _select(MODE, '{{ mode }}'),
            # What the Sleep and Awake buttons did until now. First, because it does not depend on the thermostat.
            {'action': "input_boolean.turn_{{ 'on' if mode == 'Sleep' else 'off' }}", 'target': {'entity_id': SLEEPING}, 'continue_on_error': True},
            # Already so? Plus, minus, Heat or Off may have been pressed just before, and the thermostat not have reported it yet.
            {'if': [_if('settled and ' + REACHED)], 'then': [
                {'delay': {'seconds': HOLD}},
                {'if': [_if(REACHED)], 'then': _finish('Applied')},
                {'variables': {'before': '{{ ' + NOW + ' }}', 'heated': '{{ ' + HEAT + ' }}'}}]},
            {'repeat': {'sequence': [
                _wait("states('" + NEST + "') not in ['unavailable', 'unknown']", BACK_ONLINE),
                # Started on its own: a newer press ends this script, never a command halfway.
                {'action': 'script.turn_on', 'target': {'entity_id': 'script.' + SEND}},
                _wait(HEAT + ' or ' + BY_HAND, REPORT),
                {'variables': {'heated': '{{ heated or ' + HEAT + ' }}'}},
                _wait('(' + REACHED + ' and ' + IDLE + ') or ' + BY_HAND, ANSWER),
                {'delay': {'seconds': HOLD}},          # a late report of an older command shows up now
                {'variables': {'outcome': "{{ 'applied' if " + REACHED + ' and ' + IDLE + " else 'by_hand' if " + BY_HAND + " else '' }}"}}],
                'until': [_if("outcome != '' or repeat.index >= " + str(ATTEMPTS))]}},
            {'variables': {'receipt': {'outcome': "{{ outcome or 'not_confirmed' }}"}}},
            {'choose': [{'conditions': [_if("outcome == 'applied'")], 'sequence': _finish('Applied')},
                        {'conditions': [_if("outcome == 'by_hand'")], 'sequence': _finish('Changed by hand')}],
             'default': _finish('Not confirmed')}]}


def _send():
    """One command at a time, for the mode that is selected when its turn comes. So an older press can never be the last one sent."""
    return {
        'alias': 'HORUS Household mode command', 'mode': 'queued', 'max': 2, 'max_exceeded': 'silent',
        'description': 'One thermostat command for the selected household mode. Called by HORUS Household mode only.',
        'sequence': [
            {'variables': {'wanted': "{{ states('" + MODE + "') }}"}},
            _if('wanted in ' + str(list(MODES))),
            {'variables': {'target': '{{ ' + str(MODES) + '[wanted] }}'}},
            # The numbers are Fahrenheit: outside the range the thermostat reports, for example in Celsius, nothing is sent.
            _if("(state_attr('" + NEST + "', 'min_temp') | float(999)) <= target <= (state_attr('" + NEST + "', 'max_temp') | float(-999))"),
            {'action': 'climate.set_temperature', 'target': {'entity_id': NEST}, 'data': {'hvac_mode': 'heat', 'temperature': '{{ target }}'},
             'continue_on_error': True},
            _wait(REACHED + " or not is_state('" + MODE + "', wanted)", REPORT)]}


def created():
    return {SEND: _send(), APPLY: _apply()}        # the one that is called first
