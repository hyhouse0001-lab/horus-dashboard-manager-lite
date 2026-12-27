"""AC target sync at power-on: real files, journals, record and rollback in a temporary folder, on the real 0.3.82 module.
tests/release_evidence/core_end_to_end.py in horus-home-os runs the same against a real, restarting Core."""
import base64
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'horus_dashboard_manager'))
import manager
import ac_startup_upgrade as u

FILE = 'horus-security-kiosk.js'
OLD = {'__init__.py': b'"""1.0"""\n', 'manifest.json': b'{"domain": "horus_ac_read", "version": "1.0.0"}', 'services.yaml': b'read:\n'}
NEW = {'__init__.py': b'"""1.1"""\n', 'manifest.json': b'{"domain": "horus_ac_read", "version": "1.1.0"}', 'services.yaml': b'read:\nsync:\n'}
CONFIG = b'default_config:\n\nhorus_ac_read:\n'


class Killed(BaseException):
    """The add-on stops here: no handler runs."""


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup); self.addCleanup(patch.stopall)
        root = Path(tmp.name); a, v = u.assets, u.prior; self.root = root
        (root / 'www').mkdir(); (root / 'custom_components' / 'frigidaire').mkdir(parents=True)
        self.target = root / 'custom_components' / 'horus_ac_read'; self.target.mkdir()
        for name, raw in OLD.items(): (self.target / name).write_bytes(raw)
        self.config = root / 'configuration.yaml'; self.config.write_bytes(CONFIG); self.frigidaire('0.4.6')
        patch.object(a, 'ROOT', root / 'www').start(); patch.object(a, 'JOURNALS', root / 'journal').start()
        patch.object(v, 'ROOT', root).start(); patch.object(v, 'BACKUP', root / 'below.json').start(); patch.object(u, 'BACKUP', root / 'record.json').start()
        self.old, self.new = b'verified', b'startup'
        spec = lambda data: {'path': FILE, 'size': len(data), 'sha256': a.digest(data), 'register': True}
        pins = lambda files: {k: (u.hw.blob(raw), len(raw)) for k, raw in files.items()}
        patch.object(u, 'PRIOR', spec(self.old)).start(); patch.object(u, 'ASSET', {'ref': u.REF, 'files': [spec(self.new)]}).start()
        patch.object(v, 'ASSET', {'ref': v.REF, 'files': [spec(self.old)]}).start()
        patch.object(v, 'FILES', pins(OLD)).start(); patch.object(u, 'FILES', {k: pins(NEW)[k] for k in u.FILES}).start()
        v.save({'status': 'installed', 'ref': v.REF, 'journal': None, 'configuration': ''})      # the release below, for real
        a.atomic(a.path(FILE), self.old); self.rows = [{'id': '1', **a.desired(spec(self.old))}]
        self.scripts = json.loads(json.dumps(v.presets()))
        self.log, self.fail_at, self.kill, self.up, self.state, self.valid = [], None, False, True, 'ready', True
        real = a.atomic
        def atomic(path, *rest):                                 # component files are writes too
            if Path(path).parent == self.target: self.step('file')
            return real(path, *rest)
        patch.object(a, 'atomic', atomic).start(); self.start_core()

    def frigidaire(self, version):
        (self.root / 'custom_components' / 'frigidaire' / 'manifest.json').write_text(json.dumps({'version': version, 'requirements': ['frigidaire==2.0.1']}))
    def on_disk(self): return {n: (self.target / n).read_bytes() for n in OLD}
    def start_core(self): self.loaded = json.loads((self.target / 'manifest.json').read_bytes())['version']
    def live(self): return u.assets.read(FILE)
    def step(self, name):
        self.log.append(name)
        if self.fail_at == len(self.log):
            self.fail_at = None
            raise (Killed if self.kill else manager.BridgeError)(name)
        assert set(self.on_disk()) == set(OLD)
        if self.live() == self.new: assert self.loaded == '1.1.0' and self.on_disk() == NEW, self.log       # never a dashboard ahead of its component
    def fetch(self, path, ref=None):
        self.step('fetch'); assert ref == u.REF
        raw = self.new if path.endswith('.js') else NEW[path.removeprefix(u.SOURCE)]
        return {'type': 'file', 'encoding': 'base64', 'content': base64.b64encode(raw).decode(), 'sha': u.hw.blob(raw)}
    def resource(self, action, **kw):
        if not self.up: raise manager.BridgeError('down')
        if action == 'list': return [dict(r) for r in self.rows]
        self.step('resource'); self.rows = [{'id': '1', 'url': kw['url'], 'type': kw['res_type']}]
    def script(self, k, method='GET', document=None):
        if not self.up: raise manager.BridgeError('down')
        assert method == 'GET', 'this release never writes a script'
        return self.scripts.get(k)
    def api(self, path, method='GET', document=None, missing=False):
        if not self.up: raise manager.BridgeError('down')
        assert (path, method) == (u.prior.SENSOR, 'GET'), 'and asks Frigidaire for nothing'
        return {'state': self.state, 'attributes': {'component_version': self.loaded, 'frigidaire_version': '0.4.6'}}
    def validate(self):
        self.step('validate')
        if not self.valid: raise manager.BridgeError('Core configuration did not validate')

    def phase(self): return u.phase(self.resource, self.script, self.api, None)
    def stage(self): return u.stage(self.fetch, self.resource, self.script, self.api, None, self.validate)
    def complete(self, retry=False): return u.complete(self.fetch, self.resource, self.script, self.api, None, lambda: True, retry)
    def restore(self): return u.restore(self.resource, lambda: True)
    def install(self): self.stage(); self.start_core(); self.assertTrue(self.complete()[0]); self.assertEqual(self.phase(), 'installed')
    def untouched(self):
        self.assertEqual((self.live(), self.on_disk(), self.config.read_bytes()), (self.old, OLD, CONFIG))
        self.assertEqual({p.name for p in self.target.iterdir()}, set(OLD)); self.assertEqual(u.prior.phase(self.resource, self.script, self.api, None), 'installed')


