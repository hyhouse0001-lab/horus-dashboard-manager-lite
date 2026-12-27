"""Owner-approved: On only switches an AC on (horus-home-os docs/ac-power-only.md, H-029). One small component.

  apply      horus_ac_power and its one line in configuration.yaml, Core check, one Core restart
  rollback   the line, then the files; one Core restart

No dashboard file, script or other component is touched, and no AC is commanded. The dashboard uses the component when Home Assistant
offers it and works as before without it, so nothing has to follow the restart and nothing has to go back first.
"""
import base64
import json
import re
import shutil
from pathlib import Path

import asset_manager as assets
import household_watchdogs_install as hw
from ac_verified_upgrade import active, frigidaire

REF = 'cb2c479fd064aeb285997a02fd4f8fd1f17eff52'
RELEASE_ID = 'ac-power-1@' + REF
BACKUP = Path('/data/horus-ac-power.json')
ROOT = Path('/homeassistant')
DOMAIN, VERSION, SENSOR = 'horus_ac_power', '1.0.0', 'states/sensor.horus_ac_power'
SOURCE = 'home_assistant/custom_components/horus_ac_power/'
FILES = {'__init__.py': ('ef82e4a81d984a3842ebf4e6a6b20488daba7e18', 3294),
         'manifest.json': ('556bf5ac894f802bca468f4b141df4485e5c9ce8', 324),
         'services.yaml': ('68c91749870e7cde02a4c2c24a9451c3fed05e6f', 279)}
FRAGMENT = b"horus_ac_power:\n"
# Our line alone on its line, with nothing indented below it, also not after empty lines.
LINE = re.compile(rb'(?m)^horus_ac_power:[ \t]*\r?(?:\n|\Z)(?!(?:[ \t]*\r?\n)*[ \t]+\S)')
PREPARED = '.horus-ac-power-'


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


def places():
    config, target = ROOT / 'configuration.yaml', ROOT / 'custom_components' / DOMAIN
    if config.is_symlink() or not config.is_file() or target.parent.is_symlink() or not target.parent.is_dir() or target.is_symlink():
        raise ValueError('Unexpected Home Assistant configuration layout')
    return config, target


def in_place(config, target):
    return hw.installed_matches(target, FILES) and len(LINE.findall(config.read_bytes())) == 1


def loaded(api):
    sensor = api(SENSOR, missing=True)
    return isinstance(sensor, dict) and (sensor.get('attributes') or {}).get('component_version') == VERSION


def phase(api):
    """'new' | 'blocked' | 'restart' (in place, not loaded yet) | 'installed' | 'waiting' | 'recovery_required'."""
    r = record()
    config, target = places()
    if active(r):
        if r.get('status') != 'installed' or not in_place(config, target):
            return 'recovery_required'
        return 'installed' if loaded(api) else 'restart'
    if target.exists() or hw._key_present(config.read_bytes(), DOMAIN):
        return 'waiting'                                 # somebody else's; never replaced
    return 'new' if frigidaire()[0] else 'blocked'


def fetch_exact(fetch, name, pin):
    item = fetch(SOURCE + name, ref=REF)
    if not isinstance(item, dict) or item.get('encoding') != 'base64' or item.get('sha') != pin[0]:
        raise ValueError('Pinned component file unavailable: ' + name)
    raw = base64.b64decode(item['content'])
    if len(raw) != pin[1] or hw.blob(raw) != pin[0]:
        raise ValueError('Pinned component file mismatch: ' + name)
    return raw


def with_line(original):
    return original.rstrip(b'\n') + b'\n\n' + FRAGMENT


def without_line(r, current):
    """The saved file if nothing else changed; otherwise today's file without exactly our line."""
    original = base64.b64decode(r['configuration'])
    if current in (original, with_line(original)):
        return original
    if not hw._key_present(current, DOMAIN):
        return current
    if len(LINE.findall(current)) != 1 or len(re.findall(rb'horus_ac_power\s*[\'"]?\s*:', current)) != 1:
        raise ValueError('The horus_ac_power entry in configuration.yaml was edited; remove it by hand, then go back again. Nothing else was changed')
    return LINE.sub(b'', current)


def sweep(target):
    """Folders an interrupted installation prepared. Home Assistant looks into every folder here, so one must not stay."""
    for path in target.parent.glob(PREPARED + '*'):
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)


def only_ours(target):
    """Nothing but our exact files, also when an interrupted removal already took some."""
    return target.is_dir() and all(path.name == '__pycache__' or path.name in FILES and not path.is_symlink() and path.is_file()
                                   and (hw.blob(path.read_bytes()), path.stat().st_size) == FILES[path.name] for path in target.iterdir())


def remove(r):
    config, target = places()
    current = config.read_bytes()
    wanted = without_line(r, current)
    if target.exists() and not only_ours(target):
        raise ValueError('The horus_ac_power files were changed; nothing was removed')
    sweep(target)
    # The line first: a line without its component would fail the next configuration check.
    if wanted != current:
        assets.atomic(config, wanted, config.stat().st_mode & 0o777)
    if target.exists():
        shutil.rmtree(target)
    if target.exists() or hw._key_present(config.read_bytes(), DOMAIN):
        raise ValueError('Component removal did not verify')


def apply(fetch, api, validate):
    """Everything before the restart. A failure leaves nothing behind."""
    state = phase(api)
    if state != 'new':
        raise ValueError(frigidaire()[1] if state == 'blocked' else 'horus_ac_power is there already; nothing was changed')
    config, target = places()
    files = {name: fetch_exact(fetch, name, pin) for name, pin in FILES.items()}
    manifest = json.loads(files['manifest.json'])
    if (manifest.get('domain'), manifest.get('version')) != (DOMAIN, VERSION):
        raise ValueError('Unexpected component manifest')
    compile(files['__init__.py'], '__init__.py', 'exec')
    original = config.read_bytes()
    r = {'status': 'staging', 'ref': REF, 'configuration': base64.b64encode(original).decode()}
    save(r)
    try:
        sweep(target)
        prepared = hw._write_dir(target.parent, PREPARED, files)
        prepared.rename(target)
        if config.read_bytes() != original:
            raise ValueError('configuration.yaml changed during installation')
        assets.atomic(config, with_line(original), config.stat().st_mode & 0o777)
        if not in_place(config, target):
            raise ValueError('Component installation did not verify')
        validate()
        r['status'] = 'installed'
        save(r)
    except Exception as failure:
        try:
            remove(r)
            r['status'] = 'rolled_back'
            save(r)
        except Exception as recovery:
            raise ValueError('Installation failed and needs recovery; do not restart: ' + type(failure).__name__ + ' / ' + str(recovery)) from failure
        raise
    return 'horus_ac_power ' + VERSION + ' is in place and configuration.yaml is valid. The page says when Home Assistant has loaded it. No AC was switched.'


def restore():
    """Can be repeated after a failure at any step."""
    r = record()
    if not active(r):
        raise ValueError('horus_ac_power was not installed by this release')
    remove(r)
    r['status'] = 'rolled_back'
    save(r)
    return 'horus_ac_power was removed. After the restart, On works as it did before.'
