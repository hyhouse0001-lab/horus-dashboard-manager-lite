"""TV power over the home network, without SmartThings.

SmartThings needs a paid plan since December 15, 2026. Without it both TV power scripts send nothing and fail after a minute.
Same script IDs, fields and answers as before, so the dashboard does not change.

Off   the Samsung TV integration, on the home network. Its command is the power key, which TOGGLES: it is sent only when the
      TV itself has just reported "on", never on an old report and never twice for one.
On    Wake-on-LAN to the TV's own network addresses, which can never switch a TV off, and for the living room also the Apple
      TV over HDMI (living_remote_presets.py). The addresses are read from Home Assistant at that moment; none is stored here.
"""
import copy

from living_remote_presets import OPEN, POWER, TV as CLOUD_TV, presets as remote_presets

ON = "['on','idle','playing','paused','buffering']"
OFF = "['off','standby']"
WAKE_ACTION = 'wake_on_lan.send_magic_packet'
# After its power key the Samsung TV integration answers "off" by itself for 20 s, whatever the TV does. Only a later report counts.
BLIND = 22
# The Apple TV going to sleep can switch the TV off over HDMI. Look again after this long, or the key would switch it back on.
HDMI = 15
# A TV that was just woken may still report off. An "off" request waits this long for it instead of being fooled.
WAKING = 30
# A key pressed later than this in the minute could no longer be confirmed.
LAST_KEY = 34
APPLE_SLEEP = 'horus_living_atv_sleep'
LIVING = 'media_player.living_room_the_tv_in_the_living_room_5'         # Samsung TV integration, on the home network
LIVING_SEEN = 'remote.living_room_the_tv_in_the_living_room_3'          # its remote: see `seen` below
BEDROOM = 'media_player.bedroom_the_tv_in_my_bedroom_2'                 # network media player: available only while the TV is on
# `tv` takes the commands. `seen` says on or off: the remote of the same integration, which is written only when the TV was
# really asked. The media player is also rewritten, unchanged, by update_entity calls and volume events, so the time of its
# last report proves nothing.
# The bedroom TV has no Samsung TV integration yet. Once it is paired it is found by the network address both share.
FIND = """
{%- set ns = namespace(tv='BED') -%}
{%- set mine = (device_attr('BED', 'connections') or []) | map(attribute=1) | list -%}
{%- for id in integration_entities('samsungtv') if id.startswith('DOMAIN.') -%}
{%- if (device_attr(id, 'connections') or []) | map(attribute=1) | select('in', mine) | list -%}{%- set ns.tv = id -%}{%- endif -%}
{%- endfor -%}
{{ ns.tv }}
""".strip().replace('BED', BEDROOM)
TVS = {
    # room: (template of `tv`, template of `seen`, device whose network addresses are woken)
    'living': (LIVING, LIVING_SEEN, LIVING),
    'bedroom': (FIND.replace('DOMAIN', 'media_player'), FIND.replace('DOMAIN', 'remote'), BEDROOM),
}


def _if(expression):
    return {'condition': 'template', 'value_template': '{{ ' + expression + ' }}'}


def _at(script):
    """When that script last started, in seconds; 0 if never."""
    return "(as_timestamp(state_attr('script.%s','last_triggered'), 0))" % script


def wake_id(room): return 'horus_' + room + '_tv_wake'
def key_id(room): return 'horus_' + room + '_tv_off_key'


def _wake(room, device):
    return {
        'alias': 'HORUS ' + room.title() + ' TV wake', 'mode': 'single', 'max_exceeded': 'silent',
        'description': 'Wake-on-LAN to this TV. It can only switch a TV on. Called by the TV power script.',
        'sequence': [{'repeat': {
            'for_each': "{{ (device_attr('" + device + "','connections') or []) | selectattr(0,'eq','mac') | map(attribute=1) | list }}",
            'sequence': [{'variables': {'mac': '{{ repeat.item }}'}}, {'repeat': {'count': 3, 'sequence': [
                {'action': WAKE_ACTION, 'data': {'mac': '{{ mac }}'}, 'continue_on_error': True},
                {'delay': {'milliseconds': 150}}]}}]}}]}


def _key(room, tv, seen):
    return {
        'alias': 'HORUS ' + room.title() + ' TV off key', 'mode': 'single', 'max_exceeded': 'silent',
        'description': 'One power key press, only while the TV reports that it is on. Called by the TV power script.',
        'sequence': [{'variables': {'tv': tv, 'seen': seen}},
                     _if("seen != tv and states(seen) == 'on'"),
                     {'action': 'media_player.turn_off', 'target': {'entity_id': '{{ tv }}'}, 'continue_on_error': True}]}


