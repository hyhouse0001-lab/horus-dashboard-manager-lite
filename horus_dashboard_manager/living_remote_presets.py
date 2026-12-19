"""Living-room power, Home / app launch, relative volume, and the remote dismissal of the kiosk crying pop-up.

Six new fixed scripts and two text helpers, installed by the DBM remote-refinement release. The seven scripts
of the dashboard experience release are called, never changed.
Byte-identical in horus-home-os (homeassistant_packages/) and horus-dashboard-manager-lite.
"""

TV = 'media_player.living_room_the_tv_in_the_living_room_3'          # Samsung, power reports
ATV = 'media_player.living_room_the_tv_in_the_living_room'           # Apple TV
ATV_REMOTE = 'remote.living_room_the_tv_in_the_living_room'
PODS = ['media_player.living_room_the_homepods_in_the_living_room', 'media_player.living_room_2_the_homepods_in_the_living_room']
VERIFIED_POWER = 'horus_living_tv_power'                             # installed by the release below this one
POWER, SLEEP, WAKE, OPEN, VOLUME, DISMISS = 'horus_living_remote_power', 'horus_living_atv_sleep', 'horus_living_atv_wake', 'horus_living_open', 'horus_living_volume', 'horus_kiosk_alert_dismiss'
APP_SCRIPTS = {'Netflix': 'script.horus_watch_netflix', 'Prime Video': 'script.horus_watch_prime', 'HBO Max': 'script.horus_watch_hbo'}
SOURCES = ['YouTube', 'Hulu', 'Tubi', 'Sling', 'FOX Sports', 'Pluto TV', 'Fubo', 'Peacock', 'FOX One', 'PBS KIDS', 'Disney+']
ASLEEP = "['off','standby']"
UNKNOWN = "['off','standby','unknown','unavailable']"

# Written only by the wall kiosk: "open|<event>" or "closed|<event>|<reason>". Written only by the dismiss script: "<event>".
ALERT_STATE, ALERT_REQUEST = 'input_text.horus_kiosk_crying_alert', 'input_text.horus_kiosk_crying_dismiss'
HELPERS = {'horus_kiosk_crying_alert': 'HORUS Kiosk Crying Alert', 'horus_kiosk_crying_dismiss': 'HORUS Kiosk Crying Dismiss'}

# pyatv sleeps an Apple TV with key presses (hold Home, Select), which would wake or operate it if repeated. Sleep and wake
# are scripts of their own, so their last_triggered say exactly when each was last sent.
LAST = """
{%- macro last(name) -%}
{%- set t = state_attr('script.' ~ name, 'last_triggered') -%}
{%- set t = as_datetime(t, none) if t is string else t -%}
{{ t.timestamp() if t is not none else 0 }}
{%- endmacro -%}
{%- set slept, woke = last('horus_living_atv_sleep') | float(0), last('horus_living_atv_wake') | float(0) -%}
""".strip()
SLEPT_RECENTLY = LAST + "{{ slept > woke and now().timestamp() - slept < 120 }}"
TURNING_OFF = LAST + "{{ is_state('script.horus_living_remote_power', 'on') and slept > woke and now().timestamp() - slept < 70 }}"

# Each HomePod steps from the level it reports itself. 0 is also what the Apple TV integration shows before a
# HomePod has reported anything (pyatv starts at 0.0), so 0, missing and unavailable are never used as a level.
PLAN = """
{%- set ns = namespace(rows=[]) -%}
{%- for id in pods -%}
{%- set v = state_attr(id, 'volume_level') -%}
{%- if states(id) not in ['unknown', 'unavailable'] and v is number and 0 < v <= 1 -%}
{%- set now_pct = (v * 100) | round(0) | int -%}
{%- set ns.rows = ns.rows + [{'id': id, 'from': now_pct, 'to': [1, [100, now_pct + steps | int] | min] | max}] -%}
{%- endif -%}
{%- endfor -%}
{{ ns.rows }}
""".strip()

SETTLED = """
{%- set ns = namespace(ok=true) -%}
{%- for row in plan -%}
{%- if ((state_attr(row.id, 'volume_level') | float(-1)) * 100 - row.to) | abs > 0.6 -%}{%- set ns.ok = false -%}{%- endif -%}
{%- endfor -%}
{{ ns.ok }}
""".strip()


