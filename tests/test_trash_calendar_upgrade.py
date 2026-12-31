"""The trash line follows the city calendar: installer, way back, page and guards. Real files and journals in a temporary folder.

The harness is the one of the release below, which is really installed first. The reader has its own tests, test_trash_calendar.py.
"""
import base64
import copy
import json
import unittest
from pathlib import Path
from unittest.mock import patch
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_household_mode_upgrade as harness
import manager
import trash_calendar as calendar
import trash_calendar_upgrade as u

Killed = harness.Killed
SETTINGS = {'url': 'https://city.example/events', 'zone': 'B', 'timezone': 'America/New_York', 'days': [1, 4], 'helper': u.NAME, 'notify': ['mobile_app_one']}


class Base(harness.Base):
    def setUp(self):
        super().setUp()
        self.texts, self.states, self.city = {'mine': {'id': 'mine', 'name': 'Mine'}}, {}, []
        harness.Base.apply(self)                                        # 0.3.98, really installed
        root = u.assets.JOURNALS.parent; a = u.assets
        self.raw, self.latest = json.dumps(SETTINGS).encode(), b'kiosk 17'
        for target, name, value in ((u, 'BACKUP', root / 'trash.json'), (calendar, 'SETTINGS', root / 'settings.json'), (calendar, 'STATE', root / 'state.json'),
                                    (u, 'PRIOR', u.below.ASSET['files'][0]), (u, 'SETTINGS_FILE', ('homeassistant_packages/trash_calendar.json', a.digest(self.raw))),
                                    (u, 'ASSET', {'ref': 'e' * 40, 'files': [{'path': u.KIOSK, 'size': len(self.latest), 'sha256': a.digest(self.latest), 'register': True}]}),
                                    (calendar, 'read_calendar', lambda settings, today: self.read_city()), (u, 'fill', lambda api, text, seconds=0: self.real_fill(api, text, 0))):
            patch.object(target, name, value).start()
        self.log.clear(); self.refreshed = 0; self.before = self.everything()

    real_fill = staticmethod(u.fill)
    def read_city(self):
        if self.city is None: raise OSError('no answer')
        return self.city
    def everything(self): return super().everything() + (copy.deepcopy(self.texts),) if hasattr(self, 'texts') else super().everything()
    def fetch(self, path, ref=None):
        if ref != 'e' * 40: return super().fetch(path, ref)
        self.step('fetch'); content = {'home_assistant/www/horus/' + u.KIOSK: self.latest, u.SETTINGS_FILE[0]: self.raw}[path]
        return {'type': 'file', 'encoding': 'base64', 'content': base64.b64encode(content).decode()}
    def helper(self, command, **args):
        if not command.startswith('input_text/'): return super().helper(command, **args)
        self.online()
        if command == 'input_text/list': return copy.deepcopy(list(self.texts.values()))
        self.step(command)
        if command == 'input_text/create':
            name = args['name'].lower().replace(' ', '_'); name += '_2' if name in self.taken else ''
            self.texts[name] = {'id': name, 'min': 0, 'mode': 'text', **args}; self.states[name] = 'unknown'; return copy.deepcopy(self.texts[name])
        assert command == 'input_text/delete'; del self.texts[args['input_text_id']]; self.states.pop(args['input_text_id'])
    def api(self, path, method='GET', document=None, missing=False):
        self.online()
        if path == 'services/input_text/set_value': self.step('fill'); self.states[document['entity_id'].split('.')[1]] = document['value']; return []
        if path.startswith('states/input_text.'): return {'state': self.states[path[18:]]} if path[18:] in self.states else None
        return super().api(path, missing)
    def phase(self): return u.phase(self.helper, self.resource)
    def apply(self): return u.apply(self.fetch, self.helper, self.api, self.resource, self.refresh)
    def restore(self): return u.restore(self.helper, self.resource, self.refresh)
    def untouched(self): self.assertEqual((self.everything(), self.phase(), calendar.SETTINGS.exists(), u.running()), (self.before, 'new', False, False))


