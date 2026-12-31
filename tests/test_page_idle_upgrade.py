"""Untouched pages return to Home: real files, resource rows and journals in a temporary folder."""
import base64
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'horus_dashboard_manager'))
import manager
import page_idle_upgrade as u

FILE = 'horus-security-kiosk.js'


class Killed(BaseException):
    """The add-on stops here: no handler runs."""


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup); self.addCleanup(patch.stopall)
        root = Path(tmp.name); a = u.assets; (root / 'www').mkdir()
        patch.object(a, 'ROOT', root / 'www').start(); patch.object(a, 'JOURNALS', root / 'journal').start()
        self.old, self.new = b'centred', b'idle'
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
        shown = {'new': {'page-idle-apply', 'standby-lock-rollback'}, 'installed': {'page-idle-rollback'}, 'recovery_required': {'page-idle-rollback'}}
        for phase in (*shown, 'waiting'):
            with patch.object(manager, 'page_idle_phase', return_value=phase), patch.object(manager, 'standby_lock_phase', return_value='waiting' if phase == 'installed' else 'installed'):
                for action, ok in (('/page-idle-apply', phase == 'new'), ('/page-idle-rollback', phase in ('installed', 'recovery_required')), ('/standby-lock-rollback', phase in ('new', 'waiting'))):
                    if ok: manager.require_current_advanced_action(action)
                    else:
                        with self.assertRaises(manager.BridgeError): manager.require_current_advanced_action(action)
                if phase in ('installed', 'recovery_required'):
                    for action in ('/standby-lock-apply', '/ac-startup-rollback', '/ac-startup-complete', '/ac-verified-rollback', '/remote-refine-rollback', '/stabilization-rollback', '/fullpage-rollback'):
                        with self.assertRaisesRegex(manager.BridgeError, 'stay open first'): manager.require_current_advanced_action(action)
                if phase in shown:
                    page = manager.advanced_install_markup()
                    self.assertEqual({a for a in ('page-idle-apply', 'page-idle-rollback', 'standby-lock-rollback', 'standby-lock-apply') if 'action="' + a + '"' in page}, shown[phase])
                    self.assertIs(manager.current_advanced_release(), manager.PAGE_IDLE_RELEASE)
                else: self.assertIs(manager.current_advanced_release(), manager.STANDBY_LOCK_RELEASE)

    def test_instant_ac_controls_are_the_alternative_on_the_same_file(self):
        item = manager.ac_instant_upgrade.ASSET['files'][0]
        with patch.object(manager, 'ac_instant_phase', return_value='new'):
            self.assertIs(manager.current_advanced_release(), manager.PAGE_IDLE_RELEASE); manager.require_current_advanced_action('/ac-instant-apply')
        with patch.object(manager, 'ac_instant_phase', return_value='installed'), patch.object(u.assets, 'plan', return_value=[{'before': item['sha256'], 'old': None, 'new': None}]):
            self.assertEqual(manager.page_idle_phase(), 'waiting'); self.assertIs(manager.current_advanced_release(), manager.AC_INSTANT_RELEASE)
            self.assertIn('ac-instant-rollback', manager.advanced_install_markup()); manager.require_current_advanced_action('/ac-instant-rollback')
            with self.assertRaises(manager.BridgeError): manager.require_current_advanced_action('/page-idle-apply')
        self.apply()
        for action in ('/ac-instant-apply', '/ac-instant-rollback'):
            with self.assertRaisesRegex(manager.BridgeError, 'stay open first'): manager.require_current_advanced_action(action)

    def test_every_release_route_is_refused_and_every_other_one_is_not(self):
        import re
        source = Path(manager.__file__).read_text(); line = next(l for l in source.splitlines() if l.strip().startswith('if route.path not in ("/trash-calendar-apply"'))
        routes = set(re.findall(r'"(/[a-z-]+)"', line)) - {'/trash-calendar-apply', '/trash-calendar-rollback', '/camera-count-apply', '/camera-count-rollback', '/household-mode-apply', '/household-mode-rollback', '/page-idle-apply', '/page-idle-rollback', '/tv-local-apply', '/tv-local-rollback', '/tv-home-apply', '/tv-home-rollback', '/ac-power-apply', '/ac-power-rollback', '/ac-cool-on-apply', '/ac-cool-on-rollback', '/living-volume-apply', '/living-volume-rollback', '/page-way-out-apply', '/page-way-out-rollback'}; self.assertGreater(len(routes), 100)
        steps = ('-apply', '-rollback', '-stage', '-install', '-resume', '-complete')
        self.apply()
        for action in sorted(routes):
            refused = False
            try: manager.require_current_advanced_action(action)
            except manager.BridgeError as exc: refused = 'stay open first' in str(exc)
            self.assertEqual(refused, action.endswith(steps), action)

    def test_generic_recovery_leaves_our_own_interrupted_install_to_its_button(self):
        self.kill, self.fail_at = True, 3
        with self.assertRaises(Killed): self.apply()
        self.assertEqual(manager.page_idle_phase(), 'recovery_required')
        with self.assertRaisesRegex(manager.BridgeError, 'own button'): manager.require_current_advanced_action('/recover-assets')
        manager.require_current_advanced_action('/page-idle-rollback'); self.restore(); self.untouched()

    def test_an_unexpected_error_is_not_an_error_page(self):
        for error in (TypeError, RuntimeError):
            with patch.object(u, 'phase', side_effect=error('x')): self.assertEqual(manager.page_idle_phase(), 'waiting')
        self.apply()
        with patch.object(u, 'phase', side_effect=RuntimeError('x')): self.assertEqual(manager.page_idle_phase(), 'recovery_required')

    def test_an_open_instant_ac_journal_comes_first(self):
        for state in ('installed', 'recovery_required', 'superseded', 'unowned'):
            with patch.object(manager, 'ac_instant_phase', return_value=state): self.assertEqual(manager.page_idle_phase(), 'waiting', state)
        with patch.object(manager, 'ac_instant_phase', return_value='new'): self.assertEqual(manager.page_idle_phase(), 'new')

    def test_everyday_actions_stay_available(self):
        self.apply()
        for action in ('/sync', '/apply', '/rollback', '/recover-assets'):
            try: manager.require_current_advanced_action(action)
            except manager.BridgeError as exc: self.assertNotIn('stay open first', str(exc), action)

    def test_the_page_never_locks_up_without_a_journal(self):
        self.apply(); [p.unlink() for p in u.assets.JOURNALS.glob('*.json')]
        with patch.object(manager, 'standby_lock_phase', return_value='recovery_required'):
            manager.require_current_advanced_action('/standby-lock-rollback'); self.assertIn('standby-lock-rollback', manager.advanced_install_markup())

    def test_an_unrelated_interrupted_update_keeps_the_guard(self):
        self.apply(); u.assets.save('a' * 32, {'status': 'pending', 'entries': [], 'context': {'operation': 'other'}})
        self.assertEqual(manager.page_idle_phase(), 'waiting')
        with self.assertRaisesRegex(manager.BridgeError, 'stay open first'): manager.require_current_advanced_action('/standby-lock-rollback')
        page = manager.advanced_install_markup(); self.assertIn('recover it first', page); self.assertNotIn('<form', page)

    def test_an_unreachable_home_assistant_still_guards(self):
        self.up = False; self.assertEqual(manager.page_idle_phase(), 'waiting')
        self.up = True; self.apply(); self.up = False; self.assertEqual(manager.page_idle_phase(), 'recovery_required')
        with self.assertRaisesRegex(manager.BridgeError, 'stay open first'): manager.require_current_advanced_action('/standby-lock-rollback')


class Pins(unittest.TestCase):
    def test_the_release_is_what_was_reviewed(self):
        self.assertEqual(u.PRIOR, u.prior.ASSET['files'][0]); self.assertRegex(u.REF, '^[0-9a-f]{40}$')
        self.assertNotEqual(u.ASSET['files'][0]['sha256'], u.PRIOR['sha256']); self.assertEqual(json.loads(json.dumps(u.ASSET)), u.ASSET); u.assets.manifest(u.ASSET)


if __name__ == '__main__':
    unittest.main()
