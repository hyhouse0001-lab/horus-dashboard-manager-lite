"""Owner-approved remote refinement: one frontend asset, six fixed scripts and two text helpers, on top of the
installed Entertainment remote release.

Scripts and helpers must not exist yet; nothing edited by the owner is overwritten or deleted. A recovery record is
written before the first change and any failure restores everything. The scripts of the release below are called by
the new ones and never changed. No Core restart and no TV, speaker or nursery command; the wall kiosk browser reloads once.
"""
import json
import time
from pathlib import Path
import asset_manager as assets
import remote_upgrade as prior
from living_remote_presets import HELPERS, presets

REF = '2cb3045583b58eb95ce893d2a95b325425e308aa'
RELEASE_ID = 'remote-refine-1@' + REF
OPERATION = 'remote_refine'
BACKUP = Path('/data/horus-remote-refine.json')
ASSET = {'ref': REF, 'files': [{'path': 'horus-security-kiosk.js', 'size': 539622,
    'sha256': '29a7896dbb44aed855fc6458ed5dc8a353a64fe3a5eef24179411bb5f860dc4f', 'register': True}]}
PRIOR = prior.ASSET['files'][0]
ICON = 'mdi:baby-face-outline'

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

def unfinished_or_live():
    """Local files only: something of ours may still be in Home Assistant, so releases below must not be touched."""
    r = record()
    return bool(r and r.get('status') != 'rolled_back') and (r.get('status') != 'installed'
        or assets.hash_or_none(assets.read(PRIOR['path'])) == ASSET['files'][0]['sha256'])

def predecessor(entry):
    return entry.get('before') == PRIOR['sha256'] and assets.same(entry.get('old'), assets.desired(PRIOR))

def same_script(value, expected):
    return (value.get('config', value) if isinstance(value, dict) else None) == expected

def helpers(helper):
    """{id: item} of our two helper IDs that exist now."""
    rows = helper('input_text/list')
    rows = rows.get('items') if isinstance(rows, dict) else rows
    if not isinstance(rows, list):
        raise ValueError('Unexpected helper list')
    return {r['id']: r for r in rows if isinstance(r, dict) and r.get('id') in HELPERS}

def reachable(api, attempts=1):
    # An old registry entry can make Home Assistant name the entity differently; then nothing would ever reach it.
    for attempt in range(attempts):
        if all(api('states/input_text.' + k, missing=True) for k in HELPERS):
            return True
        if attempt + 1 < attempts:
            time.sleep(1)
    return False

def complete(script, api, helper):
    found = helpers(helper)
    return (set(found) == set(HELPERS) and reachable(api) and all(found[k].get('name') == n for k, n in HELPERS.items())
            and all(same_script(script(k), v) for k, v in presets().items()))

def phase(resource, script, api, helper):
    """'new' | 'installed' | 'superseded' | 'waiting' | 'recovery_required'."""
    r = record()
    active = bool(r and r.get('status') != 'rolled_back')
    if assets.pending():
        return 'recovery_required' if active else 'waiting'
    entry = assets.plan(ASSET, resource)[0]
    if entry.get('before') == ASSET['files'][0]['sha256']:
        assets.verify(ASSET, resource)
        return 'installed' if active and r.get('status') == 'installed' and complete(script, api, helper) else 'recovery_required'
    if active:
        return 'superseded' if r.get('status') == 'installed' and not predecessor(entry) else 'recovery_required'
    return 'new' if predecessor(entry) and prior.phase(resource, script, api) == 'installed' else 'waiting'

def own_journal():
    """This release's unfinished asset transaction, found by content when our record does not name it."""
    matches = [name for name in assets.pending()
               if assets.load(name).get('context', {}).get('operation') == OPERATION
               and [x.get('item') for x in assets.load(name).get('entries', [])] == ASSET['files']]
    if len(matches) > 1:
        raise ValueError('Ambiguous release journals')
    return matches[0] if matches else None

