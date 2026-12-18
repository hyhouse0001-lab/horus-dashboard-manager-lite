"""Owner-approved Entertainment remote: one frontend asset on top of the installed dashboard experience release.

Same transaction as earlier frontend releases: exact predecessor, hash-checked download, journal before the
first write, read-back, automatic restore on failure. Scripts and automations are not touched.
"""
import asset_manager as assets
import dashboard_experience_upgrade as prior

REF = '661f22f64bdb177d6a2e3fc53ef345c3c34c67a2'
RELEASE_ID = 'entertainment-remote-1@' + REF
OPERATION = 'entertainment_remote'
ASSET = {'ref': REF, 'files': [{'path': 'horus-security-kiosk.js', 'size': 531709,
    'sha256': '3da22bf9b1ea2ab74e643461f28e0ee41cdbff7e8aa1540bf27b467a06783e7e', 'register': True}]}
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

def reload_note(refresh):
    return ' The wall kiosk browser was reloaded.' if refresh() else ' The wall kiosk did not confirm its reload: reload it once by hand.'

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
    return 'New Entertainment remote installed and verified. No Core restart and no TV command.' + reload_note(refresh)

def restore(resource, script, api, refresh=lambda: True):
    name = journal() or journal('pending')
    if not name:
        raise ValueError('This frontend was not installed by DBM, so there is no backup here to restore. Restore it from a Home Assistant backup')
    assets.check_restore(name, resource)
    assets.restore(name, resource)
    done = 'Previous Entertainment remote restored exactly.' + reload_note(refresh)
    try:
        below = prior.phase(resource, script, api)
    except Exception:       # Home Assistant unreachable now must not turn a finished restore into an error
        below = 'unknown'
    return done if below == 'installed' else done + ' The release below it could not be verified just now; check it in DBM.'
