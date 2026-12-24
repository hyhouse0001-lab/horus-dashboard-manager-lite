"""Owner-approved AC target sync at power-on (horus-home-os issue #92), on the installed verified AC setpoints (0.3.82).

  approve    horus_ac_read 1.0.0 -> 1.1.0, file by file; Core check, one Core restart. The live dashboard works with both
  complete   after the restart, and only once Home Assistant reports 1.1.0 loaded and ready: the frontend asset
  rollback   the 0.3.82 frontend, and only then the 1.0.0 files; one Core restart

The five AC scripts and configuration.yaml are not touched. No AC, or any other device, is commanded by any step.
"""
import base64
import json
from pathlib import Path

import ac_verified_upgrade as prior
import dashboard_experience_upgrade as experience
import remote_refine_upgrade as remote_refine
import asset_manager as assets
import household_watchdogs_install as hw

REF = '17587611849815a5e801764fd9a1f025fe54693e'
RELEASE_ID = 'ac-startup-1@' + REF
OPERATION = 'ac_startup'
BACKUP = Path('/data/horus-ac-startup.json')
ASSET = {'ref': REF, 'files': [{'path': 'horus-security-kiosk.js', 'size': 546999,
    'sha256': 'd71c5d7225581c52eefdcb5c2ccfb54b95182ff9484860fdd4167f779713df06', 'register': True}]}
PRIOR = prior.ASSET['files'][0]
VERSION = '1.1.0'
SOURCE = 'home_assistant/custom_components/horus_ac_read/'
# In the order they are replaced: what a restart in between would load first comes last.
FILES = {'services.yaml': ('2b50e60e3ac96d26220ebfce14d5086b05fc9e21', 1199),
         'manifest.json': ('544e124e13cceb676668a9c622deed1b8ea5821b', 272),
         '__init__.py': ('d36cbb2fc955d4e225f73f9e9348f1a36464a0c8', 20451)}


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


def active(r):
    return bool(r) and r.get('status') != 'rolled_back'


def component(pins):
    config, target = prior.places()
    return hw.installed_matches(target, pins) and len(prior.LINE.findall(config.read_bytes())) == 1


def predecessor(entry):
    return any(entry.get('before') == item['sha256'] and assets.same(entry.get('old'), assets.desired(item))
               for item in (PRIOR, experience.PRIOR))


def verified_dependencies(entry, resource, script, api, helper):
    if entry['before'] == PRIOR['sha256']:
        return prior.phase(resource, script, api, helper) == 'installed'
    # The exact popup-state asset can be live after a dashboard-only rollback.
    # Verify the dependencies of the newer frontend independently of its missing predecessor.
    record = prior.record() or {}
    return (record.get('status') == 'installed' and record.get('ref') == prior.REF
            and component(prior.FILES) and bridge_dependencies(script, api, helper))


def bridge_dependencies(script, api, helper):
    ac_scripts = prior.presets()
    return (prior.scripts_are(script, ac_scripts)
            and all(experience.same_script(script(key), value)
                    for key, value in experience.presets().items() if key not in ac_scripts)
            and experience.automation(api) == experience.awake.config()
            and experience.nursery_running(api)
            and remote_refine.complete(script, api, helper))


def popupstate_blocker(resource, script, api, helper):
    """Explain why the known older dashboard does not yet qualify for the upgrade."""
    entry = assets.plan(ASSET, resource)[0]
    if entry['before'] != experience.PRIOR['sha256']:
        return None
    if assets.pending():
        return 'An earlier dashboard transaction still needs recovery.'
    if not predecessor(entry):
        return 'The dashboard file is recognized, but its Lovelace resource registration does not match.'
    record = prior.record() or {}
    if record.get('status') != 'installed' or record.get('ref') != prior.REF or not component(prior.FILES):
        return 'The verified AC setpoints installation record or component files do not match.'
    if not bridge_dependencies(script, api, helper):
        return 'A required AC or remote script, kiosk helper, or nursery automation could not be verified.'
    return None


def ours_live():
    return assets.hash_or_none(assets.read(PRIOR['path'])) == ASSET['files'][0]['sha256']


def unfinished_or_live():
    """Local files only: something of ours may still be in Home Assistant, so releases below must not be touched."""
    r = record()
    return active(r) and (r.get('status') != 'installed' or ours_live() or component(FILES))


