import base64
import pathlib
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "horus_dashboard_manager"))
import asset_manager as a
import manual_gallery_upgrade as u
import manager

class ManualGalleryTransactionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(patch.stopall)
        p = pathlib.Path(self.temp.name)
        (p / "www/horus").mkdir(parents=True)
        patch.object(a, "ROOT", p / "www/horus").start()
        patch.object(a, "JOURNALS", p / "journals").start()
        self.prior, self.new = b"verified guardian", b"manual gallery frontend"
        patch.object(u, "PRIOR", a.digest(self.prior)).start()
        patch.object(u, "PRIOR_RESOURCE", {"url": "/local/horus/horus-security-kiosk.js?v=" + a.digest(self.prior)[:16], "type": "module"}).start()
        patch.object(u, "ASSET", {"ref": "8"*40, "files": [{"path": "horus-security-kiosk.js", "size": len(self.new), "sha256": a.digest(self.new), "register": True}]}).start()
        a.atomic(a.path("horus-security-kiosk.js"), self.prior)
        self.rows = [{"id": "r1", **u.PRIOR_RESOURCE}]
        self.fetch = Mock(return_value={"type": "file", "encoding": "base64", "content": base64.b64encode(self.new).decode()})
        self.refresh = Mock(return_value=True)
        self.lock = threading.RLock()

    def resource(self, action, **kw):
        if action == "list":
            return [dict(r) for r in self.rows]
        if action == "update":
            self.rows[0] = {"id": kw["resource_id"], "url": kw["url"], "type": kw["res_type"]}

    def apply(self, verified=True):
        return u.approve(self.fetch, self.resource, self.refresh, self.lock, lambda: verified)

    def test_predecessor_gate_and_verified_install_rollback(self):
        with self.assertRaises(ValueError):
            self.apply(False)
        self.fetch.assert_not_called()
        self.assertIn("No Core restart", self.apply())
        self.assertTrue(u.applied(self.resource))
        self.assertEqual(a.read("horus-security-kiosk.js"), self.new)
        self.assertIn("already verified", self.apply())
        self.refresh.assert_called_once()
        self.assertIn("restored", u.rollback(self.resource))
        self.assertEqual(a.read("horus-security-kiosk.js"), self.prior)
        self.assertEqual(self.rows[0]["url"], u.PRIOR_RESOURCE["url"])
        self.assertFalse(u.applied(self.resource))

    def test_unexpected_prior_and_wrong_hash_refuse(self):
        a.atomic(a.path("horus-security-kiosk.js"), b"wrong predecessor")
        with self.assertRaises(ValueError):
            self.apply()
        self.fetch.assert_not_called()
        a.atomic(a.path("horus-security-kiosk.js"), self.prior)
        self.fetch.return_value = {"type":"file","encoding":"base64","content":base64.b64encode(b"wrong").decode()}
        with self.assertRaises(ValueError):
            self.apply()
        self.assertEqual(a.read("horus-security-kiosk.js"), self.prior)

    def test_pending_journal_requires_recovery(self):
        backup = a.install(u.ASSET, a.digest(a.canonical(a.plan(u.ASSET,self.resource))),self.fetch,self.resource,{"operation":u.OPERATION})
        self.assertEqual(u.effective(self.resource)[0],"recovering")
        with self.assertRaises(ValueError):
            self.apply()
        a.finish(backup)
        self.assertEqual(u.effective(self.resource),("installed",backup))
        u.rollback(self.resource)

    def test_failure_after_swap_restores_predecessor(self):
        with patch.object(a,"finish",side_effect=OSError("disk")):
            with self.assertRaisesRegex(ValueError,"predecessor restored"):
                self.apply()
        self.assertEqual(a.read("horus-security-kiosk.js"),self.prior)
        self.refresh.assert_not_called()

    def test_candidate_bytes_without_journal_never_accepted(self):
        a.atomic(a.path("horus-security-kiosk.js"),self.new)
        self.rows[0]["url"]="/local/horus/horus-security-kiosk.js?v="+a.digest(self.new)[:16]
        with self.assertRaises(ValueError):
            u.applied(self.resource)

class ManualGallerySelectionTests(unittest.TestCase):
    def test_predecessor_and_single_advanced_card(self):
        with patch.object(manager.aureus_upgrade,"status",return_value={"phase":"installed"}), patch.object(manager,"manual_gallery_phase",return_value="new"), patch.object(manager,"manual_gallery_prerequisite",return_value=True):
            self.assertIs(manager.current_advanced_release(),manager.MANUAL_GALLERY_ADVANCED_RELEASE)
            self.assertIn('action="manual-gallery-apply"',manager.manual_gallery_card())
            self.assertIn('action="manual-gallery-rollback"',manager.form_button("/manual-gallery-rollback","Rollback"))
            with self.assertRaises(manager.BridgeError):
                manager.require_current_advanced_action("/guardian-camera-apply")
        with patch.object(manager.aureus_upgrade,"status",return_value={"phase":"installed"}), patch.object(manager,"manual_gallery_phase",return_value="installed"):
            self.assertIs(manager.current_advanced_release(),manager.MANUAL_GALLERY_ADVANCED_RELEASE)
    def test_receipt_does_not_hide_rolled_back_guardian(self):
        with tempfile.TemporaryDirectory() as folder:
            p=pathlib.Path(folder)/"receipts.json"
            p.write_text('{"'+u.RELEASE_ID+'":{"verified_at":"prior"}}')
            with patch.object(manager,"ADVANCED_RECEIPTS_PATH",str(p)), patch.object(manager,"current_advanced_release",return_value=manager.MANUAL_GALLERY_ADVANCED_RELEASE), patch.object(u,"applied",return_value=False), patch.object(manager.nanit_watchdog_frontend,"applied",return_value=False), patch.object(manager.gallery_ready_upgrade,"applied",return_value=False):
                self.assertEqual(manager.advanced_release_state(),"pending")

    def test_verified_native_successor_preserves_manual_gallery(self):
        with patch.object(u,"effective",return_value=("waiting",None)), patch.object(u,"applied",return_value=False), patch.object(manager.nanit_watchdog_frontend,"applied",return_value=True):
            self.assertEqual(manager.manual_gallery_phase(),"installed")
            self.assertTrue(manager.manual_gallery_applied())

    def test_gallery_readiness_successor_preserves_manual_gallery(self):
        with patch.object(u,"effective",return_value=("waiting",None)), patch.object(u,"applied",return_value=False), patch.object(manager.nanit_watchdog_frontend,"applied",return_value=False), patch.object(manager.gallery_ready_upgrade,"applied",return_value=True):
            self.assertEqual(manager.manual_gallery_phase(),"installed")
            self.assertTrue(manager.manual_gallery_applied())
