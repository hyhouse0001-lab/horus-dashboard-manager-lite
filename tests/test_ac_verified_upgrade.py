"""Verified AC setpoints: real files, journals, record and rollback in a temporary folder. No Home Assistant.
tests/release_evidence/core_end_to_end.py in horus-home-os runs the same module against a real, restarting Core."""
import base64
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'horus_dashboard_manager'))
import manager
import ac_verified_upgrade as u

FILE, CONFIG = 'horus-security-kiosk.js', b'default_config:\n\nhorus_nursery:\n'
SOURCES = {'__init__.py': b'"""component"""\n', 'manifest.json': b'{"domain": "horus_ac_read", "version": "1.0.0"}', 'services.yaml': b'read:\n'}


class Killed(BaseException):
    """The add-on stops here: no handler runs."""


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup); self.addCleanup(patch.stopall)
        root = Path(tmp.name); a = u.assets; self.root = root
        (root / 'www').mkdir(); (root / 'custom_components' / 'frigidaire').mkdir(parents=True)
        self.config, self.target = root / 'configuration.yaml', root / 'custom_components' / 'horus_ac_read'
        self.config.write_bytes(CONFIG); self.frigidaire('0.4.6')
        patch.object(a, 'ROOT', root / 'www').start(); patch.object(a, 'JOURNALS', root / 'journal').start()
        patch.object(u, 'BACKUP', root / 'record.json').start(); patch.object(u, 'ROOT', root).start()
        self.old, self.new = b'refined', b'verified'
        spec = lambda data: {'path': FILE, 'size': len(data), 'sha256': a.digest(data), 'register': True}
        patch.object(u, 'PRIOR', spec(self.old)).start(); patch.object(u, 'ASSET', {'ref': u.REF, 'files': [spec(self.new)]}).start()
        patch.object(u, 'FILES', {k: (u.hw.blob(v), len(v)) for k, v in SOURCES.items()}).start()
        self.below = 'installed'
        patch.object(u.prior, 'phase', side_effect=lambda *x: self.below if self.live() == self.old else 'superseded').start()
        a.atomic(a.path(FILE), self.old)
        self.rows = [{'id': '1', **a.desired(spec(self.old))}]; self.scripts = json.loads(json.dumps(u.released()))
        self.refreshed, self.log, self.fail_at, self.kill = [], [], None, False
        self.loaded = self.up = None; self.up = True; self.state = 'ready'; self.reads = {}; self.valid = True
        self.start_core()

    # --- a small Home Assistant ---
    def frigidaire(self, version, needs=('frigidaire==2.0.1',)):
        (self.root / 'custom_components' / 'frigidaire' / 'manifest.json').write_text(json.dumps({'version': version, 'requirements': list(needs)}))
    def start_core(self):
        """What a restart loads: the component only if both its files and its line are there."""
        has = b'horus_ac_read:' in self.config.read_bytes()
        assert not (has and not self.target.is_dir()), 'Core would fail its configuration'
        self.loaded = has
    def step(self, name):
        """Every write goes through here, so a test can break the n-th one."""
        self.log.append(name)
        if self.fail_at == len(self.log):
            self.fail_at = None
            raise (Killed if self.kill else manager.BridgeError)(name)
        self.consistent()
    def consistent(self):
        """Never: new scripts or frontend without the component on disk and loaded, or a new frontend with old scripts."""
        new = [k for k, v in self.scripts.items() if v == u.presets()[k]]
        if new or self.live() == self.new:
            assert self.loaded and self.target.is_dir(), self.log
        if self.live() == self.new:
            assert len(new) == 5, self.log
    def live(self): return u.assets.read(FILE)
    def fetch(self, path, ref=None):
        self.step('fetch'); assert ref == u.REF
        raw = self.new if path.endswith('.js') else SOURCES[path.removeprefix(u.SOURCE)]
        return {'type': 'file', 'encoding': 'base64', 'content': base64.b64encode(raw).decode(), 'sha': u.hw.blob(raw)}
    def resource(self, action, **kw):
        if not self.up: raise manager.BridgeError('down')
        if action == 'list': return [dict(r) for r in self.rows]
        self.step('resource'); self.rows = [{'id': '1', 'url': kw['url'], 'type': kw['res_type']}]
    def script(self, k, method='GET', document=None):
        if not self.up: raise manager.BridgeError('down')
        assert k in u.presets() and method != 'DELETE'
        if method == 'POST': self.step('script'); self.scripts[k] = json.loads(json.dumps(document))
        return self.scripts.get(k)
    def api(self, path, method='GET', document=None, missing=False):
        if not self.up: raise manager.BridgeError('down')
        if path == u.SENSOR:
            return {'state': self.state, 'attributes': {'component_version': '1.0.0', 'frigidaire_version': '0.4.6', 'problem': None}} if self.loaded else None
        assert (path, method) == ('services/horus_ac_read/read?return_response', 'POST') and self.loaded
        self.log.append('read')
        return {'service_response': self.reads.get(document['entity_id'], {'ok': True, 'settled': True, 'target': 70, 'reason': 'fetched'})}
    def validate(self):
        self.step('validate')
        if not self.valid: raise manager.BridgeError('Core configuration did not validate')

    # --- the release ---
    def phase(self): return u.phase(self.resource, self.script, self.api, None)
    def stage(self): return u.stage(self.fetch, self.resource, self.script, self.api, None, self.validate)
    def complete(self, retry=False): return u.complete(self.fetch, self.resource, self.script, self.api, None, lambda: self.refreshed.append(1) or True, retry)
    def restore(self): return u.restore(self.resource, self.script, lambda: self.refreshed.append(1) or True)
    def install(self): self.stage(); self.start_core(); self.assertTrue(self.complete()[0]); self.assertEqual(self.phase(), 'installed')
    def dashboard_is(self, which):
        self.assertEqual((self.live(), self.scripts), (self.old, u.released()) if which == 'released' else (self.new, u.presets()))
    def untouched(self, config=CONFIG):
        self.dashboard_is('released'); self.assertEqual((self.config.read_bytes(), self.target.exists()), (config, False))
        self.assertEqual([p.name for p in (self.root / 'custom_components').iterdir()], ['frigidaire'])


