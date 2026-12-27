"""The On and Off buttons of the five ACs (H-032). On, for every AC, is Cool at 70 degrees Fahrenheit.

One script per AC, because a new press must stop the run of the one before: Off right after On ends the commands of On that
were not sent yet, and is the last one. All of it runs in Home Assistant, so a phone locked right after the press changes nothing.
"""
from ac_verified_presets import ACS

TARGET_F = 70
NURSERY = 'sensor.horus_nursery_transition'
SCRIPTS = {'horus_ac_' + room + '_power': entity for room, entity in ACS.items()}


def _if(expression):
    return {'condition': 'template', 'value_template': '{{ ' + expression + ' }}'}


def _unless(expression, why):
    """Home Assistant logs this and tells the caller nothing: the dashboard sees that the AC did not follow."""
    return {'if': [_if(expression)], 'then': [{'stop': why, 'error': True}]}


# As in the setpoint scripts: Heru's routine owns his AC while it is setting it, and its own number stays.
ROUTINE = ("(is_state('" + NURSERY + "', 'in_progress') or "
           "((state_attr('" + NURSERY + "', 'steps') or {}).get('ac') or {}).get('outcome') in ['pending', 'in_progress'])")


def _script(room, entity):
    def ac(service, **data):
        return {'action': 'climate.' + service, 'target': {'entity_id': entity}, 'data': data}
    routine = [_unless(ROUTINE, 'The nursery routine is setting this AC')] if room == 'heru_room' else []
    return {
        'alias': 'HORUS ' + room + ' AC on or off', 'mode': 'restart',
        'description': 'On: Cool at ' + str(TARGET_F) + ' degrees. Called by the power button of the dashboard. A new press ends the one before.',
        'fields': {'desired': {'required': True, 'selector': {'select': {'options': ['on', 'off']}}}},
        'sequence': [
            _unless("desired is not defined or desired not in ['on', 'off']", 'Neither on nor off'),
            {'if': [_if("desired == 'off'")], 'then': [ac('set_hvac_mode', hvac_mode='off')], 'else': [
                *routine,
                # The integration sends power first, then the mode, then the number from before the AC was off.
                ac('set_hvac_mode', hvac_mode='cool'),
                # Home Assistant heard of Off or another mode meanwhile, or the routine took over: that stays.
                _unless("not is_state('" + entity + "', 'cool')", 'The AC was changed meanwhile'),
                *routine,
                ac('set_temperature', temperature=TARGET_F),
                # So that the setpoint scripts know which report to wait for. Last: 70 does not depend on it.
                {'action': 'horus_ac_read.record', 'data': {'entity_id': entity, 'temperature': TARGET_F}, 'response_variable': 'recorded', 'continue_on_error': True}]}]}


def created():
    return {name: _script(name[len('horus_ac_'):-len('_power')], entity) for name, entity in SCRIPTS.items()}
