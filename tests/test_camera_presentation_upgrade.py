"""Camera presentation (camui.1) frontend-only successor of PROJECT VERITAS.

Synthetic transaction tests run everywhere. The real-pin upgrade/rollback test runs the
exact VERITAS and camui.1 bytes from a HORUS HOME OS checkout (HORUS_HOME_OS_CHECKOUT);
without it, it is reported as skipped, never as passed.
"""
import base64
import hashlib
import os
import pathlib
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "horus_dashboard_manager"))
os.environ.setdefault("GITHUB_TOKEN", "")
import asset_manager as a
import camera_presentation_upgrade as u
import veritas_install as veritas
import manager


class Harness(unittest.TestCase):
    prior = b"veritas.1 frontend"
    new = b"veritas.1-dotonly.1-camui.1 frontend"
    pin = True

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(patch.stopall)
        p = pathlib.Path(self.temp.name)
        (p / "www/horus").mkdir(parents=True)
        patch.object(a, "ROOT", p / "www/horus").start()
        patch.object(a, "JOURNALS", p / "journals").start()
        if self.pin:
            patch.object(u, "PRIOR", a.digest(self.prior)).start()
            patch.object(u, "PRIOR_RESOURCE", {"url": "/local/horus/horus-security-kiosk.js?v=" + a.digest(self.prior)[:16], "type": "module"}).start()
            patch.object(u, "ASSET", {"ref": "c" * 40, "files": [{"path": "horus-security-kiosk.js", "size": len(self.new), "sha256": a.digest(self.new), "register": True}]}).start()
        a.atomic(a.path("horus-security-kiosk.js"), self.prior)
        self.rows = [{"id": "r1", **u.PRIOR_RESOURCE}]
        self.fetch = Mock(side_effect=lambda path, ref: {"type": "file", "encoding": "base64", "content": base64.b64encode(self.new).decode()})
        self.refresh = Mock(return_value=True)
        self.lock = threading.RLock()

    def resource(self, action, **kw):
        if action == "list":
            return [dict(r) for r in self.rows]
        if action == "update":
            self.rows[0] = {"id": kw["resource_id"], "url": kw["url"], "type": kw["res_type"]}

    def apply(self, verified=True):
        return u.approve(self.fetch, self.resource, self.refresh, self.lock, lambda: verified)


class Transaction(Harness):
    def test_predecessor_gate_install_and_exact_rollback(self):
        with self.assertRaises(ValueError):
            self.apply(False)
        self.fetch.assert_not_called()
        self.assertEqual(u.effective(self.resource)[0], "new")
        self.assertIn("No Core restart", self.apply())
        self.assertTrue(u.applied(self.resource))
        self.assertEqual(a.read("horus-security-kiosk.js"), self.new)
        self.assertEqual(self.rows[0]["url"], "/local/horus/horus-security-kiosk.js?v=" + a.digest(self.new)[:16])
        self.assertIn("already verified", self.apply())
        self.refresh.assert_called_once()
        self.assertIn("VERITAS frontend restored", u.rollback(self.resource))
        self.assertEqual(a.read("horus-security-kiosk.js"), self.prior)
        self.assertEqual(self.rows[0]["url"], u.PRIOR_RESOURCE["url"])
        self.assertFalse(u.applied(self.resource))
        with self.assertRaises(ValueError):
            u.rollback(self.resource)
        # Re-apply after rollback works (upgrade -> rollback -> upgrade).
        self.apply()
        self.assertTrue(u.applied(self.resource))

    def test_wrong_predecessor_and_wrong_candidate_refuse_without_writes(self):
        a.atomic(a.path("horus-security-kiosk.js"), b"reflow.1 frontend")
        self.assertEqual(u.effective(self.resource)[0], "waiting")
        with self.assertRaises(ValueError):
            self.apply()
        self.fetch.assert_not_called()
        a.atomic(a.path("horus-security-kiosk.js"), self.prior)
        self.fetch.side_effect = lambda path, ref: {"type": "file", "encoding": "base64", "content": base64.b64encode(b"tampered").decode()}
        with self.assertRaises(ValueError):
            self.apply()
        self.assertEqual(a.read("horus-security-kiosk.js"), self.prior)
        self.assertEqual(self.rows[0]["url"], u.PRIOR_RESOURCE["url"])

    def test_pending_journal_blocks_apply(self):
        journal = a.install(u.ASSET, a.digest(a.canonical(a.plan(u.ASSET, self.resource))), self.fetch, self.resource, {"operation": u.OPERATION})
        self.assertEqual(u.effective(self.resource)[0], "recovering")
        with self.assertRaises(ValueError):
            self.apply()
        with self.assertRaises(ValueError):
            u.applied(self.resource)
        a.finish(journal)
        self.assertEqual(u.effective(self.resource), ("installed", journal))

    def test_failure_after_swap_restores_veritas_frontend(self):
        with patch.object(a, "finish", side_effect=OSError("disk")):
            with self.assertRaisesRegex(ValueError, "VERITAS frontend restored"):
                self.apply()
        self.assertEqual(a.read("horus-security-kiosk.js"), self.prior)
        self.assertEqual(self.rows[0]["url"], u.PRIOR_RESOURCE["url"])
        self.refresh.assert_not_called()

    def test_candidate_bytes_without_journal_never_accepted(self):
        a.atomic(a.path("horus-security-kiosk.js"), self.new)
        self.rows[0]["url"] = "/local/horus/horus-security-kiosk.js?v=" + a.digest(self.new)[:16]
        with self.assertRaises(ValueError):
            u.applied(self.resource)

    def test_other_operation_journal_is_not_ours(self):
        a.install(u.ASSET, a.digest(a.canonical(a.plan(u.ASSET, self.resource))), self.fetch, self.resource, {"operation": "something_else"})
        for path in a.JOURNALS.glob("*.json"):
            a.finish(path.stem)
        with self.assertRaises(ValueError):
            u.effective(self.resource)


