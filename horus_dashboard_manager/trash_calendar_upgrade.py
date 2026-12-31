"""Owner-approved: the trash line follows the city's collection calendar. On top of the household modes (0.3.98).

  apply     settings, one text helper with the first answer in it, then one dashboard file; from then on trash_calendar.worker keeps it current
  restore   the previous dashboard file, then the helper and the settings

No component, automation, configuration line or restart. The calendar must answer before anything changes. Nothing made or edited by
somebody else is overwritten or deleted. A record is written before the first change and any failure puts everything back.
"""
import base64
import hashlib
import json
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import asset_manager as assets
import household_mode_upgrade as below
import remote_upgrade
import trash_calendar as calendar
from tv_local_upgrade import active

REF = 'aa8243738e45dc1e5e36503f0fe705aba860fd88'
RELEASE_ID = 'trash-calendar-1@' + REF
OPERATION = 'trash_calendar'
KIOSK = 'horus-security-kiosk.js'
ASSET = {'ref': REF, 'files': [{'path': 'horus-security-kiosk.js', 'size': 582175, 'sha256': '8d7c66004a8bd10153a25491bc562e573ef136e4a97370be4b6af73d00fbd1da', 'register': True}]}
SETTINGS_FILE = ('homeassistant_packages/trash_calendar.json', '006de3888ca1e2c42af86d9c08763328809bedf804eaebd96e4bfccd1614d236')     # path in the private repository, SHA-256
PRIOR = below.ASSET['files'][0]
BACKUP = Path('/data/horus-trash-calendar-release.json')
NAME, HELPER = 'horus_trash_notices', {'name': 'HORUS Trash Notices', 'icon': 'mdi:trash-can-outline', 'max': calendar.MAX_TEXT}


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


def running():
    """The worker asks this every minute. Reads one local file."""
    return (record() or {}).get('status') == 'installed'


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
    """Local files only: a dashboard update whose files the releases below and this one replaced on purpose is not waiting."""
    files = manifest.get('files') if isinstance(manifest, dict) else None
    pages = below.below
    others = [i for i in pages.ASSET['files'] if i['path'] != KIOSK]
    return (bool(files) and all(i in pages.PRIOR for i in files) and bool(journal('installed')) and bool(below.journal('installed'))
            and bool(pages.journal('installed')) and pages.files_are(ASSET['files'] + others))


def row(helper):
    """What Home Assistant has under our ID."""
    rows = helper('input_text/list')
    if not isinstance(rows, list):
        raise ValueError('Unexpected helper list')
    return next((r for r in rows if isinstance(r, dict) and r.get('id') == NAME), None)


def ours(item):
    return all(item.get(key) == value for key, value in HELPER.items()) and 'initial' not in item


def settings_ok():
    path = calendar.SETTINGS
    return not path.is_symlink() and path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == SETTINGS_FILE[1]


def phase(helper, resource):
    """'new' | 'installed' | 'superseded' | 'waiting' | 'recovery_required'."""
    r = record()
    if active(r):
        item = row(helper)
        if r.get('status') != 'installed' or own_pending() or not item or not ours(item) or not settings_ok():
            return 'recovery_required'
        entry = assets.plan(ASSET, resource)[0]
        if entry['before'] == entry['item']['sha256']:
            return 'installed' if journal('installed') and assets.same(entry['old'], entry['new']) else 'recovery_required'
        return 'recovery_required' if entry['before'] in (None, PRIOR['sha256']) else 'superseded'
    if assets.pending() or not below.journal('installed') or not predecessor(assets.plan(ASSET, resource)[0]):
        return 'waiting'
    return 'waiting' if row(helper) else 'new'


def fetch_settings(fetch):
    item = fetch(SETTINGS_FILE[0], ref=ASSET['ref'])
    if not isinstance(item, dict) or item.get('encoding') != 'base64':
        raise ValueError('Trash calendar settings unavailable')
    raw = base64.b64decode(item['content'])
    if hashlib.sha256(raw).hexdigest() != SETTINGS_FILE[1]:
        raise ValueError('Trash calendar settings mismatch')
    settings = calendar.check_settings(raw)
    if settings['helper'] != NAME:
        raise ValueError('Trash calendar settings mismatch')
    return raw, settings