class Release(Base):
    def test_install_restart_activate_and_roll_back(self):
        rows = self.resource('list'); self.assertEqual(self.phase(), 'new')
        self.stage(); self.assertEqual(self.phase(), 'staged'); self.dashboard_is('released')
        self.assertEqual(self.config.read_bytes(), CONFIG + b'\nhorus_ac_read:\n')
        for _ in range(3):                                      # Core has not restarted yet
            done, text = self.complete(); self.assertFalse(done); self.assertIn('not loaded', text)
        self.assertNotIn('read', self.log); self.dashboard_is('released')
        self.start_core(); done, text = self.complete(); self.assertTrue(done); self.assertIn('installed and verified', text)
        self.assertEqual(self.phase(), 'installed'); self.dashboard_is('verified'); self.assertEqual(self.log.count('read'), 5)
        self.log.clear(); self.restore()
        self.untouched(); self.start_core(); self.assertFalse(self.loaded)
        self.assertEqual((self.phase(), self.resource('list')), ('new', rows))
        with self.assertRaises(ValueError): self.restore()
        self.install()

    def test_server_side_goes_first_and_comes_back_last(self):
        self.stage(); self.start_core(); self.log.clear(); self.complete()
        self.assertEqual([x for x in self.log if x != 'read'], ['script'] * 5 + ['fetch', 'resource'])
        seen, rm = [], u.shutil.rmtree
        self.log.clear()
        with patch.object(u.shutil, 'rmtree', side_effect=lambda p: (seen.append((self.live(), dict(self.scripts), self.config.read_bytes())), rm(p))): self.restore()
        self.assertEqual(self.log, ['resource'] + ['script'] * 5)
        self.assertEqual(seen, [(self.old, u.released(), CONFIG)])       # dashboard, scripts and line, all back before the files go

    def test_every_failure_while_staging_leaves_nothing(self):
        self.stage(); steps = len(self.log); self.restore(); self.assertGreaterEqual(steps, 4)
        for n in range(1, steps + 1):
            self.log.clear(); self.fail_at = n
            with self.assertRaises(manager.BridgeError): self.stage()
            self.untouched(); self.assertEqual(self.phase(), 'new')
        self.valid = False
        with self.assertRaisesRegex(manager.BridgeError, 'did not validate'): self.stage()
        self.untouched()

    def test_every_failure_while_activating_returns_the_released_buttons(self):
        self.stage(); self.start_core(); self.log.clear(); self.complete(); steps = len([x for x in self.log]); self.restore(); self.start_core()
        for n in range(6, steps + 1):                           # after the five reads
            self.stage(); self.start_core(); self.log.clear(); self.fail_at = n
            with self.assertRaises((manager.BridgeError, u.assets.AssetError)): self.complete()
            self.dashboard_is('released'); self.assertEqual(self.phase(), 'staged')
            done, text = self.complete(); self.assertTrue(done); self.assertIn('Activation failed', text); self.dashboard_is('released')   # no endless retries
            self.assertIn('installed and verified', self.complete(True)[1]); self.dashboard_is('verified')
            self.restore(); self.start_core(); self.untouched()

    def test_the_add_on_can_stop_at_any_step(self):
        self.kill = True
        self.install(); self.restore(); self.start_core(); writes = len(self.log)
        stopped = 0
        for n in range(1, writes + 1):
            self.log.clear(); self.fail_at = n
            try:
                self.stage(); self.start_core(); self.complete(); self.restore(); self.start_core()
            except Killed:
                stopped += 1; self.fail_at = None
                if u.active(u.record()): self.assertIn(self.phase(), ('recovery_required', 'staged', 'installed')); self.restore()
                self.start_core()
            self.fail_at = None; self.untouched(); self.assertEqual(self.phase(), 'new')
        self.assertGreater(stopped, 15)

    def test_a_rollback_that_fails_halfway_can_be_repeated(self):
        for n in range(1, 7):
            self.install(); self.log.clear(); self.fail_at = n
            with self.assertRaises((manager.BridgeError, u.assets.AssetError)): self.restore()
            self.assertTrue(self.target.is_dir()); self.assertEqual(self.phase(), 'installed' if n == 1 else 'recovery_required')      # the component is still there
            self.restore(); self.start_core(); self.untouched()
        self.install()
        with patch.object(u.shutil, 'rmtree', side_effect=OSError('busy')), self.assertRaises(OSError): self.restore()
        self.dashboard_is('released'); self.restore(); self.untouched()


