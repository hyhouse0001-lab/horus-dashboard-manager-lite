"""Exact-predecessor, owner-approved frontend and fixed TV scripts transaction."""
import json
import os
from pathlib import Path
import asset_manager as assets
import stabilization_install as prior
from tv_power_presets import presets

REF = 'df9ef3c03291ed8db76bfcdfe3a473ac1825acc1'
RELEASE_ID = 'dashboard-experience-1@' + REF
OPERATION = 'dashboard_experience'
BACKUP = Path('/data/horus-dashboard-experience.json')
ASSET = {'ref': REF, 'files': [{'path': 'horus-security-kiosk.js', 'size': 517968,
    'sha256': '45546eb2d9f9dcbf86ba5b5df354a3c50d096a0abdcad31ab5e974f24b03e8a3', 'register': True}]}
PRIOR = prior.ASSET['files'][0]

def config(value):
    return value.get('config', value) if isinstance(value, dict) else None

def same_script(value, expected):
    actual = config(value)
    return isinstance(actual, dict) and all(actual.get(k) == v for k, v in expected.items())

def record():
    if BACKUP.is_symlink():
        raise ValueError('Unsafe backup path')
    return json.loads(BACKUP.read_text()) if BACKUP.exists() else None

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

def phase(resource, script):
    r = record()
    if assets.pending():
        return 'recovery_required' if r else 'waiting'
    entry = assets.plan(ASSET, resource)[0]
    if entry.get('before') == ASSET['files'][0]['sha256']:
        assets.verify(ASSET, resource)
        return 'installed' if r and r.get('status') == 'installed' and all(same_script(script(k), v) for k,v in presets().items()) else 'recovery_required'
    if r and r.get('status') not in ('rolled_back',):
        return 'recovery_required'
    return 'new' if predecessor(entry) else 'waiting'

def apply(fetch, resource, script, refresh):
    if phase(resource, script) != 'new':
        raise ValueError('Exact verified production frontend required')
    entries = assets.plan(ASSET, resource)
    if not predecessor(entries[0]):
        raise ValueError('Frontend predecessor changed')
    before = {k:script(k) for k in presets()}
    if any(v is not None for v in before.values()):
        raise ValueError('TV controller ID already exists; refusing overwrite')
    r = {'status':'staging','before':before,'journal':None,'ref':REF}
    save(r)
    try:
        for k,v in presets().items():
            script(k,'POST',v)
            if not same_script(script(k),v):
                raise ValueError('TV script installation did not verify')
        journal = assets.install(ASSET, assets.digest(assets.canonical(entries)), fetch, resource, {'operation':OPERATION})
        r['journal'] = journal;save(r)
        assets.verify(ASSET,resource);assets.finish(journal)
        r['status']='installed';save(r)
    except Exception:
        restore(resource,script)
        raise
    refresh()
    return 'Dashboard experience and device scripts installed and verified. No Core restart. No Alexa devices restarted.'

def restore(resource, script):
    r = record()
    if not r or r.get('ref') != REF:
        raise ValueError('Verified rollback record required')
    if r.get('journal'):
        assets.check_restore(r['journal'],resource);assets.restore(r['journal'],resource)
    for k,v in presets().items():
        actual=script(k)
        if actual is None:
            continue
        if not same_script(actual,v):
            raise ValueError('TV script changed outside release; refusing destructive rollback')
        script(k,'DELETE')
        if script(k) is not None:
            raise ValueError('TV script removal did not verify')
    r['status']='rolled_back';save(r)
    return 'Previous frontend restored; release TV scripts removed.'
