"""On, for every AC, is Cool at 70 degrees Fahrenheit (H-032). One script, called by the dashboard with the AC.

The integration's own Cool command sends power first, then the mode, then the number from before the AC was off. 70 follows
in the same run, in Home Assistant, so a phone that is locked right after the press changes nothing.
"""
from ac_verified_presets import ACS

COOL_ON, TARGET_F = 'horus_ac_cool_on', 70
HERU, NURSERY = ACS['heru_room'], 'sensor.horus_nursery_transition'


def _if(expression):
    return {'condition': 'template', 'value_template': '{{ ' + expression + ' }}'}


def _unless(expression, why):
    """Home Assistant logs this and tells the caller nothing: the dashboard sees that the AC did not follow."""
    return {'if': [_if(expression)], 'then': [{'stop': why, 'error': True}]}


# As in the setpoint scripts: Heru's routine owns his AC while it is setting it, and its own number stays.
ROUTINE = ("ac == '" + HERU + "' and (is_state('" + NURSERY + "', 'in_progress') or "
           "((state_attr('" + NURSERY + "', 'steps') or {}).get('ac') or {}).get('outcome') in ['pending', 'in_progress'])")


def created():
    return {COOL_ON: {
        'alias': 'HORUS AC on, Cool at ' + str(TARGET_F), 'mode': 'parallel', 'max': 10,
        'description': 'Switches one AC on in Cool at ' + str(TARGET_F) + ' degrees. Called by the On button of the dashboard.',
        'fields': {'entity_id': {'required': True, 'selector': {'entity': {'domain': 'climate'}}}},
        'sequence': [
            {'variables': {'ac': "{{ entity_id if entity_id is defined and entity_id is string else '' }}"}},
            _unless('ac not in ' + repr(sorted(ACS.values())), 'Not one of the five ACs'),
            _unless(ROUTINE, 'The nursery routine is setting this AC'),
            {'action': 'climate.set_hvac_mode', 'target': {'entity_id': '{{ ac }}'}, 'data': {'hvac_mode': 'cool'}},
            # Switched off, or given another mode, or taken over by the routine meanwhile: that stays.
            _unless("not is_state(ac, 'cool') or (" + ROUTINE + ')', 'The AC was changed meanwhile'),
            # So that the setpoint scripts know which report to wait for. They need horus_ac_read as well.
            {'action': 'horus_ac_read.record', 'data': {'entity_id': '{{ ac }}', 'temperature': TARGET_F}, 'response_variable': 'recorded', 'continue_on_error': True},
            {'action': 'climate.set_temperature', 'target': {'entity_id': '{{ ac }}'}, 'data': {'temperature': TARGET_F}}]}}
