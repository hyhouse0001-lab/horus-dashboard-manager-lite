"""horus_nanit_motion 1.2.1 -> 1.3.0 installer: synthetic config tree, the real bundled payloads."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "horus_dashboard_manager"))

import nanit_ingest_install as n
import manager


class Install(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.target = self.root / "custom_components" / n.DOMAIN
        self.target.mkdir(parents=True)
        for name in n.BEFORE:                                     # production 1.2.1, exactly
            (self.target / name).write_bytes((n.sentinel.PAYLOAD / name).read_bytes())
        (self.target / "__pycache__").mkdir()
        self.backup = self.root / "backup"
        self.assertTrue(n.hw.installed_matches(self.target, n.BEFORE))

    def files(self):
        return {p.name: p.read_bytes() for p in self.target.iterdir() if p.name != "__pycache__"}

    def test_pins_match_bundle_and_production_blobs(self):
        n.candidate()
        # The live HA Green blobs read on 2026-12-10 (horus_nanit_motion 1.2.1).
        self.assertEqual(n.BEFORE["__init__.py"][0], "db5f07e4c5fc8558b8a04df7b8a6bfe17b90ed46")
        self.assertEqual(set(n.AFTER) - set(n.BEFORE), {"ingest.py"})
        for name in ("reflex.py", "timing.py", "services.yaml"):
            self.assertEqual(n.AFTER[name], n.BEFORE[name])

    def test_stage_restore_reapply_exact_bytes(self):
        before = self.files()
        self.assertEqual(n.phase(None, self.root, self.backup), "new")
        self.assertIn("1.3.0", n.apply(None, lambda: None, self.root, self.backup))
        self.assertEqual(n.phase(None, self.root, self.backup), "installed")
        self.assertEqual({k for k, v in self.files().items() if before.get(k) != v}, {"__init__.py", "manifest.json", "ingest.py"})
        n.restore(None, self.root, self.backup)
        self.assertEqual(self.files(), before)
        self.assertEqual(n.phase(None, self.root, self.backup), "rolled_back")
        n.apply(None, lambda: None, self.root, self.backup)
        self.assertEqual(n.phase(None, self.root, self.backup), "installed")

    def test_failed_validation_restores(self):
        before = self.files()
        def bad():
            raise ValueError("invalid configuration")
        with self.assertRaises(ValueError):
            n.apply(None, bad, self.root, self.backup)
        self.assertEqual(self.files(), before)

    def test_edited_predecessor_refused_untouched(self):
        (self.target / "__init__.py").write_bytes(b"# owner edit\n")
        self.assertEqual(n.phase(None, self.root, self.backup), "waiting")
        with self.assertRaises(ValueError):
            n.apply(None, lambda: None, self.root, self.backup)
        self.assertEqual((self.target / "__init__.py").read_bytes(), b"# owner edit\n")
        self.assertFalse(self.backup.exists())

    def test_tampered_bundle_refused(self):
        real = n.PAYLOAD
        (self.root / "fake").mkdir()
        for name in n.AFTER:
            (self.root / "fake" / name).write_bytes((real / name).read_bytes())
        with patch.object(n, "PAYLOAD", self.root / "fake"):
            (self.root / "fake" / "ingest.py").write_bytes(b"MATCH_S = 9999\n")
            with self.assertRaises(ValueError):
                n.apply(None, lambda: None, self.root, self.backup)
        self.assertTrue(n.hw.installed_matches(self.target, n.BEFORE))

    def test_snapshot_is_atomic(self):
        # Review #9: an interrupted earlier snapshot never becomes the rollback copy.
        partial = self.backup.with_name(self.backup.name + ".partial")
        partial.mkdir()
        (partial / "__init__.py").write_bytes(b"half")
        n.apply(None, lambda: None, self.root, self.backup)
        self.assertFalse(partial.exists())
        self.assertTrue(n.snapshot_ok(self.backup))

    def test_failed_snapshot_leaves_nothing(self):
        real = n.hw.installed_matches
        def matches(target, pins):
            return False if target.name.endswith(".partial") else real(target, pins)
        with patch.object(n.hw, "installed_matches", side_effect=matches):
            with self.assertRaises(ValueError):
                n.apply(None, lambda: None, self.root, self.backup)
        self.assertFalse(self.backup.exists())
        self.assertFalse(self.backup.with_name(self.backup.name + ".partial").exists())
        self.assertTrue(real(self.target, n.BEFORE))

    def test_restore_refuses_edits_after_install(self):
        n.apply(None, lambda: None, self.root, self.backup)
        (self.target / "ingest.py").write_bytes(b"# edited\n")
        with self.assertRaises(ValueError):
            n.restore(None, self.root, self.backup)


class Wiring(unittest.TestCase):
    def test_release_first_routed_and_packaged(self):
        src = open(manager.__file__).read()
        self.assertLess(src.index("return NANIT_INGEST_ADVANCED_RELEASE"), src.index("return VERITAS_NANIT_ADVANCED_RELEASE"))
        self.assertEqual(src.count('"/nanit-ingest-apply", "/nanit-ingest-rollback", "/veritas-nanit-apply"'), 2)
        docker = (Path(manager.__file__).parent / "Dockerfile").read_text()
        self.assertIn("COPY nanit_ingest_payload/ /nanit_ingest_payload/", docker)
        self.assertIn("COPY nanit_ingest_install.py /nanit_ingest_install.py", docker)

    def test_other_rollbacks_blocked_while_installed(self):
        with patch.object(manager, "nanit_ingest_phase", return_value="installed"):
            with self.assertRaises(manager.BridgeError):
                manager.require_current_advanced_action("/veritas-nanit-rollback")


if __name__ == "__main__":
    unittest.main()