class Release(Base):
    def test_install_restart_activate_and_roll_back(self):
        rows = self.resource('list'); self.assertEqual(self.phase(), 'new'); self.stage()
        self.assertEqual((self.phase(), self.on_disk(), self.live()), ('staged', NEW, self.old))
        done, text = self.complete(); self.assertFalse(done); self.assertIn('not loaded horus_ac_read 1.1.0', text)      # 1.0.0 is still running
        self.start_core(); self.assertTrue(self.complete()[0]); self.assertEqual((self.phase(), self.live()), ('installed', self.new))
        self.restore(); self.untouched(); self.start_core(); self.assertEqual((self.phase(), self.resource('list')), ('new', rows))
        with self.assertRaises(ValueError): self.restore()
        self.install()

    def test_the_dashboard_comes_back_before_the_component(self):
        self.install(); self.log.clear(); self.restore(); self.assertEqual(self.log, ['resource', 'file', 'file', 'file'])

    def test_every_failure_while_staging(self):
        self.stage(); steps = len(self.log); self.restore()
        for n in range(1, steps + 1):
            self.log.clear(); self.fail_at = n
            with self.assertRaises(manager.BridgeError): self.stage()
            self.untouched(); self.assertEqual(self.phase(), 'new')
        self.valid = False
        with self.assertRaisesRegex(manager.BridgeError, 'did not validate'): self.stage()
        self.untouched()

    def test_every_failure_while_activating(self):
        self.stage(); self.start_core(); self.log.clear(); self.complete(); steps = len(self.log); self.restore(); self.start_core()
        for n in range(1, steps + 1):
            self.stage(); self.start_core(); self.log.clear(); self.fail_at = n
            with self.assertRaises((manager.BridgeError, u.assets.AssetError)): self.complete()
            self.assertEqual((self.live(), self.phase()), (self.old, 'staged'))
            done, text = self.complete(); self.assertTrue(done); self.assertIn('Activation failed', text)      # no endless retries
            self.assertIn('installed and verified', self.complete(True)[1]); self.restore(); self.start_core(); self.untouched()

    def test_the_add_on_can_stop_at_any_step(self):
        self.kill = True; self.install(); self.restore(); self.start_core(); writes = len(self.log); stopped = 0
        for n in range(1, writes + 1):
            self.log.clear(); self.fail_at = n
            try: self.stage(); self.start_core(); self.complete(); self.restore(); self.start_core()
            except Killed:
                stopped += 1; self.fail_at = None
                if u.active(u.record()): self.assertIn(self.phase(), ('recovery_required', 'staged', 'installed')); self.restore()
                self.start_core()
            self.fail_at = None; self.untouched(); self.assertEqual(self.phase(), 'new')
        self.assertGreater(stopped, 9)

    def test_a_rollback_that_fails_halfway_can_be_repeated(self):
        for n in range(1, 5):
            self.install(); self.log.clear(); self.fail_at = n
            with self.assertRaises((manager.BridgeError, u.assets.AssetError)): self.restore()
            self.restore(); self.start_core(); self.untouched()


