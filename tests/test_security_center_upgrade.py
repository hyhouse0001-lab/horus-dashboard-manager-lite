"""Synthetic transaction and manager release-order checks for the pinned iPad frontend."""
from unittest.mock import patch
from test_camera_presentation_upgrade import Harness
import security_center_upgrade as u
import manager

class SecurityCenter(Harness):
    prior = b"ipadpolish.1 frontend"
    new = b"seccenter.1 frontend"

    def setUp(self):
        super().setUp()
        a = u.assets
        patch.object(u, "PRIOR", a.digest(self.prior)).start()
        patch.object(u, "PRIOR_RESOURCE", {"url": "/local/horus/horus-security-kiosk.js?v=" + a.digest(self.prior)[:16], "type": "module"}).start()
        patch.object(u, "ASSET", {"ref":"f"*40,"files":[{"path":"horus-security-kiosk.js","size":len(self.new),"sha256":a.digest(self.new),"register":True}]}).start()
        patch.object(u.velocity, "native_intact", return_value=True).start()
        patch.object(u.prior, "phase", side_effect=lambda *a: "installed" if u.assets.read("horus-security-kiosk.js")==self.prior else "recovery_required").start()

    def test_apply_restore(self):
        self.assertEqual(u.phase(self.resource), "new")
        u.apply(self.fetch,self.resource)
        self.assertEqual(u.phase(self.resource), "installed")
        self.assertEqual(u.assets.read("horus-security-kiosk.js"), self.new)
        u.restore(self.resource)
        self.assertEqual(u.phase(self.resource), "new")
        self.assertEqual(u.assets.read("horus-security-kiosk.js"), self.prior)
        self.assertEqual(self.rows[0]["url"],u.PRIOR_RESOURCE["url"])

    def test_unverified_predecessor_refuses(self):
        with patch.object(u.prior, "phase", return_value="waiting"):
            with self.assertRaises(ValueError):
                u.apply(self.fetch,self.resource)
            self.fetch.assert_not_called()

    def test_failure_restores_prior(self):
        with patch.object(u.assets, "finish", side_effect=OSError("disk")):
            with self.assertRaises(OSError):
                u.apply(self.fetch,self.resource)
        self.assertEqual(u.assets.read("horus-security-kiosk.js"), self.prior)
        self.assertEqual(self.rows[0]["url"],u.PRIOR_RESOURCE["url"])

    def test_latest_card_and_rollback_guard(self):
        with patch.object(manager,"security_center_phase",return_value="new"):
            self.assertIs(manager.current_advanced_release(),manager.SECURITY_CENTER_ADVANCED_RELEASE)
            self.assertFalse(manager.security_center_applied())
            self.assertIn("Approve &amp; Apply",manager.security_center_card())
        with patch.object(manager,"security_center_phase",return_value="installed"):
            self.assertTrue(manager.security_center_applied())
            self.assertIs(manager.current_advanced_release(),manager.SECURITY_CENTER_ADVANCED_RELEASE)
            with self.assertRaises(manager.BridgeError):
                manager.require_current_advanced_action("/ipad-polish-rollback")


class Pins(Harness):
    """The real (unpatched) pins: exact validated frontend commit, bytes and rollback target."""

    def test_exact_candidate_and_rollback_pins(self):
        self.assertEqual(u.REF, "8d12d288606d98625969566255d39c016be191bb")
        self.assertEqual(u.RELEASE_ID, "security-center@" + u.REF)
        self.assertEqual(u.ASSET["files"], [{"path": "horus-security-kiosk.js", "size": 460588,
            "sha256": "4584ce2ac5138fee61b8de62292409ba3394d4b532149760873db66e61f679b8", "register": True}])
        # Rollback restores the iPad polish.1 bytes and its cache-busted resource.
        self.assertEqual(u.prior.REF, "53d06f0617f8e0cf40de0c9a35e4a7bda1f2f8e1")
        self.assertEqual(u.PRIOR, "f96444d0fb01538d13b3fe8c9d2c3cc0fe3510620ff5a4a94e6bbe6b8679cae9")
        self.assertEqual(u.PRIOR_RESOURCE, {"url": "/local/horus/horus-security-kiosk.js?v=f96444d0fb01538d", "type": "module"})
        # The candidate registers a new ?v= so iPads cannot keep a cached predecessor.
        self.assertEqual(u.assets.plan(u.ASSET, self.resource)[0]["new"]["url"], "/local/horus/horus-security-kiosk.js?v=4584ce2ac5138fee")
