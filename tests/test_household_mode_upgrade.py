"""Home, Sleep and Away set the heat: installer, way back, page and guards. Real files and journals in a temporary folder.

The scripts themselves run in horus-home-os tests/ha_integration/test_household_mode_real_ha.py, against the same file.
"""
import base64
import copy
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'horus_dashboard_manager'))
import manager
import household_climate_presets as presets
import household_mode_upgrade as u

SPORTS = 'horus-sports-data.js'
plain = lambda value: json.loads(json.dumps(value))


class Killed(BaseException):
    """The add-on stops here: no handler runs."""


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup); self.addCleanup(patch.stopall)
        root = Path(tmp.name); a = u.assets; (root / 'www').mkdir()
        patch.object(a, 'ROOT', root / 'www').start(); patch.object(a, 'JOURNALS', root / 'journal').start(); patch.object(u, 'BACKUP', root / 'modes.json').start()
        spec = lambda name, data: {'path': name, 'size': len(data), 'sha256': a.digest(data), 'register': True}
        self.oldest, self.old, self.new = [b'kiosk 14', b'sports 14'], [b'kiosk 15', b'sports 15'], b'kiosk 16'
        names = (u.KIOSK, SPORTS)
        patch.object(u.below, 'PRIOR', [spec(*x) for x in zip(names, self.oldest)]).start()
        patch.object(u.below, 'ASSET', {'ref': 'b' * 40, 'files': [spec(*x) for x in zip(names, self.old)]}).start()
        patch.object(u, 'PRIOR', spec(u.KIOSK, self.old[0])).start(); patch.object(u, 'ASSET', {'ref': 'a' * 40, 'files': [spec(u.KIOSK, self.new)]}).start()
        for name, data in zip(names, self.oldest): a.atomic(a.path(name), data)
        self.rows = [{'id': str(n), **a.desired(i)} for n, i in enumerate(u.below.PRIOR)]
        self.up, self.log, self.fail_at, self.kill, self.refreshed = True, [], None, False, 0
        self.scripts, self.helpers, self.taken = {'horus_nest_temp_up': {'alias': 'other'}}, {'mine': {'id': 'mine', 'name': 'Mine', 'options': ['a']}}, ()
        # The release below, really installed: its journal is what this one asks for.
        below = lambda path, ref=None: {'type': 'file', 'encoding': 'base64', 'content': base64.b64encode(self.old[names.index(path.rsplit('/', 1)[1])]).decode()}
        u.below.apply(below, self.resource, lambda: True)
        real = a.atomic
        def atomic(path, *rest):
            self.step('write'); return real(path, *rest)
        patch.object(a, 'atomic', atomic).start(); patch.object(u.time, 'sleep', lambda s: None).start(); patch.object(u, 'answering', lambda api, seconds=0: self.real_answering(api, 0)).start()
        self.core = '2026.12.4'; self.log.clear(); self.before = self.everything()

    real_answering = staticmethod(u.answering)
    def everything(self): return copy.deepcopy((u.assets.read(u.KIOSK), u.assets.read(SPORTS), self.rows, self.scripts, self.helpers))
    def step(self, name):
        self.log.append(name)
        if self.fail_at == len(self.log):
            self.fail_at = None
            raise (Killed if self.kill else manager.BridgeError)(name)
    def online(self):
        if not self.up: raise manager.BridgeError('down')
    def fetch(self, path, ref=None):
        self.step('fetch'); assert (path, ref) == ('home_assistant/www/horus/' + u.KIOSK, 'a' * 40)
        return {'type': 'file', 'encoding': 'base64', 'content': base64.b64encode(self.new).decode()}
    def resource(self, action, **kw):
        self.online()
        if action == 'list': return [dict(r) for r in self.rows]
        self.step('resource'); assert action == 'update'
        next(r for r in self.rows if r['id'] == kw['resource_id']).update(url=kw['url'], type=kw['res_type'])
    def script(self, name, method='GET', document=None):
        self.online()
        if method != 'GET': self.step(method + ' ' + name)
        if method == 'POST': self.scripts[name] = plain(document)
        if method == 'DELETE': self.scripts.pop(name, None)
        return copy.deepcopy(self.scripts.get(name))
    def helper(self, command, **args):
        self.online()
        if command == 'input_select/list': return copy.deepcopy(list(self.helpers.values()))
        self.step(command)
        if command == 'input_select/create':
            name = args['name'].lower().replace(' ', '_'); name += '_2' if name in self.taken else ''
            self.helpers[name] = {'id': name, **plain(args)}; return copy.deepcopy(self.helpers[name])
        assert command == 'input_select/delete'; del self.helpers[args['input_select_id']]
    def api(self, path, missing=False):
        self.online()
        if path == 'config': return {'version': self.core}
        domain, name = path.removeprefix('states/').split('.')
        return {'state': 'off'} if domain == 'script' and name in self.scripts else {'state': 'Not set'} if domain == 'input_select' and name in self.helpers else None
    def refresh(self): self.refreshed += 1; return True
    def phase(self): return u.phase(self.script, self.helper, self.resource)
    def apply(self): return u.apply(self.fetch, self.script, self.helper, self.api, self.resource, self.refresh)
    def restore(self): return u.restore(self.script, self.helper, self.resource, self.refresh)
    def untouched(self): self.assertEqual((self.everything(), self.phase()), (self.before, 'new'))


