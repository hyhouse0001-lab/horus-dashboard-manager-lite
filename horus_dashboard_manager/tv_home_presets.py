"""Living room On also brings up the Apple TV home screen (H-028).

Two scripts are replaced, horus_living_remote_power and horus_living_open, and two are added. Same fields and answers, so the
dashboard does not change.

  TV off                      wakes the TV and the Apple TV together and goes to the home screen, also when the Apple TV was
                              awake with something paused
  TV on, Apple TV playing     nothing is sent to the Apple TV
  TV on, nothing playing      goes to the home screen
  Off                         as before; a home request that is still waiting is dropped, a key that is down is let go first
  Home or an app opened       as before, and it wins over a home request of On, whichever was pressed first
"""
import copy

from living_remote_presets import ASLEEP, ATV, ATV_REMOTE, OPEN, POWER, UNKNOWN, WAKE, _detached, _if
from tv_local_presets import LIVING, OFF, _at, replaced as local_replaced

HOME, KEY = 'horus_living_atv_home', 'horus_living_atv_home_key'
# Home Assistant hears from the TV every 10 seconds. For this long after an app was opened, or the home screen shown, an "off"
# may be older than that.
RECENT = 30


def _run(script, **variables):
    return {'action': 'script.turn_on', 'target': {'entity_id': 'script.' + script}, **({'data': {'variables': variables}} if variables else {})}


def _let_go():
    """Drop a home request that waits, then wait for a key that is down: it must not be cut off, nor overlap another command."""
    return [{'action': 'script.turn_off', 'target': {'entity_id': 'script.' + HOME}},
            {'wait_template': "{{ is_state('script.%s', 'off') }}" % KEY, 'timeout': {'seconds': 3}, 'continue_on_timeout': True}]


def created():
    return {
        KEY: {
            'alias': 'HORUS Living room Apple TV home key', 'mode': 'single', 'max_exceeded': 'silent',
            'description': 'Holds Back for a second, which goes to the home screen. Never stopped halfway: the key would stay down.',
            # The TV button can open the Apple TV app instead, depending on a setting, and a second press does something else again.
            'sequence': [{'action': 'remote.send_command', 'target': {'entity_id': ATV_REMOTE}, 'data': {'command': 'menu', 'hold_secs': 1}, 'continue_on_error': True}]},
        HOME: {
            'alias': 'HORUS Living room Apple TV home screen', 'mode': 'restart', 'max_exceeded': 'silent',
            'description': 'Waits until the Apple TV is awake, then goes to its home screen. Called by the living-room power script only.',
            'sequence': [
                # Just sent to sleep: Home Assistant still shows it awake for a moment.
                {'if': [_if('slept | default(false)')], 'then': [{'delay': {'milliseconds': 3000}}]},
                {'wait_template': "{{ states('%s') not in %s }}" % (ATV, UNKNOWN), 'timeout': {'seconds': 20}, 'continue_on_timeout': False},
                {'if': [_if('woken | default(false)')], 'then': [{'delay': {'milliseconds': 1200}}]},
                _run(KEY)]}}


def replaced():
    released = local_replaced()
    power, opening = copy.deepcopy(released[POWER]), copy.deepcopy(released[OPEN])

    power['description'] = 'On wakes the TV and the Apple TV and shows its home screen, unless something is playing. Off sleeps both. Runs the verified TV power request.'
    allowed, before, choose, *rest = power['sequence']
    def recent(script): return 'now().timestamp() - %s < %s' % (_at(script), RECENT)
    # Playing counts as unwatched only when the TV itself says it is off, and not from before a recent home screen.
    playing = "states('%s') in ['playing','buffering']" % ATV
    unwatched = "(states('%s') in %s and not %s)" % (LIVING, OFF, recent(KEY))
    before['variables'].update({
        'asleep': "{{ states('%s') in %s }}" % (ATV, ASLEEP),
        # Requests of horus_living_open go to Home or the app themselves, and so does one that ran a moment ago.
        'home': "{{ desired == 'on' and not (request_id | string).startswith('open-') and not is_state('script.%s','on') and not %s and (not %s or %s) }}" % (OPEN, recent(OPEN), playing, unwatched)})
    # Also when it is awake but the TV is off: waking an Apple TV that is awake does nothing to what it plays.
    choose['choose'][0] = {'conditions': [_if("desired == 'on' and (asleep or slept_recently or (home and states('%s') in %s))" % (LIVING, OFF))], 'sequence': _detached(WAKE)}
    show = {'if': [_if('home')], 'then': [_run(HOME, woken='{{ asleep or slept_recently }}', slept='{{ slept_recently }}')]}
    power['sequence'] = [allowed, before, {'if': [_if("desired == 'off'")], 'then': _let_go()}, choose, show, *rest]

    # Right after its own check of the request, so nothing of On is left when it opens something.
    opening['sequence'][1:1] = _let_go()
    return {POWER: power, OPEN: opening}


def presets():
    return {**created(), **replaced()}
