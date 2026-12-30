"""Owner-approved: Home, Sleep and Away set the heat. On top of the pages and their way out (0.3.97).

  apply     two helpers, two scripts, then one dashboard file: the new file must never be live without what it calls
  restore   the previous dashboard file, then the scripts, then the helpers

No component, configuration line or restart, and no thermostat command: the heat stays as it is until somebody presses a mode.
Nothing made or edited by somebody else is overwritten or deleted. A record is written before the first change and any failure puts
everything back.
"""
import json
import time
from pathlib import Path

import asset_manager as assets
import page_way_out_upgrade as below
import remote_upgrade
from household_climate_presets import HELPERS, created
from tv_local_upgrade import active, config, put, scripts_are

REF = '15ad028e677dcf4fd544fac6eb6a4281848ff00e'
RELEASE_ID = 'household-modes-1@' + REF
OPERATION = 'household_modes'
KIOSK = 'horus-security-kiosk.js'
ASSET = {'ref': REF, 'files': [{'path': 'horus-security-kiosk.js', 'size': 578809, 'sha256': 'f792e0b87f123e1fbd03182bb3071900ddc8cc856dcaa59c0bf35d1fc912e6a3', 'register': True}]}
PRIOR = next(i for i in below.ASSET['files'] if i['path'] == KIOSK)
BACKUP = Path('/data/horus-household-modes.json')
OLDEST_CORE = (2026, 10)        # the oldest Home Assistant the scripts were run on
ENTITIES = ['input_select.' + name for name in HELPERS] + ['script.' + name for name in created()]


def record():
    if BACKUP.is_symlink():
        raise ValueError('Unsafe backup path')
    if not BACKUP.exists():
        return None
    data = json.loads(BACKUP.read_text())
    if not isinstance(data, dict):
        raise ValueError('Recovery record is unreadable')
    return data


def save(status):
    if BACKUP.is_symlink():
        raise ValueError('Unsafe backup path')
    assets.atomic(BACKUP, json.dumps({'status': status}).encode(), 0o600)


def predecessor(entry):
    return entry.get('before') == PRIOR['sha256'] and assets.same(entry.get('old'), assets.desired(PRIOR))


def journal(status):
    """Our newest asset transaction with this status, found by content."""
    found = []
    for path in assets.JOURNALS.glob('*.json'):
        r = assets.load(path.stem)
        entries = r.get('entries', [])
        if (r.get('status') == status and r.get('context', {}).get('operation') == OPERATION
                and [e.get('item') for e in entries] == ASSET['files'] and predecessor(entries[0])):
            found.append((path.stat().st_mtime_ns, path.stem))
    return max(found)[1] if found else None


def own_pending():
    return bool(journal('pending'))


def on_top_of(manifest):
    """Local files only: a dashboard update whose files this release and the one below replaced on purpose is not waiting."""
    files = manifest.get('files') if isinstance(manifest, dict) else None
    others = [i for i in below.ASSET['files'] if i['path'] != KIOSK]
    return (bool(files) and all(i in below.PRIOR for i in files) and bool(journal('installed')) and bool(below.journal('installed'))
            and below.files_are(ASSET['files'] + others))


def rows(helper):
    """What Home Assistant has under our two IDs."""
    found = helper('input_select/list')
    if not isinstance(found, list):
        raise ValueError('Unexpected helper list')
    return {r['id']: r for r in found if isinstance(r, dict) and r.get('id') in HELPERS}


def ours(row, name):
    return all(row.get(key) == value for key, value in HELPERS[name].items()) and 'initial' not in row


def server_side(script, helper):
    have = rows(helper)
    return len(have) == len(HELPERS) and all(ours(row, name) for name, row in have.items()) and scripts_are(script, created())