def _if(expression):
    return {'condition': 'template', 'value_template': '{{ ' + expression + ' }}'}


def _send(command):
    return {'action': 'remote.send_command', 'target': {'entity_id': ATV_REMOTE}, 'data': {'command': command}}


def _detached(script):
    # Started on its own and waited for briefly: an Apple TV error or hang must never stop the TV power request.
    return [{'action': 'script.turn_on', 'target': {'entity_id': 'script.' + script}},
            {'wait_template': "{{ is_state('script.%s', 'off') }}" % script, 'timeout': {'seconds': 4}, 'continue_on_timeout': True}]


def _reply(outcome):
    return {'variables': {'receipt': {'outcome': outcome}}}


def _power():
    return {
        'alias': 'HORUS Living room TV and Apple TV power', 'mode': 'restart', 'max_exceeded': 'silent',
        'description': 'Wakes or sleeps the Apple TV only when needed, then runs the verified TV power request. Never navigates.',
        'fields': {'request_id': {'required': True, 'selector': {'text': {}}},
                   'desired': {'required': True, 'selector': {'select': {'options': ['on', 'off']}}}},
        'sequence': [
            _if("desired in ['on','off']"),
            {'variables': {'slept_recently': SLEPT_RECENTLY}},
            {'choose': [
                # An Apple TV that is already awake gets nothing, so playback and the open app are untouched.
                {'conditions': [_if("desired == 'on' and states('%s') in %s" % (ATV, ASLEEP))],
                 'sequence': _detached(WAKE)},
                # Before the TV: a key press after it is off could wake it again over HDMI. Not when the TV is already
                # off, because the Apple TV may then be playing music on its own.
                {'conditions': [_if("desired == 'off' and not slept_recently and states('%s') not in %s and states('%s') not in %s" % (ATV, UNKNOWN, TV, UNKNOWN))],
                 'sequence': _detached(SLEEP)}]},
            {'action': 'script.' + VERIFIED_POWER, 'data': {'desired': '{{ desired }}', 'request_id': '{{ request_id }}'}, 'response_variable': 'receipt'},
            {'stop': 'Power request processed', 'response_variable': 'receipt'}]}


def _atv(word, command):
    return {'alias': 'HORUS Living room Apple TV ' + word, 'mode': 'single', 'max_exceeded': 'silent',
            'description': 'One Apple TV ' + word + '. Called by the living-room power script only.', 'sequence': [{**_send(command), 'continue_on_error': True}]}


def _open():
    launch = [{'conditions': [_if("destination == 'Home'")], 'sequence': [_send('home')]}]
    launch += [{'conditions': [_if("destination == '%s'" % name)], 'sequence': [{'action': 'script.turn_on', 'target': {'entity_id': entity}}]}
               for name, entity in APP_SCRIPTS.items()]
    return {
        'alias': 'HORUS Living room open Home or app', 'mode': 'restart', 'max_exceeded': 'silent',
        'description': 'Wakes the TV and Apple TV if they are off, then goes Home or opens one known app. The latest request wins.',
        'fields': {'destination': {'required': True, 'selector': {'select': {'options': ['Home', *APP_SCRIPTS, *SOURCES]}}}},
        'sequence': [
            _if('destination in %r' % (['Home', *APP_SCRIPTS, *SOURCES],)),
            {'variables': {'asleep': "{{ states('%s') in %s }}" % (ATV, ASLEEP)}},
            {'if': [{'condition': 'template', 'value_template': TURNING_OFF}], 'then': [_reply('turning_off'), {'stop': 'The TV is turning off', 'response_variable': 'receipt'}]},
            # A power request that is already running does this itself; restarting it would report it as superseded.
            {'if': [_if("(asleep or states('%s') in %s) and not is_state('script.%s','on')" % (TV, ASLEEP, POWER))],
             'then': [{'action': 'script.turn_on', 'target': {'entity_id': 'script.' + POWER},
                       'data': {'variables': {'desired': 'on', 'request_id': 'open-{{ now().timestamp() }}'}}}]},
            {'wait_template': "{{ states('%s') not in %s }}" % (ATV, UNKNOWN), 'timeout': {'seconds': 20}, 'continue_on_timeout': True},
            _reply('not_awake'),
            {'if': [_if("states('%s') not in %s" % (ATV, UNKNOWN))],
             'then': [
                 {'if': [_if('asleep')], 'then': [{'delay': {'milliseconds': 1200}}]},
                 {'choose': launch, 'default': [{'action': 'media_player.select_source', 'target': {'entity_id': ATV}, 'data': {'source': '{{ destination }}'}}]},
                 _reply('sent'),
                 {'stop': 'Opened', 'response_variable': 'receipt'}]},
            {'stop': 'Open request processed', 'response_variable': 'receipt'}]}


