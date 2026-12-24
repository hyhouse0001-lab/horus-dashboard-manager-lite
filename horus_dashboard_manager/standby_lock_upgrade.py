"""Owner-approved centring of the lock on the standby screen: one frontend asset on the installed AC target sync (0.3.83/0.3.84).

Presentation only. No component, script, helper, automation or configuration is written, no device is commanded and
Core is not restarted. The previous file is kept in the asset journal; the wall kiosk browser reloads once.
"""
import asset_manager as assets
import ac_startup_upgrade as prior
import remote_upgrade

REF = '2f4255f124f48e95d72a0fb2d57371754145b41f'
RELEASE_ID = 'standby-lock-1@' + REF
OPERATION = 'standby_lock'
ASSET = {'ref': REF, 'files': [{'path': 'horus-security-kiosk.js', 'size': 547190,
    'sha256': '525b2a97e378687f05084fdcb1375d8f3acf7348d7fb790d2fae3456ebfd667c', 'register': True}]}
PRIOR = prior.ASSET['files'][0]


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


def unfinished_or_live():
    """Local files only: ours is in place or half way, so the releases below must not be touched."""
    item = ASSET['files'][0]
    return bool(journal('pending') or (journal('installed') and assets.hash_or_none(assets.read(item['path'])) == item['sha256']))


def phase(resource, script, api, helper):
    """'new' | 'installed' | 'waiting' | 'recovery_required'."""
    if assets.pending():
        return 'recovery_required' if journal('pending') else 'waiting'
    entry = assets.plan(ASSET, resource)[0]
    if entry['before'] == ASSET['files'][0]['sha256']:
        if not journal('installed'):
            return 'waiting'        # not put there by this release: nothing of ours to restore, so it must not hold up the others
        return 'installed' if assets.same(entry['old'], entry['new']) else 'recovery_required'
    return 'new' if predecessor(entry) and prior.phase(resource, script, api, helper) == 'installed' else 'waiting'


def apply(fetch, resource, script, api, helper, refresh):
    if phase(resource, script, api, helper) != 'new':
        raise ValueError('The installed and verified AC target sync release is required first')
    entries = assets.plan(ASSET, resource)
    if not predecessor(entries[0]):
        raise ValueError('The dashboard file changed before installation')
    name = assets.install(ASSET, assets.digest(assets.canonical(entries)), fetch, resource, {'operation': OPERATION})
    try:
        assets.verify(ASSET, resource)
        assets.finish(name)
    except Exception as failure:
        try:
            assets.restore(name, resource)
        except Exception as recovery:
            raise ValueError('Installation failed and rollback requires recovery: ' + type(failure).__name__ + ' / ' + type(recovery).__name__) from failure
        raise
    return 'The standby lock is centred: installed and verified. No restart and no device command.' + remote_upgrade.reload_note(refresh)


def restore(resource, refresh):
    """The previous dashboard file. Can be repeated after a failure."""
    name = journal('pending') or journal('installed')
    if not name:
        raise ValueError('No verified backup of the previous dashboard file')
    assets.check_restore(name, resource)
    assets.restore(name, resource)
    return 'The previous dashboard file is in use.' + remote_upgrade.reload_note(refresh)
