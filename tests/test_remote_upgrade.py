"""Entertainment remote release: real files, journals and rollback in a temporary folder. No Home Assistant."""
import base64
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'horus_dashboard_manager'))
import manager
import remote_upgrade as u


class Remote(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup); self.addCleanup(patch.stopall)
        root = Path(tmp.name); (root / 'www').mkdir(); a = u.assets
        patch.object(a, 'ROOT', root / 'www').start(); patch.object(a, 'JOURNALS', root / 'journal').start()
        self.old, self.new = b'experience', b'remote'
        spec = lambda data: {'path': 'horus-security-kiosk.js', 'size': len(data), 'sha256': a.digest(data), 'register': True}
        self.prior = spec(self.old)
        patch.object(u, 'PRIOR', self.prior).start(); patch.object(u, 'ASSET', {'ref': 'a' * 40, 'files': [spec(self.new)]}).start()
        self.below = 'installed'
        patch.object(u.prior, 'phase', side_effect=lambda *x: self.below if self.live() == self.old else 'superseded').start()
        a.atomic(a.path(self.prior['path']), self.old)
        self.rows = [{'id': '1', **a.desired(self.prior)}, {'id': '2', 'url': '/local/owner.js', 'type': 'module'}]
        self.fetch = Mock(return_value={'type': 'file', 'encoding': 'base64', 'content': base64.b64encode(self.new).decode()})
        self.refreshed, self.reloaded = [], True

    def live(self):
        return u.assets.read('horus-security-kiosk.js')

    def resource(self, action, **kw):
        if action == 'list':
            return [dict(r) for r in self.rows]
        assert action == 'update', action
        self.rows = [{'id': r['id'], 'url': kw['url'], 'type': kw['res_type']} if r['id'] == kw['resource_id'] else r for r in self.rows]

    def phase(self): return u.phase(self.resource, None, None)
    def apply(self): return u.apply(self.fetch, self.resource, None, None, lambda: self.refreshed.append('apply') or self.reloaded)
    def restore(self): return u.restore(self.resource, None, None, lambda: self.refreshed.append('rollback') or self.reloaded)

    def test_apply_rollback_and_apply_again(self):
        before = self.resource('list')
        self.assertEqual(self.phase(), 'new'); self.apply()
        self.assertEqual((self.phase(), self.live()), ('installed', self.new))
        self.assertNotEqual(self.resource('list')[0], before[0]); self.assertEqual(self.resource('list')[1], before[1])
        with self.assertRaises(ValueError): self.apply()
        self.restore()
        self.assertEqual((self.phase(), self.live(), self.resource('list')), ('new', self.old, before))
        self.assertEqual(self.refreshed, ['apply', 'rollback'])
        self.apply(); self.assertEqual(self.phase(), 'installed')

    def test_refused_until_the_release_below_is_verified(self):
        for below in ('new', 'waiting', 'recovery_required', 'superseded'):
            self.below = below
            self.assertEqual(self.phase(), 'waiting')
            with self.assertRaisesRegex(ValueError, 'required first'): self.apply()
        self.below = 'installed'; u.assets.atomic(u.assets.path('horus-security-kiosk.js'), b'owner edit')
        with self.assertRaises(ValueError): self.apply()
        self.assertEqual(self.live(), b'owner edit'); self.fetch.assert_not_called(); self.assertEqual(self.refreshed, [])

    def test_wrong_download_changes_nothing(self):
        before = self.resource('list'); self.fetch.return_value['content'] = base64.b64encode(b'tampered').decode()
        with self.assertRaises(u.assets.AssetError): self.apply()
        self.assertEqual((self.live(), self.resource('list'), self.phase(), self.refreshed), (self.old, before, 'new', []))

    def test_failure_after_the_write_restores(self):
        before = self.resource('list')
        with patch.object(u.assets, 'finish', side_effect=OSError('disk')), self.assertRaises(OSError): self.apply()
        self.assertEqual((self.live(), self.resource('list'), self.phase(), self.refreshed), (self.old, before, 'new', []))

    def test_interrupted_install_is_recoverable(self):
        before = self.resource('list')
        with patch.object(u.assets, 'finish', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt): self.apply()
        self.assertEqual((self.phase(), self.live()), ('recovery_required', self.new))
        self.restore(); self.assertEqual((self.phase(), self.live(), self.resource('list')), ('new', self.old, before))

    def test_later_edit_blocks_rollback(self):
        self.apply(); u.assets.atomic(u.assets.path('horus-security-kiosk.js'), b'owner edit')
        with self.assertRaises(u.assets.AssetError): self.restore()
        self.assertEqual(self.live(), b'owner edit')

    def test_altered_registration_needs_recovery_and_guards_the_release_below(self):
        self.apply(); self.rows[0]['url'] = '/local/horus/horus-security-kiosk.js?v=edited'
        self.assertEqual(self.phase(), 'recovery_required')
        with self.assertRaises(u.assets.AssetError): self.restore()
        self.assertEqual(self.live(), self.new)
        with patch.object(manager.asset_bridge, 'resource', side_effect=manager.BridgeError('unreachable')):
            self.assertEqual(manager.remote_phase(), 'recovery_required')
            with self.assertRaisesRegex(manager.BridgeError, 'first'): manager.require_current_advanced_action('/dashboard-experience-rollback')

    def test_rollback_reports_a_problem_below_without_hiding_its_own_success(self):
        self.apply(); self.below = 'recovery_required'
        self.assertIn('restored exactly', self.restore()); self.assertEqual((self.live(), self.refreshed), (self.old, ['apply', 'rollback']))

    def test_kiosk_reload_is_reported_honestly(self):
        self.assertIn('kiosk browser was reloaded', self.apply()); self.reloaded = False
        self.assertIn('did not confirm its reload', self.restore()); self.assertIn('did not confirm its reload', self.apply())

    def test_outage_after_a_finished_restore_is_not_a_failure(self):
        self.apply(); u.prior.phase.side_effect = manager.BridgeError('unreachable')
        self.assertIn('restored exactly', self.restore()); self.assertEqual(self.live(), self.old)

    def test_unmanaged_copy_says_what_to_do(self):
        u.assets.atomic(u.assets.path('horus-security-kiosk.js'), self.new); self.rows[0].update(u.assets.desired(u.ASSET['files'][0]))
        self.assertEqual(self.phase(), 'recovery_required')
        with self.assertRaisesRegex(ValueError, 'not installed by DBM'): self.restore()

    def test_with_the_real_release_below(self):
        # Nothing about 0.3.79 is simulated here except Home Assistant's script and automation storage.
        patch.stopall(); e = u.prior; a = u.assets
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup); root = Path(tmp.name); (root / 'www').mkdir()
        patch.object(a, 'ROOT', root / 'www').start(); patch.object(a, 'JOURNALS', root / 'journal').start(); patch.object(e, 'BACKUP', root / 'backup.json').start()
        spec = lambda data: {'path': 'horus-security-kiosk.js', 'size': len(data), 'sha256': a.digest(data), 'register': True}
        live, exp, new = b'popupstate', b'experience', b'remote'
        patch.object(e, 'PRIOR', spec(live)).start(); patch.object(e, 'ASSET', {'ref': 'a' * 40, 'files': [spec(exp)]}).start()
        patch.object(u, 'PRIOR', spec(exp)).start(); patch.object(u, 'ASSET', {'ref': 'b' * 40, 'files': [spec(new)]}).start()
        a.atomic(a.path('horus-security-kiosk.js'), live); self.rows = [{'id': '1', **a.desired(spec(live))}]
        original = manager.nursery_awake_config(); store = {'automation': e.authority.helper_only(original)}; scripts = {}; writes = []
        def script(k, method='GET', document=None):
            if method != 'GET': writes.append((k, method))
            if method == 'POST': scripts[k] = document
            if method == 'DELETE': scripts.pop(k)
            return scripts.get(k)
        def api(path, method='GET', document=None, missing=False):
            if path == 'states/' + e.authority.NURSERY_SENSOR: return {'state': 'verified', 'attributes': {'component_version': '1'}}
            if path.startswith('states/'): return {'state': 'on', 'attributes': {'id': e.authority.AUTOMATION_ID}}
            if method == 'POST': writes.append(('automation', method)); store['automation'] = document
            return {'id': 'x', **store['automation']}
        send = lambda data: Mock(return_value={'type': 'file', 'encoding': 'base64', 'content': base64.b64encode(data).decode()})
        both = lambda: (u.phase(self.resource, script, api), e.phase(self.resource, script, api))
        quiet = lambda: None
        self.assertEqual(both(), ('waiting', 'new'))
        e.apply(send(exp), self.resource, script, api, quiet, original); self.assertEqual(both(), ('new', 'installed'))
        writes.clear()
        u.apply(send(new), self.resource, script, api, quiet); self.assertEqual(both(), ('installed', 'superseded'))
        with patch.object(manager, 'script_request', script), patch.object(manager, 'schlage_api', api), patch.object(manager.asset_bridge, 'resource', self.resource):
            self.assertEqual((manager.remote_phase(), manager.experience_phase()), ('installed', 'superseded'))
            self.assertIs(manager.current_advanced_release(), manager.REMOTE_RELEASE)
            for action in ('/dashboard-experience-rollback', '/stabilization-rollback'):
                with self.assertRaises(manager.BridgeError): manager.require_current_advanced_action(action)
        with self.assertRaises(a.AssetError): e.restore(self.resource, script, api)      # even past the manager, it refuses before any write
        self.assertEqual((writes, self.live()), ([], new))
        u.restore(self.resource, script, api); self.assertEqual((both(), writes), (('new', 'installed'), []))
        e.restore(self.resource, script, api); self.assertEqual((self.live(), scripts, store['automation']), (live, {}, e.authority.helper_only(original)))

    def test_manager_routes_and_card(self):
        allowed = {'new': {'/remote-apply'}, 'installed': {'/remote-rollback'}, 'recovery_required': {'/remote-rollback'}, 'waiting': set()}
        for phase, ok in allowed.items():
            with patch.object(manager, 'remote_phase', return_value=phase), patch.object(manager, 'experience_phase', return_value='installed' if phase == 'new' else 'superseded'):
                for action in ('/remote-apply', '/remote-rollback'):
                    if action in ok: manager.require_current_advanced_action(action)
                    else:
                        with self.assertRaises(manager.BridgeError): manager.require_current_advanced_action(action)
                if phase in ('installed', 'recovery_required'):
                    with self.assertRaisesRegex(manager.BridgeError, 'first'): manager.require_current_advanced_action('/dashboard-experience-rollback')
                if phase == 'new': manager.require_current_advanced_action('/dashboard-experience-rollback')
                if phase != 'waiting': self.assertIs(manager.current_advanced_release(), manager.REMOTE_RELEASE)
                page = manager.advanced_install_markup() if phase != 'waiting' else ''
                self.assertEqual({a for a in ('remote-apply', 'remote-rollback') if 'action="' + a + '"' in page}, {a[1:] for a in ok})
        with patch.object(manager.remote_upgrade, 'phase', side_effect=manager.BridgeError('unreachable')):
            self.assertEqual(manager.remote_phase(), 'waiting')


class Pins(unittest.TestCase):
    def test_predecessor_is_the_reviewed_0379_asset(self):
        self.assertEqual(u.PRIOR, u.prior.ASSET['files'][0]); self.assertRegex(u.REF, '^[0-9a-f]{40}$')
        self.assertNotEqual(u.ASSET['files'][0]['sha256'], u.PRIOR['sha256'])


if __name__ == '__main__':
    unittest.main()