class Release(Base):
    def test_install_restore_and_install_again(self):
        self.untouched(); self.assertIn('follows the city calendar', self.apply())
        self.assertEqual((self.phase(), u.assets.read(u.KIOSK), self.refreshed, u.running(), calendar.SETTINGS.read_bytes()), ('installed', self.latest, 1, True, self.raw))
        self.assertEqual(json.loads(self.states[u.NAME])['n'], {}); self.assertTrue(u.ours(self.texts[u.NAME])); calendar.STATE.write_text('{}')
        with self.assertRaises(ValueError): self.apply()
        self.restore(); self.untouched(); self.assertFalse(calendar.STATE.exists())
        with self.assertRaises(ValueError): self.restore()
        self.apply(); self.assertEqual(self.phase(), 'installed')

    def test_the_new_file_is_last_in_and_first_out(self):
        self.apply(); self.assertEqual([x for x in self.log if x != 'write'], ['fetch', 'input_text/create', 'fill', 'fetch', 'resource'])
        self.log.clear(); self.restore(); self.assertEqual([x for x in self.log if x != 'write'], ['resource', 'input_text/delete'])

    def test_a_calendar_that_does_not_answer_changes_nothing(self):
        for self.city in (None, [{}]):
            with self.assertRaisesRegex(ValueError, 'Nothing was changed'): self.apply()
            self.untouched(); self.assertIsNone(u.record())

    def test_every_failure_puts_everything_back(self):
        self.apply(); steps = len(self.log); self.restore(); self.assertGreater(steps, 8)
        for n in range(1, steps + 1):
            self.log.clear(); self.fail_at = n
            with self.subTest(n), self.assertRaises(manager.BridgeError): self.apply()
            self.untouched()

    def test_an_add_on_stop_at_any_step_can_be_recovered(self):
        self.apply(); steps = len(self.log); self.restore(); self.kill = True
        for n in range(1, steps + 1):
            self.log.clear(); self.fail_at = n
            with self.assertRaises(Killed): self.apply()
            self.assertFalse(u.running())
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
        good = u.assets.read(u.KIOSK); u.assets.path(u.KIOSK).write_bytes(b'mine'); self.assertEqual(self.phase(), 'waiting')
        with self.assertRaisesRegex(ValueError, 'installed first'): self.apply()
        u.assets.path(u.KIOSK).write_bytes(good); u.below.restore(self.script, self.helper, self.resource, self.refresh); self.assertEqual(self.phase(), 'waiting')

    def test_a_name_that_is_taken_is_left_alone(self):
        self.texts[u.NAME] = {'id': u.NAME, 'name': 'Mine'}; self.assertEqual(self.phase(), 'waiting')
        with self.assertRaises(ValueError): self.apply()
        del self.texts[u.NAME]; self.taken = (u.NAME,)                 # a hidden entity: Home Assistant numbers the copy
        with self.assertRaisesRegex(ValueError, 'did not match'): self.apply()
        self.untouched()

    def test_an_entity_that_is_not_a_helper_is_left_alone(self):
        self.states[u.NAME] = 'from yaml'
        with self.assertRaisesRegex(ValueError, 'nothing was changed'): self.apply()
        self.assertEqual((self.states.pop(u.NAME), u.record()), ('from yaml', None)); self.untouched()

    def test_an_edit_is_never_overwritten_or_deleted(self):
        self.apply(); good = self.everything()
        def file(): u.assets.path(u.KIOSK).write_bytes(b'mine')
        def helper(): self.texts[u.NAME]['max'] = 100
        for change, seen in ((file, 'superseded'), (helper, 'recovery_required')):
            change(); edited = self.everything(); self.assertEqual(self.phase(), seen)
            with self.assertRaises((ValueError, u.assets.AssetError)): self.restore()
            self.assertEqual(self.everything(), edited); self.assertTrue(u.running())
            u.assets.path(u.KIOSK).write_bytes(good[0]); self.texts = copy.deepcopy(good[-1]); self.assertEqual(self.phase(), 'installed')

    def test_a_tampered_download_is_refused(self):
        self.raw += b' '
        with self.assertRaisesRegex(ValueError, 'mismatch'): self.apply()
        self.raw = self.raw[:-1]; self.latest = b'tampered'
        with self.assertRaisesRegex(u.assets.AssetError, 'integrity'): self.apply()
        self.latest = b'kiosk 17'; self.untouched()

    def test_an_entity_that_does_not_answer_stops_it(self):
        real, self.api = self.api, lambda path, *a, **kw: None
        with self.assertRaisesRegex(ValueError, 'did not verify'): self.apply()
        self.api = real; self.untouched()


