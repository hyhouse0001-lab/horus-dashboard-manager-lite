"""One server-side Hatch stop for every valid Awake report (Nanit OR caregiver).

Evolves the existing automation `horus_nursery_nanit_awake_shutdown` (DBM #97, helper-only since
STABILIZATION) in place; there is no second automation. It only ever stops: nothing here starts a
sound, changes the AC or reacts to Asleep. It runs under its own system context, so horus_nursery
never mistakes it for a caregiver override, and needs no dashboard.

  nanit   a verified Awake report that is new and in order. Also turns the sleep helper off, as before.
  manual  the caregiver Awake script ran (dashboard, voice or Home Assistant), seen through its
          last_triggered, so it fires when the helper already says Awake and when a later step fails.

A helper change is still executed and verified by horus_nursery; this stop does not depend on it.
Byte-identical in horus-home-os (homeassistant_packages/) and horus-dashboard-manager-lite.
"""

AUTOMATION_ID = 'horus_nursery_nanit_awake_shutdown'
NANIT = 'sensor.horus_nanit_sleep_status'
AWAKE_SCRIPT = 'script.horus_heru_awake'
HELPER = 'input_boolean.horus_heru_sleeping'
HATCH = 'media_player.herus_room_hatch_media_player'

# Valid, new and in order. Delivery delay alone never disqualifies a report: it counts unless something
# newer already happened. Returns 'True' only through the final line.
NANIT_VALID = """
{%- set a, b = trigger.from_state, trigger.to_state -%}
{%- if trigger.id != 'nanit' or a is none or b is none or b.state != 'awake' or b.attributes.get('live_state_verified') != true -%}false
{%- else -%}
{%- set at = as_datetime(b.attributes.get('event_at') or '', none) -%}
{%- set was = as_datetime(a.attributes.get('event_at') or '', none) -%}
{%- if at is none or at.tzinfo is none -%}
{{ a.state not in ['unknown', 'unavailable', 'awake'] }}
{%- else -%}
{%- set helper, hatch = states[helper_id], states[hatch_id] -%}
{%- set last = this.attributes.get('last_triggered') -%}
{%- set last = as_datetime(last, none) if last is string else last -%}
{%- set asleep_since = helper.last_changed if helper is not none and helper.state == 'on' else none -%}
{%- set playing_since = hatch.last_changed if asleep_since is none and hatch is not none and hatch.state == 'playing' else none -%}
{{ at <= now() + timedelta(minutes=2)
   and (was is none or was.tzinfo is none or at > was or (at == was and a.state not in ['unknown', 'unavailable', 'awake']))
   and (last is none or at > last)
   and (asleep_since is none or at > asleep_since)
   and (playing_since is none or at > playing_since) }}
{%- endif -%}
{%- endif -%}
""".strip()

# A press is valid once, when it happens. Restored or re-registered script entities are not presses.
MANUAL_VALID = """
{%- set a, b = trigger.from_state, trigger.to_state -%}
{%- if trigger.id != 'manual' or a is none or b is none or a.state in ['unknown', 'unavailable'] -%}false
{%- else -%}
{%- set at = b.attributes.get('last_triggered') -%}
{%- set at = as_datetime(at, none) if at is string else at -%}
{{ at is not none and at != a.attributes.get('last_triggered') and (now() - at).total_seconds() | abs < 60 }}
{%- endif -%}
""".strip()

# Retries end the moment a newer sleep routine starts or a signed-in person starts the Hatch.
STILL_AWAKE = """
{%- set t = as_datetime(started) -%}
{%- set helper, hatch = states[helper_id], states[hatch_id] -%}
{{ not (helper is not none and helper.state == 'on' and helper.last_changed > t)
   and not (hatch is not none and hatch.state == 'playing' and hatch.last_changed > t and hatch.context.user_id is not none) }}
""".strip()


def config():
    def action(service, entity):
        return {'action': service, 'target': {'entity_id': entity}, 'continue_on_error': True}

    def template(value):
        return {'condition': 'template', 'value_template': value}

    stop = action('media_player.media_stop', HATCH)      # explicit stop, never a play/pause toggle
    refresh = {'action': 'homeassistant.update_entity', 'data': {'entity_id': [HATCH]}, 'continue_on_error': True}
    return {
        'alias': 'HORUS Nursery Automatic Awake Shutdown',
        'description': ('Stops the Hatch on any valid Awake report: verified Nanit OR the caregiver Awake script, even when the '
                        'other source says Asleep or the Hatch reports idle. Never starts anything. Helper changes and the AC '
                        'remain with horus_nursery.'),
        'mode': 'restart',
        'variables': {'helper_id': HELPER, 'hatch_id': HATCH},
        'triggers': [
            {'trigger': 'state', 'entity_id': NANIT, 'id': 'nanit'},
            {'trigger': 'state', 'entity_id': AWAKE_SCRIPT, 'attribute': 'last_triggered', 'id': 'manual'},
        ],
        'conditions': [{'condition': 'or', 'conditions': [template(NANIT_VALID), template(MANUAL_VALID)]}],
        'actions': [
            {'variables': {'started': '{{ now().isoformat() }}'}},
            {'parallel': [
                stop,
                {'if': [template("{{ trigger.id == 'nanit' }}")], 'then': [action('input_boolean.turn_off', HELPER)]},
            ]},
            # "Idle" can be false telemetry, so the second stop is unconditional while Heru is still awake.
            {'delay': {'seconds': 3}},
            template(STILL_AWAKE),
            stop,
            refresh,
            # A third and last stop only if the Hatch itself still reports playing.
            {'delay': {'seconds': 7}},
            template(STILL_AWAKE),
            template("{{ is_state(hatch_id, 'playing') }}"),
            stop,
            refresh,
        ],
    }
