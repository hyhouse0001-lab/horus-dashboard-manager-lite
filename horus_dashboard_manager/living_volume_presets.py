"""Living-room Volume from the level the Apple TV reports (H-010). Replaces one script of living_remote_presets.

The HomePods report no level while they play the TV's sound, so the released script sent nothing. The Apple TV does report one, and
setting it changes what the room hears (tried with the owner on 2026-12-27). The HomePods are only used while it sleeps, as before.
Byte-identical in horus-home-os (homeassistant_packages/) and horus-dashboard-manager-lite.
"""
from living_remote_presets import ATV, PLAN, PODS, SETTLED, UNKNOWN, VOLUME

FINDER, SENSOR = 'horus_living_volume.find', 'sensor.horus_living_volume'

# The component's answer counts first: it waits for a search that is running, and its 0 is one the Apple TV reported.
# In the state itself 0 and missing both mean "not reported".
LEVEL = """
{%- set v = state_attr('""" + ATV + """', 'volume_level') -%}
{%- if found is defined and found.found | default(false) and found.level is number -%}{{ found.level }}
{%- elif v is number and 0 < v <= 1 -%}{{ v * 100 }}
{%- else -%}{{ none }}{%- endif -%}
""".strip()

# One unit per press, 1 to 100. From 0 or 1, down stays where it is.
STEP = """
{%- if level is not number -%}{{ [] }}
{%- else -%}
{%- set now_pct = level | round(0) | int -%}
{%- set to = now_pct if steps < 0 and now_pct <= 1 else [1, [100, now_pct + steps | int] | min] | max -%}
{{ [{'id': '""" + ATV + """', 'from': now_pct, 'to': to}] }}
{%- endif -%}
""".strip()


def _if(expression):
    return {'condition': 'template', 'value_template': '{{ ' + expression + ' }}'}


def _reply(outcome):
    return {'variables': {'receipt': {'outcome': outcome}}}


def replaced():
    return {VOLUME: {
        'alias': 'HORUS Living room relative volume', 'mode': 'queued', 'max': 10, 'max_exceeded': 'silent',
        'description': 'One-unit steps from the level the Apple TV reports now. Not reported yet: horus_living_volume finds it first. '
                       'While the Apple TV sleeps, from the level each HomePod reports. Never from a guess.',
        'fields': {'steps': {'required': True, 'selector': {'number': {'min': -10, 'max': 10, 'step': 1}}}},
        'sequence': [
            _if('steps is number and -10 <= steps <= 10 and steps != 0'),
            {'variables': {'awake': "{{ states('%s') not in %s }}" % (ATV, UNKNOWN), 'pods': PODS}},
            {'variables': {'finder': "{{ states('%s') == 'ready' }}" % SENSOR}},
            {'if': [_if('awake and finder')], 'then': [{'action': FINDER, 'response_variable': 'found', 'continue_on_error': True}]},
            {'variables': {'level': LEVEL}},
            {'if': [_if('awake')], 'then': [{'variables': {'plan': STEP}}], 'else': [{'variables': {'plan': PLAN}}]},
            _reply("{{ ('unconfirmed' if awake and finder else 'unreported') if not plan "
                   "else 'changed' if plan | map(attribute='from') | list != plan | map(attribute='to') | list else 'limit' }}"),
            {'if': [_if('plan | count > 0')],
             'then': [
                 # Absolute and sent once, never retried.
                 {'repeat': {'for_each': '{{ plan }}', 'sequence': [
                     {'if': [_if("repeat.item['from'] != repeat.item['to']")],
                      'then': [{'action': 'media_player.volume_set', 'target': {'entity_id': '{{ repeat.item.id }}'},
                                'data': {'volume_level': "{{ repeat.item['to'] / 100 }}"}, 'continue_on_error': True}]}]}},
                 # The next queued request must start from the new level, not from the one before this change.
                 {'if': [_if("receipt.outcome == 'changed'")],
                  'then': [{'wait_template': SETTLED, 'timeout': {'seconds': 4}, 'continue_on_timeout': True},
                           {'if': [_if('not wait.completed')], 'then': [_reply('unconfirmed')]}]}]},
            {'stop': 'Volume request processed', 'response_variable': 'receipt'}]}}