class Gates(Base):
    def test_only_the_tested_frigidaire_can_be_approved(self):
        for version, needs in (('0.4.7', ['frigidaire==2.0.1']), ('0.4.6', ['frigidaire==2.0.2']), ('0.4.6', [])):
            self.frigidaire(version, needs); self.assertEqual(self.phase(), 'blocked'); self.assertIn(version, u.frigidaire()[1])
            with self.assertRaisesRegex(ValueError, 'Tested: 0.4.6'): self.stage()
            self.untouched()
        (self.root / 'custom_components' / 'frigidaire' / 'manifest.json').unlink(); self.assertEqual(self.phase(), 'blocked')

    def test_it_is_checked_again_after_the_restart(self):
        self.stage(); self.start_core()
        for self.state in ('unsupported', 'untested', 'waiting'):
            done, text = self.complete(); self.assertFalse(done); self.assertIn(self.state, text)
        self.assertNotIn('read', self.log); self.dashboard_is('released'); self.state = 'ready'
        entities = list(u.ACS.values())
        for reason in ('unsupported_integration', 'no_live_entity'):
            self.reads = {entities[3]: {'ok': False, 'reason': reason}}; self.assertIn('heru_room', self.complete()[1])
        self.reads = {e: {'ok': False, 'reason': 'unavailable'} for e in entities}; self.assertIn('No AC returned', self.complete()[1])
        self.log.clear(); self.reads = {e: {'ok': False, 'reason': 'backoff'} for e in entities}; self.assertIn('not answering', self.complete()[1])
        self.assertEqual(self.log, ['read']); self.dashboard_is('released')          # one question, not five
        self.reads = {e: {'ok': False, 'reason': 'unavailable'} for e in entities[1:]}      # four units unplugged for the winter
        self.assertTrue(self.complete()[0]); self.dashboard_is('verified')

    def test_needs_the_release_below_and_unedited_scripts(self):
        for self.below in ('new', 'waiting', 'recovery_required', 'superseded'):
            self.assertEqual(self.phase(), 'waiting')
            with self.assertRaisesRegex(ValueError, 'required first'): self.stage()
        self.below = 'installed'; self.scripts['horus_ac_heru_room_set'] = {**self.scripts['horus_ac_heru_room_set'], 'icon': 'mdi:x'}
        self.assertEqual(self.phase(), 'waiting')

    def test_never_adopts_a_component_or_line_that_is_already_there(self):
        self.config.write_bytes(CONFIG + b'horus_ac_read:\n'); self.assertEqual(self.phase(), 'waiting'); self.config.write_bytes(CONFIG)
        self.target.mkdir(); self.assertEqual(self.phase(), 'waiting')

    def test_a_script_edited_after_approval_is_kept(self):
        self.stage(); self.start_core(); mine = {'mine': 1}; self.scripts['horus_ac_guest_room_set'] = mine
        done, text = self.complete(); self.assertTrue(done); self.assertIn('edited', text)
        self.assertEqual((self.scripts['horus_ac_guest_room_set'], self.live()), (mine, self.old))
        self.scripts['horus_ac_guest_room_set'] = u.released()['horus_ac_guest_room_set']; self.assertTrue(self.complete(True)[0]); self.dashboard_is('verified')

    def test_owner_edits_block_rollback_before_any_change(self):
        self.install(); self.scripts['horus_ac_guest_room_set'] = {'mine': 1}; self.assertEqual(self.phase(), 'recovery_required')
        with self.assertRaisesRegex(ValueError, 'changed outside'): self.restore()
        self.assertEqual(self.live(), self.new); self.scripts['horus_ac_guest_room_set'] = u.presets()['horus_ac_guest_room_set']
        staged = self.config.read_bytes()
        for edit in (CONFIG + b'\nhorus_ac_read:\n  mine: 1\n', staged + b'horus_ac_read:\n'):
            self.config.write_bytes(edit)
            with self.assertRaisesRegex(ValueError, 'was edited'): self.restore()
            self.dashboard_is('verified')
        self.config.write_bytes(staged); (self.target / 'services.yaml').write_bytes(b'mine')
        with self.assertRaisesRegex(ValueError, 'files were changed'): self.restore()
        self.dashboard_is('verified')

    def test_other_configuration_edits_survive_the_rollback(self):
        self.install(); self.config.write_bytes(b'# mine\n' + self.config.read_bytes() + b'\nlight:\n  - platform: demo\n'); self.restore()
        text = self.config.read_bytes(); self.assertNotIn(b'horus_ac_read', text)
        for kept in (b'# mine', b'default_config:', b'horus_nursery:', b'light:\n  - platform: demo\n'): self.assertIn(kept, text)

    def test_the_component_can_be_removed_while_core_does_not_start(self):
        self.stage(); self.up = False; self.restore(); self.up = True; self.untouched()

    def test_tampered_downloads_are_refused(self):
        with patch.dict(SOURCES, {'__init__.py': b'import os\n'}), self.assertRaisesRegex(ValueError, 'mismatch|unavailable'): self.stage()
        self.untouched()

    def test_a_later_frontend_is_superseded_not_broken(self):
        self.install(); u.assets.atomic(u.assets.path(FILE), b'later'); self.assertEqual(self.phase(), 'superseded')


