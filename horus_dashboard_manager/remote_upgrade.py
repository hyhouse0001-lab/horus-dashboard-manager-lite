"""Owner-approved Entertainment remote: one frontend asset on top of the installed dashboard experience release.

Same transaction as earlier frontend releases: exact predecessor, hash-checked download, journal before the
first write, read-back, automatic restore on failure. Scripts and automations are not touched.
"""
import asset_manager as assets
import dashboard_experience_upgrade as prior

REF = '969550e97eefff351e2137279e7a8d7247290a4f'
RELEASE_ID = 'entertainment-remote-1@' + REF
OPERATION = 'entertainment_remote'
ASSET = {'ref': REF, 'files': [{'path': 'horus-security-kiosk.js', 'size': 531510,
    'sha256': '0c7cafe18164b02becbbfa1f4a03a12019c3e0e69a8187d3a7a98eea9967cf41', 'register': True}]}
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

def phase(resource, script, api):
    """'new' | 'installed' | 'waiting' | 'recovery_required'."""
    if assets.pending():
        return 'recovery_required' if journal('pending') else 'waiting'
    entry = assets.plan(ASSET, resource)[0]
    if entry.get('before') == ASSET['files'][0]['sha256']:
        assets.verify(ASSET, resource)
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
        raise ValueError('No Entertainment remote installation to restore')
    assets.check_restore(name, resource)
    assets.restore(name, resource)
    refresh()       # the old page is live again either way
    if prior.phase(resource, script, api) != 'installed':
        raise ValueError('Previous frontend restored, but its release did not verify; inspect it in DBM')
    return 'Previous Entertainment remote restored exactly.'
