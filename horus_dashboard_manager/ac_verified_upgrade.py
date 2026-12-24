"""Owner-approved verified AC setpoints (horus-home-os issue #92): one component, five scripts, one frontend asset.

  approve    save configuration.yaml, add horus_ac_read and its one configuration line, Core check, one Core restart
  complete   after the restart, and only once Home Assistant reports the component loaded, the installed Frigidaire
             integration supported and a verified read answered: the five scripts, then the frontend
  rollback   the frontend, then the released scripts, and only then the component; one Core restart

The scripts replace the released ones under the same IDs, only while those are unedited. The new scripts and frontend
are never live without the component they need. No AC, or any other device, is commanded by any step.
"""
import base64
import json
import re
import shutil
from pathlib import Path

import asset_manager as assets
import household_watchdogs_install as hw
import remote_refine_upgrade as prior
from ac_verified_presets import ACS, presets
from tv_power_presets import presets as released_presets

REF = 'de084026dd80c06ea3e295631e0461a95b22ea53'
RELEASE_ID = 'ac-verified-1@' + REF
OPERATION = 'ac_verified'
BACKUP = Path('/data/horus-ac-verified.json')
ROOT = Path('/homeassistant')
ASSET = {'ref': REF, 'files': [{'path': 'horus-security-kiosk.js', 'size': 542090,
    'sha256': 'b9ec52360562be549dbede76de96ff3c5fe8f5d9b44488b1d675643c309887e6', 'register': True}]}
PRIOR = prior.ASSET['files'][0]
DOMAIN, VERSION, SENSOR = 'horus_ac_read', '1.0.0', 'states/sensor.horus_ac_read'
SOURCE = 'home_assistant/custom_components/horus_ac_read/'
FILES = {'__init__.py': ('c83de534369457035cc5eb8610e0c7b7a5429122', 16800),
         'manifest.json': ('bc44d2b55330e8c02929c4186ef5ff71355dc643', 272),
         'services.yaml': ('6b84f54c1b6b5a70593788b1e181c17d79876d99', 890)}
FRAGMENT = b'horus_ac_read:\n'
# The integration these reads were tested with: version and library, as its own manifest names them.
FRIGIDAIRE = {'0.4.6': 'frigidaire==2.0.1'}
LINE = re.compile(rb'(?m)^horus_ac_read:[ \t]*\r?(?:\n|\Z)(?![ \t]+\S)')


def released():
    return {k: v for k, v in released_presets().items() if k in presets()}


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


def places():
    config, target = ROOT / 'configuration.yaml', ROOT / 'custom_components' / DOMAIN
    if config.is_symlink() or not config.is_file() or target.parent.is_symlink() or not target.parent.is_dir() or target.is_symlink():
        raise ValueError('Unexpected Home Assistant configuration layout')
    return config, target


def frigidaire():
    """(supported, text) for the integration on disk. Nothing is asked of it."""
    try:
        manifest = json.loads((ROOT / 'custom_components' / 'frigidaire' / 'manifest.json').read_text())
        version, needs = str(manifest['version']), manifest.get('requirements') or []
    except (OSError, ValueError, KeyError, TypeError):
        return False, 'The Frigidaire integration was not found in Home Assistant’s custom components.'
    if FRIGIDAIRE.get(version) in needs:
        return True, 'Frigidaire ' + version + ' is installed, the tested version.'
    return False, ('Frigidaire ' + version + ' (' + (', '.join(map(str, needs)) or 'no library named') + ') is installed. Tested: '
                   + ', '.join(v + ' (' + lib + ')' for v, lib in FRIGIDAIRE.items()) + '.')


def component_ok(config, target):
    return hw.installed_matches(target, FILES) and len(LINE.findall(config.read_bytes())) == 1


def predecessor(entry):
    return entry.get('before') == PRIOR['sha256'] and assets.same(entry.get('old'), assets.desired(PRIOR))


def scripts_are(script, documents):
    return all(prior.same_script(script(k), v) for k, v in documents.items())


def unfinished_or_live():
    """Local files only: something of ours may still be in Home Assistant, so releases below must not be touched."""
    r = record()
    return active(r) and (r.get('status') != 'installed' or (ROOT / 'custom_components' / DOMAIN).exists()
                          or assets.hash_or_none(assets.read(PRIOR['path'])) == ASSET['files'][0]['sha256'])


