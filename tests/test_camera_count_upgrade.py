"""Camera history count (horus_blink_recovery 1.5.4 -> 1.5.6) on the real bytes: 1.5.4 from the fixtures, 1.5.6 as the three known edits of it."""
import base64
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'horus_dashboard_manager'))
import camera_count_upgrade as u
import manager

FIXTURES = Path(__file__).parent / 'fixtures' / 'sentinel_sources'
INDEX = b'CREATE INDEX IF NOT EXISTS source_time ON source_events(at);\n'
EDITS = {'__init__.py': (b'\nVERSION = "1.5.4"\n', b'\nVERSION = "1.5.6"\n'),
         'manifest.json': (b'"version": "1.5.4"', b'"version": "1.5.6"'),
         'veritas.py': (INDEX, INDEX + b'CREATE INDEX IF NOT EXISTS source_matched ON source_events(matched_event_id);\n')}


def old_files():
    found = {}
    for path in FIXTURES.rglob(u.DOMAIN + '/*'):
        if path.is_file() and path.name in u.BEFORE and path.name not in found:
            raw = path.read_bytes()
            if (u.hw.blob(raw), len(raw)) == u.BEFORE[path.name]:
                found[path.name] = raw
    return found


OLD = old_files()
NEW = dict(OLD)
for _name, (_a, _b) in EDITS.items():
    if _name in OLD:
        assert OLD[_name].count(_a) == 1
        NEW[_name] = OLD[_name].replace(_a, _b)


class Killed(BaseException):
    """The add-on stops here."""


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup); self.addCleanup(patch.stopall)
        self.root = Path(tmp.name) / 'homeassistant'; self.target = self.root / 'custom_components' / u.DOMAIN
        self.target.mkdir(parents=True); self.write(OLD); (self.target / '__pycache__').mkdir()
        self.version, self.up = '1.5.4', True
        patch.object(u, 'ROOT', self.root).start(); patch.object(u, 'BACKUP', Path(tmp.name) / 'data' / 'copy').start()

    def write(self, files):
        for name, raw in files.items(): (self.target / name).write_bytes(raw)

    def files(self): return {p.name: p.read_bytes() for p in self.target.iterdir() if p.is_file()} if self.target.exists() else None
    def fetch(self, path, ref):
        self.assertEqual(ref, u.REF); raw = NEW[path.removeprefix(u.SOURCE)]
        return {'encoding': 'base64', 'content': base64.b64encode(raw).decode(), 'sha': u.hw.blob(raw)}
    def api(self, path, missing=False):
        if not self.up: raise manager.BridgeError('down')
        self.assertEqual(path, u.SENSOR); return {'state': 'ok', 'attributes': {'component_version': self.version}}
    def apply(self, validate=lambda: None): return u.apply(self.fetch, self.api, validate)
    def clean(self): self.assertEqual(sorted(p.name for p in self.root.iterdir()), ['custom_components']); self.assertEqual([p.name for p in self.target.parent.iterdir()], [u.DOMAIN])


