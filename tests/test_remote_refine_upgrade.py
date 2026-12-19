"""Remote refinement release: real files, journals, record and rollback in a temporary folder. No Home Assistant."""
import base64
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'horus_dashboard_manager'))
import manager
import remote_refine_upgrade as u

FILE = 'horus-security-kiosk.js'


class Refine(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup); self.addCleanup(patch.stopall)
        root = Path(tmp.name); (root / 'www').mkdir(); a = u.assets
        patch.object(a, 'ROOT', root / 'www').start(); patch.object(a, 'JOURNALS', root / 'journal').start(); patch.object(u, 'BACKUP', root / 'refine.json').start()
        self.old, self.new = b'remote', b'refined'
        spec = lambda data: {'path': FILE, 'size': len(data), 'sha256': a.digest(data), 'register': True}
        patch.object(u, 'PRIOR', spec(self.old)).start(); patch.object(u, 'ASSET', {'ref': 'a' * 40, 'files': [spec(self.new)]}).start()
        self.below = 'installed'
        patch.object(u.prior, 'phase', side_effect=lambda *x: self.below if self.live() == self.old else 'waiting').start()
        a.atomic(a.path(FILE), self.old)
        self.rows = [{'id': '1', **a.desired(spec(self.old))}]; self.scripts, self.texts, self.refreshed, self.broken = {}, {'owner': {'id': 'owner', 'name': 'Owner note'}}, [], None; self.renamed = None; patch.object(u.time, 'sleep').start()
        self.fetch = Mock(return_value={'type': 'file', 'encoding': 'base64', 'content': base64.b64encode(self.new).decode()})

    def live(self): return u.assets.read(FILE)
    def resource(self, action, **kw):
        if action == 'list': return [dict(r) for r in self.rows]
        assert action == 'update', action
        self.rows = [{'id': '1', 'url': kw['url'], 'type': kw['res_type']}]
    def script(self, k, method='GET', document=None):
        if method == 'POST':
            if self.broken == k: raise manager.BridgeError('script API')
            self.scripts[k] = document
        if method == 'DELETE': self.scripts.pop(k)
        return self.scripts.get(k)
    def helper(self, command, **args):
        if command == 'input_text/list': return list(self.texts.values())
        if command == 'input_text/create':
            ident = args['name'].lower().replace(' ', '_')
            if self.broken == ident: ident += '_2'
            self.texts[ident] = {'id': ident, 'name': args['name']}; return self.texts[ident]
        assert command == 'input_text/delete', command
        self.texts.pop(args['input_text_id'])
    def api(self, path, missing=False):
        ident = path.removeprefix('states/input_text.'); return {'state': 'unknown'} if ident in self.texts and ident != self.renamed else None
    def phase(self): return u.phase(self.resource, self.script, self.api, self.helper)
    def apply(self): return u.apply(self.fetch, self.resource, self.script, self.api, lambda: self.refreshed.append(1) or True, self.helper)
    def restore(self): return u.restore(self.resource, self.script, self.api, self.helper, lambda: self.refreshed.append(1) or True)
    def untouched(self): self.assertEqual((self.live(), self.scripts, set(self.texts)), (self.old, {}, {'owner'}))

    def test_apply_rollback_and_apply_again(self):
        rows = self.resource('list'); self.assertEqual(self.phase(), 'new')
        self.assertIn('installed and verified', self.apply()); self.assertEqual((self.phase(), self.live()), ('installed', self.new))
        self.assertEqual(self.scripts, u.presets()); self.assertEqual(set(self.texts), {'owner', *u.HELPERS})
        with self.assertRaises(ValueError): self.apply()
        self.restore(); self.untouched(); self.assertEqual((self.phase(), self.resource('list'), len(self.refreshed)), ('new', rows, 2))
        with self.assertRaises(ValueError): self.restore()
        self.apply(); self.assertEqual(self.phase(), 'installed')

    def test_needs_the_release_below(self):
        for self.below in ('new', 'waiting', 'recovery_required'):
            self.assertEqual(self.phase(), 'waiting')
            with self.assertRaisesRegex(ValueError, 'required first'): self.apply()
        self.untouched()

    def test_never_overwrites_an_existing_script_or_helper(self):
        self.scripts['horus_living_open'] = {'mine': 1}
        with self.assertRaisesRegex(ValueError, 'refusing overwrite'): self.apply()
        self.assertEqual((self.scripts, self.live()), ({'horus_living_open': {'mine': 1}}, self.old)); self.scripts.clear()
        self.texts['horus_kiosk_crying_alert'] = {'id': 'horus_kiosk_crying_alert', 'name': 'Mine'}
        with self.assertRaisesRegex(ValueError, 'refusing overwrite'): self.apply()
        self.assertIn('horus_kiosk_crying_alert', self.texts)

    def test_every_failure_restores_everything(self):
        for self.broken in ('horus_living_volume', 'horus_kiosk_crying_alert', 'horus_kiosk_crying_dismiss'):
            with self.assertRaises((ValueError, manager.BridgeError)): self.apply()
            self.untouched(); self.assertEqual(self.phase(), 'new')
        self.broken = None
        with patch.object(u.assets, 'finish', side_effect=OSError('disk')), self.assertRaises(OSError): self.apply()
        self.untouched(); good = self.fetch.return_value['content']
        self.fetch.return_value['content'] = base64.b64encode(b'tampered').decode()
        with self.assertRaises(u.assets.AssetError): self.apply()
        self.untouched(); self.fetch.return_value['content'] = good; self.assertEqual(self.refreshed, []); self.apply()

    def test_interrupted_install_is_recoverable(self):
        with patch.object(u.assets, 'finish', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt): self.apply()
        self.assertEqual(self.phase(), 'recovery_required'); self.restore(); self.untouched()

    def test_owner_edits_block_rollback_before_any_change(self):
        self.apply(); self.scripts['horus_living_volume'] = {'edited': 1}
        self.assertEqual(self.phase(), 'recovery_required')
        with self.assertRaisesRegex(ValueError, 'changed outside'): self.restore()
        self.assertEqual((self.live(), len(self.scripts)), (self.new, 6)); self.scripts['horus_living_volume'] = u.presets()['horus_living_volume']
        u.assets.atomic(u.assets.path(FILE), b'owner edit')
        with self.assertRaises(u.assets.AssetError): self.restore()
        self.assertEqual((self.live(), len(self.scripts)), (b'owner edit', 6))

    def test_manager_routes_card_and_guards(self):
        allowed = {'new': {'/remote-refine-apply'}, 'installed': {'/remote-refine-rollback'}, 'recovery_required': {'/remote-refine-rollback'}, 'waiting': set(), 'superseded': set()}
        for phase, ok in allowed.items():
            with patch.object(manager, 'refine_phase', return_value=phase), patch.object(manager, 'remote_phase', return_value='installed' if phase == 'new' else 'waiting'), patch.object(manager, 'experience_phase', return_value='superseded'):
                for action in ('/remote-refine-apply', '/remote-refine-rollback'):
                    if action in ok: manager.require_current_advanced_action(action)
                    else:
                        with self.assertRaises(manager.BridgeError): manager.require_current_advanced_action(action)
                if phase in ('installed', 'recovery_required', 'superseded'):
                    for action in ('/remote-rollback', '/dashboard-experience-rollback', '/stabilization-rollback'):
                        with self.assertRaisesRegex(manager.BridgeError, 'first'): manager.require_current_advanced_action(action)
                if phase == 'new': manager.require_current_advanced_action('/remote-rollback')
                if phase in ('new', 'installed', 'recovery_required'):
                    self.assertIs(manager.current_advanced_release(), manager.REFINE_RELEASE); page = manager.advanced_install_markup()
                    self.assertEqual({a for a in ('remote-refine-apply', 'remote-refine-rollback') if 'action="' + a + '"' in page}, {a[1:] for a in ok})

    def test_an_outage_keeps_guarding_the_releases_below(self):
        with patch.object(manager.asset_bridge, 'resource', side_effect=manager.BridgeError('unreachable')):
            self.assertEqual(manager.refine_phase(), 'waiting'); self.apply(); self.assertEqual(manager.refine_phase(), 'recovery_required')

    def test_a_rollback_that_stopped_halfway_can_be_repeated(self):
        self.apply(); real = self.script
        def flaky(k, method='GET', document=None):
            if method == 'DELETE' and len(self.scripts) == 4: raise manager.BridgeError('script API')
            return real(k, method, document)
        with self.assertRaises(manager.BridgeError): u.restore(self.resource, flaky, None, self.helper)
        self.assertEqual((self.live(), len(self.scripts), self.phase()), (self.old, 4, 'recovery_required'))
        self.restore(); self.untouched(); self.assertEqual(self.phase(), 'new')

    def test_an_outage_during_an_unfinished_install_also_guards(self):
        u.save({'status': 'staging', 'journal': None, 'ref': u.REF})
        with patch.object(manager.asset_bridge, 'resource', side_effect=manager.BridgeError('unreachable')):
            self.assertEqual(manager.refine_phase(), 'recovery_required')

    def test_a_helper_renamed_by_the_owner_blocks_rollback(self):
        self.apply(); self.texts['horus_kiosk_crying_alert']['name'] = 'Mine'
        with self.assertRaisesRegex(ValueError, 'helper changed'): self.restore()
        self.assertEqual((self.live(), len(self.scripts), len(self.texts)), (self.new, 6, 3))

    def test_only_the_copy_home_assistant_just_made_is_removed(self):
        self.texts['horus_kiosk_crying_alert_3'] = {'id': 'horus_kiosk_crying_alert_3', 'name': 'HORUS Kiosk Crying Alert'}; self.broken = 'horus_kiosk_crying_alert'
        with self.assertRaisesRegex(ValueError, 'ID did not match'): self.apply()
        self.assertEqual(set(self.texts), {'owner', 'horus_kiosk_crying_alert_3'}); self.assertEqual(u.record()['status'], 'rolled_back')

    def test_a_helper_entity_under_another_name_fails_and_restores(self):
        self.renamed = 'horus_kiosk_crying_dismiss'
        with self.assertRaisesRegex(ValueError, 'did not verify'): self.apply()
        self.untouched()

    def test_a_later_frontend_is_superseded_not_broken(self):
        self.apply(); data = b'later'; u.assets.atomic(u.assets.path(FILE), data); self.assertEqual(self.phase(), 'superseded')

    def test_the_releases_below_keep_their_own_recovery_buttons(self):
        for below, label in (('installed', 'Restore previous'), ('recovery_required', 'needs recovery')):
            with patch.object(manager, 'refine_phase', return_value='waiting'), patch.object(manager, 'remote_phase', return_value='waiting'), patch.object(manager, 'experience_phase', return_value=below):
                page = manager.advanced_install_markup(); self.assertIn('action="dashboard-experience-rollback"', page); self.assertIn(label, page)

    def test_manager_only_allows_the_fixed_scripts_and_helpers(self):
        for command, args in (('input_text/create', {'name': 'Other', 'icon': u.ICON}), ('input_text/create', {'name': 'HORUS Kiosk Crying Alert', 'icon': 'mdi:x'}), ('input_text/update', {}),
                              ('input_text/delete', {'input_text_id': 'owner'}), ('input_text/delete', {'input_text_id': 'horus_kiosk_crying_alert_x'}), ('input_text/delete', {}), ('input_text/list', {'a': 1})):
            with self.assertRaisesRegex(manager.BridgeError, 'Unapproved|Invalid'): manager.helper_command(command, **args)
        with patch.dict('os.environ', {}, clear=True):
            for command, args in (('input_text/list', {}), ('input_text/create', {'name': 'HORUS Kiosk Crying Alert', 'icon': u.ICON}), ('input_text/delete', {'input_text_id': 'horus_kiosk_crying_dismiss_2'})):
                with self.assertRaisesRegex(manager.BridgeError, 'token'): manager.helper_command(command, **args)
            for k, v in u.presets().items():
                with self.assertRaisesRegex(manager.BridgeError, 'token'): manager.script_request(k, 'POST', v)
                with self.assertRaisesRegex(manager.BridgeError, 'differs'): manager.script_request(k, 'POST', {})
                with self.assertRaisesRegex(manager.BridgeError, 'token'): manager.script_request(k, 'DELETE')


class Pins(unittest.TestCase):
    def test_predecessor_is_the_reviewed_0380_asset(self):
        self.assertEqual(u.PRIOR, u.prior.ASSET['files'][0]); self.assertRegex(u.REF, '^[0-9a-f]{40}$'); self.assertNotEqual(u.REF, '0' * 40)
        self.assertNotEqual(u.ASSET['files'][0]['sha256'], u.PRIOR['sha256'])
        self.assertFalse(set(u.presets()) & set(manager.tv_power_presets()))


if __name__ == '__main__':
    unittest.main()