class Release(Base):
    def test_install_restore_and_install_again(self):
        self.untouched(); self.assertIn('Nothing was changed on the thermostat', self.apply())
        self.assertEqual((self.phase(), u.assets.read(u.KIOSK), u.assets.read(SPORTS), self.refreshed), ('installed', self.new, self.old[1], 1))
        self.assertEqual({k: v for k, v in self.scripts.items() if k in u.created()}, plain(u.created()))
        self.assertEqual({k: {x: v[x] for x in v if x != 'id'} for k, v in self.helpers.items() if k in u.HELPERS}, plain(u.HELPERS))
        with self.assertRaises(ValueError): self.apply()
        self.assertIn('keeps its setting', self.restore()); self.untouched()
        with self.assertRaises(ValueError): self.restore()
        self.apply(); self.assertEqual(self.phase(), 'installed')

    def test_the_new_file_is_last_in_and_first_out(self):
        self.apply(); order = [x for x in self.log if x != 'write']
        self.assertEqual(order, ['input_select/create'] * 2 + ['POST ' + n for n in u.created()] + ['fetch', 'resource'])
        self.log.clear(); self.restore()
        self.assertEqual([x for x in self.log if x != 'write'], ['resource'] + ['DELETE ' + n for n in reversed(u.created())] + ['input_select/delete'] * 2)

    def test_every_failure_puts_everything_back(self):
        self.apply(); steps = len(self.log); self.restore(); self.assertGreater(steps, 10)
        for n in range(1, steps + 1):
            self.log.clear(); self.fail_at = n
            with self.subTest(n), self.assertRaises(manager.BridgeError): self.apply()
            self.untouched()

    def test_an_add_on_stop_at_any_step_can_be_recovered(self):
        self.apply(); steps = len(self.log); self.restore(); self.kill = True
        for n in range(1, steps + 1):
            self.log.clear(); self.fail_at = n
            with self.assertRaises(Killed): self.apply()
            if self.phase() != 'new':
                self.assertEqual(self.phase(), 'recovery_required', n); self.restore()
            self.untouched()

    def test_an_interrupted_way_back_can_be_finished(self):
        self.apply(); self.log.clear(); self.restore(); steps = len(self.log)
        for self.kill in (False, True):
            for n in range(1, steps + 1):
                self.apply(); self.log.clear(); self.fail_at = n
                with self.assertRaises((manager.BridgeError, Killed)): self.restore()
                self.assertEqual(self.phase(), 'installed' if n == 1 else 'recovery_required', n); self.restore(); self.untouched()

    def test_needs_the_release_below_exactly(self):
        u.assets.path(u.KIOSK).write_bytes(b'mine'); self.assertEqual(self.phase(), 'waiting')
        with self.assertRaisesRegex(ValueError, 'installed first'): self.apply()
        u.assets.path(u.KIOSK).write_bytes(self.old[0]); [p.unlink() for p in u.assets.JOURNALS.glob('*.json')]; self.assertEqual(self.phase(), 'waiting')

    def test_names_that_are_taken_are_left_alone(self):
        for box, name in ((self.scripts, presets.APPLY), (self.helpers, 'horus_household_mode')):
            box[name] = {'id': name, 'name': 'Mine', 'alias': 'mine'}; self.assertEqual(self.phase(), 'waiting')
            with self.assertRaises(ValueError): self.apply()
            self.assertEqual(self.log, []); del box[name]
        self.taken = ('horus_household_mode_status',)                 # a hidden entity: Home Assistant numbers the copy
        with self.assertRaisesRegex(ValueError, 'did not match'): self.apply()
        self.untouched()

    def test_an_edit_is_never_overwritten_or_deleted(self):
        self.apply(); good = self.everything()
        def file(): u.assets.path(u.KIOSK).write_bytes(b'mine')
        def script(): self.scripts[presets.APPLY]['icon'] = 'x'
        def helper(): self.helpers['horus_household_mode']['options'].append('Party')
        for change, seen in ((file, 'superseded'), (script, 'recovery_required'), (helper, 'recovery_required')):
            change(); edited = self.everything(); self.assertEqual(self.phase(), seen)
            with self.assertRaises((ValueError, u.assets.AssetError)): self.restore()
            self.assertEqual(self.everything(), edited)
            u.assets.path(u.KIOSK).write_bytes(good[0]); self.scripts, self.helpers = copy.deepcopy(good[3:]); self.assertEqual(self.phase(), 'installed')

    def test_a_tampered_download_is_refused(self):
        self.new = b'tampered'
        with self.assertRaisesRegex(u.assets.AssetError, 'integrity'): self.apply()
        self.untouched()

    def test_entities_that_do_not_answer_stop_it(self):
        self.api = lambda path, missing=False: {'version': '2027.1.0b1'} if path == 'config' else None
        with self.assertRaisesRegex(ValueError, 'did not verify'): self.apply()
        self.untouched()


    def test_an_older_or_unknown_home_assistant_is_refused(self):
        for self.core in ('2026.9.4', '2025.12.1', None, 'x'):
            with self.assertRaisesRegex(ValueError, '2026.10'): self.apply()
            self.assertEqual(self.log, []); self.untouched()