def _power(room, tv, seen):
    wake, key = wake_id(room), key_id(room)
    audit = {'room': room, 'request_id': '{{ request_id }}', 'desired': '{{ desired }}'}
    paired = "seen in integration_entities('samsungtv')"
    is_on, is_off, seconds = 'states(seen) in ' + ON, 'states(seen) in ' + OFF, 'now().timestamp()'
    # "Fresh": the TV said it after this request, after the integration's own "off", and after the Apple TV had time to act.
    after = [_at(key) + ' + %s' % BLIND] + ([_at(APPLE_SLEEP) + ' + %s' % HDMI] if room == 'living' else [])
    def newer(than): return "(states[seen] is not none and as_timestamp(states[seen].last_reported) > [" + ', '.join(than) + "] | max)"
    fresh = newer(['as_timestamp(started)', *after])
    # On: an "on" from before a recent off proves nothing. Without a recent off it is believed as it stands.
    is_done = "((%s and " % is_on + newer(['0', *after]) + ") if desired == 'on' else (%s and %s and %s - %s > %s))" % (is_off, fresh, seconds, _at(wake), WAKING)
    left = "[0.1, 58 - (now() - as_datetime(started)).total_seconds()] | max"

    def attempt(script):
        return [{'event': 'horus_tv_command_audit', 'event_data': {**audit, 'outcome': 'attempt', 'attempt': '{{ repeat.index }}'}},
                {'action': 'script.turn_on', 'target': {'entity_id': 'script.' + script}}]
    ask = {'action': 'homeassistant.update_entity', 'data': {'entity_id': ['{{ tv }}']}, 'continue_on_error': True}
    return {
        'alias': 'HORUS ' + room.title() + ' verified TV power',
        'description': 'Over the home network. Latest request wins; at most one minute; answers only what the TV reported.',
        'mode': 'restart', 'max_exceeded': 'silent', 'trace': {'stored_traces': 20},
        'fields': {'request_id': {'required': True, 'selector': {'text': {}}},
                   'desired': {'required': True, 'selector': {'select': {'options': ['on', 'off']}}}},
        'sequence': [
            _if("desired in ['on','off']"),
            {'variables': {'started': '{{ now().isoformat() }}', 'tv': tv, 'seen': seen}},
            {'variables': {'already': "{{ " + is_done + " if desired == 'on' else " + is_off + " }}"}},
            # A bedroom TV that is not paired cannot be switched off from here: say so at once.
            {'if': [_if("desired == 'on' or " + paired)], 'then': [{'repeat': {
                'while': [_if('(now() - as_datetime(started)).total_seconds() < 56'), _if('repeat.index == 1 or not ' + is_done)],
                'sequence': [
                    {'choose': [
                        # Waking a TV that is on does nothing, so the first round always sends it: its report may be old.
                        {'conditions': [_if("desired == 'on'")], 'sequence': attempt(wake)},
                        {'conditions': [_if(is_on + ' and ' + fresh + ' and (now() - as_datetime(started)).total_seconds() < %s' % LAST_KEY)], 'sequence': attempt(key)}],
                     # Off, and the last report is too old to act on: ask the TV, at most every 5 seconds.
                     'default': [{'if': [_if('repeat.index % 5 == 1 and not ' + fresh)], 'then': [ask]}]},
                    {'wait_template': '{{ ' + is_done + ' }}', 'continue_on_timeout': True,
                     'timeout': {'seconds': "{{ [8 if desired == 'on' else 1, " + left + "] | min }}"}}]}}]},
            {'variables': {'result': "{{ 'failed' if not " + is_done + " else 'already_reported' if already and " + _at(key) + " < as_timestamp(started) else 'confirmed' }}"}},
            {'event': 'horus_tv_command_audit', 'event_data': {**audit, 'outcome': '{{ result }}'}},
            {'variables': {'receipt': {'request_id': '{{ request_id }}', 'desired': '{{ desired }}', 'outcome': '{{ result }}'}}},
            {'stop': 'Power verification complete', 'response_variable': 'receipt'}]}


def _swap(node):
    """The released living-room scripts, asking the TV on the home network instead of SmartThings. Nothing else changes."""
    if isinstance(node, dict): return {k: _swap(v) for k, v in node.items()}
    if isinstance(node, list): return [_swap(v) for v in node]
    return node.replace("'" + CLOUD_TV + "'", "'" + LIVING + "'") if isinstance(node, str) else node


def created():
    result = {}
    for room, (tv, seen, device) in TVS.items():
        result[wake_id(room)], result[key_id(room)] = _wake(room, device), _key(room, tv, seen)
    return result


def replaced():
    result = {'horus_' + room + '_tv_power': _power(room, tv, seen) for room, (tv, seen, _device) in TVS.items()}
    released = copy.deepcopy(remote_presets())
    result.update({name: _swap(released[name]) for name in (POWER, OPEN)})
    return result


def presets():
    return {**created(), **replaced()}
