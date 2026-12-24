"""Instant AC frontend: exact predecessor, transactional installation and rollback, no device writes."""
import base64
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'horus_dashboard_manager'))
import ac_instant_upgrade as u
import manager


class Release(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(patch.stopall)
        root = Path(tmp.name)
        (root / 'www').mkdir()
        patch.object(u.assets, 'ROOT', root / 'www').start()
        patch.object(u.assets, 'JOURNALS', root / 'journal').start()
        self.old, self.new = b'old startup', b'new instant controls'
        spec = lambda raw: {'path': 'horus-security-kiosk.js', 'size': len(raw), 'sha256': u.assets.digest(raw), 'register': True}
        patch.object(u.standby, 'ASSET', {'ref': u.standby.REF, 'files': [spec(self.old)]}).start()
        patch.object(u, 'ASSET', {'ref': u.REF, 'files': [spec(self.new)]}).start()
        self.standby_journal = patch.object(u.standby, 'journal', return_value='b' * 32).start()
        self.real_ready = u.ready
        self.prereq = patch.object(u, 'ready', return_value=True).start()
        patch.object(u.prior, 'component', return_value=True).start()
        patch.object(u.verified, 'scripts_are', return_value=True).start()
        patch.object(u.prior, 'not_ready', return_value=None).start()
        self.path = u.assets.path('horus-security-kiosk.js')
        u.assets.atomic(self.path, self.old)
        self.rows = [{'id': '1', **u.assets.desired(spec(self.old))}]
        self.before = [dict(row) for row in self.rows]
        self.fail = False
        self.refreshes = 0

    def resource(self, action, **kw):
        if action == 'list':
            return [dict(r) for r in self.rows]
        if self.fail:
            self.fail = False
            raise u.assets.AssetError('interrupted registration')
        assert action == 'update'
        self.rows = [{'id': '1', 'url': kw['url'], 'type': kw['res_type']}]

    def fetch(self, path, ref=None):
        assert ref == u.REF and path == 'home_assistant/www/horus/horus-security-kiosk.js'
        return {'type': 'file', 'encoding': 'base64', 'content': base64.b64encode(self.new).decode()}

    def refresh(self):
        self.refreshes += 1
        return True

    def phase(self):
        return u.phase(self.resource, None, None, None)

    def apply(self):
        return u.apply(self.fetch, self.resource, None, None, None, self.refresh)

    def restore(self):
        return u.restore(self.resource, self.refresh)

    def test_install_restore_reapply(self):
        self.assertEqual(self.phase(), 'new')
        self.apply()
        self.assertEqual(self.phase(), 'installed')
        self.assertEqual(self.path.read_bytes(), self.new)
        self.assertNotEqual(self.rows, self.before)
        with self.assertRaises(ValueError):
            self.apply()
        self.restore()
        self.assertEqual((self.path.read_bytes(), self.rows, self.phase()), (self.old, self.before, 'new'))
        self.apply()
        self.assertEqual(self.phase(), 'installed')

    def test_backend_not_ready_and_unknown_predecessor(self):
        self.prereq.return_value = False
        self.assertEqual(self.phase(), 'blocked')
        with self.assertRaises(ValueError):
            self.apply()
        self.assertEqual(self.path.read_bytes(), self.old)
        self.prereq.return_value = True
        u.assets.atomic(self.path, b'owner edits')
        self.assertEqual(self.phase(), 'waiting')
        with self.assertRaises(ValueError):
            self.apply()
        self.assertEqual(self.path.read_bytes(), b'owner edits')

    def test_registration_conflict_and_tampered_download(self):
        self.rows[0]['url'] += 'bad'
        self.assertEqual(self.phase(), 'waiting')
        self.rows = [dict(r) for r in self.before]
        with patch.object(self, 'fetch', return_value={'type':'file','encoding':'base64','content':'ZmFrZQ=='}):
            with self.assertRaises(u.assets.AssetError):
                self.apply()
        self.assertEqual((self.path.read_bytes(), self.rows), (self.old, self.before))

    def test_registration_failure_restores_exactly(self):
        self.fail = True
        with self.assertRaises(u.assets.AssetError):
            self.apply()
        self.assertEqual((self.path.read_bytes(), self.rows, self.phase()), (self.old, self.before, 'new'))

    def test_interrupted_install_can_recover(self):
        class Stopped(BaseException):
            pass
        with patch.object(u.assets, 'finish', side_effect=Stopped):
            with self.assertRaises(Stopped):
                self.apply()
        self.assertEqual(self.phase(), 'recovery_required')
        self.restore()
        self.assertEqual((self.path.read_bytes(), self.rows, self.phase()), (self.old, self.before, 'new'))

    def test_owner_edits_not_overwritten(self):
        self.apply()
        u.assets.atomic(self.path, b'owner edits')
        self.assertEqual(self.phase(), 'superseded')
        with self.assertRaises(u.assets.AssetError):
            self.restore()
        self.assertEqual(self.path.read_bytes(), b'owner edits')

    def test_rollback_is_recoverable(self):
        self.apply()
        self.fail = True
        with self.assertRaises(u.assets.AssetError):
            self.restore()
        self.assertEqual(self.phase(), 'recovery_required')
        self.restore()
        self.assertEqual((self.path.read_bytes(), self.rows, self.phase()), (self.old, self.before, 'new'))

    def test_manager_approval_and_rollback_guards(self):
        for phase in ('new','blocked','installed','recovery_required','superseded','waiting'):
            with patch.object(manager, 'ac_instant_phase', return_value=phase):
                for action, allowed in (('/ac-instant-apply', phase=='new'),('/ac-instant-rollback', phase in ('installed','recovery_required'))):
                    if allowed:
                        manager.require_current_advanced_action(action)
                    else:
                        with self.assertRaises(manager.BridgeError):
                            manager.require_current_advanced_action(action)
                if phase in ('installed','recovery_required','superseded'):
                    with self.assertRaisesRegex(manager.BridgeError, 'Restore instant'):
                        manager.require_current_advanced_action('/standby-lock-rollback')
                if phase != 'waiting':
                    page = manager.advanced_install_markup()
                    self.assertEqual('action="ac-instant-apply"' in page, phase=='new')
                    self.assertEqual('action="ac-instant-rollback"' in page, phase in ('installed','recovery_required'))

    def test_real_preflight_checks_local_backend_and_standby(self):
        # Restore the real preflight for this test and mock only the external dependencies.
        with patch.object(u, 'ready', self.real_ready), patch.object(u.standby, 'phase', return_value='installed'), patch.object(u.verified, 'frigidaire', return_value=(True, 'local manifest')):
            self.assertTrue(u.ready(self.resource, None, None, None))
            with patch.object(u.prior, 'not_ready', return_value='not ready'):
                self.assertFalse(u.ready(self.resource, None, None, None))
            with patch.object(u.standby, 'phase', return_value='new'):
                self.assertFalse(u.ready(self.resource, None, None, None))

    def test_unowned_standby_does_not_hide_predecessor_recovery(self):
        self.standby_journal.return_value = None
        self.assertEqual(self.phase(), 'waiting')
        with self.assertRaises(ValueError):
            self.apply()

    def test_backend_change_during_install_restores_exact_predecessor(self):
        with patch.object(u.prior, 'not_ready', return_value='backend changed'):
            with self.assertRaisesRegex(ValueError, 'backend changed'):
                self.apply()
        self.assertEqual((self.path.read_bytes(), self.rows), (self.old, self.before))

    def test_no_older_or_generic_asset_writes_while_instant_active(self):
        for state in ('installed', 'recovery_required', 'superseded'):
            with patch.object(manager, 'ac_instant_phase', return_value=state):
                for action in ('/apply', '/rollback', '/standby-lock-apply', '/standby-lock-rollback', '/remote-refine-apply', '/ac-startup-complete', '/reflex-stage'):
                    with self.assertRaisesRegex(manager.BridgeError, 'Restore instant'):
                        manager.require_current_advanced_action(action)
                with patch.object(u.assets, 'pending', return_value=['a' * 32]), patch.object(u.assets, 'load', return_value={'entries':[{'item':u.ASSET['files'][0]}]}):
                    with self.assertRaisesRegex(manager.BridgeError, 'own recovery'):
                        manager.require_current_advanced_action('/recover-assets')

    def test_unowned_instant_has_no_impossible_restore(self):
        u.assets.atomic(self.path, self.new)
        self.rows = [{'id': '1', **u.assets.desired(u.ASSET['files'][0])}]
        self.assertEqual(self.phase(), 'unowned')
        with patch.object(manager, 'ac_instant_phase', return_value='unowned'):
            page = manager.advanced_install_markup()
            self.assertIn('no verified rollback journal', page)
            self.assertNotIn('action="ac-instant-rollback"', page)
            for action in ('/ac-instant-rollback', '/standby-lock-rollback', '/apply', '/rollback'):
                with self.assertRaises(manager.BridgeError):
                    manager.require_current_advanced_action(action)
        with self.assertRaisesRegex(ValueError, 'No verified'):
            self.restore()
        self.assertEqual(self.path.read_bytes(), self.new)

    def test_unexpected_status_failure_with_owned_asset_is_recovery(self):
        self.apply()
        with patch.object(u, 'phase', side_effect=TypeError('bad response')):
            self.assertEqual(manager.ac_instant_phase(), 'recovery_required')
            with self.assertRaises(manager.BridgeError):
                manager.require_current_advanced_action('/standby-lock-rollback')

    def test_absent_asset_mount_without_own_journal_defers_to_predecessor(self):
        with patch.object(u, 'phase', side_effect=u.assets.AssetError('mount unavailable')), patch.object(u.assets, 'read', side_effect=u.assets.AssetError('mount unavailable')):
            self.assertEqual(manager.ac_instant_phase(), 'waiting')

    def test_pins(self):
        self.assertRegex(u.REF, '^[a-f0-9]{40}$')
