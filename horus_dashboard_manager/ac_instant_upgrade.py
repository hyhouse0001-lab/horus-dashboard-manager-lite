"""Frontend-only AC instant controls successor. Exact centred standby asset, ready backend, explicit approval.
The existing asset journal contains and verifies the actual prior bytes and resource registration.
No Core restart, script change, component change or climate command is performed.
"""
import asset_manager as assets
import ac_startup_upgrade as prior
import ac_verified_upgrade as verified
import standby_lock_upgrade as standby
import remote_upgrade

REF = '87abfe236a82aa43c2f04b3366e8a6ed9a6fa6fa'
ASSET = {'ref': REF, 'files': [{'path': 'horus-security-kiosk.js', 'size': 549332,
    'sha256': 'dbfec0857aab6ebb50cc9692d683c17a0ec85b210b4c51f48c0520a336a32f56', 'register': True}]}
OPERATION = 'ac_instant_controls'
RELEASE_ID = 'ac-instant-1@' + REF


def predecessor(entry):
    item = standby.ASSET['files'][0]
    return entry['before'] == item['sha256'] and assets.same(entry['old'], assets.desired(item))


def journal():
    matches = []
    for path in assets.JOURNALS.glob('*.json'):
        record = assets.load(path.stem)
        if record.get('context', {}).get('operation') != OPERATION or record.get('status') == 'restored':
            continue
        entries = record.get('entries', [])
        if (record.get('status') not in ('pending', 'installed') or len(entries) != 1
                or entries[0].get('item') != ASSET['files'][0] or not predecessor(entries[0])):
            raise ValueError('Unexpected AC controls recovery journal; refusing to overwrite')
        matches.append((path.stem, record['status']))
    if len(matches) > 1:
        raise ValueError('Ambiguous AC controls recovery journals')
    return matches[0] if matches else (None, None)


def ready(resource, script, api, helper):
    return (standby.phase(resource, script, api, helper) == 'installed'
            and prior.component(prior.FILES) and verified.scripts_are(script, verified.presets())
            and verified.frigidaire()[0] and prior.not_ready(api) is None)


def phase(resource, script, api, helper):
    name, status = journal()
    live = assets.hash_or_none(assets.read(ASSET['files'][0]['path']))
    previous = standby.ASSET['files'][0]['sha256']
    ours = ASSET['files'][0]['sha256']
    if name:
        if live not in (previous, ours):
            return 'superseded'
        if status == 'pending' or assets.pending():
            return 'recovery_required'
        if live != ours:
            return 'recovery_required'
        assets.verify(ASSET, resource)
        # Check the still-required component and scripts without asking Frigidaire.
        return 'installed' if (prior.component(prior.FILES) and verified.scripts_are(script, verified.presets())
                               and prior.not_ready(api) is None) else 'recovery_required'
    if live == ours:
        return 'unowned'  # no authentic rollback journal: do not offer an impossible Restore
    if live != previous or assets.pending():
        return 'waiting'
    entry = assets.plan(ASSET, resource)[0]
    if not predecessor(entry) or not standby.journal('installed'):
        return 'waiting'   # a manually copied standby file is not an owned predecessor
    return 'new' if ready(resource, script, api, helper) else 'blocked'


def apply(fetch, resource, script, api, helper, refresh):
    if phase(resource, script, api, helper) != 'new':
        raise ValueError('Verify the exact installed centred standby lock release and ready AC component first')
    entries = assets.plan(ASSET, resource)
    if not predecessor(entries[0]) or not ready(resource, script, api, helper):
        raise ValueError('AC controls predecessor changed before approval')
    # Download and verify before mutation; asset_manager checks the plan again during the transaction.
    name = assets.install(ASSET, assets.digest(assets.canonical(entries)), fetch, resource, {'operation': OPERATION})
    try:
        assets.verify(ASSET, resource)
        if not prior.component(prior.FILES) or not verified.scripts_are(script, verified.presets()) or prior.not_ready(api):
            raise ValueError('Required AC backend changed during installation')
        assets.finish(name)
    except Exception:
        assets.restore(name, resource)
        raise
    return 'Instant AC controls installed and verified. No Core restart or AC command.' + remote_upgrade.reload_note(refresh)


def restore(resource, refresh):
    name, _status = journal()
    if not name:
        raise ValueError('No verified AC controls rollback journal; nothing was changed')
    if any(other != name for other in assets.pending()):
        raise ValueError('Another asset transaction must be recovered first')
    assets.check_restore(name, resource)
    # Make an interrupted rollback discoverable even when the installed record previously said complete.
    assets.mark_pending(name)
    assets.restore(name, resource)
    try:
        if not predecessor(assets.plan(ASSET, resource)[0]):
            raise ValueError('Previous centred standby frontend did not verify after rollback')
    except Exception:
        # Do not unlock the predecessor if the final registration/readback failed.
        assets.mark_pending(name)
        raise
    return 'Previous centred standby dashboard restored exactly. No Core restart.' + remote_upgrade.reload_note(refresh)
