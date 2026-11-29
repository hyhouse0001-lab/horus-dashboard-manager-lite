import base64
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "horus_dashboard_manager"))
import household_watchdogs_install as hw


def pins(files):
    return {name: (hw.blob(raw), len(raw)) for name, raw in files.items()}


OLD = {"manifest.json": b'{"domain":"horus_blink_recovery","version":"1.0.0"}', "policy.py": b"x = 1\n", "__init__.py": b"x = 2\n"}
NEW = {"manifest.json": b'{"domain":"horus_blink_recovery","version":"1.1.0"}', "policy.py": b"x = 1\n",
       "__init__.py": b"x = 3\n", "battery.py": b"y = 1\n", "discovery.py": b"z = 1\n", "services.yaml": b"a: 1\n"}
WD = {"manifest.json": b'{"domain":"horus_watchdogs","version":"1.0.0"}', "__init__.py": b"w = 1\n",
      "services.yaml": b"b: 1\n", "configuration.fragment.yaml": b"horus_watchdogs:\n"}


class Repo:
    """Fake GitHub contents API pinned to one ref."""
    def __init__(self, ref, tree):
        self.ref, self.tree, self.calls = ref, tree, []

    def __call__(self, path, ref=None):
        self.calls.append((path, ref))
        raw = self.tree.get(path) if ref == self.ref else None
        if raw is None:
            return None
        return {"encoding": "base64", "sha": hw.blob(raw), "content": base64.b64encode(raw).decode()}


class HouseholdInstallTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name) / "ha"
        self.blink = self.root / "custom_components/horus_blink_recovery"
        self.blink.mkdir(parents=True)
        for name, raw in OLD.items():
            (self.blink / name).write_bytes(raw)
        (self.blink / "__pycache__").mkdir()
        self.cfg = self.root / "configuration.yaml"
        self.original = b"default_config:\n\nhorus_blink_recovery:\n"
        self.cfg.write_bytes(self.original)
        self.backup = pathlib.Path(self.tmp.name) / "data/household-watchdogs.before"
        self.backup.parent.mkdir()
        tree = {hw.SOURCES[hw.BLINK] + n: r for n, r in NEW.items()}
        tree.update({hw.SOURCES[hw.WATCHDOGS] + n: r for n, r in WD.items()})
        self.fetch = Repo(hw.REF, tree)
        for name, value in (("BLINK_100", pins(OLD)), ("BLINK_110", pins(NEW)), ("WATCHDOG_FILES", pins(WD))):
            p = patch.object(hw, name, value)
            p.start()
            self.addCleanup(p.stop)

    def stage(self):
        return hw.stage(self.fetch, self.root, self.backup)

    def files(self, d):
        return {p.name: p.read_bytes() for p in d.iterdir() if p.is_file()}

    def test_stage_upgrades_and_backs_up(self):
        msg = self.stage()
        self.assertIn("SHADOW", msg)
        self.assertEqual(self.files(self.blink), NEW)
        wd = self.root / "custom_components/horus_watchdogs"
        self.assertEqual(self.files(wd), {k: v for k, v in WD.items() if k != "configuration.fragment.yaml"})
        self.assertEqual(self.cfg.read_bytes(), self.original + b"\nhorus_watchdogs:\n")
        self.assertEqual(self.files(self.backup / "horus_blink_recovery"), OLD)
        self.assertEqual((self.backup / "configuration.yaml").read_bytes(), self.original)
        self.assertTrue(all(ref == hw.REF for _, ref in self.fetch.calls))
        self.assertFalse([p for p in self.blink.parent.iterdir() if p.name.startswith(".")])
        with self.assertRaises(ValueError):
            self.stage()                          # idempotence guard

    def test_rollback_restores_exactly(self):
        self.stage()
        hw.unstage(self.root, self.backup)
        self.assertEqual(self.files(self.blink), OLD)
        self.assertEqual(self.cfg.read_bytes(), self.original)
        self.assertFalse(self.backup.exists())
        self.assertTrue(list(self.backup.parent.glob("household-watchdogs.before.restored-*")))
        self.stage()                              # re-stage after rollback is possible

    def test_rollback_refuses_later_edits(self):
        self.stage()
        changed = self.cfg.read_bytes() + b"# owner edit\n"
        self.cfg.write_bytes(changed)
        with self.assertRaises(ValueError):
            hw.unstage(self.root, self.backup)
        self.assertEqual(self.cfg.read_bytes(), changed)
        self.assertEqual(self.files(self.blink), NEW)

    def test_rollback_refuses_modified_staged_files(self):
        self.stage()
        (self.blink / "battery.py").write_bytes(b"tampered = 1\n")
        with self.assertRaises(ValueError):
            hw.unstage(self.root, self.backup)

    def test_refuses_unexpected_installed_blink(self):
        (self.blink / "__init__.py").write_bytes(b"local edit\n")
        with self.assertRaises(ValueError):
            self.stage()
        self.assertEqual(self.cfg.read_bytes(), self.original)
        self.assertFalse(self.backup.exists())

    def test_refuses_without_blink_config_or_with_existing_watchdogs(self):
        self.cfg.write_bytes(b"default_config:\n")
        with self.assertRaises(ValueError):
            self.stage()
        self.cfg.write_bytes(self.original + b"horus_watchdogs:\n")
        with self.assertRaises(ValueError):
            self.stage()
        self.cfg.write_bytes(self.original)
        (self.root / "custom_components/horus_watchdogs").mkdir()
        (self.root / "custom_components/horus_watchdogs/__init__.py").write_bytes(b"other = 1\n")
        with self.assertRaises(ValueError):
            self.stage()
        self.assertFalse(self.backup.exists())

    def test_integrity_mismatch_writes_nothing(self):
        self.fetch.tree[hw.SOURCES[hw.WATCHDOGS] + "__init__.py"] = b"evil = 1\n"
        with self.assertRaises(ValueError):
            self.stage()
        self.assertEqual(self.files(self.blink), OLD)
        self.assertEqual(self.cfg.read_bytes(), self.original)
        self.assertFalse(self.backup.exists())

    def test_wrong_ref_fails(self):
        self.fetch.ref = "main"
        with self.assertRaises(ValueError):
            self.stage()

    def test_invalid_python_or_manifest_writes_nothing(self):
        for name, raw in (("battery.py", b"bad syntax !!!"), ("manifest.json", b'{"domain":"blink","version":"1.1.0"}')):
            tree = dict(NEW, **{name: raw})
            self.fetch.tree.update({hw.SOURCES[hw.BLINK] + n: r for n, r in tree.items()})
            with patch.object(hw, "BLINK_110", pins(tree)):
                with self.assertRaises((ValueError, SyntaxError)):
                    self.stage()
            self.assertEqual(self.files(self.blink), OLD)
            self.assertFalse(self.backup.exists())

    def test_failure_during_swap_restores_previous(self):
        real = hw._swap
        calls = []

        def flaky(target, replacement):
            calls.append(target)
            return real(target, replacement)
        with patch.object(hw, "_swap", side_effect=flaky), patch.object(hw.os, "replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.stage()
        self.assertEqual(self.files(self.blink), OLD)
        self.assertFalse((self.root / "custom_components/horus_watchdogs").exists())
        self.assertEqual(self.cfg.read_bytes(), self.original)
        self.assertFalse(self.backup.exists())
        self.assertFalse([p for p in self.blink.parent.iterdir() if p.name.startswith(".")])

    def test_existing_backup_blocks(self):
        self.backup.mkdir()
        with self.assertRaises(ValueError):
            self.stage()

    def test_symlinked_config_rejected(self):
        real = self.root / "real.yaml"
        real.write_bytes(self.original)
        self.cfg.unlink()
        self.cfg.symlink_to(real)
        with self.assertRaises(ValueError):
            self.stage()


@unittest.skipUnless(os.environ.get("HORUS_HOME_OS_CHECKOUT"), "set HORUS_HOME_OS_CHECKOUT to verify real pins")
class RealPinTests(unittest.TestCase):
    """Verifies the committed pins against the actual horus-home-os commit."""
    def test_real_pins_and_installed_100(self):
        repo = os.environ["HORUS_HOME_OS_CHECKOUT"]

        def fetch(path, ref=None):
            raw = subprocess.run(["git", "-C", repo, "show", ref + ":" + path], capture_output=True, check=True).stdout
            return {"encoding": "base64", "sha": hw.blob(raw), "content": base64.b64encode(raw).decode()}
        blink = hw.download(fetch, hw.BLINK, hw.BLINK_110)
        wd = hw.download(fetch, hw.WATCHDOGS, hw.WATCHDOG_FILES)
        hw.verify_payload(hw.BLINK, blink)
        self.assertEqual(wd.pop("configuration.fragment.yaml"), hw.FRAGMENT)
        hw.verify_payload(hw.WATCHDOGS, wd)
        for name, (sha, size) in hw.BLINK_100.items():
            raw = subprocess.run(["git", "-C", repo, "show", "fd33827ecef437cdf6727b312fbdf2219ec6597f:" + hw.SOURCES[hw.BLINK] + name],
                                 capture_output=True, check=True).stdout
            self.assertEqual((hw.blob(raw), len(raw)), (sha, size))


if __name__ == "__main__":
    unittest.main()