class Release(Base):
    def test_the_pins_are_the_three_known_edits_of_1_5_4(self):
        self.assertEqual(set(OLD), set(u.BEFORE)); self.assertEqual(set(u.CHANGED), set(EDITS)); self.assertRegex(u.REF, '^[0-9a-f]{40}$'); self.assertNotEqual(u.REF, '0' * 40)
        self.assertEqual({n: (u.hw.blob(r), len(r)) for n, r in NEW.items()}, u.AFTER)

    def test_install_restart_go_back_and_install_again(self):
        self.assertEqual(u.phase(self.api), 'new'); self.assertFalse(u.applied())
        for _ in range(2):
            self.apply(); self.assertEqual((self.files(), u.phase(self.api)), (NEW, 'restart')); self.clean()
            self.version = '1.5.6'; self.assertEqual(u.phase(self.api), 'installed'); self.assertTrue(u.applied())
            with self.assertRaises(ValueError): self.apply()
            u.restore(); self.assertEqual((self.files(), u.phase(self.api)), (OLD, 'new')); self.clean()
            with self.assertRaises(ValueError): u.restore()
            self.version = '1.5.4'

    def test_a_refused_configuration_puts_everything_back(self):
        def invalid(): raise manager.BridgeError('config invalid')
        with self.assertRaisesRegex(manager.BridgeError, 'config invalid'): self.apply(invalid)
        self.assertEqual((self.files(), u.phase(self.api)), (OLD, 'new')); self.clean()

    def test_a_tampered_or_missing_download_changes_nothing(self):
        real = self.fetch
        for bad in (lambda p, ref: {**real(p, ref), 'content': base64.b64encode(b'x = 1\n').decode()}, lambda p, ref: {**real(p, ref), 'sha': 'x'}, lambda p, ref: None):
            with self.assertRaises(ValueError): u.apply(bad, self.api, lambda: None)
            self.assertEqual(self.files(), OLD); self.assertFalse(u.BACKUP.exists()); self.clean()

    def test_files_somebody_else_changed_are_never_replaced(self):
        self.write({'veritas.py': b'# mine\n'}); mine = self.files()
        self.assertEqual(u.phase(self.api), 'waiting'); self.assertFalse(u.applied())
        with self.assertRaises(ValueError): self.apply()
        self.assertEqual(self.files(), mine); self.write(OLD); self.apply(); self.write({'veritas.py': b'# mine\n'}); mine = self.files()
        self.assertEqual(u.phase(self.api), 'recovery_required')
        with self.assertRaisesRegex(ValueError, 'changed after this release'): u.restore()
        self.assertEqual(self.files(), mine)

    def test_a_damaged_copy_is_never_put_back(self):
        self.apply(); (u.BACKUP / 'veritas.py').write_bytes(b'x'); self.assertEqual(u.phase(self.api), 'recovery_required')
        with self.assertRaisesRegex(ValueError, 'missing or changed'): u.restore()
        self.assertEqual(self.files(), NEW)

    def test_links_are_refused(self):
        real = self.target.rename(self.root / 'elsewhere'); self.target.symlink_to(real)
        with self.assertRaises(ValueError): u.phase(self.api)

    def stops(self, step):
        """Run it, stopping the add-on before each file operation in turn, until one run gets through."""
        for at in range(200):
            count = [0]
            def before(real):
                def call(*args, **kw):
                    count[0] += 1
                    if count[0] == at + 1: raise Killed()
                    return real(*args, **kw)
                return call
            patches = [patch.object(Path, n, before(getattr(Path, n))) for n in ('rename', 'mkdir', 'write_bytes')] + [patch.object(u.shutil, 'rmtree', before(u.shutil.rmtree))]
            for p in patches: p.start()
            try: step(); done = True
            except Killed: done = False
            finally:
                for p in patches: p.stop()
            yield done
            if done: return
        self.fail('never finished')

    def test_a_stop_at_any_step_of_the_install_can_be_undone_or_repeated(self):
        seen = set()
        for done in self.stops(self.apply):
            state = u.phase(self.api); seen.add(state)
            self.assertIn(state, ('new', 'restart', 'recovery_required')); self.assertIn(self.files(), (OLD, NEW, None))
            if state == 'new': self.apply()
            u.restore(); self.assertEqual((self.files(), u.phase(self.api)), (OLD, 'new')); self.clean(); self.assertFalse(u.BACKUP.exists())
        self.assertEqual(seen, {'new', 'restart', 'recovery_required'})

    def test_a_stop_at_any_step_of_the_way_back_can_be_finished(self):
        self.apply()
        for done in self.stops(u.restore):
            if u.applied(): u.restore()
            self.assertEqual((self.files(), u.phase(self.api)), (OLD, 'new')); self.apply(); self.clean()

    def test_home_assistant_never_sees_a_second_copy(self):
        names = set()
        real = Path.rename
        def watch(path, to):
            names.update(p.name for p in self.target.parent.iterdir()); result = real(path, to); names.update(p.name for p in self.target.parent.iterdir()); return result
        with patch.object(Path, 'rename', watch): self.apply(); u.restore()
        self.assertEqual(names, {u.DOMAIN})