class Manager(Base):
    def setUp(self):
        super().setUp()
        for name, value in (('github_request', self.fetch), ('refresh_kiosk_after_apply', self.refresh), ('script_request', self.script), ('helper_command', self.helper),
                            ('schlage_api', self.api), ('living_volume_phase', lambda: 'installed'), ('_ac_cool_on_markup', lambda: '')): patch.object(manager, name, value).start()
        patch.object(manager.asset_bridge, 'resource', self.resource).start()

    def actions(self): return {a for a in ('household-mode-apply', 'household-mode-rollback', 'page-way-out-rollback') if 'action="' + a + '"' in manager.advanced_install_markup()}
    def refused(self, action):
        try: manager.require_current_advanced_action(action)
        except manager.BridgeError: return True
        return False

    def test_what_is_offered_and_what_is_refused(self):
        self.assertEqual((self.actions(), manager.current_advanced_release()), ({'household-mode-apply', 'page-way-out-rollback'}, manager.HOUSEHOLD_MODE_RELEASE))
        self.assertIs(manager.HOUSEHOLD_MODE_RELEASE['applied'](), False)
        self.assertEqual([self.refused('/household-mode-' + x) for x in ('apply', 'rollback')], [False, True])
        self.apply()
        self.assertEqual((self.actions(), manager.current_advanced_release()), ({'household-mode-rollback'}, manager.HOUSEHOLD_MODE_RELEASE))
        self.assertIs(manager.HOUSEHOLD_MODE_RELEASE['applied'](), True)
        self.assertEqual([self.refused(x) for x in ('/household-mode-apply', '/household-mode-rollback', '/page-way-out-rollback')], [True, False, True])
        self.restore(); self.assertFalse(self.refused('/page-way-out-rollback'))

    def test_the_card_asks_for_the_away_temperature_and_names_every_preset(self):
        card = manager.household_mode_card()
        self.assertIn('switches the heat on, also if it was off', card)
        for mode, degrees in presets.MODES.items(): self.assertIn(mode + ' ' + str(degrees) + '°', card)
        self.assertIn('you confirm ' + str(presets.MODES['Away']) + '° for Away', card)

    def test_an_outage_is_not_a_recovery_and_offers_nothing(self):
        self.apply(); self.up = False
        self.assertEqual((manager.household_mode_phase(), self.actions(), manager.HOUSEHOLD_MODE_RELEASE['applied']()), ('unknown', set(), None))
        self.up = True; self.restore(); self.up = False; self.assertEqual(manager.household_mode_phase(), 'waiting')

    def test_an_interrupted_install_is_finished_with_its_own_button(self):
        self.apply(); at = len(self.log); self.restore(); self.log.clear(); self.kill, self.fail_at = True, at - 3
        with self.assertRaises(Killed): self.apply()
        self.assertTrue(u.own_pending()); self.assertEqual((manager.household_mode_phase(), self.actions()), ('recovery_required', {'household-mode-rollback'}))
        with self.assertRaisesRegex(manager.BridgeError, 'own button'): manager.require_current_advanced_action('/recover-assets')
        self.up = False; self.assertEqual(manager.household_mode_phase(), 'recovery_required'); self.up = True
        self.restore(); self.untouched()

    def test_the_release_below_waits_until_this_way_back_is_finished(self):
        self.apply(); self.log.clear(); self.restore(); at = self.log.index('DELETE ' + presets.APPLY) + 1
        self.apply(); self.log.clear(); self.fail_at = at
        with self.assertRaises(manager.BridgeError): self.restore()
        self.assertEqual((manager.household_mode_phase(), manager.page_way_out_phase()), ('recovery_required', 'installed'))
        with self.assertRaisesRegex(manager.BridgeError, 'without heating first'): manager.require_current_advanced_action('/page-way-out-rollback')
        self.restore(); self.assertFalse(self.refused('/page-way-out-rollback'))

    def test_an_open_instant_ac_journal_comes_first(self):
        with patch.object(manager, 'ac_instant_phase', return_value='superseded'):
            with self.assertRaisesRegex(manager.BridgeError, 'instant AC'): manager.require_current_advanced_action('/household-mode-apply')
            self.apply(); self.assertFalse(self.refused('/household-mode-rollback'))

    def test_the_dashboard_update_below_is_not_offered_again(self):
        live = {'views': []}; state = {'proposal_sha': 'sha', 'after_sha256': manager.digest(live)}
        applied = lambda files: manager.already_applied({'base_sha256': 'b' * 64, 'assets': {'ref': 'c' * 40, 'files': files}}, 'sha', live)
        with patch.object(manager, 'state_read', return_value=state):
            for files in (u.below.PRIOR[:1], u.below.PRIOR): self.assertTrue(applied(files))
            self.apply()
            for files in (u.below.PRIOR[:1], u.below.PRIOR): self.assertTrue(applied(files))
            self.assertFalse(applied([{**u.below.PRIOR[0], 'sha256': 'd' * 64}]))
            u.assets.path(u.KIOSK).write_bytes(b'mine'); self.assertFalse(applied(u.below.PRIOR[:1]))


