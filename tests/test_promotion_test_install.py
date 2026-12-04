"""Synthetic configuration tree, actual pinned native upgrade/rollback bytes."""
import base64
import pathlib
import tempfile
import unittest
from unittest.mock import patch

from test_sentinel_install import pinned_source, PREDECESSOR_REF
import promotion_test_install as p
import manager

def fetch(path, ref):
    if ref == p.REF and path.rsplit("/", 1)[-1] in ("veritas.py", "services.yaml") or ref == p.REF and "/horus_background/" in path:
        ref = "3b6cc4f215975c84ca2534e9aa7bf38e09bf93fe"
    raw = pinned_source(ref, path)
    return {"encoding": "base64", "content": base64.b64encode(raw).decode(), "sha": p.hw.blob(raw)}

class PromotionInstall(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name)
        self.backup = self.root / "backup"
        self.cfg = self.root / "configuration.yaml"
        self.cfg.write_text("horus_blink_recovery:\nhorus_nanit_motion:\n")
        self.targets = {d: self.root / d for d in p.BEFORE}
        for d, pins in p.BEFORE.items():
            self.targets[d].mkdir()
            for name, pin in pins.items():
                # The VERITAS release retains the SENTINEL blobs unchanged.
                ref = p.v.REF
                if d == p.hw.BLINK and name not in p.v.BLINK_CHANGED:
                    ref = p.v.sentinel.REF if name in p.v.sentinel.BLINK_CHANGED else PREDECESSOR_REF
                raw = pinned_source(ref, p.SOURCES[d] + name)
                self.assertEqual((p.hw.blob(raw), len(raw)), pin)
                (self.targets[d] / name).write_bytes(raw)
        self.journal = None
        def install_frontend(*args):
            self.journal = "synthetic-velocity-journal"
            return self.journal
        def restore_frontend(*args):
            self.journal = None
        for obj, attr, side in ((p, "frontend_backup", lambda resource: self.journal), (p, "frontend_install", install_frontend), (p.assets, "restore", restore_frontend), (p.assets, "check_restore", lambda *args: None)):
            m = patch.object(obj, attr, side_effect=side)
            m.start()
            self.addCleanup(m.stop)
        for obj, attr, value in ((p, "layout", (self.cfg, self.targets, self.backup)),
                                 (p.camui, "effective", ("installed", "synthetic-journal")),
                                 (p.camui, "veritas_native_intact", True)):
            m = patch.object(obj, attr, return_value=value)
            m.start()
            self.addCleanup(m.stop)

    def test_stage_then_restore_exact_bytes(self):
        before = self.cfg.read_bytes()
        self.assertEqual(p.phase(None, self.root, self.backup), "new")
        p.apply(fetch, None, lambda: None, self.root, self.backup)
        self.assertEqual(p.phase(None, self.root, self.backup), "installed")
        self.assertTrue(p.snapshot_ok(self.backup))
        self.assertTrue(p.matches(self.targets, p.AFTER))
        self.assertEqual(self.journal, "synthetic-velocity-journal")
        p.restore(None, self.root, self.backup)
        self.assertEqual(p.phase(None, self.root, self.backup), "rolled_back")
        self.assertIsNone(self.journal)
        self.assertTrue(p.matches(self.targets, p.BEFORE))
        self.assertEqual(before, self.cfg.read_bytes())

    def test_validation_failure_restores_both_components(self):
        def fail():
            raise ValueError("synthetic configuration failure")
        with self.assertRaises(ValueError):
            p.apply(fetch, None, fail, self.root, self.backup)
        self.assertTrue(p.matches(self.targets, p.BEFORE))
        self.assertTrue(p.snapshot_ok(self.backup))

    def test_bad_download_no_writes(self):
        with self.assertRaises(ValueError):
            p.apply(lambda path, ref: {"encoding": "base64", "sha": "bad", "content": ""}, None,
                    lambda: None, self.root, self.backup)
        self.assertFalse(self.backup.exists())
        self.assertTrue(p.matches(self.targets, p.BEFORE))

    def test_csrf_forms_and_predecessor_guard(self):
        self.assertIn('name="csrf"', manager.form_button("/promotion-test-start", "Test"))
        with patch.object(manager, "promotion_phase", return_value="installed"):
            self.assertIs(manager.current_advanced_release(), manager.PROMOTION_ADVANCED_RELEASE)
            with self.assertRaises(manager.BridgeError):
                manager.require_current_advanced_action("/camera-presentation-rollback")
