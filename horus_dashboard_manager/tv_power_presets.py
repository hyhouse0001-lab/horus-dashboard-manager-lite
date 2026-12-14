"""Fixed explicit-power scripts, installed by the existing DBM preset installer.

Each physical TV has one restart-mode runner shared by every dashboard client.
No Apple TV, HomePod, keypress toggle or unverified wake path is used.
"""

def presets():
    result = {}
    for room, sources in {
        'bedroom': ['media_player.bedroom_the_tv_in_my_bedroom'],
        'living': ['media_player.living_room_the_tv_in_the_living_room_5',
                   'media_player.living_room_the_tv_in_the_living_room_3'],
    }.items():
        confirmed = "{{ expand(sources)|selectattr('state','in', ['off','standby'] if desired == 'off' else ['on','idle','playing','paused','buffering'])|selectattr('last_reported','ge',as_datetime(started))|list|count > 0 and expand(sources)|selectattr('state','in', ['on','idle','playing','paused','buffering'] if desired == 'off' else ['off','standby'])|selectattr('last_reported','ge',as_datetime(started))|list|count == 0 }}"
        result['horus_' + room + '_tv_power'] = {
            'alias': 'HORUS ' + room.title() + ' verified TV power',
            'description': 'Explicit power only; latest request cancels prior retries; bounded 60 second verification window.',
            'mode': 'restart', 'max_exceeded': 'silent',
            'trace': {'stored_traces': 20},
            'fields': {'request_id': {'required': True, 'selector': {'text': {}}}, 'desired': {'required': True, 'selector': {'select': {'options': ['on','off']}}}},
            'sequence': [
                {'condition': 'template', 'value_template': "{{ desired in ['on','off'] }}"},
                {'variables': {'started': '{{ now().isoformat() }}', 'sources': sources}},
                {'repeat': {
                    'while': [
                        {'condition': 'template', 'value_template': '{{ (now()-as_datetime(started)).total_seconds() < 60 and repeat.index <= 6 }}'},
                        {'condition': 'template', 'value_template': '{{ not (' + confirmed[3:-3] + ') }}'},
                    ],
                    'sequence': [
                        {'variables': {'method': '{{ sources[(repeat.index-1) % (sources|length)] }}'}},
                        {'event': 'horus_tv_command_audit', 'event_data': {'room': room, 'request_id': '{{ request_id }}', 'outcome': 'attempt', 'method': '{{ method }}', 'desired': '{{ desired }}', 'attempt': '{{ repeat.index }}'}},
                        {'if': [{'condition': 'template', 'value_template': "{{ states(method) not in ['unknown','unavailable'] and (state_attr(method,'supported_features')|int(0)|bitwise_and(128 if desired == 'on' else 256)) != 0 }}"}],
                         'then': [{'action': 'media_player.turn_{{ desired }}', 'target': {'entity_id': '{{ method }}'}, 'continue_on_error': True}]},
                        {'action': 'homeassistant.update_entity', 'target': {'entity_id': sources}, 'continue_on_error': True},
                        {'wait_template': confirmed, 'timeout': {'seconds': '{{ [10, [0, 60-(now()-as_datetime(started)).total_seconds()]|max]|min }}'}, 'continue_on_timeout': True},
                    ]}},
                {'event': 'horus_tv_command_audit', 'event_data': {'room': room, 'request_id': '{{ request_id }}', 'desired': '{{ desired }}', 'outcome': "{{ 'confirmed' if (" + confirmed[3:-3] + ") else 'failed' }}"}},
            ],
        }
    return result