class Fixed(unittest.TestCase):
    def test_only_these_documents_can_be_written(self):
        name, document = next(iter(presets.HELPERS.items()))
        for command, args in (('input_select/create', {**document, 'options': ['x']}), ('input_select/create', {'name': 'Mine', 'options': ['x']}), ('input_select/create', {**document, 'initial': 'Home'}),
                              ('input_select/delete', {'input_select_id': 'mine'}), ('input_select/delete', {'input_select_id': name + '_x'}), ('input_select/list', {'x': 1}), ('input_select/update', {})):
            with self.assertRaisesRegex(manager.BridgeError, 'Unapproved|Invalid'): manager.helper_command(command, **args)
        for method, script, body in (('POST', presets.APPLY, {'alias': 'x'}), ('DELETE', 'horus_nest_temp_up', None)):
            with self.assertRaisesRegex(manager.BridgeError, 'approved'): manager.script_request(script, method, body)

    def test_the_release_is_what_was_reviewed(self):
        self.assertRegex(u.REF, '^[0-9a-f]{40}$'); self.assertNotEqual(u.REF, '0' * 40); u.assets.manifest(u.ASSET)
        self.assertEqual(hashlib.sha256(Path(presets.__file__).read_bytes()).hexdigest(), 'dc5a6530e5619987164401cf5bb5817520f9821e0733f89a63f9368d14cbf320')   # the file tested in horus-home-os
        self.assertEqual(presets.MODES, {'Home': 70, 'Sleep': 65, 'Away': 55})


if __name__ == '__main__':
    unittest.main()