class Manager(Base):
    def setUp(self):
        super().setUp()
        for name, value in (('github_request', self.fetch), ('refresh_kiosk_after_apply', self.refresh), ('script_request', self.script), ('helper_command', self.helper), ('schlage_api', self.api),
                            ('camera_count_phase', lambda: 'installed'), ('living_volume_phase', lambda: 'installed'), ('_ac_cool_on_markup', lambda: '')): patch.object(manager, name, value).start()
        patch.object(manager.asset_bridge, 'resource', self.resource).start()

    def actions(self): return {a for a in ('trash-calendar-apply', 'trash-calendar-rollback', 'camera-count-rollback', 'household-mode-rollback', 'page-way-out-rollback') if 'action="' + a + '"' in manager.advanced_install_markup()}
    def refused(self, action):
        try: manager.require_current_advanced_action(action)
        except manager.BridgeError: return True
        return False

    def test_what_is_offered_and_what_is_refused(self):
        release = manager.TRASH_CALENDAR_RELEASE
        self.assertEqual((self.actions(), manager.current_advanced_release()), ({'trash-calendar-apply', 'camera-count-rollback', 'household-mode-rollback'}, release)); self.assertIs(release['applied'](), False)
        self.assertEqual([self.refused('/trash-calendar-' + x) for x in ('apply', 'rollback')], [False, True]); self.apply()
        self.assertEqual((self.actions(), manager.current_advanced_release()), ({'trash-calendar-rollback', 'camera-count-rollback'}, release)); self.assertIs(release['applied'](), True)
        self.assertEqual([self.refused(x) for x in ('/trash-calendar-apply', '/trash-calendar-rollback', '/household-mode-rollback', '/page-way-out-rollback', '/camera-count-rollback')], [True, False, True, True, False])
        self.restore(); self.assertFalse(self.refused('/household-mode-rollback'))

    def test_the_card_says_who_is_told(self):
        card = manager.trash_calendar_card()
        for text in ('Dad’s phone and Mom’s phone', 'Approve &amp; Apply' if 'Approve &amp; Apply' in card else 'Approve & Apply', 'No restart', 'You can go back'): self.assertIn(text, card)

    def test_an_outage_is_not_a_recovery_and_offers_nothing(self):
        self.apply(); self.up = False
        self.assertEqual((manager.trash_calendar_phase(), manager.TRASH_CALENDAR_RELEASE['applied']()), ('unknown', None)); self.assertNotIn('trash-calendar-rollback', self.actions())
        self.up = True; self.restore(); self.up = False; self.assertEqual(manager.trash_calendar_phase(), 'waiting')

    def test_an_interrupted_install_is_finished_with_its_own_button(self):
        self.apply(); at = len(self.log); self.restore(); self.log.clear(); self.kill, self.fail_at = True, at - 3
        with self.assertRaises(Killed): self.apply()
        self.assertTrue(u.own_pending()); self.assertEqual(manager.trash_calendar_phase(), 'recovery_required')
        with self.assertRaisesRegex(manager.BridgeError, 'own button'): manager.require_current_advanced_action('/recover-assets')
        self.restore(); self.untouched()

    def test_the_release_below_waits_until_this_way_back_is_finished(self):
        self.apply(); self.log.clear(); self.restore(); at = self.log.index('input_text/delete') + 1
        self.apply(); self.log.clear(); self.fail_at = at
        with self.assertRaises(manager.BridgeError): self.restore()
        self.assertEqual((manager.trash_calendar_phase(), manager.household_mode_phase()), ('recovery_required', 'installed'))
        with self.assertRaisesRegex(manager.BridgeError, 'without the city calendar first'): manager.require_current_advanced_action('/household-mode-rollback')
        self.restore(); self.assertFalse(self.refused('/household-mode-rollback'))

    def test_an_open_instant_ac_journal_comes_first(self):
        with patch.object(manager, 'ac_instant_phase', return_value='superseded'):
            with self.assertRaisesRegex(manager.BridgeError, 'instant AC'): manager.require_current_advanced_action('/trash-calendar-apply')

    def test_the_dashboard_update_below_is_not_offered_again(self):
        live = {'views': []}; state = {'proposal_sha': 'sha', 'after_sha256': manager.digest(live)}; pages = u.below.below
        applied = lambda files: manager.already_applied({'base_sha256': 'b' * 64, 'assets': {'ref': 'c' * 40, 'files': files}}, 'sha', live)
        with patch.object(manager, 'state_read', return_value=state):
            self.apply()
            for files in (pages.PRIOR[:1], pages.PRIOR): self.assertTrue(applied(files))
            self.assertFalse(applied([{**pages.PRIOR[0], 'sha256': 'd' * 64}])); u.assets.path(u.KIOSK).write_bytes(b'mine'); self.assertFalse(applied(pages.PRIOR[:1]))


class Fixed(unittest.TestCase):
    def test_only_this_helper_can_be_written(self):
        for command, args in (('input_text/create', {**u.HELPER, 'max': 100}), ('input_text/create', {**u.HELPER, 'initial': 'x'}), ('input_text/create', {'name': 'Mine'}), ('input_text/delete', {'input_text_id': 'mine'}), ('input_text/delete', {'input_text_id': u.NAME + '_x'}), ('input_text/list', {'x': 1})):
            with self.assertRaisesRegex(manager.BridgeError, 'Unapproved|Invalid'): manager.helper_command(command, **args)

    def test_the_release_is_what_was_reviewed(self):
        self.assertRegex(u.REF, '^[0-9a-f]{40}$'); self.assertNotEqual(u.REF, '0' * 40); u.assets.manifest(u.ASSET); self.assertRegex(u.SETTINGS_FILE[1], '^[0-9a-f]{64}$')
        self.assertEqual(u.PRIOR['sha256'], u.below.ASSET['files'][0]['sha256'])

    def test_the_image_has_both_files(self):
        docker = (Path(u.__file__).parent / 'Dockerfile').read_text()
        for name in ('trash_calendar.py', 'trash_calendar_upgrade.py'): self.assertIn('COPY ' + name + ' /' + name + '\n', docker)


# Only this release's tests run here, not the harness's own.
def load_tests(loader, tests, pattern):
    return unittest.TestSuite(loader.loadTestsFromTestCase(c) for c in (Release, Manager, Fixed))


if __name__ == '__main__':
    unittest.main()
