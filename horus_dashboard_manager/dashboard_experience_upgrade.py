"""Owner-approved dashboard experience transaction: one frontend asset, seven fixed device scripts and
the shared Hatch awake stop (the existing nursery automation, changed in place).

Exact predecessors are required for all three; nothing edited by the owner is ever overwritten or
deleted. A recovery record is written before the first change and any failure restores everything.
No Core restart: Home Assistant reloads scripts and automations through its own configuration API.
"""
import json
import os
import time
from pathlib import Path
import asset_manager as assets
import nursery_authority as authority
import nursery_awake_stop as awake
from tv_power_presets import presets

REF = 'f9ece83fd1c1066a146b4ca995c6ae266794e38f'
RELEASE_ID = 'dashboard-experience-1@' + REF
OPERATION = 'dashboard_experience'
BACKUP = Path('/data/horus-dashboard-experience.json')
ASSET = {'ref': REF, 'files': [{'path': 'horus-security-kiosk.js', 'size': 521492,
    'sha256': '42235267617ecc83a056cb682cd75dbc7829b8f17cea1e6dced44414cb48987e', 'register': True}]}
# Live production frontend: the Heru popup correction (horus-home-os #85), applied December 16.
PRIOR = {'path': 'horus-security-kiosk.js', 'size': 509044,
    'sha256': '72c4df82ee5d874d93d45c454da5bdfd4227c4d181ec71c825768a61207cdc90', 'register': True}

def config(value):
    return value.get('config', value) if isinstance(value, dict) else None

def same_script(value, expected):
    # Exact, not a subset: an owner who adds so much as an icon has edited the script.
    return config(value) == expected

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
    temporary = BACKUP.with_suffix('.tmp')
    if temporary.is_symlink():
        raise ValueError('Unsafe backup path')
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w') as f:
        json.dump(data, f);f.flush();os.fsync(f.fileno())
    os.replace(temporary, BACKUP)

def predecessor(entry):
    return entry.get('before') == PRIOR['sha256'] and assets.same(entry.get('old'), assets.desired(PRIOR))

def automation(api):
    return authority._config(api(authority.PATH, missing=True))

def set_automation(api, document):
    api(authority.PATH, 'POST', document)
    if automation(api) != document:
        raise ValueError('Nursery awake automation did not verify')

def enabled(api, attempts=1, sleep=None):
    # Home Assistant re-creates the entity while it reloads the automation, so allow it a few seconds.
    for attempt in range(attempts):
        live = api('states/' + authority.ENTITY, missing=True)
        if isinstance(live, dict) and live.get('state') == 'on' and (live.get('attributes') or {}).get('id') == authority.AUTOMATION_ID:
            return True
        if attempt + 1 < attempts:
            (sleep or time.sleep)(1)
    return False

def nursery_running(api):
    """horus_nursery turns Heru's AC off on every awake transition; the shared stop deliberately does not."""
    sensor = api('states/' + authority.NURSERY_SENSOR, missing=True)
    return (isinstance(sensor, dict) and sensor.get('state') not in (None, 'unknown', 'unavailable')
            and isinstance((sensor.get('attributes') or {}).get('component_version'), str))

def phase(resource, script, api):
    """'new' | 'installed' | 'superseded' | 'waiting' | 'recovery_required'."""
    r = record()
    if assets.pending():
        return 'recovery_required' if r and r.get('status') != 'rolled_back' else 'waiting'
    entry = assets.plan(ASSET, resource)[0]
    if entry.get('before') == ASSET['files'][0]['sha256']:
        assets.verify(ASSET, resource)
        return 'installed' if (r and r.get('status') == 'installed' and automation(api) == awake.config()
            and all(same_script(script(k), v) for k,v in presets().items())) else 'recovery_required'
    if r and r.get('status') == 'installed' and not predecessor(entry):
        return 'superseded'      # a later approved frontend; its own release owns the page now
    if r and r.get('status') != 'rolled_back':
        return 'recovery_required'
    return 'new' if predecessor(entry) else 'waiting'

