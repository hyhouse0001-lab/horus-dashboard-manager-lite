"""Owner-approved: On puts every AC in Cool at 70 (H-032). Five new scripts, on top of the verified setpoint scripts.

No dashboard file, no restart, no AC command. A script edited by the owner is never overwritten or deleted, a record is written
before the first change, and a failure puts everything back.
"""
import json
from pathlib import Path

import asset_manager as assets
from ac_cool_on_presets import created
from ac_verified_presets import presets as setpoint_scripts
from tv_local_upgrade import active, config, put, scripts_are

RELEASE_ID = 'ac-cool-on-70-1'
BACKUP = Path('/data/horus-ac-cool-on.json')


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


def phase(script):
    """'new' | 'installed' | 'waiting' | 'recovery_required'."""
    r = record()
    if active(r):
        return 'installed' if r.get('status') == 'installed' and scripts_are(script, created()) else 'recovery_required'
    return 'new' if scripts_are(script, setpoint_scripts()) and not any(script(name) is not None for name in created()) else 'waiting'


def apply(script):
    if phase(script) != 'new':
        raise ValueError('The AC plus and minus scripts must be installed first, unchanged')
    save('staging')
    try:
        put(script, created())
        save('installed')
    except Exception as failure:
        try:
            restore(script)
        except Exception as recovery:
            raise ValueError('Installation failed and going back needs another try: ' + type(failure).__name__ + ' / ' + type(recovery).__name__) from failure
        raise
    return 'On now puts an AC in Cool at 70. No restart, and no AC was switched.'


def restore(script):
    """Without the scripts the dashboard uses the On from before. Can be repeated after a failure."""
    if not active(record()):
        raise ValueError('The On button was not changed by this release')
    if any(config(script(name)) not in (None, document) for name, document in created().items()):
        raise ValueError('An AC script was edited after this release; nothing was changed')
    for name in created():
        if script(name) is not None:
            script(name, 'DELETE')
            if script(name) is not None:
                raise ValueError('Script removal did not verify')
    save('rolled_back')
    return 'On is as it was before: it only turns the AC on.'
