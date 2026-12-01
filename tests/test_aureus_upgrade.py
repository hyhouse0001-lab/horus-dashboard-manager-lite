import base64
import pathlib
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "horus_dashboard_manager"))
import asset_manager as a
import aureus_upgrade as u
import manager


class AureusUpgradeTests(unittest.TestCase):
    """Pinned AUREUS frontend release: exact prior, verified install, no restart, safe rollback."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(patch.stopall)
        p = pathlib.Path(self.temp.name)
        (p / "www/horus").mkdir(parents=True)
        patch.object(a, "ROOT", p / "www/horus").start()
        patch.object(a, "JOURNALS", p / "journals").start()
        patch.object(u, "STATE", p / "aureus.json").start()
        self.prior = b"prior frontend"
        self.new = b"aureus frontend"
        patch.object(u, "PRIOR", a.digest(self.prior)).start()
        patch.object(u, "PRIOR_RESOURCE", {"url": "/local/horus/horus-security-kiosk.js?v=" + a.digest(self.prior)[:16], "type": "module"}).start()
        patch.object(u, "ASSET", {"ref": "7" * 40, "files": [{"path": "horus-security-kiosk.js", "size": len(self.new), "sha256": a.digest(self.new), "register": True}]}).start()
        (p / "www/horus/horus-security-kiosk.js").write_bytes(self.prior)
        self.rows = [{"id": "r1", "url": u.PRIOR_RESOURCE["url"], "type": "module"}]
        self.fetch = Mock(return_value={"type": "file", "encoding": "base64", "content": base64.b64encode(self.new).decode()})
        self.refresh = Mock(return_value=True)
        self.lock = threading.RLock()

    def resource(self, action, **kw):
        if action == "list":
            return [dict(r) for r in self.rows]
        if action == "update":
            self.rows[0] = {"id": kw["resource_id"], "url": kw["url"], "type": kw["res_type"]}
        elif action == "create":
            self.rows.append({"id": "r2", "url": kw["url"], "type": kw["res_type"]})

    def test_pending_only_for_exact_prior_then_verified_complete(self):
        self.assertIs(u.applied(self.resource), False)
        msg = u.approve(self.fetch, self.resource, self.refresh, self.lock)
        self.assertIn("No Core restart required", msg)
        self.assertEqual(a.read("horus-security-kiosk.js"), self.new)
        self.assertEqual(self.rows[0]["url"], "/local/horus/horus-security-kiosk.js?v=" + a.digest(self.new)[:16])
        self.assertIs(u.applied(self.resource), True)
        self.refresh.assert_called_once()
        self.fetch.assert_called_with("home_assistant/www/horus/horus-security-kiosk.js", ref="7" * 40)

    def test_never_restarts_core(self):
        with patch("urllib.request.urlopen") as net:
            u.approve(self.fetch, self.resource, self.refresh, self.lock)
            net.assert_not_called()
        self.assertFalse(hasattr(u, "core_api"))

    def test_refuses_unexpected_prior_without_changes(self):
        a.atomic(a.path("horus-security-kiosk.js"), b"some newer frontend")
        with self.assertRaisesRegex(ValueError, "Expected the exact"):
            u.approve(self.fetch, self.resource, self.refresh, self.lock)
        self.assertEqual(a.read("horus-security-kiosk.js"), b"some newer frontend")
        self.refresh.assert_not_called()
        with self.assertRaises(ValueError):
            u.applied(self.resource)

    def test_integrity_mismatch_changes_nothing(self):
        self.fetch.return_value = {"type": "file", "encoding": "base64", "content": base64.b64encode(b"tampered").decode()}
        with self.assertRaises(ValueError):
            u.approve(self.fetch, self.resource, self.refresh, self.lock)
        self.assertEqual(a.read("horus-security-kiosk.js"), self.prior)
        self.assertEqual(u.status()["phase"], "new")
        self.refresh.assert_not_called()

    def test_repeat_approval_is_idempotent_and_never_reinstalls(self):
        u.approve(self.fetch, self.resource, self.refresh, self.lock)
        calls = self.fetch.call_count
        self.assertIn("already installed", u.approve(self.fetch, self.resource, self.refresh, self.lock))
        self.assertEqual(self.fetch.call_count, calls)
        self.refresh.assert_called_once()

    def test_interrupted_after_journal_completion_is_reported_installed_and_rollback_works(self):
        backup = a.install(u.ASSET, a.digest(a.canonical(a.plan(u.ASSET, self.resource))), self.fetch, self.resource, {"operation": "aureus_frontend"})
        a.finish(backup)
        u.save({"phase": "preparing"})            # crash before the final state write
        self.assertEqual(u.effective(self.resource), ("installed", backup))
        self.assertIs(u.applied(self.resource), True)
        self.assertIn("already installed", u.approve(self.fetch, self.resource, self.refresh, self.lock))
        self.assertEqual(u.status()["phase"], "installed")
        self.assertIn("restored", u.rollback(self.resource))
        self.assertEqual(a.read("horus-security-kiosk.js"), self.prior)

    def test_interrupted_with_pending_journal_reports_recovering_and_refuses(self):
        name = a.secrets.token_hex(16)
        a.save(name, {"status": "pending", "entries": [], "context": {}})
        u.save({"phase": "preparing"})
        self.assertEqual(u.effective(self.resource)[0], "recovering")
        with self.assertRaises(ValueError):
            u.applied(self.resource)
        with self.assertRaisesRegex(ValueError, "Recover assets"):
            u.approve(self.fetch, self.resource, self.refresh, self.lock)

    def test_interrupted_before_any_write_returns_to_new(self):
        u.save({"phase": "preparing"})
        self.assertEqual(u.effective(self.resource)[0], "new")
        self.assertIs(u.applied(self.resource), False)
        self.assertIn("verified", u.approve(self.fetch, self.resource, self.refresh, self.lock))

    def test_failure_after_install_restores_prior(self):
        with patch.object(a, "finish", side_effect=OSError("disk")):
            with self.assertRaisesRegex(ValueError, "previous Continuous Camera asset restored"):
                u.approve(self.fetch, self.resource, self.refresh, self.lock)
        self.assertEqual(a.read("horus-security-kiosk.js"), self.prior)
        self.assertEqual(self.rows[0]["url"], u.PRIOR_RESOURCE["url"])
        self.assertEqual(u.status()["phase"], "new")
        self.refresh.assert_not_called()

    def test_rollback_restores_prior_asset_and_resource(self):
        u.approve(self.fetch, self.resource, self.refresh, self.lock)
        self.assertIn("restored", u.rollback(self.resource))
        self.assertEqual(a.read("horus-security-kiosk.js"), self.prior)
        self.assertEqual(self.rows[0]["url"], u.PRIOR_RESOURCE["url"])
        self.assertEqual(u.status()["phase"], "rolled_back")
        self.assertIs(u.applied(self.resource), False)
        with self.assertRaises(ValueError):
            u.rollback(self.resource)

    def test_rollback_refuses_when_asset_changed_after_install(self):
        u.approve(self.fetch, self.resource, self.refresh, self.lock)
        a.atomic(a.path("horus-security-kiosk.js"), b"edited later")
        with self.assertRaises(ValueError):
            u.rollback(self.resource)
        self.assertEqual(a.read("horus-security-kiosk.js"), b"edited later")

    def test_unconfirmed_kiosk_refresh_is_reported_not_hidden(self):
        self.refresh.return_value = False
        self.assertIn("unconfirmed", u.approve(self.fetch, self.resource, self.refresh, self.lock))

    def test_refuses_until_continuous_camera_verified(self):
        for value in (False, None):
            with self.assertRaisesRegex(ValueError, "Continuous Camera Intelligence must be verified"):
                u.approve(self.fetch, self.resource, self.refresh, self.lock, lambda: value)
        self.assertEqual(a.read("horus-security-kiosk.js"), self.prior)
        self.assertEqual(u.status()["phase"], "new")
        self.fetch.assert_not_called()

    def test_manager_publishes_exactly_one_release_with_pinned_asset(self):
        release = manager.ACTIVE_ADVANCED_RELEASE
        self.assertEqual(release["actions"], ("/aureus-apply",))
        for action in ("/camera-continuity-apply", "/camera-continuity-resume", "/camera-continuity-rollback"):
            self.assertNotIn(action, manager.ARCHIVED_ADVANCED_ACTIONS)
        self.assertTrue(release["id"].startswith("aureus-frontend-1.0.4@"))
        self.assertNotIn("/aureus-apply", manager.ARCHIVED_ADVANCED_ACTIONS)
        with patch.object(manager, "aureus_prerequisite", return_value=True):
            self.assertIn("No Home Assistant restart", release["render"]())
            self.assertIn('action="aureus-apply"', release["render"]())

    def test_unfinished_continuous_camera_keeps_its_controls_and_hides_aureus_apply(self):
        with patch.object(manager, "aureus_prerequisite", return_value=False), patch.object(manager.camera_continuity_workflow, "status", return_value={"phase": "restart_requested"}):
            card = manager.ACTIVE_ADVANCED_RELEASE["render"]()
            self.assertIn('action="camera-continuity-resume"', card)
            self.assertIn('action="camera-continuity-rollback"', card)
            self.assertNotIn('action="aureus-apply"', card)
            self.assertIs(manager.ACTIVE_ADVANCED_RELEASE["applied"](), False)
            manager.require_current_advanced_action("/camera-continuity-resume")


class AureusAdvancedSlotTests(unittest.TestCase):
    def test_pending_release_shows_one_card_then_disappears_after_verified_receipt(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(manager, "ADVANCED_RECEIPTS_PATH", str(pathlib.Path(folder) / "r.json")):
            with patch.object(u, "applied", return_value=False), patch.object(u, "effective", return_value=("new", None)), patch.object(manager, "aureus_prerequisite", return_value=True):
                markup = manager.advanced_install_markup()
                self.assertEqual(markup.count("<form"), 1)
                self.assertIn('action="aureus-apply"', markup)
                manager.require_current_advanced_action("/aureus-apply")
            with patch.object(u, "applied", return_value=True), patch.object(u, "effective", return_value=("installed", "b")), patch.object(manager, "aureus_prerequisite", return_value=True):
                self.assertIn("No pending updates", manager.advanced_install_markup())
            with patch.object(u, "applied", return_value=False), patch.object(u, "effective", return_value=("new", None)), patch.object(manager, "aureus_prerequisite", return_value=True):
                self.assertIn("No pending updates", manager.advanced_install_markup())
                with self.assertRaises(manager.BridgeError):
                    manager.require_current_advanced_action("/aureus-apply")

    def test_uncertain_state_never_offers_approval(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(manager, "ADVANCED_RECEIPTS_PATH", str(pathlib.Path(folder) / "r.json")):
            with patch.object(u, "effective", side_effect=ValueError("inspect")), patch.object(manager, "aureus_prerequisite", return_value=True):
                self.assertIn("status unavailable", manager.advanced_install_markup())
                self.assertNotIn("<form", manager.advanced_install_markup())


class AureusLifecycleTests(unittest.TestCase):
    def test_installed_aureus_does_not_depend_on_original_continuity_fingerprint(self):
        # After AUREUS replaces the Continuous Camera asset, the old fingerprint no longer verifies.
        with patch.object(u, "status", return_value={"phase": "installed"}), patch.object(u, "effective", return_value=("installed", "b")), patch.object(u, "applied", return_value=True), \
             patch.object(manager, "camera_continuity_applied", side_effect=AssertionError("must not be consulted")), \
             patch.object(manager, "aureus_prerequisite", return_value=False):
            self.assertIs(manager.aureus_applied(), True)
            self.assertNotIn("camera-continuity", manager.aureus_card())

    def test_prerequisite_uses_continuity_transaction_not_asset_fingerprint(self):
        with patch.object(manager.camera_continuity_workflow, "status", return_value={"phase": "installed"}), \
             patch.object(manager.camera_continuity_workflow, "version_ready", return_value=True), \
             patch.object(manager.assets, "verify", side_effect=AssertionError("fingerprint must not be required")):
            self.assertIs(manager.aureus_prerequisite(), True)
        with patch.object(manager.camera_continuity_workflow, "status", return_value={"phase": "restart_requested"}):
            self.assertIs(manager.aureus_prerequisite(), False)


class AureusPinTests(unittest.TestCase):
    def test_pin_shape(self):
        a.manifest(u.ASSET)
        self.assertRegex(u.ASSET["ref"], r"^[0-9a-f]{40}$")
        self.assertEqual(u.PRIOR, "edbae3cced719f1fac7c9977dd6105ea6b6d6be97bdd823da9db007ca4bbcd00")
        self.assertEqual(u.ASSET["files"][0]["path"], "horus-security-kiosk.js")
        self.assertTrue(u.ASSET["files"][0]["register"])


if __name__ == "__main__":
    unittest.main()