def own_journal():
    """This release's unfinished asset transaction, found by content when our record does not name it."""
    matches = [name for name in assets.pending()
               if assets.load(name).get('context',{}).get('operation') == OPERATION
               and [x.get('item') for x in assets.load(name).get('entries',[])] == ASSET['files']]
    if len(matches) > 1:
        raise ValueError('Ambiguous release journals')
    return matches[0] if matches else None

def apply(fetch, resource, script, api, refresh, original):
    """original: the DBM 0.3.76 automation. Live is that, or its helper-only STABILIZATION form."""
    if phase(resource, script, api) != 'new':
        raise ValueError('Exact verified production frontend required')
    entries = assets.plan(ASSET, resource)
    if not predecessor(entries[0]):
        raise ValueError('Frontend predecessor changed')
    if any(script(k) is not None for k in presets()):
        raise ValueError('Device script ID already exists; refusing overwrite')
    before = automation(api)
    if before not in (original, authority.helper_only(original)):
        raise ValueError('Nursery awake automation was edited or removed; preserved, nothing changed')
    if not enabled(api):
        raise ValueError('Nursery awake automation is not enabled; preserved, nothing changed')
    if not nursery_running(api):
        raise ValueError('horus_nursery is not running, so nothing would turn the nursery AC off; nothing changed')
    r = {'status':'staging','automation':before,'journal':None,'ref':REF}
    save(r)
    try:
        # Server side first: the new frontend must never be live without the scripts it calls.
        for k,v in presets().items():
            script(k,'POST',v)
            if not same_script(script(k),v):
                raise ValueError('Device script installation did not verify')
        set_automation(api, awake.config())
        if not enabled(api, 10):
            raise ValueError('Nursery awake automation is not running after the change')
        journal = assets.install(ASSET, assets.digest(assets.canonical(entries)), fetch, resource, {'operation':OPERATION})
        r['journal'] = journal;save(r)
        assets.verify(ASSET,resource);assets.finish(journal)
        r['status']='installed';save(r)
    except Exception as failure:
        # restore() finds an unrecorded asset journal itself, so a failed save or self-restore is covered.
        try:
            restore(resource,script,api)
        except Exception as recovery:
            r = record() or r
            r['status']='recovery_required';r['original_error']=type(failure).__name__;r['recovery_error']=type(recovery).__name__
            try:
                save(r)
            except OSError:
                pass        # the earlier 'staging' record still reads as recovery_required
            raise ValueError('Release failed and rollback requires recovery: '+type(failure).__name__+' / '+type(recovery).__name__) from failure
        raise
    refresh()
    return 'Dashboard experience, device scripts and the shared Hatch awake stop installed and verified. No Core restart. No device was commanded.'

def restore(resource, script, api, refresh=lambda: None):
    r = record()
    if not r or r.get('ref') != REF or not isinstance(r.get('automation'), dict):
        raise ValueError('Verified rollback record required')
    # Preflight everything before changing anything.
    for k,v in presets().items():
        actual=script(k)
        if actual is not None and not same_script(actual,v):
            raise ValueError('Device script changed outside release; refusing destructive rollback')
    if automation(api) not in (awake.config(), r['automation']):
        raise ValueError('Nursery awake automation changed outside release; refusing destructive rollback')
    journal = r.get('journal') or own_journal()
    if journal:
        assets.check_restore(journal,resource);assets.restore(journal,resource);r['journal']=journal
    # Never remove the scripts (or the automation) from under a frontend that still calls them.
    if assets.plan(ASSET,resource)[0].get('before') == ASSET['files'][0]['sha256']:
        raise ValueError('Release frontend is still live and has no rollback journal; nothing else was changed')
    if automation(api) != r['automation']:
        set_automation(api, r['automation'])
    for k,v in presets().items():
        actual=script(k)
        if actual is None:
            continue
        if not same_script(actual,v):
            raise ValueError('Device script changed outside release; refusing destructive rollback')
        script(k,'DELETE')
        if script(k) is not None:
            raise ValueError('Device script removal did not verify')
    r['status']='rolled_back';save(r)
    refresh()      # open dashboards must not keep calling scripts that no longer exist
    return 'Previous frontend and nursery awake automation restored exactly; release scripts removed.'