def phase(resource, script, api, helper):
    """'new' | 'blocked' | 'staged' | 'installed' | 'superseded' | 'waiting' | 'recovery_required'."""
    r = record()
    if assets.pending():
        return 'recovery_required' if active(r) else 'waiting'
    entry = assets.plan(ASSET, resource)[0]
    if active(r):
        if r.get('status') == 'staged':
            return ('staged' if component(FILES) and predecessor(entry)
                    and entry['before'] == r.get('predecessor', PRIOR['sha256']) else 'recovery_required')
        if r.get('status') != 'installed':
            return 'recovery_required'
        if entry.get('before') != ASSET['files'][0]['sha256']:
            return 'recovery_required' if predecessor(entry) else 'superseded'
        assets.verify(ASSET, resource)
        return 'installed' if component(FILES) and prior.scripts_are(script, prior.presets()) else 'recovery_required'
    if not predecessor(entry) or not verified_dependencies(entry, resource, script, api, helper):
        return 'waiting'
    return 'new' if prior.frigidaire()[0] else 'blocked'


def put(files):
    """Each file is replaced whole; the folder is never missing or empty."""
    _config, target = prior.places()
    for name in FILES:
        path = target / name
        if path.is_symlink():
            raise ValueError('Unexpected component file')
        if not path.exists() or path.read_bytes() != files[name]:
            assets.atomic(path, files[name], 0o644)


def saved(r):
    files = {name: base64.b64decode(r['component'][name]) for name in FILES}
    for name, raw in files.items():
        if (hw.blob(raw), len(raw)) != prior.FILES[name]:
            raise ValueError('The saved component files are damaged')
    return files


def only_known_files():
    """Every file is exactly the old or the new one, also halfway through a replacement."""
    _config, target = prior.places()
    names = {p.name for p in target.iterdir() if p.name != '__pycache__'} if target.is_dir() else set()
    known = names == set(FILES) and all(
        not (target / n).is_symlink() and (hw.blob((target / n).read_bytes()), (target / n).stat().st_size) in (FILES[n], prior.FILES[n]) for n in FILES)
    if not known:
        raise ValueError('The horus_ac_read files were changed; refusing destructive rollback')


def fetch_exact(fetch, name, pin):
    item = fetch(SOURCE + name, ref=REF)
    if not isinstance(item, dict) or item.get('encoding') != 'base64' or item.get('sha') != pin[0]:
        raise ValueError('Pinned component file unavailable: ' + name)
    raw = base64.b64decode(item['content'])
    if len(raw) != pin[1] or hw.blob(raw) != pin[0]:
        raise ValueError('Pinned component file mismatch: ' + name)
    return raw


def stage(fetch, resource, script, api, helper, validate):
    """The approved step before the restart. The dashboard is not touched yet."""
    state = phase(resource, script, api, helper)
    if state != 'new':
        raise ValueError(prior.frigidaire()[1] if state == 'blocked' else 'The installed and verified 0.3.82 release is required first')
    files = {name: fetch_exact(fetch, name, pin) for name, pin in FILES.items()}
    manifest = json.loads(files['manifest.json'])
    if (manifest.get('domain'), manifest.get('version')) != (prior.DOMAIN, VERSION):
        raise ValueError('Unexpected component manifest')
    compile(files['__init__.py'], '__init__.py', 'exec')
    _config, target = prior.places()
    entry = assets.plan(ASSET, resource)[0]
    if not predecessor(entry) or not verified_dependencies(entry, resource, script, api, helper):
        raise ValueError('The verified dashboard predecessor changed before staging')
    r = {'status': 'staging', 'ref': REF, 'journal': None, 'predecessor': entry['before'],
         'component': {name: base64.b64encode((target / name).read_bytes()).decode() for name in FILES}}
    saved(r)
    save(r)
    try:
        put(files)
        if not component(FILES):
            raise ValueError('Component installation did not verify')
        validate()
        r['status'] = 'staged'
        save(r)
    except Exception as failure:
        try:
            put(saved(r))
            if not component(prior.FILES):
                raise ValueError('Component restoration did not verify')
            r['status'] = 'rolled_back'
            save(r)
        except Exception as recovery:
            raise ValueError('Staging failed and needs recovery; do not restart: ' + type(failure).__name__ + ' / ' + str(recovery)) from failure
        raise
    return ('horus_ac_read ' + VERSION + ' is in place and the configuration verified. The dashboard changes only after '
            'Home Assistant has restarted and reports it ready. No AC was commanded.')


