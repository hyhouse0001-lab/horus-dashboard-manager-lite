"""Living room On with the Apple TV home screen: installer, rollback, page and guards. No Home Assistant."""
import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import test_tv_local_upgrade as base
import manager
import tv_home_presets as presets
import tv_home_upgrade as u

POWER, OPEN, HOME, KEY = 'horus_living_remote_power', 'horus_living_open', 'horus_living_atv_home', 'horus_living_atv_home_key'


class AppleTvHome(base.Home):
    """On a house where the TV buttons release is installed. The tests of that release run here again with this one present."""
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        patch.object(u, 'BACKUP', Path(tmp.name) / 'home.json').start()

    def ready(self):
        self.apply(); self.installed = copy.deepcopy(self.scripts); self.log.clear()

    def home(self): return manager.tv_home_phase()
    def put(self): return u.apply(self.script, manager.tv_local_phase())

    def test_home_apply_restore_and_apply_again(self):
        self.assertEqual(self.home(), 'waiting')
        with self.assertRaises(ValueError): self.put()
        self.ready(); self.assertEqual(self.home(), 'new'); self.assertIn('No restart', self.put())
        self.assertEqual((self.home(), self.phase()), ('installed', 'installed'))
        self.assertEqual([x for x in self.log if x[0] != 'GET' and not x[1].startswith('config')], [('POST', KEY), ('POST', HOME), ('POST', POWER), ('POST', OPEN)])
        self.assertEqual({k: v for k, v in self.scripts.items() if v != self.installed.get(k)}, json.loads(json.dumps(presets.presets())))
        with self.assertRaises(ValueError): self.put()
        u.restore(self.script); self.assertEqual(self.scripts, self.installed); self.assertEqual((self.home(), self.phase()), ('new', 'installed'))
        with self.assertRaises(ValueError): u.restore(self.script)
        self.put(); self.assertEqual(self.home(), 'installed')

    def test_home_failures_put_everything_back(self):
        self.ready()
        for self.broken in (('POST', KEY), ('POST', HOME), ('POST', POWER), ('POST', OPEN)):
            with self.assertRaises(manager.BridgeError): self.put()
            self.assertEqual(self.scripts, self.installed); self.assertEqual(self.home(), 'new')
        self.broken = None; self.put(); self.broken = ('DELETE', HOME)
        with self.assertRaises(manager.BridgeError): u.restore(self.script)
        self.assertEqual((self.home(), self.phase()), ('recovery_required', 'installed')); self.broken = None; u.restore(self.script); self.assertEqual(self.scripts, self.installed)
        with patch.object(u, 'put', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt): self.put()
        self.assertEqual(self.home(), 'recovery_required'); u.restore(self.script); self.assertEqual(self.scripts, self.installed)

    def test_home_never_overwrites_an_edit(self):
        self.ready(); self.scripts[HOME] = {'alias': 'mine'}; self.assertEqual(self.home(), 'waiting')
        with self.assertRaises(ValueError): self.put()
        del self.scripts[HOME]; self.put(); self.scripts[POWER]['icon'] = 'x'; edited = copy.deepcopy(self.scripts)
        self.assertEqual((self.home(), self.phase()), ('recovery_required', 'recovery_required'))
        with self.assertRaisesRegex(ValueError, 'nothing was changed'): u.restore(self.script)
        self.assertEqual(self.scripts, edited)

    def test_the_key_is_never_stopped_halfway(self):
        for name, document in presets.presets().items():
            text = json.dumps(document)
            self.assertEqual('hold_secs' in text, name == KEY)
            self.assertNotIn(json.dumps({'action': 'script.turn_off', 'target': {'entity_id': 'script.' + KEY}}), text)
        self.assertEqual(presets.created()[KEY]['mode'], 'single')      # started with script.turn_on, so nothing that is stopped waits in it

    def test_home_page_and_guards(self):
        shown = {'new': {'tv-home-apply', 'tv-local-rollback'}, 'installed': {'tv-home-rollback'}, 'recovery_required': {'tv-home-rollback'}, 'unknown': set()}
        for phase, buttons in shown.items():
            with patch.object(manager, 'tv_home_phase', return_value=phase), patch.object(manager, 'tv_local_phase', return_value='installed'), \
                    patch.object(manager, '_older_install_markup', return_value=''):
                page = manager.advanced_install_markup()
                self.assertEqual({a for a in ('tv-home-apply', 'tv-home-rollback', 'tv-local-apply', 'tv-local-rollback') if 'action="' + a + '"' in page}, buttons)
                self.assertIs(manager.current_advanced_release(), manager.TV_HOME_RELEASE)
                for action in ('/tv-home-apply', '/tv-home-rollback', '/tv-local-rollback', '/remote-refine-rollback'):
                    if action[1:] in buttons: manager.require_current_advanced_action(action)
                    else:
                        with self.assertRaises(manager.BridgeError): manager.require_current_advanced_action(action)

    def test_home_outage_is_not_a_recovery(self):
        self.ready(); self.put()
        with patch.object(manager, 'script_request', side_effect=manager.BridgeError('away')):
            self.assertEqual(self.home(), 'unknown'); self.assertIsNone(manager.TV_HOME_RELEASE['applied']())
        self.assertIs(manager.TV_HOME_RELEASE['applied'](), True)

    def test_home_only_fixed_scripts_get_through(self):
        patch.stopall()
        with patch.dict('os.environ', {'SUPERVISOR_TOKEN': 't'}), patch.object(manager, 'urlopen', side_effect=AssertionError('sent')):
            for name, document in {**u.released(), **presets.presets()}.items():
                with self.assertRaisesRegex(AssertionError, 'sent'): manager.script_request(name, 'POST', document)
            for name in presets.presets():
                with self.assertRaises(manager.BridgeError): manager.script_request(name, 'POST', {'sequence': []})


if __name__ == '__main__':
    unittest.main()
