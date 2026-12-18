"""Owner-approved Entertainment remote: one frontend asset on top of the installed dashboard experience release.

Same transaction as earlier frontend releases: exact predecessor, hash-checked download, journal before the
first write, read-back, automatic restore on failure. Scripts and automations are not touched.
"""
import asset_manager as assets
import dashboard_experience_upgrade as prior

REF = '8c4b0242d983311a3fbded8513f4c83761571ac0'
RELEASE_ID = 'entertainment-remote-1@' + REF
OPERATION = 'entertainment_remote'
ASSET = {'ref': REF, 'files': [{'path': 'horus-security-kiosk.js', 'size': 531543,
    'sha256': '4bacee629edb8ce59b0739f227a0d9d13d5fed21b14b3abe4cb8e6fb703ac981', 'register': True}]}
PRIOR = prior.ASSET['files'][0]

def predecessor(entry):
    return entry.get('before') == PRIOR['sha256'] and assets.same(entry.get('old'), assets.desired(PRIOR))

def own(name, status):
    record = assets.load(name)
    entries = record.get('entries', [])
    return (record.get('context', {}).get('operation') == OPERATION and record.get('status') == status
            and len(entries) == 1 and entries[0].get('item') == ASSET['files'][0] and predecessor(entries[0]))

def journal(status='installed'):
    found = [(p.stat().st_mtime_ns, p.stem) for p in assets.JOURNALS.glob('*.json') if own(p.stem, status)]
    return max(found)[1] if found else None

def live_and_ours():
    """Local files only: our asset is in place and our journal can restore it."""
    item = ASSET['files'][0]
    return assets.hash_or_none(assets.read(item['path'])) == item['sha256'] and bool(journal() or journal('pending'))

def phase(resource, script, api):
    """'new' | 'installed' | 'waiting' | 'recovery_required'."""
    if assets.pending():
        return 'recovery_required' if journal('pending') else 'waiting'
    entry = assets.plan(ASSET, resource)[0]
    if entry.get('before') == ASSET['files'][0]['sha256']:
        try:
            assets.verify(ASSET, resource)
        except assets.AssetError:
            return 'recovery_required'      # the file is live but its registration was altered
        return 'installed' if journal() else 'recovery_required'
    # The scripts this remote calls belong to the release below it: that one must be complete and verified.
    return 'new' if predecessor(entry) and prior.phase(resource, script, api) == 'installed' else 'waiting'

def apply(fetch, resource, script, api, refresh):
    if phase(resource, script, api) != 'new':
        raise ValueError('The installed and verified dashboard experience release is required first')
    entries = assets.plan(ASSET, resource)
    if not predecessor(entries[0]):
        raise ValueError('Frontend predecessor changed')
    name = assets.install(ASSET, assets.digest(assets.canonical(entries)), fetch, resource, {'operation': OPERATION})
    try:
        assets.verify(ASSET, resource)
        assets.finish(name)
    except Exception:
        assets.restore(name, resource)
        raise
    refresh()
    return 'New Entertainment remote installed and verified. No Core restart. No device was commanded.'

def restore(resource, script, api, refresh=lambda: None):
    name = journal() or journal('pending')
    if not name:
        raise ValueError('This frontend was not installed by DBM, so there is no backup here to restore. Restore it from a Home Assistant backup')
    assets.check_restore(name, resource)
    assets.restore(name, resource)
    refresh()       # the old page is live again either way
    if prior.phase(resource, script, api) != 'installed':
        return 'Previous Entertainment remote restored exactly. The release below it reports a problem of its own; see DBM.'
    return 'Previous Entertainment remote restored exactly.'