class Pins(unittest.TestCase):
    def test_predecessor_is_the_installed_veritas_frontend(self):
        self.assertEqual(u.PRIOR, veritas.ASSET["files"][0]["sha256"])
        self.assertEqual(u.PRIOR, "9bf91f4e66802132ac2c16c617d17cadfd1966be6047fb495cb538d1b8fe5a93")
        f = u.ASSET["files"][0]
        self.assertEqual((f["path"], f["register"]), ("horus-security-kiosk.js", True))
        self.assertRegex(u.ASSET["ref"], r"^[0-9a-f]{40}$")
        self.assertRegex(f["sha256"], r"^[0-9a-f]{64}$")
        self.assertNotEqual(f["sha256"], u.PRIOR)
        self.assertTrue(u.RELEASE_ID.endswith(u.ASSET["ref"]))

    def test_manifest_version_and_dockerfile(self):
        root = pathlib.Path(__file__).resolve().parents[1] / "horus_dashboard_manager"
        self.assertIn("version: 0.3.100", (root / "config.yaml").read_text())
        self.assertIn("COPY camera_presentation_upgrade.py /camera_presentation_upgrade.py", (root / "Dockerfile").read_text())


CHECKOUT = os.environ.get("HORUS_HOME_OS_CHECKOUT")


@unittest.skipUnless(CHECKOUT, "set HORUS_HOME_OS_CHECKOUT to verify real pins")
class RealPins(Harness):
    """Exact VERITAS -> camui.1 -> VERITAS bytes from the pinned Home OS commits."""
    pin = False

    @staticmethod
    def show(ref):
        return subprocess.check_output(["git", "-C", CHECKOUT, "show", ref + ":home_assistant/www/horus/horus-security-kiosk.js"])

    def setUp(self):
        self.prior = self.show(veritas.REF)
        self.new = self.show(u.ASSET["ref"])
        super().setUp()

    def test_real_upgrade_and_byte_exact_rollback(self):
        f = u.ASSET["files"][0]
        self.assertEqual(hashlib.sha256(self.prior).hexdigest(), u.PRIOR)
        self.assertEqual((len(self.new), hashlib.sha256(self.new).hexdigest()), (f["size"], f["sha256"]))
        self.assertIn(b'-veritas.1-dotonly.1-camui.1";', self.new)
        self.apply()
        self.assertEqual(a.read("horus-security-kiosk.js"), self.new)
        u.rollback(self.resource)
        self.assertEqual(a.read("horus-security-kiosk.js"), self.prior)


