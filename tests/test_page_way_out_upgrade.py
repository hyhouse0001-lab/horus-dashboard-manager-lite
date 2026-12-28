"""Pages, their way out and buttons that answer: two real files, resource rows and journals in a temporary folder."""
import base64
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'horus_dashboard_manager'))
import manager
import page_way_out_upgrade as u

FILES = ('horus-security-kiosk.js', 'horus-sports-data.js')


class Killed(BaseException):
    """The add-on stops here: no handler runs."""


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup); self.addCleanup(patch.stopall)
        root = Path(tmp.name); a = u.assets; (root / 'www').mkdir()
        patch.object(a, 'ROOT', root / 'www').start(); patch.object(a, 'JOURNALS', root / 'journal').start()
        self.old, self.new = [b'kiosk before', b'sports before'], [b'kiosk after', b'sports after']
        spec = lambda name, data: {'path': name, 'size': len(data), 'sha256': a.digest(data), 'register': True}
        self.prior = [spec(*x) for x in zip(FILES, self.old)]
        patch.object(u, 'PRIOR', self.prior).start(); patch.object(u, 'ASSET', {'ref': 'a' * 40, 'files': [spec(*x) for x in zip(FILES, self.new)]}).start()
        for name, data in zip(FILES, self.old): a.atomic(a.path(name), data)
        self.rows = [{'id': str(n), **a.desired(i)} for n, i in enumerate(self.prior)]; self.before = [dict(r) for r in self.rows]
        self.up, self.log, self.fail_at, self.kill, self.refreshed = True, [], None, False, []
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
        self.step('fetch'); assert ref == 'a' * 40
        return {'type': 'file', 'encoding': 'base64', 'content': base64.b64encode(self.new[FILES.index(path.removeprefix('home_assistant/www/horus/'))]).decode()}
    def resource(self, action, **kw):
        if not self.up: raise manager.BridgeError('down')
        if action == 'list': return [dict(r) for r in self.rows]
        self.step('resource'); assert action == 'update'
        for r in self.rows:
            if r['id'] == kw['resource_id']: r.update(url=kw['url'], type=kw['res_type'])
    def refresh(self): self.refreshed.append(self.live()); return True
    def live(self): return [u.assets.read(n) for n in FILES]
    def phase(self): return u.phase(self.resource)
    def apply(self): return u.apply(self.fetch, self.resource, self.refresh)
    def restore(self): return u.restore(self.resource, self.refresh)
    def untouched(self): self.assertEqual((self.live(), self.rows, self.phase()), (self.old, self.before, 'new'))


class Release(Base):
    def test_install_restore_and_install_again(self):
        self.untouched(); self.assertIn('was reloaded', self.apply())
        self.assertEqual((self.phase(), self.live(), self.refreshed), ('installed', self.new, [self.new]))
        self.assertEqual([r['url'] for r in self.rows], [u.assets.desired(i)['url'] for i in u.ASSET['files']])
        with self.assertRaises(ValueError): self.apply()
        self.assertIn('previous dashboard files', self.restore()); self.untouched()
        self.apply(); self.assertEqual(self.phase(), 'installed')

    def test_every_failure_returns_both_files(self):
        self.apply(); steps = len(self.log); self.restore(); self.assertGreater(steps, 6)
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
            if self.phase() != 'new':
                self.assertEqual(self.phase(), 'installed' if n == 1 else 'recovery_required'); self.restore()
            self.untouched()

    def test_an_add_on_stop_during_the_way_back_can_be_finished(self):
        self.apply(); self.log.clear(); self.restore(); steps = len(self.log); self.kill = True
        for n in range(1, steps + 1):
            self.apply(); self.log.clear(); self.fail_at = n
            with self.assertRaises(Killed): self.restore()
            if self.phase() != 'new':
                self.assertEqual(self.phase(), 'installed' if n == 1 else 'recovery_required'); self.restore()
            self.untouched()

    def test_needs_both_exact_files_and_registrations_below(self):
        for n, name in enumerate(FILES):
            u.assets.path(name).write_bytes(b'mine'); self.assertEqual(self.phase(), 'waiting')
            with self.assertRaisesRegex(ValueError, 'installed first'): self.apply()
            u.assets.path(name).write_bytes(self.old[n]); self.untouched()
            url, self.rows[n]['url'] = self.rows[n]['url'], '/local/horus/' + name + '?v=other'
            self.assertEqual(self.phase(), 'waiting'); self.rows[n]['url'] = url
        self.untouched()

    def test_a_later_change_is_never_overwritten(self):
        for n, name in enumerate(FILES):
            self.apply(); u.assets.path(name).write_bytes(b'mine')
            with self.assertRaises(u.assets.AssetError): self.restore()
            self.assertEqual((self.live()[n], self.phase()), (b'mine', 'waiting'))
            u.assets.path(name).write_bytes(self.new[n]); self.restore()

    def test_a_tampered_download_is_refused(self):
        self.new = [self.new[0], b'tampered']
        with self.assertRaisesRegex(u.assets.AssetError, 'integrity'): self.apply()
        self.untouched()

    def test_files_this_release_did_not_install_hold_nothing_up(self):
        self.apply(); [p.unlink() for p in u.assets.JOURNALS.glob('*.json')]
        self.assertEqual(self.phase(), 'waiting')
        with self.assertRaisesRegex(ValueError, 'No verified backup'): self.restore()


