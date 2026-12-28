"""Living-room Volume: real files, record and rollback in a temporary folder, the script, the page and the restart rule. No Home
Assistant; script and component run in horus-home-os tests/ha_integration/test_living_volume_real_pyatv.py from the same files."""
import base64
import copy
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'horus_dashboard_manager'))
import manager
import living_volume_upgrade as u
from living_volume_presets import replaced

CONFIG = b'default_config:\n\nhorus_ac_read:\n\nhorus_ac_power:\n'
SOURCES = {'__init__.py': b'"""component"""\n', 'manifest.json': b'{"domain": "horus_living_volume", "version": "1.0.0"}', 'services.yaml': b'find:\n'}
ACTIONS = ('/living-volume-apply', '/living-volume-rollback')
NAME = u.VOLUME


class Killed(BaseException):
    """The app stops here: no handler runs."""


class Release(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup); self.addCleanup(patch.stopall); self.root = root = Path(tmp.name)
        (root / 'custom_components').mkdir()
        self.config, self.target = root / 'configuration.yaml', root / 'custom_components' / 'horus_living_volume'; self.config.write_bytes(CONFIG)
        for name, value in (('ROOT', root), ('BACKUP', root / 'record.json'), ('FILES', {k: (u.hw.blob(v), len(v)) for k, v in SOURCES.items()})):
            patch.object(u, name, value).start()
        self.scripts = json.loads(json.dumps(u.released())); self.before = copy.deepcopy(self.scripts)
        patch.object(manager, 'schlage_api', self.api).start(); patch.object(manager, 'script_request', self.script).start()
        self.loaded, self.up, self.valid, self.damage, self.broken, self.asleep = False, True, True, None, False, {'heru': 'off', 'household': 'off'}

    def script(self, name, method='GET', document=None):
        self.assertEqual(name, NAME)
        if not self.up: raise manager.BridgeError('down')
        self.assertNotEqual(method, 'DELETE')
        if method == 'POST':
            if self.broken: raise manager.BridgeError('no')
            self.scripts[name] = json.loads(json.dumps(document))
        return copy.deepcopy(self.scripts.get(name))

    def api(self, path, method='GET', document=None, missing=False):
        self.assertEqual((method, missing), ('GET', True))
        if not self.up: raise manager.BridgeError('down')
        if path in u.SLEEPERS:
            state = self.asleep['heru' if 'heru' in path else 'household']
            return None if state is None else {'state': state}
        self.assertEqual(path, u.SENSOR)
        return {'state': 'ready', 'attributes': {'component_version': '1.0.0'}} if self.loaded else None

    def fetch(self, path, ref=None):
        self.assertEqual(ref, u.REF); name = path.removeprefix(u.SOURCE); raw = SOURCES[name]
        return {'encoding': 'base64', 'content': base64.b64encode(raw if name != self.damage else raw + b' ').decode(), 'sha': u.hw.blob(raw)}

    def validate(self):
        self.assertTrue(u.in_place(self.config, self.target)); self.assertEqual(self.scripts, self.before, 'the script comes after the check')
        if not self.valid: raise manager.BridgeError('did not validate')

    def restart(self):
        self.loaded = b'horus_living_volume:' in self.config.read_bytes()
        self.assertFalse(self.loaded and not self.target.is_dir(), 'Core would fail its configuration')

    def phase(self): return manager.living_volume_phase()
    def apply(self): return u.apply(self.fetch, self.script, self.api, self.validate)
    def restore(self): return u.restore(self.script)
    def untouched(self, config=CONFIG):
        self.assertEqual((self.config.read_bytes(), list((self.root / 'custom_components').iterdir()), self.scripts), (config, [], self.before))

    def test_install_restart_go_back_and_again(self):
        self.assertEqual(self.phase(), 'new'); self.assertIn('sound was not changed', self.apply()); self.assertEqual(self.phase(), 'restart')
        self.assertEqual((self.config.read_bytes(), self.scripts), (CONFIG + b'\nhorus_living_volume:\n', json.loads(json.dumps(replaced()))))
        self.assertEqual({p.name: p.read_bytes() for p in self.target.iterdir()}, SOURCES)
        with self.assertRaises(ValueError): self.apply()
        self.restart(); self.assertEqual(self.phase(), 'installed'); self.restore(); self.untouched(); self.restart(); self.assertEqual(self.phase(), 'new')
        with self.assertRaises(ValueError): self.restore()
        self.apply(); self.restore(); self.untouched()                          # back again before any restart

    def test_failures_leave_nothing(self):
        for name in SOURCES:
            self.damage = name
            with self.assertRaisesRegex(ValueError, 'mismatch'): self.apply()
            self.untouched(); self.assertEqual(self.phase(), 'new')
        self.damage, self.valid = None, False
        with self.assertRaisesRegex(manager.BridgeError, 'validate'): self.apply()
        self.untouched(); self.valid, self.broken = True, True
        with self.assertRaises(manager.BridgeError): self.apply()
        self.untouched(); self.assertEqual(self.phase(), 'new')

    def test_stopped_at_any_step_it_can_go_back(self):
        steps = []; real_write, real_rename, real_put = u.assets.atomic, Path.rename, u.put
        def counting(real):
            def step(*a, **k):
                steps.append(1)
                if len(steps) == self.stop: raise Killed()
                return real(*a, **k)
            return step
        for self.stop in range(1, 6):
            steps.clear()
            with patch.object(u.assets, 'atomic', counting(real_write)), patch.object(Path, 'rename', counting(real_rename)), patch.object(u, 'put', counting(real_put)):
                with self.assertRaises(Killed): self.apply()
            if self.stop == 1: self.assertEqual(self.phase(), 'new'); self.untouched(); continue
            self.assertEqual(self.phase(), 'recovery_required')
            self.restore(); self.untouched(); self.assertEqual(self.phase(), 'new'); (self.root / 'record.json').unlink()

    def test_a_way_back_stopped_anywhere_can_be_finished(self):
        for gone in ([], ['__init__.py'], list(SOURCES)):
            self.apply()
            def half(path, *a, **k):
                for name in gone: (path / name).unlink()
                raise Killed()
            with patch.object(u.shutil, 'rmtree', half), self.assertRaises(Killed): self.restore()
            self.assertEqual(self.phase(), 'recovery_required'); self.assertEqual(self.scripts, self.before); self.restart()
            self.restore(); self.untouched(); self.assertEqual(self.phase(), 'new')

    def test_an_edit_is_never_overwritten_or_deleted(self):
        self.scripts[NAME]['mode'] = 'single'; self.assertEqual(self.phase(), 'waiting')
        with self.assertRaises(ValueError): self.apply()
        self.scripts = copy.deepcopy(self.before); self.apply(); self.scripts[NAME]['icon'] = 'x'; edited = copy.deepcopy(self.scripts); config = self.config.read_bytes()
        self.assertEqual(self.phase(), 'recovery_required')
        with self.assertRaisesRegex(ValueError, 'nothing was changed'): self.restore()
        self.assertEqual((self.scripts, self.config.read_bytes()), (edited, config)); self.assertTrue(self.target.is_dir())
        self.scripts = json.loads(json.dumps(replaced())); (self.target / '__init__.py').write_text('mine')
        with self.assertRaisesRegex(ValueError, 'nothing was removed'): self.restore()
        self.assertEqual(self.config.read_bytes(), config)

    def test_other_lines_are_kept_and_an_edited_line_stops_it(self):
        self.apply(); self.config.write_bytes(self.config.read_bytes() + b'\nmine:\n  a: 1\n'); self.restore(); self.untouched(CONFIG + b'\n\nmine:\n  a: 1\n')
        self.config.write_bytes(CONFIG); self.apply(); self.config.write_bytes(CONFIG + b'\nhorus_living_volume:\n\n  x: 1\n')
        with self.assertRaisesRegex(ValueError, 'was edited'): self.restore()
        self.assertEqual(self.scripts, json.loads(json.dumps(replaced())), 'nothing else was changed')

    def test_not_offered_when_something_of_that_name_is_there(self):
        self.target.mkdir(); self.assertEqual(self.phase(), 'waiting'); self.target.rmdir()
        self.config.write_bytes(CONFIG + b'horus_living_volume:\n'); self.assertEqual(self.phase(), 'waiting')

    def test_an_outage_is_not_a_recovery(self):
        self.apply(); self.up = False; self.assertEqual(self.phase(), 'unknown'); self.assertIsNone(manager.LIVING_VOLUME_RELEASE['applied']())
        self.up = True; self.assertIs(manager.LIVING_VOLUME_RELEASE['applied'](), True, 'a restart that waits is not a waiting update')

    def test_a_restart_only_when_both_are_plainly_awake(self):
        with patch.object(manager, 'validate_and_restart_eye', return_value='RESTARTED') as restart:
            for heru, household in (('on', 'off'), ('off', 'on'), ('unknown', 'off'), ('off', None), (None, None), ('unavailable', 'unavailable')):
                self.asleep = {'heru': heru, 'household': household}; self.assertIn('was not restarted', manager.restart_unless_asleep())
            self.up = False; self.assertIn('was not restarted', manager.restart_unless_asleep()); restart.assert_not_called()
            self.up, self.asleep = True, {'heru': 'off', 'household': 'off'}
            self.assertEqual(manager.restart_unless_asleep(), 'RESTARTED'); restart.assert_called_once_with(clear_kiosk_cache=False)

    def test_page_buttons_and_guards(self):
        shown = {'new': ACTIONS[:1], 'restart': ACTIONS[1:], 'installed': ACTIONS[1:], 'recovery_required': ACTIONS[1:], 'unknown': ()}
        for phase, buttons in shown.items():
            with patch.object(manager, 'living_volume_phase', return_value=phase), patch.object(manager, '_ac_cool_on_markup', return_value='BELOW'):
                page = manager.advanced_install_markup(); self.assertEqual(page.count('BELOW'), 1)
                self.assertIs(manager.current_advanced_release(), manager.LIVING_VOLUME_RELEASE)
                for action in ACTIONS:
                    self.assertEqual(page.count('action="' + action[1:] + '"'), int(action in buttons))
                    if action in buttons: manager.require_current_advanced_action(action)
                    else:
                        with self.assertRaises(manager.BridgeError): manager.require_current_advanced_action(action)
                if phase != 'new':
                    with self.assertRaisesRegex(manager.BridgeError, 'HomePods only first'): manager.require_current_advanced_action('/remote-refine-rollback')

    def test_only_this_script_in_these_forms_gets_through(self):
        patch.stopall()
        with patch.dict('os.environ', {'SUPERVISOR_TOKEN': 't'}), patch.object(manager, 'urlopen', side_effect=AssertionError('sent')):
            for document in (replaced()[NAME], u.released()[NAME]):
                with self.assertRaisesRegex(AssertionError, 'sent'): manager.script_request(NAME, 'POST', document)
            for name, document in ((NAME, {'sequence': []}), ('horus_living_open', replaced()[NAME])):
                with self.assertRaises(manager.BridgeError): manager.script_request(name, 'POST', document)

    def test_the_file_that_was_tested_with_the_real_library(self):
        self.assertEqual(hashlib.sha256((Path(manager.__file__).parent / 'living_volume_presets.py').read_bytes()).hexdigest(), 'ea6088386c032af514165da337c4eba440e38dc81ac23a9a70c3801d8559617f')
        self.assertRegex(u.REF, '^[0-9a-f]{40}$')


if __name__ == '__main__':
    unittest.main()