def phase(resource, script, api, helper):
    """'new' | 'blocked' | 'staged' | 'installed' | 'superseded' | 'waiting' | 'recovery_required'."""
    r = record()
    if assets.pending():
        return 'recovery_required' if active(r) else 'waiting'
    config, target = places()
    entry = assets.plan(ASSET, resource)[0]
    if active(r):
        if r.get('status') == 'staged':
            return 'staged' if component_ok(config, target) and predecessor(entry) else 'recovery_required'
        if r.get('status') != 'installed':
            return 'recovery_required'
        if entry.get('before') != ASSET['files'][0]['sha256']:
            return 'recovery_required' if predecessor(entry) else 'superseded'
        assets.verify(ASSET, resource)
        return 'installed' if component_ok(config, target) and scripts_are(script, presets()) else 'recovery_required'
    if (target.exists() or hw._key_present(config.read_bytes(), DOMAIN) or not predecessor(entry)
            or prior.phase(resource, script, api, helper) != 'installed' or not scripts_are(script, released())):
        return 'waiting'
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
    if len(LINE.findall(current)) != 1 or len(re.findall(rb'horus_ac_read\s*[\'"]?\s*:', current)) != 1:
        raise ValueError('The horus_ac_read entry in configuration.yaml was edited; remove it by hand, then restore again. Nothing else was changed')
    return LINE.sub(b'', current)


def remove_component(r):
    config, target = places()
    current = config.read_bytes()
    wanted = without_line(r, current)
    if target.exists() and not hw.installed_matches(target, FILES):
        raise ValueError('The horus_ac_read files were changed; refusing destructive rollback')
    # The line first: a line without its component would fail the next configuration check.
    if wanted != current:
        assets.atomic(config, wanted, config.stat().st_mode & 0o777)
    if target.exists():
        shutil.rmtree(target)
    if target.exists() or hw._key_present(config.read_bytes(), DOMAIN):
        raise ValueError('Component removal did not verify')


def stage(fetch, resource, script, api, helper, validate):
    """The approved step before the restart. The scripts and the frontend are not touched yet."""
    state = phase(resource, script, api, helper)
    if state != 'new':
        raise ValueError(frigidaire()[1] if state == 'blocked' else 'The installed and verified 0.3.81 release is required first')
    config, target = places()
    files = {name: fetch_exact(fetch, name, pin) for name, pin in FILES.items()}
    manifest = json.loads(files['manifest.json'])
    if (manifest.get('domain'), manifest.get('version')) != (DOMAIN, VERSION):
        raise ValueError('Unexpected component manifest')
    compile(files['__init__.py'], '__init__.py', 'exec')
    original = config.read_bytes()
    r = {'status': 'staging', 'ref': REF, 'journal': None, 'configuration': base64.b64encode(original).decode()}
    save(r)
    prepared = None
    try:
        prepared = hw._write_dir(target.parent, '.horus-ac-read-', files)
        prepared.rename(target)
        prepared = None
        if config.read_bytes() != original:
            raise ValueError('configuration.yaml changed during installation')
        assets.atomic(config, with_line(original), config.stat().st_mode & 0o777)
        if not component_ok(config, target):
            raise ValueError('Component installation did not verify')
        validate()
        r['status'] = 'staged'
        save(r)
    except Exception as failure:
        if prepared is not None and prepared.exists():
            shutil.rmtree(prepared)
        try:
            remove_component(r)
            r['status'] = 'rolled_back'
            save(r)
        except Exception as recovery:
            raise ValueError('Staging failed and needs recovery; do not restart: ' + type(failure).__name__ + ' / ' + str(recovery)) from failure
        raise
    return ('horus_ac_read ' + VERSION + ' added and the configuration verified. The AC scripts and the dashboard change only after '
            'Home Assistant has restarted and the component has answered. No AC was commanded.')


def not_loaded(api):
    """What the component itself reports, if that is not 'ready'. Asks Frigidaire for nothing."""
    sensor = api(SENSOR, missing=True)
    about = sensor.get('attributes') or {} if isinstance(sensor, dict) else {}
    if about.get('component_version') != VERSION:
        return 'Home Assistant has not loaded horus_ac_read yet.'
    if sensor.get('state') != 'ready':
        return ('horus_ac_read is loaded but reports “' + str(sensor.get('state')) + '” for Frigidaire ' + str(about.get('frigidaire_version')) + '.'
                + (' Problem: ' + str(about['problem']) + '.' if about.get('problem') else ''))
    return None


