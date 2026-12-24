"""Centred standby lock: real files, resource rows and journals in a temporary folder, on the real AC target sync module."""
import base64
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'horus_dashboard_manager'))
import manager
import standby_lock_upgrade as u

FILE = 'horus-security-kiosk.js'


class Killed(BaseException):
    """The add-on stops here: no handler runs."""


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup); self.addCleanup(patch.stopall)
        root = Path(tmp.name); a = u.assets; (root / 'www').mkdir()
        patch.object(a, 'ROOT', root / 'www').start(); patch.object(a, 'JOURNALS', root / 'journal').start()
        self.old, self.new = b'startup', b'centred'
        spec = lambda data: {'path': FILE, 'size': len(data), 'sha256': a.digest(data), 'register': True}
        patch.object(u, 'PRIOR', spec(self.old)).start(); patch.object(u, 'ASSET', {'ref': u.REF, 'files': [spec(self.new)]}).start()
        a.atomic(a.path(FILE), self.old); self.rows = [{'id': '1', **a.desired(spec(self.old))}]; self.before = [dict(r) for r in self.rows]
        self.below, self.up, self.log, self.fail_at, self.kill, self.refreshed = 'installed', True, [], None, False, []
        patch.object(u.prior, 'phase', lambda *_: self.below).start()
        real = a.atomic
        def atomic(path, *rest):
            self.step('write'); return real(path, *rest)
        patch.object(a, 'atomic', atomic).start()

    def step(self, name):
        self.log.append(name)
        if self.fail_at == len(self.log):
            self.fail_at = None
            raise (Killed if self.kill else manager.BridgeError)(name)
    def fetch(self, path, ref=None):
        self.step('fetch'); assert (path, ref) == ('home_assistant/www/horus/' + FILE, u.REF)
        return {'type': 'file', 'encoding': 'base64', 'content': base64.b64encode(self.new).decode()}
    def resource(self, action, **kw):
        if not self.up: raise manager.BridgeError('down')
        if action == 'list': return [dict(r) for r in self.rows]
        self.step('resource'); self.rows = [{'id': '1', 'url': kw['url'], 'type': kw['res_type']}]
    def forbidden(self, *a, **k): raise AssertionError('this release touches nothing but the dashboard file')
    def refresh(self): self.refreshed.append(self.live()); return True
    def live(self): return u.assets.read(FILE)
    def phase(self): return u.phase(self.resource, self.forbidden, self.forbidden, self.forbidden)
    def apply(self): return u.apply(self.fetch, self.resource, self.forbidden, self.forbidden, self.forbidden, self.refresh)
    def restore(self): return u.restore(self.resource, self.refresh)
    def untouched(self): self.assertEqual((self.live(), self.rows, self.phase()), (self.old, self.before, 'new'))


class Release(Base):
    def test_install_restore_and_install_again(self):
        self.untouched(); self.assertIn('was reloaded', self.apply())
        self.assertEqual((self.phase(), self.live(), self.refreshed), ('installed', self.new, [self.new]))
        with self.assertRaises(ValueError): self.apply()
        self.assertIn('previous dashboard file', self.restore()); self.untouched(); self.assertEqual(self.refreshed, [self.new, self.old])
        self.apply(); self.assertEqual(self.phase(), 'installed')

    def test_every_failure_returns_the_previous_file(self):
        self.apply(); steps = len(self.log); self.restore()
        for n in range(1, steps + 1):
            self.log.clear(); self.fail_at = n
            with self.assertRaises(manager.BridgeError): self.apply()
            self.untouched()

    def test_an_add_on_stop_at_any_step_can_be_recovered(self):
        self.apply(); steps = len(self.log); self.restore(); self.kill = True
        for n in range(1, steps + 1):
            self.log.clear(); self.fail_at = n
            with self.assertRaises(Killed): self.apply()
            if self.phase() != 'new':
                self.assertEqual(self.phase(), 'recovery_required'); self.restore()
            self.untouched()

    def test_a_failed_restore_can_be_repeated(self):
        self.apply(); self.log.clear(); self.restore(); steps = len(self.log)
        for n in range(1, steps + 1):
            self.apply(); self.log.clear(); self.fail_at = n
            with self.assertRaises(manager.BridgeError): self.restore()
            if self.phase() != 'new':        # at the last step everything is back already
                self.assertIn(self.phase(), ('installed', 'recovery_required')); self.restore()
            self.untouched()

    def test_needs_the_exact_release_below(self):
        for self.below in ('new', 'staged', 'recovery_required', 'waiting'):
            self.assertEqual(self.phase(), 'waiting')
            with self.assertRaisesRegex(ValueError, 'required first'): self.apply()
        self.below = 'installed'; u.assets.path(FILE).write_bytes(b'mine'); self.assertEqual(self.phase(), 'waiting')

    def test_a_later_change_is_never_overwritten(self):
        self.apply(); u.assets.path(FILE).write_bytes(b'mine')
        with self.assertRaises(u.assets.AssetError): self.restore()
        self.assertEqual((self.live(), self.phase()), (b'mine', 'waiting'))

    def test_a_file_this_release_did_not_install_holds_nothing_up(self):
        self.apply(); [p.unlink() for p in u.assets.JOURNALS.glob('*.json')]
        self.assertEqual((self.phase(), u.unfinished_or_live()), ('waiting', False))
        with self.assertRaisesRegex(ValueError, 'No verified backup'): self.restore()

    def test_a_tampered_download_is_refused(self):
        self.new = b'tampered'
        with self.assertRaisesRegex(u.assets.AssetError, 'integrity'): self.apply()
        self.untouched()


