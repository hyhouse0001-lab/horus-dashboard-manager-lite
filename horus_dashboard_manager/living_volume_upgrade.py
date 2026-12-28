"""Owner-approved: living-room Volume from the level the Apple TV reports (horus-home-os docs/living-volume.md, H-010).

  apply      the component horus_living_volume and its one line in configuration.yaml, Core check, then one released script replaced
  rollback   the script exactly as released, then the line, then the files

The script works before the component is loaded, for a level the Apple TV has reported. So the restart may wait: the caller restarts
Home Assistant only when nobody sleeps. No dashboard file, no volume command. Nothing edited by the owner is overwritten or deleted.
"""
import base64
import json
import re
import shutil
from pathlib import Path

import asset_manager as assets
import household_watchdogs_install as hw
from living_remote_presets import VOLUME, presets as remote_presets
from living_volume_presets import replaced
from tv_local_upgrade import active, config as script_config, put, scripts_are

REF = '6e157622e624a7c48224b3ab53f01aba76ca377e'
RELEASE_ID = 'living-volume-1@' + REF
BACKUP = Path('/data/horus-living-volume.json')
ROOT = Path('/homeassistant')
DOMAIN, VERSION, SENSOR = 'horus_living_volume', '1.0.0', 'states/sensor.horus_living_volume'
SLEEPERS = ('states/input_boolean.horus_heru_sleeping', 'states/input_boolean.horus_household_sleeping')
SOURCE = 'home_assistant/custom_components/horus_living_volume/'
FILES = {'__init__.py': ('c91251e91f71212dc723dd39c06e24562332faf9', 7762),
         'manifest.json': ('0a8cd8ab9749d963ff37e3de0d8e2a8bde431ce3', 342),
         'services.yaml': ('9a49b7440b99f18f18e8b577eb1efeb46e30d259', 170)}
FRAGMENT = b"horus_living_volume:\n"
# Our line alone on its line, with nothing indented below it, also not after empty lines.
LINE = re.compile(rb'(?m)^horus_living_volume:[ \t]*\r?(?:\n|\Z)(?!(?:[ \t]*\r?\n)*[ \t]+\S)')
PREPARED = '.horus-living-volume-'


def released():
    return {VOLUME: remote_presets()[VOLUME]}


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


def everyone_awake(api):
    """Both switches are plainly off. Unknown, missing or unreadable counts as sleeping."""
    try:
        return all((api(path, missing=True) or {}).get('state') == 'off' for path in SLEEPERS)
    except Exception:
        return False


def phase(script, api):
    """'new' | 'restart' (works, the search starts with the next restart) | 'installed' | 'waiting' | 'recovery_required'."""
    r = record()
    config, target = places()
    if active(r):
        if r.get('status') != 'installed' or not in_place(config, target) or not scripts_are(script, replaced()):
            return 'recovery_required'
        return 'installed' if loaded(api) else 'restart'
    if target.exists() or hw._key_present(config.read_bytes(), DOMAIN):
        return 'waiting'                                 # somebody else's; never replaced
    return 'new' if scripts_are(script, released()) else 'waiting'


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
    if len(LINE.findall(current)) != 1 or len(re.findall(rb'horus_living_volume\s*[\'"]?\s*:', current)) != 1:
        raise ValueError('The horus_living_volume entry in configuration.yaml was edited; remove it by hand, then go back again. Nothing else was changed')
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


def remove(r, script):
    config, target = places()
    current = config.read_bytes()
    before, after = released(), replaced()
    # Everything is checked before anything changes.
    wanted = without_line(r, current)
    if target.exists() and not only_ours(target):
        raise ValueError('The horus_living_volume files were changed; nothing was removed')
    if any(script_config(script(name)) not in (before[name], after[name]) for name in after):
        raise ValueError('The Volume script was edited after this release; nothing was changed')
    # The script first: it asks for the component.
    put(script, {name: document for name, document in before.items() if script_config(script(name)) != document})
    sweep(target)
    # Then the line: a line without its component would fail the next configuration check.
    if wanted != current:
        assets.atomic(config, wanted, config.stat().st_mode & 0o777)
    if target.exists():
        shutil.rmtree(target)
    if target.exists() or hw._key_present(config.read_bytes(), DOMAIN):
        raise ValueError('Component removal did not verify')


def apply(fetch, script, api, validate):
    """Everything before the restart. A failure leaves nothing behind."""
    if phase(script, api) != 'new':
        raise ValueError('The released Volume script must be in place, unchanged, and horus_living_volume must not be there yet')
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
        put(script, replaced())
        r['status'] = 'installed'
        save(r)
    except Exception as failure:
        try:
            remove(r, script)
            r['status'] = 'rolled_back'
            save(r)
        except Exception as recovery:
            raise ValueError('Installation failed and needs recovery; do not restart: ' + type(failure).__name__ + ' / ' + str(recovery)) from failure
        raise
    return 'Living room Volume now follows the Apple TV’s own volume. The sound was not changed.'


def restore(script):
    """Can be repeated after a failure at any step."""
    r = record()
    if not active(r):
        raise ValueError('The Volume buttons were not changed by this release')
    remove(r, script)
    r['status'] = 'rolled_back'
    save(r)
    return 'Living room Volume works as it did before: only from the level the HomePods report.'
