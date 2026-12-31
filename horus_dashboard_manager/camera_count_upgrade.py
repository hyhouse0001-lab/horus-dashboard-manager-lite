"""Owner-approved: the camera history count no longer holds up the wall tablet's reports (H-005).

  apply      horus_blink_recovery 1.5.4 -> 1.5.6, three files: one index for the count, and the version
  rollback   the exact 1.5.4 files from a verified copy; the index may stay in the history file, 1.5.4 ignores it

No dashboard file, script, setting or configuration line. The component is swapped as a whole folder, so Home Assistant never finds
half of it, and prepared folders stay outside custom_components, where it would look into them. Files changed by anybody else are
never overwritten. The change starts with the next restart, which the caller asks for only when nobody sleeps.
"""
import base64
import json
import shutil
import tempfile
from pathlib import Path

import household_watchdogs_install as hw
import veritas_nanit_install as below

REF = '3ab0938d1ea5d4b8afb1294f622bff542f8780cf'
RELEASE_ID = 'camera-count-1@' + REF
ROOT = Path('/homeassistant')
BACKUP = Path('/data/horus-camera-count.before')
DOMAIN, VERSION, SENSOR = below.DOMAIN, '1.5.6', 'states/sensor.horus_blink_camera_health'
SOURCE = below.SOURCE
BEFORE = below.AFTER
CHANGED = {
    '__init__.py': ('4e3f346153556e1862d59b7bbce0c8a20c15c8ab', 113107),
    'manifest.json': ('967c73f0c3510431694638679a1cde15eff04c51', 325),
    'veritas.py': ('81f8ece52f0e273dbfb9449681b7b0bc5c608b27', 69234),
}
AFTER = {**BEFORE, **CHANGED}
PREPARED = '.horus-camera-count-'


def places():
    parent = ROOT / 'custom_components'
    target = parent / DOMAIN
    if parent.is_symlink() or not parent.is_dir() or target.is_symlink() or BACKUP.is_symlink():
        raise ValueError('Unexpected Home Assistant configuration layout')
    return target


def snapshot_ok():
    return not BACKUP.is_symlink() and hw.installed_matches(BACKUP, BEFORE)


def applied():
    """Our files are in place, or an interrupted step of ours is still open. Files only; asks nobody."""
    target = places()
    return BACKUP.exists() and not hw.installed_matches(target, BEFORE)


def loaded(api):
    sensor = api(SENSOR, missing=True)
    return isinstance(sensor, dict) and (sensor.get('attributes') or {}).get('component_version') == VERSION


def phase(api):
    """'new' | 'restart' (starts with the next restart) | 'installed' | 'waiting' | 'recovery_required'."""
    target = places()
    if hw.installed_matches(target, BEFORE):
        return 'new'
    if not BACKUP.exists():
        return 'waiting'                                 # another version, never replaced
    if not hw.installed_matches(target, AFTER) or not snapshot_ok():
        return 'recovery_required'
    return 'installed' if loaded(api) else 'restart'


def fetch_exact(fetch, name, pin):
    item = fetch(SOURCE + name, ref=REF)
    if not isinstance(item, dict) or item.get('encoding') != 'base64' or item.get('sha') != pin[0]:
        raise ValueError('Pinned component file unavailable: ' + name)
    raw = base64.b64decode(item['content'])
    if len(raw) != pin[1] or hw.blob(raw) != pin[0]:
        raise ValueError('Pinned component file mismatch: ' + name)
    return raw


def sweep():
    """Folders an interrupted step left behind."""
    for path in ROOT.glob(PREPARED + '*'):
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)


def swap(target, files):
    """The whole folder at once. The old one is deleted only after the new one is in place."""
    sweep()
    prepared = hw._write_dir(ROOT, PREPARED + 'new-', files)
    old = Path(tempfile.mkdtemp(prefix=PREPARED + 'old-', dir=ROOT)) / DOMAIN
    if target.exists():
        target.rename(old)
    try:
        prepared.rename(target)
    except Exception:
        if old.exists():
            old.rename(target)
        raise
    finally:
        if target.exists():
            sweep()


def apply(fetch, api, validate):
    """Everything before the restart. A failure leaves the files that were there."""
    if phase(api) != 'new':
        raise ValueError('horus_blink_recovery 1.5.4 must be in place, unchanged')
    target = places()
    files = {name: fetch_exact(fetch, name, pin) if name in CHANGED else (target / name).read_bytes() for name, pin in AFTER.items()}
    manifest = json.loads(files['manifest.json'])
    if (manifest.get('domain'), manifest.get('version')) != (DOMAIN, VERSION):
        raise ValueError('Unexpected component manifest')
    for name, raw in files.items():
        if name.endswith('.py'):
            compile(raw, name, 'exec')
    if not snapshot_ok():
        if BACKUP.exists():
            shutil.rmtree(BACKUP)                        # a copy that was interrupted; the files themselves are untouched
        BACKUP.mkdir(mode=0o700, parents=True)
        for name in BEFORE:
            (BACKUP / name).write_bytes((target / name).read_bytes())
        if not snapshot_ok():
            raise ValueError('The copy to go back to did not verify; nothing was changed')
    try:
        swap(target, files)
        if not hw.installed_matches(target, AFTER):
            raise ValueError('Component installation did not verify')
        validate()
    except Exception as failure:
        try:
            put_back(target)
        except Exception as recovery:
            raise ValueError('Installation failed and needs recovery; do not restart: ' + type(failure).__name__ + ' / ' + str(recovery)) from failure
        raise
    return 'The faster camera history count is installed.'


def forget():
    """1.5.4 is back: nothing here is ours any more. A copy kept longer would claim whatever version comes next."""
    sweep()
    if BACKUP.exists():
        shutil.rmtree(BACKUP)


def put_back(target):
    if hw.installed_matches(target, BEFORE):
        forget()
        return
    if not snapshot_ok():
        raise ValueError('The copy of horus_blink_recovery 1.5.4 is missing or changed; nothing was changed')
    if target.exists() and not hw.installed_matches(target, AFTER):
        raise ValueError('The horus_blink_recovery files were changed after this release; nothing was changed')
    swap(target, {name: (BACKUP / name).read_bytes() for name in BEFORE})
    if not hw.installed_matches(target, BEFORE):
        raise ValueError('horus_blink_recovery 1.5.4 did not verify')
    forget()


def restore():
    """Can be repeated after a failure at any step."""
    if not applied():
        raise ValueError('The camera history count was not changed by this release')
    put_back(places())
    return 'The camera history count works as it did before.'
