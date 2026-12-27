"""Owner-approved TV power over the home network instead of SmartThings (no paid plan).

  apply     Home Assistant's own Wake on LAN integration if it is not there yet, four new scripts, then four released ones replaced
  restore   the four released scripts exactly as they were, then the new ones and the integration entry removed

No dashboard file, no Home Assistant restart, and no TV command. Nothing edited by the owner is overwritten or deleted. A record is
written before the first change and any failure puts everything back.
"""
import json
from pathlib import Path

import asset_manager as assets
from living_remote_presets import presets as remote_presets
from tv_home_presets import replaced as with_home
from tv_local_presets import LIVING, LIVING_SEEN, created, replaced
from tv_power_presets import presets as power_presets

RELEASE_ID = 'tv-home-network-1'
BACKUP = Path('/data/horus-tv-local.json')
# Home Assistant offers its wake action only while one Wake on LAN entry exists. This address belongs to no device, so the button
# that comes with the entry does nothing. The TVs' own addresses stay in Home Assistant.
PLACEHOLDER = '02:00:00:00:00:00'


def released():
    everything = {**power_presets(), **remote_presets()}
    return {name: everything[name] for name in replaced()}


def record():
    if BACKUP.is_symlink():
        raise ValueError('Unsafe backup path')
    if not BACKUP.exists():
        return None
    data = json.loads(BACKUP.read_text())
    if not isinstance(data, dict):
        raise ValueError('Recovery record is unreadable')
    return data


def save(data):
    if BACKUP.is_symlink():
        raise ValueError('Unsafe backup path')
    assets.atomic(BACKUP, json.dumps(data).encode(), 0o600)


def active(r):
    return bool(r) and r.get('status') != 'rolled_back'


def config(value):
    return value.get('config', value) if isinstance(value, dict) else None


def scripts_are(script, documents):
    return all(config(script(name)) == document for name, document in documents.items())


def loaded(wake):
    return [e for e in wake('list') if isinstance(e, dict) and e.get('state') == 'loaded']


def linked(api):
    """The TV's home network link exists and answers; a TV that is off counts."""
    return all((api('states/' + entity, missing=True) or {}).get('state') in ('on', 'off') for entity in (LIVING, LIVING_SEEN))


def phase(script, api, wake):
    """'new' | 'installed' | 'waiting' | 'recovery_required'."""
    r = record()
    if active(r):
        # The next release (tv_home_upgrade) replaces some of these scripts again. That is not an edit by the owner.
        ours, next_release = {**created(), **replaced()}, with_home()
        if r.get('status') != 'installed' or any(config(script(name)) not in (document, next_release.get(name, document)) for name, document in ours.items()):
            return 'recovery_required'
        return 'installed' if loaded(wake) else 'recovery_required'
    return 'new' if linked(api) and scripts_are(script, released()) and not any(script(name) is not None for name in created()) else 'waiting'


def put(script, documents):
    for name, document in documents.items():
        script(name, 'POST', document)
        if config(script(name)) != document:
            raise ValueError('Script installation did not verify')


def apply(script, api, wake):
    if phase(script, api, wake) != 'new':
        raise ValueError('The living-room TV must be reachable on the home network, with the released TV scripts unchanged')
    r = {'status': 'staging', 'entry': None}
    save(r)
    try:
        if not wake('list'):
            r['entry'] = wake('create')
            save(r)
        if not loaded(wake):
            raise ValueError('Wake on LAN did not load')
        put(script, created())          # first: the replaced scripts call them
        put(script, replaced())
        r['status'] = 'installed'
        save(r)
    except Exception as failure:
        try:
            restore(script, api, wake)
        except Exception as recovery:
            raise ValueError('Installation failed and going back needs another try: ' + type(failure).__name__ + ' / ' + type(recovery).__name__) from failure
        raise
    return 'The TV buttons now use the home network. No restart, and no TV was switched.'


def restore(script, api, wake):
    """The released scripts, exactly. Can be repeated after a failure."""
    r = record()
    if not active(r):
        raise ValueError('The TV buttons were not changed by this release')
    before, after, new = released(), replaced(), created()
    # Everything is checked before anything changes.
    if any(config(script(name)) not in (before[name], after[name]) for name in after) or any(config(script(name)) not in (None, new[name]) for name in new):
        raise ValueError('A TV script was edited after this release; nothing was changed')
    put(script, {name: document for name, document in before.items() if config(script(name)) != document})
    for name in new:
        if script(name) is not None:
            script(name, 'DELETE')
            if script(name) is not None:
                raise ValueError('Script removal did not verify')
    # An interrupted install may not have noted its entry; the placeholder address tells which one is ours.
    for entry in wake('list'):
        if entry.get('entry_id') == r.get('entry') or PLACEHOLDER in str(entry.get('title')):
            wake('delete', entry['entry_id'])
    r['status'] = 'rolled_back'
    save(r)
    return 'The previous TV scripts are back. They need SmartThings.'