def not_ready(api):
    """Why the new scripts must not be activated yet, or None. Includes a verified read of the ACs."""
    reason = not_loaded(api)
    if reason:
        return reason
    answers = {}
    for room, entity in ACS.items():
        reply = api('services/' + DOMAIN + '/read?return_response', 'POST', {'entity_id': entity})
        answers[room] = reply.get('service_response') if isinstance(reply, dict) else None
        if not isinstance(answers[room], dict):
            return 'horus_ac_read did not answer for ' + room + '.'
        if answers[room].get('reason') in ('fetch_failed', 'backoff', 'busy', 'timeout'):
            return 'Frigidaire is not answering right now (' + answers[room]['reason'] + ').'     # do not ask it four more times
    broken = [room for room, a in answers.items() if a.get('reason') in ('unsupported_integration', 'no_live_entity')]
    if broken:
        return 'These ACs cannot be verified: ' + ', '.join(broken) + '.'
    if not any(a.get('ok') is True and type(a.get('target')) in (int, float) for a in answers.values()):
        return 'No AC returned a verified setpoint yet (' + ', '.join(sorted({str(a.get('reason')) for a in answers.values()})) + ').'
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
    if not scripts_are(script, released()):
        r['halted'] = 'An AC script was edited after approval, so it was not replaced. Put it back and try again, or restore.'
        save(r)
        return True, r['halted']
    entries = assets.plan(ASSET, resource)
    r.update(status='activating', halted=None)
    save(r)
    try:
        # Server side first: the new frontend must never be live without what it calls.
        for k, v in presets().items():
            script(k, 'POST', v)
            if not prior.same_script(script(k), v):
                raise ValueError('Script installation did not verify')
        r['journal'] = assets.install(ASSET, assets.digest(assets.canonical(entries)), fetch, resource, {'operation': OPERATION})
        save(r)
        assets.verify(ASSET, resource)
        assets.finish(r['journal'])
        r['status'] = 'installed'
        save(r)
    except Exception as failure:
        try:
            restore_dashboard(r, resource, script)
            r.update(status='staged', journal=None, halted='Activation failed (' + type(failure).__name__ + '); the released scripts and dashboard are back. Try again, or restore.')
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
    return True, 'Verified AC setpoints installed and verified. No AC was commanded.' + prior.prior.reload_note(refresh)


def own_journal():
    """This release's unfinished asset transaction, found by content when our record does not name it."""
    matches = [name for name in assets.pending()
               if assets.load(name).get('context', {}).get('operation') == OPERATION
               and [x.get('item') for x in assets.load(name).get('entries', [])] == ASSET['files']]
    if len(matches) > 1:
        raise ValueError('Ambiguous release journals')
    return matches[0] if matches else None


def restore_dashboard(r, resource, script):
    """The released frontend, then the released scripts. Each script is checked before anything changes."""
    new, old = presets(), released()
    for k in new:
        actual = script(k)
        if not prior.same_script(actual, new[k]) and not prior.same_script(actual, old[k]):
            raise ValueError('An AC script changed outside this release; refusing destructive rollback')
    journal = r.get('journal') or own_journal()
    if journal:
        assets.check_restore(journal, resource)
        assets.restore(journal, resource)
    if assets.plan(ASSET, resource)[0].get('before') == ASSET['files'][0]['sha256']:
        raise ValueError('Release frontend is still live and has no rollback journal; nothing else was changed')
    for k, v in old.items():
        if not prior.same_script(script(k), v):
            script(k, 'POST', v)
            if not prior.same_script(script(k), v):
                raise ValueError('Script restoration did not verify')


def restore(resource, script, refresh):
    """Everything back, the component last. Can be repeated after a failure at any step."""
    r = record()
    if not active(r) or r.get('ref') != REF:
        raise ValueError('Verified rollback record required')
    # Refuse before changing anything if the last step could not be done.
    config, target = places()
    without_line(r, config.read_bytes())
    if target.exists() and not hw.installed_matches(target, FILES):
        raise ValueError('The horus_ac_read files were changed; refusing destructive rollback')
    note = ''
    if r.get('status') not in ('staged', 'staging', 'dashboard_restored'):      # those never changed, or already restored, the scripts
        restore_dashboard(r, resource, script)
        r['status'] = 'dashboard_restored'
        save(r)
        note = prior.prior.reload_note(refresh)
    remove_component(r)
    r['status'] = 'rolled_back'
    save(r)
    return 'The released AC scripts and dashboard are in use, and horus_ac_read was removed.' + note