class Gates(Base):
    def test_exact_popupstate_route_restores_its_own_predecessor(self):
        older = b'popup-state'
        item = {**u.PRIOR, 'size': len(older), 'sha256': u.assets.digest(older)}
        u.assets.atomic(u.assets.path(FILE), older)
        self.rows = [{'id': '1', **u.assets.desired(item)}]
        with patch.object(u.experience, 'PRIOR', item), patch.object(u, 'bridge_dependencies', return_value=False) as dependencies:
            self.assertEqual(self.phase(), 'waiting')
            self.assertIn('could not be verified', u.popupstate_blocker(self.resource, self.script, self.api, None))
            dependencies.return_value = True
            self.assertEqual(self.phase(), 'new')
            self.install()
            self.assertEqual(self.live(), self.new)
            self.restore()
            self.assertEqual(self.live(), older)
            self.assertEqual(self.rows, [{'id': '1', **u.assets.desired(item)}])


    def test_needs_the_exact_release_below(self):
        u.prior.save({'status': 'staged', 'ref': u.prior.REF, 'journal': None, 'configuration': ''}); self.assertEqual(self.phase(), 'waiting')
        with self.assertRaisesRegex(ValueError, '0.3.82 release is required'): self.stage()
        u.prior.save({'status': 'installed', 'ref': u.prior.REF, 'journal': None, 'configuration': ''}); self.assertEqual(self.phase(), 'new')
        (self.target / 'services.yaml').write_bytes(b'mine'); self.assertEqual(self.phase(), 'waiting')

    def test_only_the_tested_frigidaire(self):
        self.frigidaire('0.4.7'); self.assertEqual(self.phase(), 'blocked')
        with self.assertRaisesRegex(ValueError, 'Tested: 0.4.6'): self.stage()

    def test_not_ready_after_the_restart(self):
        self.stage(); self.start_core()
        for self.state in ('unsupported', 'untested', 'waiting'):
            done, text = self.complete(); self.assertFalse(done); self.assertIn(self.state, text); self.assertEqual(self.live(), self.old)

    def test_owner_edits_are_kept(self):
        self.stage(); self.start_core(); self.scripts['horus_ac_guest_room_set'] = {'mine': 1}
        self.assertIn('edited', self.complete()[1]); self.assertEqual(self.live(), self.old)
        self.scripts = json.loads(json.dumps(u.prior.presets())); self.assertTrue(self.complete(True)[0])
        (self.target / '__init__.py').write_bytes(b'mine'); self.assertEqual(self.phase(), 'recovery_required')
        with self.assertRaisesRegex(ValueError, 'files were changed'): self.restore()
        self.assertEqual(self.live(), self.new)

    def test_the_component_can_be_put_back_while_core_does_not_start(self):
        self.stage(); self.up = False; self.restore(); self.up = True; self.untouched()

    def test_tampered_downloads_are_refused(self):
        with patch.dict(NEW, {'__init__.py': b'import os\n'}), self.assertRaisesRegex(ValueError, 'mismatch|unavailable'): self.stage()
        self.untouched()