def apply(fetch, resource, script, api, refresh, helper):
    if phase(resource, script, api, helper) != 'new':
        raise ValueError('The installed and verified Entertainment remote release is required first')
    entries = assets.plan(ASSET, resource)
    if not predecessor(entries[0]):
        raise ValueError('Frontend predecessor changed')
    if any(script(k) is not None for k in presets()):
        raise ValueError('A script with one of the new IDs already exists; refusing overwrite')
    if helpers(helper):
        raise ValueError('A helper with one of the new IDs already exists; refusing overwrite')
    r = {'status': 'staging', 'journal': None, 'ref': REF}
    save(r)
    try:
        # Server side first: the new frontend must never be live without what it calls.
        for k, name in HELPERS.items():
            made = helper('input_text/create', name=name, icon=ICON)
            if not isinstance(made, dict) or made.get('id') != k:
                # Home Assistant chose another ID, so a hidden entity already owns ours. Take back exactly what was made.
                if isinstance(made, dict) and made.get('name') == name and isinstance(made.get('id'), str) and made['id'].startswith(k + '_'):
                    r['copy'] = made['id']; save(r)         # restore() removes exactly this one
                raise ValueError('Helper ID did not match')
        for k, v in presets().items():
            script(k, 'POST', v)
            if not same_script(script(k), v):
                raise ValueError('Script installation did not verify')
        if not reachable(api, 5) or not complete(script, api, helper):
            raise ValueError('Scripts and helpers did not verify')
        r['journal'] = assets.install(ASSET, assets.digest(assets.canonical(entries)), fetch, resource, {'operation': OPERATION})
        save(r)
        assets.verify(ASSET, resource); assets.finish(r['journal'])
        r['status'] = 'installed'; save(r)
    except Exception as failure:
        try:
            restore(resource, script, api, helper)
        except Exception as recovery:
            r = record() or r
            r.update(status='recovery_required', original_error=type(failure).__name__, recovery_error=type(recovery).__name__)
            try:
                save(r)
            except OSError:
                pass        # the earlier 'staging' record still reads as recovery_required
            raise ValueError('Release failed and rollback requires recovery: ' + type(failure).__name__ + ' / ' + type(recovery).__name__) from failure
        raise
    return 'Remote refinement installed and verified. No Core restart and no TV, speaker or nursery command.' + prior.reload_note(refresh)

def restore(resource, script, api, helper, refresh=None):
    r = record()
    if not r or r.get('ref') != REF or r.get('status') == 'rolled_back':
        raise ValueError('Verified rollback record required')
    # Preflight everything before changing anything.
    for k, v in presets().items():
        actual = script(k)
        if actual is not None and not same_script(actual, v):
            raise ValueError('A script changed outside this release; refusing destructive rollback')
    if any(item.get('name') != HELPERS[k] for k, item in helpers(helper).items()):
        raise ValueError('A helper changed outside this release; refusing destructive rollback')
    journal = r.get('journal') or own_journal()
    if journal:
        assets.check_restore(journal, resource); assets.restore(journal, resource)
    # Never remove the scripts from under a frontend that still calls them.
    if assets.plan(ASSET, resource)[0].get('before') == ASSET['files'][0]['sha256']:
        raise ValueError('Release frontend is still live and has no rollback journal; nothing else was changed')
    for k in presets():
        if script(k) is not None:
            script(k, 'DELETE')
            if script(k) is not None:
                raise ValueError('Script removal did not verify')
    for k in helpers(helper):
        helper('input_text/delete', input_text_id=k)
    if helpers(helper):
        raise ValueError('Helper removal did not verify')
    if r.get('copy'):
        helper('input_text/delete', input_text_id=r.pop('copy'))
    r['status'] = 'rolled_back'; save(r)
    return 'Previous remote and Heru page restored exactly; the six scripts and two helpers were removed.' + (prior.reload_note(refresh) if refresh else '')
