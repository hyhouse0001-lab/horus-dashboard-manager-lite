"""PROJECT STABILIZATION A/A2/B installer: synthetic config tree, actual pinned bytes.

The predecessor is produced by the real VELOCITY installer (as in production), then the
stabilization release is staged, verified, and rolled back to exact bytes.
"""
import base64
import pathlib
import tempfile
import unittest
from unittest.mock import patch

from test_sentinel_install import pinned_source
import test_promotion_test_install as velocity_test
import stabilization_install as s
import manager


def fetch(path, ref):
    raw = pinned_source(ref, path)
    return {"encoding": "base64", "content": base64.b64encode(raw).decode(), "sha": s.hw.blob(raw)}


class StabilizationInstall(velocity_test.PromotionInstall):
    def setUp(self):
        super().setUp()
        velocity_test.p.apply(velocity_test.fetch, None, lambda: None, self.root, self.backup)   # production predecessor
        self.assertTrue(velocity_test.p.matches(self.targets, s.BEFORE))
        self.sbackup = self.root / "stab-backup"
        self.nursery = self.root / s.NURSERY
        self.sjournal = None
        def install(*args, **kw):
            self.sjournal = "synthetic-stab-journal"
            return self.sjournal
        def restore(*args):
            self.sjournal = None
        entry = {"before": s.PRIOR["sha256"], "old": "prior"}
        for obj, attr, kw in ((s, "layout", {"return_value": (self.cfg, self.targets, self.nursery, self.sbackup)}),
                              (s, "frontend_journal", {"side_effect": lambda: self.sjournal}),
                              (s.prior_frontend, "phase", {"return_value": "installed"}),
                              (s.assets, "pending", {"return_value": []}),
                              (s.assets, "plan", {"return_value": [entry]}),
                              (s.assets, "same", {"return_value": True}),
                              (s.assets, "desired", {"return_value": "prior"}),
                              (s.assets, "install", {"side_effect": install}),
                              (s.assets, "verify", {"return_value": None}),
                              (s.assets, "finish", {"return_value": None}),
                              (s.assets, "restore", {"side_effect": restore}),
                              (s.assets, "check_restore", {"return_value": None})):
            m = patch.object(obj, attr, **kw)
            m.start()
            self.addCleanup(m.stop)

    # Inherited VELOCITY tests run in their own module, not under these patches.
    locals().update({n: None for n in dir(velocity_test.PromotionInstall) if n.startswith("test_")})

    def test_stage_then_restore_exact_bytes_and_config(self):
        before = self.cfg.read_bytes()
        self.assertEqual(s.phase(None, self.root, self.sbackup), "new")
        msg = s.apply(fetch, None, lambda: None, self.root, self.sbackup)
        self.assertIn("No client was authorized", msg)
        self.assertEqual(s.phase(None, self.root, self.sbackup), "installed")
        self.assertTrue(s._matches(self.targets, s.AFTER))
        self.assertTrue(s.hw.installed_matches(self.nursery, s.NURSERY_FILES))
        self.assertEqual(self.cfg.read_bytes(), before.rstrip(b"\n") + b"\n\nhorus_nursery:\n")
        self.assertEqual(self.sjournal, "synthetic-stab-journal")
        s.restore(None, self.root, self.sbackup)
        self.assertEqual(s.phase(None, self.root, self.sbackup), "rolled_back")
        self.assertTrue(s._matches(self.targets, s.BEFORE))
        self.assertFalse(self.nursery.exists())
        self.assertEqual(self.cfg.read_bytes(), before)
        self.assertIsNone(self.sjournal)

    def test_core_check_failure_restores_everything(self):
        before = self.cfg.read_bytes()
        def fail():
            raise ValueError("synthetic configuration failure")
        with self.assertRaises(ValueError):
            s.apply(fetch, None, fail, self.root, self.sbackup)
        self.assertTrue(s._matches(self.targets, s.BEFORE))
        self.assertFalse(self.nursery.exists())
        self.assertEqual(self.cfg.read_bytes(), before)
        self.assertIsNone(self.sjournal, "frontend never installed")

    def test_frontend_failure_restores_everything(self):
        before = self.cfg.read_bytes()
        with patch.object(s.assets, "verify", side_effect=s.assets.AssetError("synthetic hash mismatch")):
            with self.assertRaises(s.assets.AssetError):
                s.apply(fetch, None, lambda: None, self.root, self.sbackup)
        self.assertTrue(s._matches(self.targets, s.BEFORE))
        self.assertEqual(self.cfg.read_bytes(), before)
        self.assertFalse(self.nursery.exists())

    def test_bad_download_writes_nothing(self):
        with self.assertRaises(ValueError):
            s.apply(lambda path, ref: {"encoding": "base64", "sha": "bad", "content": ""}, None, lambda: None, self.root, self.sbackup)
        self.assertFalse(self.sbackup.exists())
        self.assertFalse(self.nursery.exists())

    def test_wrong_predecessor_refused(self):
        (self.targets[s.v.BACKGROUND] / "services.yaml").write_bytes(b"edited\n")
        self.assertNotEqual(s.phase(None, self.root, self.sbackup), "new")
        with self.assertRaises(ValueError):
            s.apply(fetch, None, lambda: None, self.root, self.sbackup)

    def test_existing_nursery_key_refused(self):
        self.cfg.write_bytes(self.cfg.read_bytes() + b"horus_nursery:\n")
        self.assertNotEqual(s.phase(None, self.root, self.sbackup), "new")

    def test_rollback_preserves_owner_config_edits(self):
        s.apply(fetch, None, lambda: None, self.root, self.sbackup)
        self.cfg.write_bytes(self.cfg.read_bytes() + b"owner_added: true\n")
        with self.assertRaises(ValueError):
            s.restore(None, self.root, self.sbackup)
        self.assertTrue(s._matches(self.targets, s.AFTER), "nothing changed on refusal")

    def test_pins_match_fixtures_and_versions(self):
        for d, pins in s.CHANGED.items():
            for name, pin in pins.items():
                raw = pinned_source(s.REF, s.SOURCES[d] + name)
                self.assertEqual((s.hw.blob(raw), len(raw)), pin, d + "/" + name)
        self.assertEqual(pinned_source(s.REF, s.NURSERY_SOURCE + "configuration.fragment.yaml"), s.FRAGMENT)
        self.assertEqual(s.ASSET["files"][0]["sha256"], "31a0828ea8e02c9e2daf4a459c8233e3648bef702e583ef28f161deea712d42c")
        self.assertEqual(s.VERSIONS[s.NURSERY], "1.0.1")
        self.assertIn("transition.py", s.NURSERY_FILES)
        # Final round: every horus_nursery module at REF is pinned and installed (reconcile.py included).
        src = pathlib.Path(__file__).parent / "fixtures" / "sentinel_sources" / s.REF / s.NURSERY_SOURCE
        self.assertEqual(set(s.NURSERY_FILES), {f.name for f in src.iterdir()} - {"configuration.fragment.yaml"})
        for name, pin in s.NURSERY_FILES.items():
            raw = pinned_source(s.REF, s.NURSERY_SOURCE + name)
            self.assertEqual((s.hw.blob(raw), len(raw)), pin, name)

    def test_awake_automation_snapshot_then_restored_on_rollback(self):
        from test_nursery_authority import FakeHA, ORIGINAL
        ha = FakeHA()
        msg = s.apply(fetch, None, lambda: None, self.root, self.sbackup, api=ha, automation=ORIGINAL)
        self.assertIn("Awake automation: recorded", msg)
        self.assertEqual(ha.posts, [], "apply never changes the automation")
        self.assertEqual(s.nursery_authority.complete(ha, self.sbackup), "migrated")
        self.assertEqual(s.nursery_authority._config(ha(s.nursery_authority.PATH)), s.nursery_authority.helper_only(ORIGINAL))
        s.restore(None, self.root, self.sbackup, api=ha)
        self.assertEqual(s.nursery_authority._config(ha(s.nursery_authority.PATH)), ORIGINAL)
        self.assertEqual(s.phase(None, self.root, self.sbackup), "rolled_back")

    def test_rollback_refuses_if_automation_edited_and_changes_nothing(self):
        from test_nursery_authority import FakeHA, ORIGINAL
        ha = FakeHA()
        s.apply(fetch, None, lambda: None, self.root, self.sbackup, api=ha, automation=ORIGINAL)
        s.nursery_authority.complete(ha, self.sbackup)
        ha.config["alias"] = "owner edit"
        with self.assertRaises(ValueError):
            s.restore(None, self.root, self.sbackup, api=ha)
        self.assertTrue(s._matches(self.targets, s.AFTER), "nothing rolled back when the automation is ambiguous")


if __name__ == "__main__":
    unittest.main()


class ManagerWiring(unittest.TestCase):
    def test_offered_first_and_guards_older_rollbacks(self):
        with patch.object(manager, "stabilization_phase", return_value="new"):
            self.assertIs(manager.current_advanced_release(), manager.STABILIZATION_ADVANCED_RELEASE)
        with patch.object(manager, "stabilization_phase", return_value="installed"):
            with self.assertRaises(manager.BridgeError):
                manager.require_current_advanced_action("/nursery-no-tv-rollback")
            manager.require_current_advanced_action("/stabilization-rollback")
        self.assertIn('action="stabilization-apply"', manager.stabilization_card())
        self.assertIn("confirmation", manager.stabilization_card())