def make_helper(helper):
    made = helper('input_text/create', **HELPER)
    if not isinstance(made, dict) or made.get('id') != NAME:
        # Home Assistant chose a numbered ID because ours is taken. Take back exactly the one just made.
        if isinstance(made, dict) and made.get('name') == HELPER['name'] and str(made.get('id')).startswith(NAME + '_'):
            helper('input_text/delete', input_text_id=made['id'])
        raise ValueError('Helper ID did not match')


def fill(api, text, seconds=8):
    """The first answer is in the helper before the dashboard asks for it. A hidden entity could already own the name."""
    end = time.monotonic() + seconds
    entity = 'input_text.' + NAME
    while True:
        if isinstance(api('states/' + entity, missing=True), dict):
            api('services/input_text/set_value', 'POST', {'entity_id': entity, 'value': text})
            if (api('states/' + entity, missing=True) or {}).get('state') == text:
                return True
        if time.monotonic() >= end:
            return False
        time.sleep(0.5)


def apply(fetch, helper, api, resource, refresh):
    if phase(helper, resource) != 'new':
        raise ValueError('The last dashboard update must be installed first, unchanged, and nothing else may use the name of the trash helper')
    raw, settings = fetch_settings(fetch)
    now = time.time()
    today = datetime.fromtimestamp(now, ZoneInfo(settings['timezone'])).date()
    try:
        text = calendar.helper_text(calendar.notices(calendar.read_calendar(settings, today), settings, today), now)
    except Exception as failure:
        raise ValueError('The city calendar could not be read (' + type(failure).__name__ + '). Nothing was changed; please try again later') from failure
    if api('states/input_text.' + NAME, missing=True) is not None:      # made in YAML or by something else: not in the helper list
        raise ValueError('Something else already uses the name of the trash helper; nothing was changed')
    entries = assets.plan(ASSET, resource)
    save('staging')
    try:
        if calendar.STATE.exists():
            calendar.STATE.unlink()
        assets.atomic(calendar.SETTINGS, raw, 0o600)
        make_helper(helper)
        if not ours(row(helper) or {}) or not fill(api, text):
            raise ValueError('The trash helper did not verify')
        name = assets.install(ASSET, assets.digest(assets.canonical(entries)), fetch, resource, {'operation': OPERATION})
        assets.verify(ASSET, resource)
        assets.finish(name)
        save('installed')
    except Exception as failure:
        try:
            remove(helper, resource)
        except Exception as recovery:
            raise ValueError('Installation failed and going back needs another try: ' + type(failure).__name__ + ' / ' + type(recovery).__name__) from failure
        raise
    return 'The trash line now follows the city calendar.' + remote_upgrade.reload_note(refresh)


def remove(helper, resource):
    name, item = journal('pending') or journal('installed'), row(helper)
    # Everything is checked before anything changes.
    if name:
        assets.check_restore(name, resource)
    if item and not ours(item):
        raise ValueError('The trash helper was edited after this release; nothing was changed')
    if running():
        save('staging')                 # the worker stops here
    if name:
        assets.mark_pending(name)       # until the file is back, this is an interrupted step, also after an add-on stop
        assets.restore(name, resource)
    if item:
        helper('input_text/delete', input_text_id=NAME)
        if row(helper):
            raise ValueError('Helper removal did not verify')
    for path in (calendar.SETTINGS, calendar.STATE):
        path.unlink(missing_ok=True)
    save('rolled_back')


def restore(helper, resource, refresh):
    """Can be repeated after a failure at any step."""
    if not active(record()):
        raise ValueError('The trash calendar was not installed by this release')
    remove(helper, resource)
    return 'The previous trash line is in use.' + remote_upgrade.reload_note(refresh)
