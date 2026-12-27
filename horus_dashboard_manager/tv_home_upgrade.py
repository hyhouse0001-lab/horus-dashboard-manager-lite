"""Owner-approved: living room On also shows the Apple TV home screen (H-028). On top of the TV buttons release (tv_local_upgrade).

Two new scripts, then two replaced. No dashboard file, no restart, no TV or Apple TV command. A script edited by the owner is never
overwritten or deleted, a record is written before the first change, and any failure puts everything back.
"""
import json
from pathlib import Path

import asset_manager as assets
from tv_home_presets import created, replaced
from tv_local_presets import replaced as local_replaced
from tv_local_upgrade import active, config, put, scripts_are

RELEASE_ID = 'tv-apple-tv-home-1'
BACKUP = Path('/data/horus-tv-home.json')


def released():
    return {name: local_replaced()[name] for name in replaced()}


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


def phase(script, below):
    """'new' | 'installed' | 'waiting' | 'recovery_required'. `below`: the phase of the TV buttons release."""
    r = record()
    if active(r):
        return 'installed' if r.get('status') == 'installed' and scripts_are(script, {**created(), **replaced()}) else 'recovery_required'
    return 'new' if below == 'installed' and scripts_are(script, released()) and not any(script(name) is not None for name in created()) else 'waiting'


def apply(script, below):
    if phase(script, below) != 'new':
        raise ValueError('The TV buttons must be installed first, with their scripts unchanged')
    save('staging')
    try:
        put(script, created())          # first: the replaced ones call them
        put(script, replaced())
        save('installed')
    except Exception as failure:
        try:
            restore(script)
        except Exception as recovery:
            raise ValueError('Installation failed and going back needs another try: ' + type(failure).__name__ + ' / ' + type(recovery).__name__) from failure
        raise
    return 'On in the living room now also shows the Apple TV home screen. No restart, and nothing was switched.'


def restore(script):
    """The scripts of the TV buttons release, exactly. Can be repeated after a failure."""
    if not active(record()):
        raise ValueError('The On button was not changed by this release')
    before, after, new = released(), replaced(), created()
    if any(config(script(name)) not in (before[name], after[name]) for name in after) or any(config(script(name)) not in (None, new[name]) for name in new):
        raise ValueError('A TV script was edited after this release; nothing was changed')
    put(script, {name: document for name, document in before.items() if config(script(name)) != document})
    for name in new:
        if script(name) is not None:
            script(name, 'DELETE')
            if script(name) is not None:
                raise ValueError('Script removal did not verify')
    save('rolled_back')
    return 'On in the living room is as it was before: it no longer goes to the Apple TV home screen.'
