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
                        {'wait_template': confirmed, 'timeout': {'seconds': '{{ [10, [0, 60-(now()-as_datetime(started)).total_seconds()]|max]|min }}'}, 'continue_on_timeout': True},
                    ]}},
                {'event': 'horus_tv_command_audit', 'event_data': {'room': room, 'request_id': '{{ request_id }}', 'desired': '{{ desired }}', 'outcome': "{{ 'confirmed' if (" + confirmed[3:-3] + ") else 'failed' }}"}},
                {'variables': {'receipt': {'request_id': '{{ request_id }}','desired': '{{ desired }}','outcome': "{{ 'confirmed' if (" + confirmed[3:-3] + ") else 'failed' }}"}}},
                {'stop': 'Power verification complete', 'response_variable': 'receipt'},
            ],
        }
    for room,entity in {'living_room':'living_room_living_room_ac','dining_room':'dining_room_dining_room_ac','my_bedroom':'bedroom_my_bedroom_ac','heru_room':'herus_room_herus_ac','guest_room':'guest_bedroom_guest_room_ac'}.items():
        entity='climate.'+entity
        result['horus_ac_'+room+'_set']={'alias':'HORUS '+room+' absolute setpoint','mode':'restart','fields':{key:{'required':True} for key in ('temperature','expected','expected_mode')},'sequence':[
            {'condition':'template','value_template':"{{ states('hen') == expected_mode and expected_mode not in ['off','unknown','unavailable','heat_cool'] and state_attr('hen','temperature') == expected and temperature is number and temperature >= [60,state_attr('hen','min_temp')|float(60)]|max and temperature <= [90,state_attr('hen','max_temp')|float(90)]|min }}".replace('hen',entity)},
            *([{'condition':'template','value_template':"{{ states('sensor.horus_nursery_transition') == 'idle' or state_attr('sensor.horus_nursery_transition','finished_at') is not none }}"}] if room=='heru_room' else []),
            {'action':'climate.set_temperature','target':{'entity_id':entity},'data':{'temperature':'{{ temperature }}'}}]}
    return result
