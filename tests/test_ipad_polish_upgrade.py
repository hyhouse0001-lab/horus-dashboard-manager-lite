"""Synthetic transaction and manager release-order checks for the pinned iPad frontend."""
from unittest.mock import patch
from test_camera_presentation_upgrade import Harness
import ipad_polish_upgrade as u
import manager

class Polish(Harness):
    prior = b"ipadimmersive.2 frontend"
    new = b"ipadpolish.1 frontend"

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
        with patch.object(manager,"ipad_polish_phase",return_value="new"):
            self.assertIs(manager.current_advanced_release(),manager.IPAD_POLISH_ADVANCED_RELEASE)
            self.assertFalse(manager.ipad_polish_applied())
            self.assertIn("Approve &amp; Apply",manager.ipad_polish_card())
        with patch.object(manager,"ipad_polish_phase",return_value="installed"):
            self.assertTrue(manager.ipad_polish_applied())
            self.assertIs(manager.current_advanced_release(),manager.IPAD_POLISH_ADVANCED_RELEASE)
            with self.assertRaises(manager.BridgeError):
                manager.require_current_advanced_action("/ipad-immersive-rollback")


class Pins(Harness):
    """The real (unpatched) pins: exact validated frontend commit, bytes and rollback target."""

    def test_exact_candidate_and_rollback_pins(self):
        self.assertEqual(u.REF, "53d06f0617f8e0cf40de0c9a35e4a7bda1f2f8e1")
        self.assertEqual(u.RELEASE_ID, "ipad-polish@" + u.REF)
        self.assertEqual(u.ASSET["files"], [{"path": "horus-security-kiosk.js", "size": 454866,
            "sha256": "f96444d0fb01538d13b3fe8c9d2c3cc0fe3510620ff5a4a94e6bbe6b8679cae9", "register": True}])
        # Rollback restores the iPad immersive.2 bytes and its cache-busted resource.
        self.assertEqual(u.prior.REF, "4ae9cc84d5684fdc4c7095178aa26a188b1e9e3e")
        self.assertEqual(u.PRIOR, "a05432ed415b98651712dfe2f8a99c512f78cf83683ba054d8f564aac9203ec6")
        self.assertEqual(u.PRIOR_RESOURCE, {"url": "/local/horus/horus-security-kiosk.js?v=a05432ed415b9865", "type": "module"})
        # The candidate registers a new ?v= so iPads cannot keep a cached predecessor.
        self.assertEqual(u.assets.plan(u.ASSET, self.resource)[0]["new"]["url"], "/local/horus/horus-security-kiosk.js?v=f96444d0fb01538d")
