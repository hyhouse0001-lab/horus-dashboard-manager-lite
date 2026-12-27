"""TV power over the home network: installer, rollback, the narrow Wake on LAN calls and the page. No Home Assistant."""
import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'horus_dashboard_manager'))
import manager
import tv_local_presets as presets
import tv_local_upgrade as u


class Home(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup); self.addCleanup(patch.stopall)
        patch.object(u, 'BACKUP', Path(tmp.name) / 'tv.json').start()
        self.scripts, self.entries, self.log, self.broken = copy.deepcopy(u.released()), [], [], None
        self.scripts['mine'] = {'alias': 'mine'}; self.before = copy.deepcopy(self.scripts)
        self.states = {u.LIVING: 'on', u.LIVING_SEEN: 'on'}
        patch.object(manager, 'script_request', self.script).start(); patch.object(manager, 'schlage_api', self.api).start()

    def script(self, name, method='GET', document=None):
        if method != 'GET':
            self.log.append((method, name))
            if self.broken == (method, name): raise manager.BridgeError('script API')
        if method == 'POST': self.scripts[name] = json.loads(json.dumps(document))
        if method == 'DELETE': del self.scripts[name]
        return copy.deepcopy(self.scripts.get(name))

    def api(self, path, method='GET', document=None, missing=False):
        if path.startswith('states/'): return {'state': self.states[path[7:]]} if path[7:] in self.states else None
        self.log.append((method, path))
        if path == 'config/config_entries/entry?domain=wake_on_lan': return copy.deepcopy(self.entries)
        if (method, path) == ('POST', 'config/config_entries/flow'): self.assertEqual(document, {'handler': 'wake_on_lan'}); return {'type': 'form', 'flow_id': 'f1'}
        if (method, path) == ('POST', 'config/config_entries/flow/f1'):
            self.assertEqual(document, {'mac': u.PLACEHOLDER})
            self.entries.append({'entry_id': 'E1', 'title': 'Wake on LAN ' + u.PLACEHOLDER, 'state': 'setup_error' if self.broken == 'wake' else 'loaded'})
            return {'type': 'create_entry', 'result': self.entries[-1]}
        if method == 'DELETE' and path.startswith('config/config_entries/entry/'): self.entries = [e for e in self.entries if e['entry_id'] != path.rsplit('/', 1)[1]]; return {}
        raise AssertionError((method, path))

    def phase(self): return manager.tv_local_phase()
    def apply(self): return u.apply(self.script, self.api, manager.wake_integration)
    def restore(self): return u.restore(self.script, self.api, manager.wake_integration)
    def untouched(self): self.assertEqual((self.scripts, self.entries), (self.before, []))

    def test_apply_restore_and_apply_again(self):
        self.assertEqual(self.phase(), 'new'); self.assertIn('No restart', self.apply()); self.assertEqual(self.phase(), 'installed')
        self.assertEqual({k: v for k, v in self.scripts.items() if k != 'mine'}, json.loads(json.dumps(presets.presets())))
        order = [name for method, name in self.log if method == 'POST' and not name.startswith('config')]
        self.assertLess(max(order.index(n) for n in presets.created()), min(order.index(n) for n in presets.replaced()))
        with self.assertRaises(ValueError): self.apply()
        self.restore(); self.untouched(); self.assertEqual(self.phase(), 'new')
        with self.assertRaises(ValueError): self.restore()
        self.apply(); self.assertEqual(self.phase(), 'installed')

    def test_an_existing_wake_on_lan_entry_is_used_and_kept(self):
        self.entries = mine = [{'entry_id': 'O', 'title': 'Wake on LAN of the owner', 'state': 'loaded'}]
        self.apply(); self.restore(); self.assertEqual(self.entries, mine)

    def test_every_failure_puts_everything_back(self):
        for self.broken in ['wake', *(('POST', n) for n in presets.presets())]:
            with self.assertRaises((ValueError, manager.BridgeError)): self.apply()
            self.untouched(); self.assertEqual(self.phase(), 'new', self.broken)

    def test_a_failed_way_back_can_be_repeated(self):
        self.apply(); self.broken = ('POST', 'horus_living_open')
        with self.assertRaises(manager.BridgeError): self.restore()
        self.assertEqual(self.phase(), 'recovery_required'); self.broken = None; self.restore(); self.untouched()

    def test_interrupted_install_is_recoverable(self):
        real = u.put
        with patch.object(u, 'put', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt): self.apply()
        self.assertEqual(self.phase(), 'recovery_required'); self.restore(); self.untouched()
        r = {'status': 'staging', 'entry': None}; u.save(r); self.api('config/config_entries/flow', 'POST', {'handler': 'wake_on_lan'}); self.api('config/config_entries/flow/f1', 'POST', {'mac': u.PLACEHOLDER})
        self.restore(); self.untouched()

    def test_owner_edits_are_never_overwritten(self):
        self.scripts['horus_living_open']['icon'] = 'mdi:tv'; self.assertEqual(self.phase(), 'waiting')
        with self.assertRaises(ValueError): self.apply()
        self.scripts = copy.deepcopy(self.before); self.scripts['horus_living_tv_wake'] = {'alias': 'mine'}; self.assertEqual(self.phase(), 'waiting')
        self.scripts = copy.deepcopy(self.before); self.apply(); self.scripts['horus_bedroom_tv_power']['icon'] = 'x'; edited = copy.deepcopy(self.scripts)
        self.assertEqual(self.phase(), 'recovery_required')
        with self.assertRaisesRegex(ValueError, 'nothing was changed'): self.restore()
        self.assertEqual(self.scripts, edited)

    def test_needs_the_tv_on_the_home_network(self):
        for state in ('unavailable', None):
            self.states = {u.LIVING: 'on'} if state is None else {u.LIVING: 'on', u.LIVING_SEEN: state}
            self.assertEqual(self.phase(), 'waiting')
            with self.assertRaises(ValueError): self.apply()
        self.states = {u.LIVING: 'off', u.LIVING_SEEN: 'off'}; self.assertEqual(self.phase(), 'new')

    def test_only_our_calls_get_through(self):
        for args in (('delete', 'nope'), ('delete', '../x'), ('delete', None), ('reload', 'E1')):
            with self.assertRaises(manager.BridgeError): manager.wake_integration(*args)
        patch.stopall()
        with patch.dict('os.environ', {'SUPERVISOR_TOKEN': 't'}), patch.object(manager, 'urlopen', side_effect=AssertionError('sent')):
            for name, method, document in (('horus_living_tv_wake', 'POST', {'sequence': []}), ('horus_living_tv_power', 'POST', {'sequence': []}), ('horus_living_tv_power', 'PATCH', None), ('other', 'GET', None)):
                with self.assertRaises(manager.BridgeError): manager.script_request(name, method, document)
            for name, document in {**u.released(), **presets.presets()}.items():
                with self.assertRaisesRegex(AssertionError, 'sent'): manager.script_request(name, 'POST', document)

    def test_page_buttons_and_guards(self):
        shown = {'new': {'tv-local-apply'}, 'installed': {'tv-local-rollback'}, 'recovery_required': {'tv-local-rollback'}, 'unknown': {'tv-local-rollback'}}
        for phase, buttons in shown.items():
            with patch.object(manager, 'tv_local_phase', return_value=phase), patch.object(manager, '_older_install_markup', return_value=''):
                page = manager.advanced_install_markup()
                self.assertEqual({a for a in ('tv-local-apply', 'tv-local-rollback') if 'action="' + a + '"' in page}, buttons)
                self.assertIs(manager.current_advanced_release(), manager.TV_LOCAL_RELEASE)
                for action, ok in (('/tv-local-apply', phase == 'new'), ('/tv-local-rollback', phase in ('installed', 'recovery_required'))):
                    if ok: manager.require_current_advanced_action(action)
                    else:
                        with self.assertRaises(manager.BridgeError): manager.require_current_advanced_action(action)
                if phase != 'new':
                    for action in ('/remote-refine-rollback', '/dashboard-experience-rollback'):
                        with self.assertRaisesRegex(manager.BridgeError, 'TV buttons first'): manager.require_current_advanced_action(action)
        with patch.object(manager, 'tv_local_phase', return_value='waiting'): self.assertIsNot(manager.current_advanced_release(), manager.TV_LOCAL_RELEASE)

    def test_an_outage_is_not_a_recovery(self):
        down = patch.object(manager, 'script_request', side_effect=manager.BridgeError('away'))
        with down: self.assertEqual(self.phase(), 'waiting')
        self.apply()
        with patch.object(manager, 'script_request', side_effect=manager.BridgeError('away')): self.assertEqual(self.phase(), 'unknown'); self.assertIsNone(manager.TV_LOCAL_RELEASE['applied']())
        self.assertIs(manager.TV_LOCAL_RELEASE['applied'](), True)

    def test_no_network_address_and_no_toggle_outside_the_guarded_script(self):
        text = json.dumps(presets.presets())
        self.assertNotRegex(text, r'(?i)\b[0-9a-f]{2}(:[0-9a-f]{2}){5}\b')
        for name, document in presets.presets().items():
            self.assertEqual('turn_off' in json.dumps(document), name.endswith('_tv_off_key'), name)
        for name in ('horus_living_remote_power', 'horus_living_open'):
            self.assertEqual(json.dumps(presets.replaced()[name]).replace(presets.LIVING, presets.CLOUD_TV), json.dumps(u.released()[name]))


if __name__ == '__main__':
    unittest.main()
