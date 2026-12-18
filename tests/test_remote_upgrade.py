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
        self.refreshed = []

    def live(self):
        return u.assets.read('horus-security-kiosk.js')

    def resource(self, action, **kw):
        if action == 'list':
            return [dict(r) for r in self.rows]
        assert action == 'update', action
        self.rows = [{'id': r['id'], 'url': kw['url'], 'type': kw['res_type']} if r['id'] == kw['resource_id'] else r for r in self.rows]

    def phase(self): return u.phase(self.resource, None, None)
    def apply(self): return u.apply(self.fetch, self.resource, None, None, lambda: self.refreshed.append('apply'))
    def restore(self): return u.restore(self.resource, None, None, lambda: self.refreshed.append('rollback'))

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
