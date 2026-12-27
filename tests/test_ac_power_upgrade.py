"""AC power: real files, record and rollback in a temporary folder, and the page. No Home Assistant."""
import base64
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'horus_dashboard_manager'))
import manager
import ac_power_upgrade as u
import ac_verified_upgrade as verified

CONFIG = b'default_config:\n\nhorus_nursery:\n\nhorus_ac_read:\n'
SOURCES = {'__init__.py': b'"""component"""\n', 'manifest.json': b'{"domain": "horus_ac_power", "version": "1.0.0"}', 'services.yaml': b'turn_on:\n'}


class Killed(BaseException):
    """The app stops here: no handler runs."""


class Release(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup); self.addCleanup(patch.stopall); self.root = root = Path(tmp.name)
        (root / 'custom_components' / 'frigidaire').mkdir(parents=True); self.frigidaire('0.4.6')
        self.config, self.target = root / 'configuration.yaml', root / 'custom_components' / 'horus_ac_power'; self.config.write_bytes(CONFIG)
        for module, name, value in ((u, 'ROOT', root), (verified, 'ROOT', root), (u, 'BACKUP', root / 'record.json'),
                                    (u, 'FILES', {k: (u.hw.blob(v), len(v)) for k, v in SOURCES.items()})): patch.object(module, name, value).start()
        patch.object(manager, 'schlage_api', self.api).start()
        self.loaded, self.up, self.valid, self.damage = False, True, True, None

    def frigidaire(self, version): (self.root / 'custom_components' / 'frigidaire' / 'manifest.json').write_text(json.dumps({'version': version, 'requirements': ['frigidaire==2.0.1']}))
    def restart(self):
        self.loaded = b'horus_ac_power:' in self.config.read_bytes()
        self.assertFalse(self.loaded and not self.target.is_dir(), 'Core would fail its configuration')
    def api(self, path, method='GET', document=None, missing=False):
        self.assertEqual((path, method, missing), (u.SENSOR, 'GET', True))
        if not self.up: raise manager.BridgeError('down')
        return {'state': 'ready', 'attributes': {'component_version': '1.0.0'}} if self.loaded else None
    def fetch(self, path, ref=None):
        self.assertEqual(ref, u.REF); name = path.removeprefix(u.SOURCE); raw = SOURCES[name]
        return {'encoding': 'base64', 'content': base64.b64encode(raw if name != self.damage else raw + b' ').decode(), 'sha': u.hw.blob(raw)}
    def validate(self):
        self.assertTrue(u.in_place(self.config, self.target))
        if not self.valid: raise manager.BridgeError('did not validate')
    def phase(self): return manager.ac_power_phase()
    def apply(self): return u.apply(self.fetch, self.api, self.validate)
    def untouched(self, config=CONFIG):
        self.assertEqual((self.config.read_bytes(), sorted(p.name for p in (self.root / 'custom_components').iterdir())), (config, ['frigidaire']))

    def test_install_restart_go_back_and_again(self):
        self.assertEqual(self.phase(), 'new'); self.assertIn('No AC was switched', self.apply()); self.assertEqual(self.phase(), 'restart')
        self.assertEqual(self.config.read_bytes(), CONFIG + b'\nhorus_ac_power:\n')
        self.assertEqual({p.name: p.read_bytes() for p in self.target.iterdir()}, SOURCES)
        with self.assertRaises(ValueError): self.apply()
        self.restart(); self.assertEqual(self.phase(), 'installed'); u.restore(); self.untouched(); self.restart(); self.assertEqual(self.phase(), 'new')
        with self.assertRaises(ValueError): u.restore()
        self.apply(); self.restart(); self.assertEqual(self.phase(), 'installed')

    def test_failures_leave_nothing(self):
        for name in SOURCES:
            self.damage = name
            with self.assertRaisesRegex(ValueError, 'mismatch'): self.apply()
            self.untouched(); self.assertEqual(self.phase(), 'new')
        self.damage, self.valid = None, False
        with self.assertRaisesRegex(manager.BridgeError, 'validate'): self.apply()
        self.untouched(); self.assertEqual(self.phase(), 'new')

    def test_stopped_at_any_write_it_can_go_back(self):
        writes = []; real_write, real_rename = u.assets.atomic, Path.rename
        def counting(real):
            def step(*a, **k):
                writes.append(1)
                if len(writes) == self.stop: raise Killed()
                return real(*a, **k)
            return step
        for self.stop in range(1, 5):
            writes.clear()
            with patch.object(u.assets, 'atomic', counting(real_write)), patch.object(Path, 'rename', counting(real_rename)):
                try: self.apply()
                except Killed: pass
                else: self.fail('fewer steps than thought')
            if self.stop == 1: self.assertEqual(self.phase(), 'new'); self.untouched(); continue
            self.assertEqual(self.phase(), 'recovery_required')
            u.restore(); self.untouched(); self.assertEqual(self.phase(), 'new'); (self.root / 'record.json').unlink()

    def test_a_way_back_stopped_anywhere_can_be_finished(self):
        real = u.shutil.rmtree
        for gone in ([], ['__init__.py'], ['manifest.json', 'services.yaml'], list(SOURCES)):
            self.apply()
            def half(path, *a, **k):
                for name in gone: (path / name).unlink()
                raise Killed()
            with patch.object(u.shutil, 'rmtree', half), self.assertRaises(Killed): u.restore()
            self.assertEqual(self.phase(), 'recovery_required'); self.assertNotIn(b'horus_ac_power', self.config.read_bytes())
            u.restore(); self.untouched(); self.assertEqual(self.phase(), 'new')
        self.assertIs(u.shutil.rmtree, real)

    def test_a_disk_error_and_an_old_leftover_leave_no_prepared_folder(self):
        left = self.root / 'custom_components' / '.horus-ac-power-old'; left.mkdir(); (left / 'manifest.json').write_bytes(SOURCES['manifest.json'])
        self.apply(); self.assertFalse(left.exists()); u.restore(); self.untouched()
        real = Path.write_bytes
        def full(path, raw):
            if path.name == 'services.yaml': raise OSError('disk full')
            return real(path, raw)
        with patch.object(Path, 'write_bytes', full), self.assertRaises(OSError): self.apply()
        self.untouched(); self.assertEqual(self.phase(), 'new')

    def test_other_lines_and_other_peoples_files_are_kept(self):
        self.apply(); self.config.write_bytes(self.config.read_bytes() + b'\nmine:\n  a: 1\n'); u.restore()
        self.untouched(CONFIG + b'\n\nmine:\n  a: 1\n')
        self.config.write_bytes(CONFIG); self.apply(); self.config.write_bytes(CONFIG + b'\nhorus_ac_power:\n  x: 1\n'); self.assertEqual(self.phase(), 'recovery_required')
        with self.assertRaisesRegex(ValueError, 'was edited'): u.restore()
        self.config.write_bytes(CONFIG + b'\nhorus_ac_power:\n\n  x: 1\n'); self.assertEqual(self.phase(), 'recovery_required')
        with self.assertRaisesRegex(ValueError, 'was edited'): u.restore()
        self.config.write_bytes(CONFIG + b'\nhorus_ac_power:\n'); (self.target / '__init__.py').write_text('mine')
        with self.assertRaisesRegex(ValueError, 'nothing was removed'): u.restore()
        self.assertTrue(self.target.is_dir()); self.assertIn(b'horus_ac_power:', self.config.read_bytes())

    def test_not_offered_when_something_of_that_name_is_there(self):
        self.target.mkdir(); self.assertEqual(self.phase(), 'waiting'); self.target.rmdir()
        self.config.write_bytes(CONFIG + b'horus_ac_power:\n'); self.assertEqual(self.phase(), 'waiting')
        with self.assertRaises(ValueError): self.apply()

    def test_an_untested_frigidaire_is_refused(self):
        self.frigidaire('0.5.0'); self.assertEqual(self.phase(), 'blocked')
        with self.assertRaisesRegex(ValueError, '0.5.0'): self.apply()
        self.untouched()

    def test_the_lines_of_the_two_components_do_not_mix(self):
        self.apply(); config = self.config.read_bytes()
        self.assertEqual((len(verified.LINE.findall(config)), len(u.LINE.findall(config))), (1, 1))
        self.assertEqual(verified.LINE.sub(b'', config).count(b'horus_ac_power:'), 1)

    def test_a_restart_or_an_outage_is_not_a_recovery(self):
        self.apply(); self.up = False; self.assertEqual(self.phase(), 'unknown'); self.assertIsNone(manager.AC_POWER_RELEASE['applied']())
        self.up = True; self.assertIsNone(manager.AC_POWER_RELEASE['applied']()); self.restart(); self.assertIs(manager.AC_POWER_RELEASE['applied'](), True)

    def test_page_buttons_and_guards(self):
        shown = {'new': {'ac-power-apply'}, 'blocked': set(), 'restart': {'ac-power-rollback'}, 'installed': {'ac-power-rollback'}, 'recovery_required': {'ac-power-rollback'}, 'unknown': set()}
        for phase, buttons in shown.items():
            with patch.object(manager, 'ac_power_phase', return_value=phase), patch.object(manager, '_tv_home_markup', return_value='BELOW'):
                page = manager.advanced_install_markup(); self.assertIn('BELOW', page)
                self.assertEqual({a for a in ('ac-power-apply', 'ac-power-rollback') if 'action="' + a + '"' in page}, buttons)
                if phase != "blocked": self.assertIs(manager.current_advanced_release(), manager.AC_POWER_RELEASE)
                for action in ('/ac-power-apply', '/ac-power-rollback'):
                    if action[1:] in buttons: manager.require_current_advanced_action(action)
                    else:
                        with self.assertRaises(manager.BridgeError): manager.require_current_advanced_action(action)


