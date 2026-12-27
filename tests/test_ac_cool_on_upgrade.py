"""On puts an AC in Cool at 70: installer, rollback, page and guards. No Home Assistant; the script itself runs in
horus-home-os tests/ha_integration/test_ac_cool_on_real_frigidaire.py against the same file."""
import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'horus_dashboard_manager'))
import manager
import ac_cool_on_upgrade as u
from ac_cool_on_presets import COOL_ON, created
from ac_verified_presets import ACS, presets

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
        if self.broken == method: raise manager.BridgeError('no')
        if method == 'POST': self.scripts[name] = json.loads(json.dumps(document))
        if method == 'DELETE': self.scripts.pop(name, None)
        return copy.deepcopy(self.scripts.get(name))

    def phase(self): return manager.ac_cool_on_phase()

    def test_apply_restore_and_apply_again(self):
        self.assertEqual(self.phase(), 'new'); self.assertIn('No restart', u.apply(self.script)); self.assertEqual(self.phase(), 'installed')
        self.assertEqual(self.log, [('POST', COOL_ON)]); self.assertEqual(self.scripts, {**self.before, **json.loads(json.dumps(created()))})
        with self.assertRaises(ValueError): u.apply(self.script)
        u.restore(self.script); self.assertEqual((self.scripts, self.phase()), (self.before, 'new'))
        with self.assertRaises(ValueError): u.restore(self.script)
        u.apply(self.script); self.assertEqual(self.phase(), 'installed')

    def test_failures_put_everything_back(self):
        self.broken = 'POST'
        with self.assertRaises(manager.BridgeError): u.apply(self.script)
        self.assertEqual((self.scripts, self.phase()), (self.before, 'new')); self.broken = None
        with patch.object(u, 'put', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt): u.apply(self.script)
        self.assertEqual(self.phase(), 'recovery_required'); u.restore(self.script); u.apply(self.script); self.broken = 'DELETE'
        with self.assertRaises(manager.BridgeError): u.restore(self.script)
        self.assertEqual(self.phase(), 'installed'); self.broken = None; u.restore(self.script); self.assertEqual(self.scripts, self.before)

    def test_an_edit_is_never_overwritten_or_deleted(self):
        self.scripts[COOL_ON] = {'alias': 'mine'}; self.assertEqual(self.phase(), 'waiting')
        with self.assertRaises(ValueError): u.apply(self.script)
        del self.scripts[COOL_ON]; u.apply(self.script); self.scripts[COOL_ON]['icon'] = 'x'; self.assertEqual(self.phase(), 'recovery_required')
        with self.assertRaisesRegex(ValueError, 'nothing was changed'): u.restore(self.script)
        self.assertEqual(self.scripts[COOL_ON]['icon'], 'x')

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

    def test_only_this_script_gets_through(self):
        patch.stopall()
        with patch.dict('os.environ', {'SUPERVISOR_TOKEN': 't'}), patch.object(manager, 'urlopen', side_effect=AssertionError('sent')):
            for args in (('POST', created()[COOL_ON]), ('DELETE',), ('GET',)):
                with self.assertRaisesRegex(AssertionError, 'sent'): manager.script_request(COOL_ON, *args)
            with self.assertRaises(manager.BridgeError): manager.script_request(COOL_ON, 'POST', {'sequence': []})

    def test_the_script_only_switches_on_and_only_the_five_acs(self):
        text = json.dumps(created())
        for entity in ACS.values(): self.assertIn(entity, text)
        steps = [s for s in created()[COOL_ON]['sequence'] if 'action' in s]
        self.assertEqual([s['action'] for s in steps], ['climate.set_hvac_mode', 'horus_ac_read.record', 'climate.set_temperature'])
        self.assertEqual((steps[0]['data'], steps[2]['data']), ({'hvac_mode': 'cool'}, {'temperature': 70}))


if __name__ == '__main__':
    unittest.main()