class Manager(Base):
    ACTIONS = ('/ac-verified-apply', '/ac-verified-complete', '/ac-verified-rollback')
    def setUp(self):
        super().setUp()
        for name, value in (('script_request', self.script), ('schlage_api', self.api), ('github_request', self.fetch), ('refresh_kiosk_after_apply', lambda: True)): patch.object(manager, name, value).start()
        patch.object(manager.asset_bridge, 'resource', self.resource).start()

    def test_routes_card_and_guards(self):
        allowed = {'new': {0}, 'staged': {1, 2}, 'installed': {2}, 'recovery_required': {2}, 'waiting': set(), 'blocked': set(), 'superseded': set()}
        for phase, ok in allowed.items():
            with patch.object(manager, 'ac_verified_phase', return_value=phase), patch.object(manager, 'refine_phase', return_value='installed'):
                for i, action in enumerate(self.ACTIONS):
                    if i in ok: manager.require_current_advanced_action(action)
                    else:
                        with self.assertRaises(manager.BridgeError): manager.require_current_advanced_action(action)
                if phase in ('staged', 'installed', 'recovery_required', 'superseded'):
                    for action in ('/remote-refine-rollback', '/remote-rollback', '/dashboard-experience-rollback', '/stabilization-rollback'):
                        with self.assertRaisesRegex(manager.BridgeError, 'verified AC'): manager.require_current_advanced_action(action)
                else: manager.require_current_advanced_action('/remote-refine-rollback')
                if phase in ('new', 'blocked', 'staged', 'installed', 'recovery_required'):
                    page = manager.advanced_install_markup()
                    self.assertEqual({i for i, a in enumerate(self.ACTIONS) if 'action="' + a[1:] + '"' in page}, ok, phase)
                if ok: self.assertIs(manager.current_advanced_release(), manager.AC_VERIFIED_RELEASE)

    def test_the_card_names_the_restart_and_the_installed_version(self):
        self.assertIn('One Home Assistant restart', manager.ac_verified_card()); self.assertIn('Frigidaire 0.4.6 is installed', manager.ac_verified_card())
        self.frigidaire('0.5.0'); page = manager.advanced_install_markup(); self.assertIn('Frigidaire 0.5.0', page); self.assertNotIn('ac-verified-apply', page)

    def test_the_worker_waits_for_core_and_finishes_once(self):
        self.stage(); naps = []
        def sleep(_):
            naps.append(1)
            if len(naps) == 1: self.up = False                  # Core goes away
            if len(naps) == 3: self.up = True; self.start_core(); self.state = 'waiting'
            if len(naps) == 4: self.state = 'ready'
        self.assertIn('installed and verified', manager.ac_verified_worker(sleep)); self.assertEqual(len(naps), 4); self.dashboard_is('verified')
        self.assertEqual(manager.ac_verified_worker(sleep), 'Nothing is waiting to be activated.')

    def test_the_page_never_fetches_from_frigidaire(self):
        self.stage(); self.start_core(); self.log.clear(); self.assertIn('Activation runs within a minute', manager.advanced_install_markup()); self.assertEqual(self.log, [])

    def test_a_restarting_core_is_not_a_recovery_and_still_guards(self):
        self.stage(); self.up = False; self.assertEqual(manager.ac_verified_phase(), 'staged'); self.assertIn('restarting or cannot be reached', manager.advanced_install_markup())
        self.up = True; self.start_core(); self.complete(); self.up = False; self.assertEqual(manager.ac_verified_phase(), 'recovery_required')

    def test_only_the_two_approved_forms_of_each_script(self):
        patch.stopall()
        with patch.dict('os.environ', {}, clear=True):
            for k in u.presets():
                for good in (u.presets()[k], u.released()[k]):
                    with self.assertRaisesRegex(manager.BridgeError, 'token'): manager.script_request(k, 'POST', good)
                for bad in ({}, {**u.presets()[k], 'mode': 'queued'}, u.presets()['horus_ac_heru_room_set' if k != 'horus_ac_heru_room_set' else 'horus_ac_my_bedroom_set']):
                    with self.assertRaisesRegex(manager.BridgeError, 'differs'): manager.script_request(k, 'POST', bad)


class Pins(unittest.TestCase):
    def test_the_release_is_what_was_reviewed(self):
        self.assertEqual(u.PRIOR, u.prior.ASSET['files'][0]); self.assertRegex(u.REF, '^[0-9a-f]{40}$'); self.assertNotEqual(u.ASSET['files'][0]['sha256'], u.PRIOR['sha256'])
        self.assertEqual(set(u.presets()), set(u.released())); self.assertEqual(len(u.presets()), 5)
        self.assertTrue(all(u.presets()[k] != u.released()[k] for k in u.presets()))


if __name__ == '__main__':
    unittest.main()