class ManagerSelection(unittest.TestCase):
    def test_card_selected_only_on_exact_veritas(self):
        with patch.object(manager, "camera_presentation_phase", return_value="new"), patch.object(manager, "veritas_phase", return_value="installed"), \
                patch.object(manager, "camera_presentation_prerequisite", return_value=True):
            self.assertIs(manager.current_advanced_release(), manager.CAMERA_PRESENTATION_ADVANCED_RELEASE)
            self.assertFalse(manager.camera_presentation_applied())
            card = manager.camera_presentation_card()
            self.assertIn('action="camera-presentation-apply"', card)
            self.assertIn("No native files", card.replace("no native files", "No native files"))
        for vphase in ("new", "recovery_required", "unverified", "waiting"):
            with patch.object(manager, "camera_presentation_phase", return_value="new"), patch.object(manager, "veritas_phase", return_value=vphase):
                self.assertIsNot(manager.current_advanced_release(), manager.CAMERA_PRESENTATION_ADVANCED_RELEASE, vphase)
        with patch.object(manager, "camera_presentation_phase", return_value="installed"):
            self.assertIs(manager.current_advanced_release(), manager.CAMERA_PRESENTATION_ADVANCED_RELEASE)
            self.assertTrue(manager.camera_presentation_applied())
        with patch.object(manager, "camera_presentation_phase", return_value="new"), patch.object(manager, "camera_presentation_prerequisite", return_value=False):
            with self.assertRaises(ValueError):
                manager.camera_presentation_applied()

    def test_veritas_reported_superseded_only_with_intact_native(self):
        with patch.object(manager.veritas_install, "phase", return_value="recovery_required"), \
                patch.object(manager, "camera_presentation_phase", return_value="installed"):
            with patch.object(manager.camera_presentation_upgrade, "veritas_native_intact", return_value=True):
                self.assertEqual(manager.veritas_phase(), "superseded")
                self.assertTrue(manager.veritas_applicable())
            with patch.object(manager.camera_presentation_upgrade, "veritas_native_intact", return_value=False):
                self.assertEqual(manager.veritas_phase(), "recovery_required")
        with patch.object(manager.veritas_install, "phase", return_value="installed"), \
                patch.object(manager, "camera_presentation_phase", return_value="new"):
            self.assertEqual(manager.veritas_phase(), "installed")

    def test_prerequisite_uses_exact_veritas_phase(self):
        for phase, expected in (("installed", True), ("new", False), ("recovery_required", False)):
            with patch.object(manager.veritas_install, "phase", return_value=phase):
                self.assertIs(manager.camera_presentation_prerequisite(), expected)
        with patch.object(manager.veritas_install, "phase", side_effect=OSError("io")):
            self.assertFalse(manager.camera_presentation_prerequisite())

    def test_actions_are_routable_and_gated(self):
        self.assertIn('action="camera-presentation-rollback"', manager.form_button("/camera-presentation-rollback", "x", danger=True))
        with patch.object(manager, "current_advanced_release", return_value=manager.VERITAS_ADVANCED_RELEASE):
            with self.assertRaises(manager.BridgeError):
                manager.require_current_advanced_action("/camera-presentation-apply")

    def test_veritas_rollback_refused_while_successor_installed(self):
        with patch.object(veritas, "phase", return_value="recovery_required"):
            with self.assertRaises(ValueError):
                veritas.rollback_all(None, threading.RLock())

    def test_veritas_native_intact_is_read_only_and_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertFalse(u.veritas_native_intact(pathlib.Path(tmp) / "missing", pathlib.Path(tmp) / "none"))


from test_veritas_install import Staging as _VeritasStaging, fetch as _veritas_fetch, SOURCES_AVAILABLE
_sentinel_home = _VeritasStaging.sentinel_home


@unittest.skipUnless(SOURCES_AVAILABLE, "pinned sources unavailable")
class VeritasNativeIntact(unittest.TestCase):
    """Exact VERITAS native staging (pinned blobs) is what 'superseded' requires."""
    def test_intact_tracks_real_veritas_native_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, blink, background = _sentinel_home(self, tmp)
            backup = pathlib.Path(tmp) / "veritas.before"
            self.assertFalse(u.veritas_native_intact(root, backup), "SENTINEL 1.4.0 only")
            with patch.object(veritas, "frontend_preflight"):
                veritas.stage(_veritas_fetch, None, root, backup)
            self.assertTrue(u.veritas_native_intact(root, backup))
            (blink / "veritas.py").write_bytes(b"tampered")
            self.assertFalse(u.veritas_native_intact(root, backup), "tampered native file")


del _VeritasStaging  # imported for its fixture builder only; its tests run in their own module


if __name__ == "__main__":
    unittest.main()