class Manager(Base):
    def setUp(self):
        super().setUp()
        for name, value in (('schlage_api', self.api), ('_household_mode_markup', lambda: 'BELOW'), ('household_mode_phase', lambda: 'installed')): patch.object(manager, name, value).start()

    def actions(self): return {a for a in ('camera-count-apply', 'camera-count-rollback') if 'action="' + a + '"' in manager.advanced_install_markup()}
    def refused(self, action):
        try: manager.require_current_advanced_action(action)
        except manager.BridgeError: return True
        return False

    def test_what_is_offered_and_what_is_refused(self):
        release = manager.CAMERA_COUNT_RELEASE
        self.assertEqual((self.actions(), manager.current_advanced_release()), ({'camera-count-apply'}, release)); self.assertIs(release['applied'](), False)
        self.assertEqual([self.refused('/camera-count-' + x) for x in ('apply', 'rollback')], [False, True])
        self.apply()
        for self.version in ('1.5.4', '1.5.6'):
            self.assertEqual((self.actions(), manager.current_advanced_release()), ({'camera-count-rollback'}, release)); self.assertIs(release['applied'](), True)
            self.assertEqual([self.refused('/camera-count-' + x) for x in ('apply', 'rollback')], [True, False]); self.assertIn('BELOW', manager.advanced_install_markup())

    def test_the_release_whose_files_it_replaced_stays_installed_and_waits(self):
        with patch.object(manager.veritas_nanit_install, 'phase', return_value='recovery_required'):
            self.assertEqual(manager.veritas_nanit_phase(), 'recovery_required'); self.apply(); self.assertEqual(manager.veritas_nanit_phase(), 'installed')
            for action in ('/veritas-nanit-rollback', '/veritas-nanit-apply'):
                with self.assertRaisesRegex(manager.BridgeError, 'slower camera count first'): manager.require_current_advanced_action(action)
            u.restore(); self.assertEqual(manager.veritas_nanit_phase(), 'recovery_required')

    def test_after_going_back_a_later_change_below_is_not_claimed(self):
        def invalid(): raise manager.BridgeError('config invalid')
        for step in (lambda: (self.apply(), u.restore()), lambda: self.assertRaises(manager.BridgeError, self.apply, invalid)):
            self.write(OLD); step(); self.write({'veritas.py': b'# another version\n'})
            with patch.object(manager.veritas_nanit_install, 'phase', return_value='rolled_back'):
                self.assertEqual((manager.camera_count_phase(), manager.veritas_nanit_phase(), self.actions()), ('waiting', 'rolled_back', set()))

    def test_an_outage_is_not_a_recovery_and_offers_nothing(self):
        self.apply(); self.up = False; self.assertEqual((manager.camera_count_phase(), self.actions(), manager.CAMERA_COUNT_RELEASE['applied']()), ('unknown', set(), None))

    def test_another_version_or_no_component_offers_nothing(self):
        self.write({'veritas.py': b'# newer\n'}); self.assertEqual((manager.camera_count_phase(), self.actions(), manager.current_advanced_release()), ('waiting', set(), manager.HOUSEHOLD_MODE_RELEASE))
        u.shutil.rmtree(self.target); self.assertEqual(manager.camera_count_phase(), 'waiting')

    def test_the_card_says_what_restarts(self):
        card = manager.camera_count_card(); self.assertIn('Home Assistant restarts once', card); self.assertIn('does not restart now', card); self.assertNotIn('Coming soon', card)

    def test_it_restarts_only_when_nobody_sleeps(self):
        source = Path(manager.__file__).read_text(); part = source[source.index("if route.path in ('/camera-count-apply'"):]; part = part[:part.index('elif route.path')]
        self.assertIn('restart_unless_asleep()', part); self.assertIn('validate_reflex_suite_config', part)


if __name__ == '__main__':
    unittest.main()