class Manager(Base):
    def setUp(self):
        super().setUp()
        for name, value in (('script_request', self.forbidden), ('schlage_api', self.forbidden), ('github_request', self.fetch), ('refresh_kiosk_after_apply', self.refresh)): patch.object(manager, name, value).start()
        patch.object(manager.asset_bridge, 'resource', self.resource).start()

    def test_routes_page_and_guards(self):
        shown = {'new': {'standby-lock-apply', 'ac-startup-rollback'}, 'installed': {'standby-lock-rollback'}, 'recovery_required': {'standby-lock-rollback'}}
        for phase in (*shown, 'waiting'):
            with patch.object(manager, 'standby_lock_phase', return_value=phase), patch.object(manager, 'ac_startup_phase', return_value='superseded' if phase == 'installed' else 'installed'):
                for action, ok in (('/standby-lock-apply', phase == 'new'), ('/standby-lock-rollback', phase in ('installed', 'recovery_required')), ('/ac-startup-rollback', phase in ('new', 'waiting'))):
                    if ok: manager.require_current_advanced_action(action)
                    else:
                        with self.assertRaises(manager.BridgeError): manager.require_current_advanced_action(action)
                if phase in ('installed', 'recovery_required'):
                    for action in ('/ac-startup-complete', '/ac-verified-rollback', '/remote-refine-rollback', '/stabilization-rollback', '/fullpage-rollback'):
                        with self.assertRaisesRegex(manager.BridgeError, 'standby screen first'): manager.require_current_advanced_action(action)
                if phase in shown:
                    page = manager.advanced_install_markup()
                    self.assertEqual({a for a in ('standby-lock-apply', 'standby-lock-rollback', 'ac-startup-rollback', 'ac-startup-apply') if 'action="' + a + '"' in page}, shown[phase])
                    self.assertIs(manager.current_advanced_release(), manager.STANDBY_LOCK_RELEASE)
                else: self.assertIs(manager.current_advanced_release(), manager.AC_STARTUP_RELEASE)

    def test_everyday_actions_stay_available(self):
        self.apply()
        for action in ('/sync', '/apply', '/rollback', '/recover-assets'):
            try: manager.require_current_advanced_action(action)
            except manager.BridgeError as exc: self.assertNotIn('standby screen first', str(exc), action)

    def test_the_page_never_locks_up_without_a_journal(self):
        self.apply(); [p.unlink() for p in u.assets.JOURNALS.glob('*.json')]
        with patch.object(manager, 'ac_startup_phase', return_value='recovery_required'):
            manager.require_current_advanced_action('/ac-startup-rollback'); self.assertIn('ac-startup-rollback', manager.advanced_install_markup())

    def test_an_unrelated_interrupted_update_keeps_the_guard(self):
        self.apply(); u.assets.save('a' * 32, {'status': 'pending', 'entries': [], 'context': {'operation': 'other'}})
        self.assertEqual(manager.standby_lock_phase(), 'waiting')
        with self.assertRaisesRegex(manager.BridgeError, 'standby screen first'): manager.require_current_advanced_action('/ac-startup-rollback')
        page = manager.advanced_install_markup(); self.assertIn('recover it first', page); self.assertNotIn('<form', page)

    def test_an_unreachable_home_assistant_still_guards(self):
        self.up = False; self.assertEqual(manager.standby_lock_phase(), 'waiting')
        self.up = True; self.apply(); self.up = False; self.assertEqual(manager.standby_lock_phase(), 'recovery_required')
        with self.assertRaisesRegex(manager.BridgeError, 'standby screen first'): manager.require_current_advanced_action('/ac-startup-rollback')


class Pins(unittest.TestCase):
    def test_the_release_is_what_was_reviewed(self):
        self.assertEqual(u.PRIOR, u.prior.ASSET['files'][0]); self.assertRegex(u.REF, '^[0-9a-f]{40}$')
        self.assertNotEqual(u.ASSET['files'][0]['sha256'], u.PRIOR['sha256']); self.assertEqual(json.loads(json.dumps(u.ASSET)), u.ASSET); u.assets.manifest(u.ASSET)


if __name__ == '__main__':
    unittest.main()