class Manager(Base):
    def setUp(self):
        super().setUp()
        for name, value in (('github_request', self.fetch), ('refresh_kiosk_after_apply', self.refresh), ('living_volume_phase', lambda: 'installed'), ('_ac_cool_on_markup', lambda: '')): patch.object(manager, name, value).start()
        patch.object(manager.asset_bridge, 'resource', self.resource).start()

    def actions(self): return {a for a in ('page-way-out-apply', 'page-way-out-rollback') if 'action="' + a + '"' in manager.advanced_install_markup()}
    def refused(self, action):
        try: manager.require_current_advanced_action(action)
        except manager.BridgeError: return True
        return False

    def test_page_routes_and_what_is_offered(self):
        self.assertEqual((self.actions(), manager.current_advanced_release()), ({'page-way-out-apply'}, manager.PAGE_WAY_OUT_RELEASE))
        self.assertIs(manager.PAGE_WAY_OUT_RELEASE['applied'](), False)
        self.assertEqual((self.refused('/page-way-out-apply'), self.refused('/page-way-out-rollback')), (False, True))
        self.apply()
        self.assertEqual((self.actions(), manager.current_advanced_release()), ({'page-way-out-rollback'}, manager.PAGE_WAY_OUT_RELEASE))
        self.assertIs(manager.PAGE_WAY_OUT_RELEASE['applied'](), True)
        self.assertEqual((self.refused('/page-way-out-apply'), self.refused('/page-way-out-rollback')), (True, False))
        u.assets.path(FILES[0]).write_bytes(b'next update')
        self.assertEqual((self.actions(), manager.current_advanced_release()), (set(), manager.LIVING_VOLUME_RELEASE))
        self.assertTrue(self.refused('/page-way-out-apply') and self.refused('/page-way-out-rollback'))

    def test_an_open_instant_ac_journal_comes_first(self):
        for state in ('installed', 'recovery_required', 'superseded', 'unowned'):
            with patch.object(manager, 'ac_instant_phase', return_value=state), self.assertRaisesRegex(manager.BridgeError, 'instant AC'):
                manager.require_current_advanced_action('/page-way-out-apply')
        self.apply()
        with patch.object(manager, 'ac_instant_phase', return_value='superseded'): self.assertFalse(self.refused('/page-way-out-rollback'))

    def test_an_outage_is_not_a_recovery_and_offers_nothing(self):
        self.apply(); self.up = False
        self.assertEqual((manager.page_way_out_phase(), self.actions(), manager.PAGE_WAY_OUT_RELEASE['applied']()), ('unknown', set(), None))
        self.up = True; self.restore(); self.up = False; self.assertEqual(manager.page_way_out_phase(), 'waiting')

    def test_an_interrupted_install_is_finished_with_its_own_button(self):
        self.kill, self.fail_at = True, 5
        with self.assertRaises(Killed): self.apply()
        self.assertEqual((manager.page_way_out_phase(), self.actions()), ('recovery_required', {'page-way-out-rollback'}))
        with self.assertRaisesRegex(manager.BridgeError, 'own button'): manager.require_current_advanced_action('/recover-assets')
        self.restore(); self.untouched()

    def proposal(self, files): return {'base_sha256': 'b' * 64, 'assets': {'ref': 'c' * 40, 'files': files}}

    def test_the_dashboard_update_below_is_not_offered_again(self):
        """It would put the old file back over this release."""
        live = {'views': []}; state = {'proposal_sha': 'sha', 'after_sha256': manager.digest(live)}
        with patch.object(manager, 'state_read', return_value=state):
            applied = lambda files: manager.already_applied(self.proposal(files), 'sha', live)
            for files in (self.prior[:1], self.prior): self.assertTrue(applied(files))
            self.apply()
            for files in (self.prior[:1], self.prior): self.assertTrue(applied(files))
            self.assertFalse(applied([{**self.prior[0], 'sha256': 'd' * 64}]))                       # another update really waits
            self.assertFalse(manager.already_applied(self.proposal(self.prior[:1]), 'newer', live))
            u.assets.path(FILES[0]).write_bytes(b'mine'); self.assertFalse(applied(self.prior[:1]))   # as before this release
            u.assets.path(FILES[0]).write_bytes(self.new[0]); self.restore(); self.assertTrue(applied(self.prior[:1]))


class Pins(unittest.TestCase):
    def test_the_release_is_what_was_reviewed(self):
        self.assertRegex(u.REF, '^[0-9a-f]{40}$'); self.assertEqual(json.loads(json.dumps(u.ASSET)), u.ASSET); u.assets.manifest(u.ASSET)
        self.assertEqual([i['path'] for i in u.ASSET['files']], [i['path'] for i in u.PRIOR])
        self.assertFalse({i['sha256'] for i in u.ASSET['files']} & {i['sha256'] for i in u.PRIOR})


if __name__ == '__main__':
    unittest.main()
