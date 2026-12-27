"""Living room On also brings up the Apple TV home screen (H-028).

One script is replaced, horus_living_remote_power, and one is added. Same fields and answers, so the dashboard does not change.

  TV off                      wakes the TV and the Apple TV together and goes to the home screen, also when the Apple TV was
                              awake with something paused
  TV on, Apple TV playing     nothing is sent to the Apple TV
  TV on, nothing playing      goes to the home screen
  Off                         as before, and a home request that is still waiting is dropped
"""
import copy

from living_remote_presets import ASLEEP, ATV, ATV_REMOTE, POWER, TURNING_OFF, UNKNOWN, WAKE, _detached, _if
from tv_local_presets import LIVING, ON, replaced as local_replaced

HOME = 'horus_living_atv_home'


def created():
    return {HOME: {
        'alias': 'HORUS Living room Apple TV home screen', 'mode': 'restart', 'max_exceeded': 'silent',
        'description': 'Waits until the Apple TV is awake, then goes to its home screen. Called by the living-room power script only.',
        'sequence': [
            {'wait_template': "{{ states('%s') not in %s }}" % (ATV, UNKNOWN), 'timeout': {'seconds': 20}, 'continue_on_timeout': False},
            {'if': [_if('woken | default(false)')], 'then': [{'delay': {'milliseconds': 1200}}]},
            # Off was pressed on another screen meanwhile: a key press would wake it all again.
            {'condition': 'not', 'conditions': [{'condition': 'template', 'value_template': TURNING_OFF}]},
            # Holding Back always goes to the home screen. The TV button can open the Apple TV app instead, depending on a setting,
            # and a second press does something else again.
            {'action': 'remote.send_command', 'target': {'entity_id': ATV_REMOTE}, 'data': {'command': 'menu', 'hold_secs': 1}, 'continue_on_error': True}]}}


def replaced():
    document = copy.deepcopy(local_replaced()[POWER])
    document['description'] = 'On wakes the TV and the Apple TV and shows its home screen, unless something is playing. Off sleeps both. Runs the verified TV power request.'
    allowed, before, choose, *rest = document['sequence']
    on = "states('%s') in %s" % (LIVING, ON)
    before['variables'].update({
        'asleep': "{{ states('%s') in %s }}" % (ATV, ASLEEP),
        # Requests to open Home or an app (horus_living_open) go there themselves.
        'home': "{{ desired == 'on' and not (request_id | string).startswith('open-') and not (%s and states('%s') in ['playing','buffering']) }}" % (on, ATV)})
    # Also when it is awake but the TV is off: waking an Apple TV that is awake does nothing to what it plays.
    choose['choose'][0] = {'conditions': [_if("desired == 'on' and (asleep or home and not %s)" % on)], 'sequence': _detached(WAKE)}
    drop = {'if': [_if("desired == 'off'")], 'then': [{'action': 'script.turn_off', 'target': {'entity_id': 'script.' + HOME}}]}
    show = {'if': [_if('home')], 'then': [{'action': 'script.turn_on', 'target': {'entity_id': 'script.' + HOME}, 'data': {'variables': {'woken': '{{ asleep }}'}}}]}
    document['sequence'] = [allowed, before, drop, choose, show, *rest]
    return {POWER: document}


def presets():
    return {**created(), **replaced()}