def phase(script, helper, resource):
    """'new' | 'installed' | 'superseded' | 'waiting' | 'recovery_required'."""
    r = record()
    if active(r):
        if r.get('status') != 'installed' or own_pending() or not server_side(script, helper):
            return 'recovery_required'
        entry = assets.plan(ASSET, resource)[0]
        if entry['before'] == entry['item']['sha256']:
            return 'installed' if journal('installed') and assets.same(entry['old'], entry['new']) else 'recovery_required'
        return 'recovery_required' if entry['before'] in (None, PRIOR['sha256']) else 'superseded'
    if assets.pending() or not below.journal('installed') or not predecessor(assets.plan(ASSET, resource)[0]):
        return 'waiting'
    return 'waiting' if rows(helper) or any(script(name) is not None for name in created()) else 'new'


def make_helpers(helper):
    for name, document in HELPERS.items():
        made = helper('input_select/create', **document)
        if not isinstance(made, dict) or made.get('id') != name:
            # Home Assistant chose a numbered ID because ours is taken. Take back exactly the one just made.
            if isinstance(made, dict) and made.get('name') == document['name'] and str(made.get('id')).startswith(name + '_'):
                helper('input_select/delete', input_select_id=made['id'])
            raise ValueError('Helper ID did not match')


def answering(api, seconds=8):
    """The dashboard finds them by these entity IDs. A hidden entity could already own one."""
    end = time.monotonic() + seconds
    while True:
        states = [api('states/' + entity, missing=True) for entity in ENTITIES]
        if all(isinstance(s, dict) and s.get('state') not in (None, 'unavailable', 'unknown') for s in states):
            return True
        if time.monotonic() >= end:
            return False
        time.sleep(0.5)


def tested_core(api):
    version = (api('config') or {}).get('version')
    return isinstance(version, str) and tuple(int(x) if x.isdigit() else 0 for x in version.split('.')[:2]) >= OLDEST_CORE


def apply(fetch, script, helper, api, resource, refresh):
    if phase(script, helper, resource) != 'new':
        raise ValueError('The last dashboard update must be installed first, unchanged, and nothing else may use the names of the household modes')
    if not tested_core(api):
        raise ValueError('The household modes need Home Assistant 2026.10 or newer')
    entries = assets.plan(ASSET, resource)
    save('staging')
    try:
        make_helpers(helper)
        put(script, created())
        if not server_side(script, helper) or not answering(api):
            raise ValueError('Scripts and helpers did not verify')
        name = assets.install(ASSET, assets.digest(assets.canonical(entries)), fetch, resource, {'operation': OPERATION})
        assets.verify(ASSET, resource)
        assets.finish(name)
        save('installed')
    except Exception as failure:
        try:
            remove(script, helper, resource)
        except Exception as recovery:
            raise ValueError('Installation failed and going back needs another try: ' + type(failure).__name__ + ' / ' + type(recovery).__name__) from failure
        raise
    return 'Home, Sleep and Away now set the heat. Nothing was changed on the thermostat: press a mode to start.' + remote_upgrade.reload_note(refresh)


def remove(script, helper, resource):
    name, have = journal('pending') or journal('installed'), rows(helper)
    # Everything is checked before anything changes.
    if name:
        assets.check_restore(name, resource)
    if any(config(script(key)) not in (None, document) for key, document in created().items()):
        raise ValueError('A household mode script was edited after this release; nothing was changed')
    if not all(ours(row, key) for key, row in have.items()):
        raise ValueError('A household mode helper was edited after this release; nothing was changed')
    if name:
        assets.mark_pending(name)       # until the file is back, this is an interrupted step, also after an add-on stop
        assets.restore(name, resource)
    for key in reversed(created()):     # the one that calls the other first
        if script(key) is not None:
            script(key, 'DELETE')
            if script(key) is not None:
                raise ValueError('Script removal did not verify')
    for key in have:
        helper('input_select/delete', input_select_id=key)
    if rows(helper):
        raise ValueError('Helper removal did not verify')
    save('rolled_back')


def restore(script, helper, resource, refresh):
    """Can be repeated after a failure at any step."""
    if not active(record()):
        raise ValueError('The household modes were not installed by this release')
    remove(script, helper, resource)
    return 'The previous dashboard is in use. The thermostat keeps its setting.' + remote_upgrade.reload_note(refresh)
