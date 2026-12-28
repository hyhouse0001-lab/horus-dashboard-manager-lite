"""Owner-approved: every page fills its screen, has its way out and answers to a tap. Two dashboard files, on top of AC On at Cool 70 (0.3.95).

No component, script, helper, automation or configuration is written, no device is commanded and Core is not restarted.
Both previous files and their registrations are kept in the asset journal; the wall kiosk browser reloads once.
"""
import asset_manager as assets
import remote_upgrade

REF = 'e7e24d9709bfb7635a2779588cf7cf70da988207'
RELEASE_ID = 'page-way-out-1@' + REF
OPERATION = 'page_way_out'
ASSET = {'ref': REF, 'files': [
    {'path': 'horus-security-kiosk.js', 'size': 575299, 'sha256': 'd2e4ad3f973e628c3d294d6dc078cf5b687f4f10b531759de65841ee17a55e69', 'register': True},
    {'path': 'horus-sports-data.js', 'size': 25369, 'sha256': '64a02545d6111404145f2f885f7bb8b1e38d757c4102c1ccb7c1321428ac9e52', 'register': True}]}
# The last applied dashboard updates put these two in place.
PRIOR = [
    {'path': 'horus-security-kiosk.js', 'size': 572621, 'sha256': '7cb14a38fefe21a40335cf78b8f408048cdd98b9f300ebda89db5f86a928b27b', 'register': True},
    {'path': 'horus-sports-data.js', 'size': 24414, 'sha256': 'de1c4ea0d81d656f89fa3785db69ad08593b5c84da7ed23196bbab93dff8e859', 'register': True}]


def predecessors(entries):
    return len(entries) == len(PRIOR) and all(
        e.get('before') == p['sha256'] and assets.same(e.get('old'), assets.desired(p)) for e, p in zip(entries, PRIOR))


def journal(status):
    """Our newest asset transaction with this status, found by content."""
    found = []
    for path in assets.JOURNALS.glob('*.json'):
        r = assets.load(path.stem)
        entries = r.get('entries', [])
        if (r.get('status') == status and r.get('context', {}).get('operation') == OPERATION
                and [e.get('item') for e in entries] == ASSET['files'] and predecessors(entries)):
            found.append((path.stat().st_mtime_ns, path.stem))
    return max(found)[1] if found else None


def files_are(items):
    return all(assets.hash_or_none(assets.read(i['path'])) == i['sha256'] for i in items)


def own_pending():
    return bool(journal('pending'))


def on_top_of(manifest):
    """Local files only: this release is in place and replaced exactly what that dashboard update installed.

    Such an update was applied and is not waiting. Applying it again would undo this release.
    """
    files = manifest.get('files') if isinstance(manifest, dict) else None
    return bool(files) and all(i in PRIOR for i in files) and bool(journal('installed')) and files_are(ASSET['files'])


def phase(resource):
    """'new' | 'installed' | 'waiting' | 'recovery_required'."""
    if assets.pending():
        return 'recovery_required' if own_pending() else 'waiting'
    entries = assets.plan(ASSET, resource)
    if all(e['before'] == e['item']['sha256'] for e in entries):
        if not journal('installed'):
            return 'waiting'        # not put there by this release: nothing of ours to restore
        return 'installed' if all(assets.same(e['old'], e['new']) for e in entries) else 'recovery_required'
    if predecessors(entries):
        return 'new'
    # Going back stopped half way: each file and registration is still one of the two we know.
    ours = [(e['before'] in (e['item']['sha256'], p['sha256']) and (assets.same(e['old'], e['new']) or assets.same(e['old'], assets.desired(p))))
            for e, p in zip(entries, PRIOR)]
    return 'recovery_required' if journal('installed') and all(ours) else 'waiting'


def apply(fetch, resource, refresh):
    if phase(resource) != 'new':
        raise ValueError('The last dashboard update must be installed first, unchanged')
    entries = assets.plan(ASSET, resource)
    if not predecessors(entries):
        raise ValueError('A dashboard file changed before installation')
    name = assets.install(ASSET, assets.digest(assets.canonical(entries)), fetch, resource, {'operation': OPERATION})
    try:
        assets.verify(ASSET, resource)
        assets.finish(name)
    except Exception as failure:
        try:
            assets.restore(name, resource)
        except Exception as recovery:
            raise ValueError('Installation failed and going back needs another try: ' + type(failure).__name__ + ' / ' + type(recovery).__name__) from failure
        raise
    return 'Installed and checked. Home Assistant did not restart and no device was switched.' + remote_upgrade.reload_note(refresh)


def restore(resource, refresh):
    """Both previous files. Can be repeated after a failure."""
    name = journal('pending') or journal('installed')
    if not name:
        raise ValueError('No verified backup of the previous dashboard files')
    assets.check_restore(name, resource)
    assets.restore(name, resource)
    return 'The previous dashboard files are in use.' + remote_upgrade.reload_note(refresh)