class Manager(Base):
    ACTIONS = ('/ac-startup-apply', '/ac-startup-complete', '/ac-startup-rollback')
    def setUp(self):
        super().setUp()
        for name, value in (('script_request', self.script), ('schlage_api', self.api), ('github_request', self.fetch), ('refresh_kiosk_after_apply', lambda: True)): patch.object(manager, name, value).start()
        patch.object(manager.asset_bridge, 'resource', self.resource).start()

    def test_routes_card_and_guards(self):
        allowed = {'new': {0}, 'staged': {1, 2}, 'installed': {2}, 'recovery_required': {2}, 'waiting': set(), 'blocked': set(), 'superseded': set()}
        for phase, ok in allowed.items():
            with patch.object(manager, 'ac_startup_phase', return_value=phase), patch.object(manager, 'ac_verified_phase', return_value='installed'), patch.object(manager, 'ac_cool_on_phase', return_value='waiting'):
                for i, action in enumerate(self.ACTIONS):
                    if i in ok: manager.require_current_advanced_action(action)
                    else:
                        with self.assertRaises(manager.BridgeError): manager.require_current_advanced_action(action)
                if phase in ('staged', 'installed', 'recovery_required', 'superseded'):
                    for action in ('/ac-verified-rollback', '/ac-verified-complete', '/remote-refine-rollback', '/dashboard-experience-rollback'):
                        with self.assertRaisesRegex(manager.BridgeError, 'target sync first'): manager.require_current_advanced_action(action)
                else: manager.require_current_advanced_action('/ac-verified-rollback')
                if phase in ('new', 'blocked', 'staged', 'installed', 'recovery_required'):
                    page = manager.advanced_install_markup(); self.assertEqual({i for i, a in enumerate(self.ACTIONS) if 'action="' + a[1:] + '"' in page}, ok, phase)
                if ok: self.assertIs(manager.current_advanced_release(), manager.AC_STARTUP_RELEASE)

    def test_the_worker_waits_for_core_and_finishes_once(self):
        self.stage(); naps = []
        def sleep(_):
            naps.append(1)
            if len(naps) == 1: self.up = False
            if len(naps) == 3: self.up = True; self.start_core()
        self.assertIn('installed and verified', manager.ac_startup_worker(sleep)); self.assertEqual((len(naps), self.live()), (3, self.new))
        self.assertEqual(manager.ac_startup_worker(sleep), 'Nothing is waiting to be activated.')

    def test_a_restarting_core_is_not_a_recovery_and_still_guards(self):
        self.stage(); self.up = False; self.assertEqual(manager.ac_startup_phase(), 'staged'); self.assertIn('restarting or cannot be reached', manager.advanced_install_markup())
        with self.assertRaisesRegex(manager.BridgeError, 'target sync first'): manager.require_current_advanced_action('/ac-verified-rollback')


class Pins(unittest.TestCase):
    def test_the_release_is_what_was_reviewed(self):
        self.assertEqual(u.PRIOR, u.prior.ASSET['files'][0]); self.assertEqual(set(u.FILES), set(u.prior.FILES))
        self.assertRegex(u.REF, '^[0-9a-f]{40}$'); self.assertNotEqual(u.ASSET['files'][0]['sha256'], u.PRIOR['sha256']); self.assertNotEqual(u.FILES['__init__.py'], u.prior.FILES['__init__.py'])


if __name__ == '__main__':
    unittest.main()
