"""VELOCITY refinement: synthetic real asset transaction, pinned predecessor and rollback."""
import base64
from unittest.mock import Mock, patch
from test_camera_presentation_upgrade import Harness
import velocity_hotfix as u
import manager

class Refinement(Harness):
    prior = b"velocity.1 frontend"
    new = b"velocityfix.1 frontend"

    def setUp(self):
        super().setUp()
        self.addCleanup(patch.stopall)
        a = u.assets
        patch.object(u, "PRIOR", a.digest(self.prior)).start()
        patch.object(u, "PRIOR_RESOURCE", {"url": "/local/horus/horus-security-kiosk.js?v=" + a.digest(self.prior)[:16], "type": "module"}).start()
        patch.object(u, "ASSET", {"ref":"f"*40,"files":[{"path":"horus-security-kiosk.js","size":len(self.new),"sha256":a.digest(self.new),"register":True}]}).start()
        patch.object(u, "native_intact", return_value=True).start()
        patch.object(u.prior, "phase", side_effect=lambda *a: "installed" if u.assets.read("horus-security-kiosk.js")==self.prior else "recovery_required").start()

    def test_apply_restore(self):
        self.assertEqual(u.phase(self.resource),"new")
        u.apply(self.fetch,self.resource)
        self.assertEqual(u.phase(self.resource),"installed")
        self.assertEqual(u.assets.read("horus-security-kiosk.js"),self.new)
        u.restore(self.resource)
        self.assertEqual(u.phase(self.resource),"new")
        self.assertEqual(u.assets.read("horus-security-kiosk.js"),self.prior)

    def test_invalid_predecessor(self):
        with patch.object(u.prior,"phase",return_value="waiting"):
            with self.assertRaises(ValueError):
                u.apply(self.fetch,self.resource)
            self.fetch.assert_not_called()

    def test_failed_finish_rolls_back(self):
        with patch.object(u.assets,"finish",side_effect=OSError("disk")):
            with self.assertRaises(OSError):
                u.apply(self.fetch,self.resource)
        self.assertEqual(u.assets.read("horus-security-kiosk.js"),self.prior)
        self.assertEqual(self.rows[0]["url"],u.PRIOR_RESOURCE["url"])

    def test_manager_order(self):
        with patch.object(manager,"velocity_refinement_phase",return_value="installed"):
            self.assertIs(manager.current_advanced_release(),manager.VELOCITY_REFINEMENT_ADVANCED_RELEASE)
            self.assertEqual(manager.promotion_phase(),"installed")
            with self.assertRaises(manager.BridgeError):
                manager.require_current_advanced_action("/promotion-rollback")
        with patch.object(manager,"velocity_refinement_phase",return_value="new"):
            self.assertIs(manager.current_advanced_release(),manager.VELOCITY_REFINEMENT_ADVANCED_RELEASE)
            self.assertFalse(manager.velocity_refinement_applied())