def not_ready(api):
    """Why the dashboard must not be activated yet, or None. Asks Frigidaire for nothing."""
    sensor = api(prior.SENSOR, missing=True)
    about = sensor.get('attributes') or {} if isinstance(sensor, dict) else {}
    if about.get('component_version') != VERSION:
        return 'Home Assistant has not loaded horus_ac_read ' + VERSION + ' yet.'
    if sensor.get('state') != 'ready':
        return ('horus_ac_read is loaded but reports “' + str(sensor.get('state')) + '” for Frigidaire ' + str(about.get('frigidaire_version')) + '.'
                + (' Problem: ' + str(about['problem']) + '.' if about.get('problem') else ''))
    return None


def complete(fetch, resource, script, api, helper, refresh, retry=False):
    """The approved step after the restart. Safe to repeat; returns (finished, text)."""
    r = record()
    if not r or r.get('status') != 'staged':
        return True, 'Nothing is waiting to be activated.'
    if r.get('halted') and not retry:
        return True, r['halted']
    if phase(resource, script, api, helper) != 'staged':
        raise ValueError('The staged release changed; restore it')
    reason = not_ready(api)
    if reason:
        return False, reason
    if not prior.scripts_are(script, prior.presets()):
        r['halted'] = 'An AC script was edited after approval. Put it back and try again, or restore.'
        save(r)
        return True, r['halted']
    entries = assets.plan(ASSET, resource)
    if entries[0]['before'] == experience.PRIOR['sha256'] and not bridge_dependencies(script, api, helper):
        raise ValueError('A dashboard dependency changed after approval')
    r.update(status='activating', halted=None)
    save(r)
    try:
        r['journal'] = assets.install(ASSET, assets.digest(assets.canonical(entries)), fetch, resource, {'operation': OPERATION})
        save(r)
        assets.verify(ASSET, resource)
        assets.finish(r['journal'])
        r['status'] = 'installed'
        save(r)
    except Exception as failure:
        try:
            restore_frontend(r, resource)
            r.update(status='staged', journal=None, halted='Activation failed (' + type(failure).__name__ + '); the previous dashboard is back. Try again, or restore.')
            save(r)
        except Exception as recovery:
            r = record() or r
            r.update(status='recovery_required', original_error=type(failure).__name__, recovery_error=type(recovery).__name__)
            try:
                save(r)
            except OSError:
                pass        # the earlier 'activating' record still reads as recovery_required
            raise ValueError('Activation failed and rollback requires recovery: ' + type(failure).__name__ + ' / ' + type(recovery).__name__) from failure
        raise
    return True, 'AC target sync installed and verified. No AC was commanded.' + prior.prior.prior.reload_note(refresh)


def own_journal():
    """This release's unfinished asset transaction, found by content when our record does not name it."""
    matches = [name for name in assets.pending()
               if assets.load(name).get('context', {}).get('operation') == OPERATION
               and [x.get('item') for x in assets.load(name).get('entries', [])] == ASSET['files']]
    if len(matches) > 1:
        raise ValueError('Ambiguous release journals')
    return matches[0] if matches else None


def restore_frontend(r, resource):
    journal = r.get('journal') or own_journal()
    if journal:
        assets.check_restore(journal, resource)
        assets.restore(journal, resource)
    if ours_live():
        raise ValueError('Release frontend is still live and has no rollback journal; nothing else was changed')


def restore(resource, refresh):
    """The dashboard, then the component files. Can be repeated after a failure at any step."""
    r = record()
    if not active(r) or r.get('ref') != REF:
        raise ValueError('Verified rollback record required')
    # Refuse before changing anything if the last step could not be done.
    old = saved(r)
    only_known_files()
    note = ''
    if r.get('status') not in ('staged', 'staging', 'dashboard_restored'):      # the dashboard never changed, or is back already
        restore_frontend(r, resource)
        r['status'] = 'dashboard_restored'
        save(r)
        note = prior.prior.prior.reload_note(refresh)
    put(old)
    if not component(prior.FILES):
        raise ValueError('Component restoration did not verify')
    r['status'] = 'rolled_back'
    save(r)
    return 'The previous dashboard is in use, and horus_ac_read ' + prior.VERSION + ' is back in place.' + note