def _volume():
    return {
        'alias': 'HORUS Living room relative volume', 'mode': 'queued', 'max': 10, 'max_exceeded': 'silent',
        'description': 'One-unit steps from the level each HomePod reports now. No reported level: nothing is sent. Requests run one at a time.',
        'fields': {'steps': {'required': True, 'selector': {'number': {'min': -10, 'max': 10, 'step': 1}}}},
        'sequence': [
            _if('steps is number and -10 <= steps <= 10 and steps != 0'),
            {'variables': {'pods': PODS}},
            {'variables': {'plan': PLAN}},
            _reply("{{ 'unreported' if not plan else 'changed' if plan | map(attribute='from') | list != plan | map(attribute='to') | list else 'limit' }}"),
            {'if': [_if('plan | count > 0')],
             'then': [
                 # Absolute, so two entities of one stereo pair cannot add up to two steps. Sent once, never retried.
                 {'repeat': {'for_each': '{{ plan }}', 'sequence': [
                     {'if': [_if("repeat.item['from'] != repeat.item['to']")],
                      'then': [{'action': 'media_player.volume_set', 'target': {'entity_id': '{{ repeat.item.id }}'},
                                'data': {'volume_level': "{{ repeat.item['to'] / 100 }}"}, 'continue_on_error': True}]}]}},
                 # The next queued request must start from the new level, not from the one before this change.
                 {'wait_template': SETTLED, 'timeout': {'seconds': 4}, 'continue_on_timeout': True},
                 {'if': [_if('not wait.completed')], 'then': [_reply('unconfirmed')]}]},
            {'stop': 'Volume request processed', 'response_variable': 'receipt'}]}


def _dismiss():
    current = "states('%s')" % ALERT_STATE
    return {
        'alias': 'HORUS Dismiss kiosk crying pop-up', 'mode': 'parallel', 'max': 10,
        'description': 'Asks the wall kiosk to close one exact crying pop-up and waits for its answer. Touches no nursery device, sensor or status.',
        'fields': {'event': {'required': True, 'selector': {'text': {}}}},
        'sequence': [
            _if("event is string and event is match('^[A-Za-z0-9-]{1,64}$')"),
            _reply("{{ 'acknowledged' if %s.startswith('closed|' ~ event ~ '|') else 'stale' }}" % current),
            {'if': [_if("%s == 'open|' ~ event" % current)],
             'then': [
                 {'action': 'input_text.set_value', 'target': {'entity_id': ALERT_REQUEST}, 'data': {'value': '{{ event }}'}},
                 {'wait_template': "{{ %s != 'open|' ~ event }}" % current, 'timeout': {'seconds': 10}, 'continue_on_timeout': True},
                 _reply("{{ 'acknowledged' if %s.startswith('closed|' ~ event ~ '|') else 'no_answer' if %s == 'open|' ~ event else 'stale' }}" % (current, current)),
                 # Withdrawn either way: a kiosk that reconnects later must not act on an old request.
                 {'if': [_if("is_state('%s', event)" % ALERT_REQUEST)],
                  'then': [{'action': 'input_text.set_value', 'target': {'entity_id': ALERT_REQUEST}, 'data': {'value': ''}}]}]},
            {'stop': 'Dismissal processed', 'response_variable': 'receipt'}]}


def presets():
    return {POWER: _power(), SLEEP: _atv('sleep', 'suspend'), WAKE: _atv('wake', 'wakeup'), OPEN: _open(), VOLUME: _volume(), DISMISS: _dismiss()}
