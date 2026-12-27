"""On puts an AC in Cool at 70: installer, rollback, page and guards. No Home Assistant; the scripts themselves run in
horus-home-os tests/ha_integration/test_ac_cool_on_real_frigidaire.py against the same file."""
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
import ac_cool_on_upgrade as u
from ac_cool_on_presets import SCRIPTS, created
from ac_verified_presets import ACS, presets

ONE, LAST = list(created())[0], list(created())[-1]
ACTIONS = ('/ac-cool-on-apply', '/ac-cool-on-rollback')


class CoolOn(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup); self.addCleanup(patch.stopall)
        patch.object(u, 'BACKUP', Path(tmp.name) / 'cool.json').start()
        self.scripts, self.log, self.broken = json.loads(json.dumps(presets())), [], None
        self.before = copy.deepcopy(self.scripts)
        patch.object(manager, 'script_request', self.script).start()

    def script(self, name, method='GET', document=None):
        if method != 'GET': self.log.append((method, name))
        if self.broken in (method, (method, name)): raise manager.BridgeError('no')
        if method == 'POST': self.scripts[name] = json.loads(json.dumps(document))
        if method == 'DELETE': self.scripts.pop(name, None)
        return copy.deepcopy(self.scripts.get(name))

    def phase(self): return manager.ac_cool_on_phase()

    def test_apply_restore_and_apply_again(self):
        self.assertEqual(self.phase(), 'new'); self.assertIn('No restart', u.apply(self.script)); self.assertEqual(self.phase(), 'installed')
        self.assertEqual(self.log, [('POST', name) for name in created()]); self.assertEqual(self.scripts, {**self.before, **json.loads(json.dumps(created()))})
        with self.assertRaises(ValueError): u.apply(self.script)
        u.restore(self.script); self.assertEqual((self.scripts, self.phase()), (self.before, 'new'))
        with self.assertRaises(ValueError): u.restore(self.script)
        u.apply(self.script); self.assertEqual(self.phase(), 'installed')

    def test_failures_put_everything_back(self):
        for self.broken in ('POST', ('POST', LAST)):
            with self.assertRaises(manager.BridgeError): u.apply(self.script)
            self.assertEqual((self.scripts, self.phase()), (self.before, 'new'))
        self.broken = None
        with patch.object(u, 'put', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt): u.apply(self.script)
        self.assertEqual(self.phase(), 'recovery_required'); u.restore(self.script); u.apply(self.script); self.broken = ('DELETE', LAST)
        with self.assertRaises(manager.BridgeError): u.restore(self.script)
        self.assertEqual(self.phase(), 'recovery_required'); self.broken = None; u.restore(self.script); self.assertEqual(self.scripts, self.before)

    def test_an_edit_is_never_overwritten_or_deleted(self):
        self.scripts[LAST] = {'alias': 'mine'}; self.assertEqual(self.phase(), 'waiting')
        with self.assertRaises(ValueError): u.apply(self.script)
        del self.scripts[LAST]; u.apply(self.script); self.scripts[LAST]['icon'] = 'x'; edited = copy.deepcopy(self.scripts); self.assertEqual(self.phase(), 'recovery_required')
        with self.assertRaisesRegex(ValueError, 'nothing was changed'): u.restore(self.script)
        self.assertEqual(self.scripts, edited)

    def test_waits_for_the_released_plus_and_minus(self):
        self.scripts['horus_ac_living_room_set']['mode'] = 'single'; self.assertEqual(self.phase(), 'waiting')

    def test_an_outage_is_not_a_recovery(self):
        u.apply(self.script)
        with patch.object(manager, 'script_request', side_effect=manager.BridgeError('away')):
            self.assertEqual(self.phase(), 'unknown'); self.assertIsNone(manager.AC_COOL_ON_RELEASE['applied']())
        self.assertIs(manager.AC_COOL_ON_RELEASE['applied'](), True)

    def test_page_and_guards(self):
        for phase, buttons in {'new': ACTIONS[:1], 'installed': ACTIONS[1:], 'recovery_required': ACTIONS[1:], 'unknown': ()}.items():
            with patch.object(manager, 'ac_cool_on_phase', return_value=phase), patch.object(manager, '_ac_power_markup', return_value='BELOW'), \
                    patch.object(manager, 'advanced_release_state', return_value='pending'):
                page = manager.advanced_install_markup(); self.assertEqual(page.count('BELOW'), 1)
                self.assertIs(manager.current_advanced_release(), manager.AC_COOL_ON_RELEASE)
                for action in ACTIONS:
                    self.assertEqual(page.count('action="' + action[1:] + '"'), int(action in buttons))
                    if action in buttons: manager.require_current_advanced_action(action)
                    else:
                        with self.assertRaises(manager.BridgeError): manager.require_current_advanced_action(action)

    def test_the_component_it_uses_stays(self):
        for phase in ('installed', 'recovery_required', 'unknown'):
            with patch.object(manager, 'ac_cool_on_phase', return_value=phase), self.assertRaisesRegex(manager.BridgeError, 'Cool at 70 first'):
                manager.require_current_advanced_action('/ac-verified-rollback')

    def test_only_these_scripts_get_through(self):
        patch.stopall()
        with patch.dict('os.environ', {'SUPERVISOR_TOKEN': 't'}), patch.object(manager, 'urlopen', side_effect=AssertionError('sent')):
            for args in (('POST', created()[ONE]), ('DELETE',), ('GET',)):
                with self.assertRaisesRegex(AssertionError, 'sent'): manager.script_request(ONE, *args)
            for document in ({'sequence': []}, created()[LAST]):
                with self.assertRaises(manager.BridgeError): manager.script_request(ONE, 'POST', document)

    def test_the_file_that_was_tested_with_the_real_integration(self):
        self.assertEqual(hashlib.sha256((Path(manager.__file__).parent / 'ac_cool_on_presets.py').read_bytes()).hexdigest(), '5666db5ef5b1dc345ad4c091186b61802e8c907e9d9962199d3798e8d7ee719a')

    def test_one_script_per_ac_and_a_new_press_ends_the_one_before(self):
        self.assertEqual(sorted(SCRIPTS.values()), sorted(ACS.values())); self.assertEqual(set(created()), set(SCRIPTS))
        for name, document in created().items():
            text = json.dumps(document); self.assertEqual([e for e in ACS.values() if e in text], [SCRIPTS[name]]); self.assertEqual(document['mode'], 'restart')


if __name__ == '__main__':
    unittest.main()