class ShownOnce(unittest.TestCase):
    """The whole page, as it is when the dashboard file is newer than every older release: those all say "waiting"."""
    OLDER = ('page_idle_phase', 'ac_instant_phase', 'standby_lock_phase', 'ac_startup_phase', 'ac_verified_phase', 'refine_phase', 'remote_phase', 'experience_phase')

    def page(self, state='pending', **phases):
        older = {name: (lambda: 'waiting') for name in self.OLDER}
        with patch.multiple(manager, page_idle_guards=lambda: False, standby_lock_guards=lambda: False, advanced_release_state=lambda: state,
                            **{**older, 'ac_cool_on_phase': lambda: 'waiting', **{name: (lambda value=value: value) for name, value in phases.items()}}):
            return manager.advanced_install_markup()

    def test_a_waiting_update_has_one_card(self):
        for action, phases in (('ac-cool-on-apply', {'ac_cool_on_phase': 'new', 'ac_power_phase': 'installed', 'tv_home_phase': 'installed', 'tv_local_phase': 'installed'}),
                               ('ac-power-apply', {'ac_power_phase': 'new', 'tv_home_phase': 'installed', 'tv_local_phase': 'installed'}),
                               ('tv-home-apply', {'ac_power_phase': 'waiting', 'tv_home_phase': 'new', 'tv_local_phase': 'installed'}),
                               ('tv-home-apply', {'ac_power_phase': 'blocked', 'tv_home_phase': 'new', 'tv_local_phase': 'installed'}),
                               ('tv-local-apply', {'ac_power_phase': 'waiting', 'tv_home_phase': 'waiting', 'tv_local_phase': 'new'})):
            page = self.page(**phases)
            self.assertEqual((page.count('action="' + action + '"'), page.count('Approve &amp; Apply')), (1, 1), action)

    def test_an_older_release_without_a_place_of_its_own_still_shows_at_the_bottom(self):
        release = {'id': 'x', 'render': lambda: 'OLDER CARD'}
        with patch.object(manager, 'current_advanced_release', return_value=release):
            self.assertEqual(self.page(ac_power_phase='installed', tv_home_phase='installed', tv_local_phase='installed').count('OLDER CARD'), 1)

    def test_nothing_waiting(self):
        page = self.page(state='complete', ac_power_phase='installed', tv_home_phase='installed', tv_local_phase='installed')
        self.assertNotIn('Approve &amp; Apply', page); self.assertIn('No pending updates', page)


class Pins(unittest.TestCase):
    def test_exact_commit_and_files(self):
        self.assertRegex(u.REF, '^[0-9a-f]{40}$'); self.assertEqual(set(u.FILES), set(SOURCES)); self.assertTrue(u.RELEASE_ID.endswith(u.REF))
        self.assertEqual(u.FRAGMENT, b'horus_ac_power:\n')


if __name__ == '__main__':
    unittest.main()
