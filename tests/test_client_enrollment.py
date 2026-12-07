"""STABILIZATION Workstream A: DBM telemetry-device enrollment page (synthetic data)."""
import pathlib
import sys
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlencode

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "horus_dashboard_manager"))
import client_enrollment as ce
import manager

# The four production rows observed December 7 (all pending), plus one revoked.
ROWS = [
    {"client_id": "kiosk-mx8e0qvn38hx", "user_id": "u1", "status": "pending", "kind": "kiosk", "origin": None,
     "first_requested": 1796500000, "last_requested": 1796600000, "possible_duplicates": []},
    {"client_id": "iphone-4fdd6802840d", "user_id": "u1", "status": "pending", "kind": "iphone",
     "origin": "https://example.ui.nabu.casa", "platform": "iPhone", "app": "HA app",
     "possible_duplicates": ["iphone-mx8ighyhhbzh"]},
    {"client_id": "iphone-mx8ighyhhbzh", "user_id": "u1", "status": "pending", "kind": "iphone", "stale": True,
     "possible_duplicates": ["iphone-4fdd6802840d"]},
    {"client_id": "ipad-mx9k1whc0akk", "user_id": "u1", "status": "authorized", "kind": "ipad",
     "approved_at": 1796600000, "approved_by": "Horus via Supervisor", "last_report_ok": 1796600100},
    {"client_id": "other-abc123", "user_id": "u1", "status": "revoked", "kind": "other", "revoked_at": 1796600000},
]
AUDIT = [{"at": 1796600000, "client_id": "ipad-mx9k1whc0akk", "action": "approved", "actor": "Horus", "detail": "on_device"}]


def form(**kw):
    return {k: [v] for k, v in kw.items()}


class Render(unittest.TestCase):
    def test_lists_every_state_with_identity_and_history(self):
        out = ce.render({"clients": ROWS, "audit": AUDIT}, "tok", "n0nce")
        for cid in (r["client_id"] for r in ROWS):
            self.assertIn('data-client="' + cid + '"', out)
        self.assertIn("3 waiting for approval", out)
        self.assertIn("iPhone · HA app", out)
        self.assertIn("secure address example.ui.nabu.casa", out)
        self.assertIn("address not reported", out)
        self.assertIn("No activity for 14 days", out)
        self.assertIn("one ID per address", out)
        self.assertIn("Audit history", out)
        self.assertIn("approved ipad-mx9k1whc0akk by Horus (on_device)", out)
        self.assertEqual(out.count('action="client-revoke"'), 1, "only the approved client can be revoked")
        self.assertEqual(out.count('action="client-forget"'), 4)

    def test_refused_requests_are_visible(self):
        out = ce.render({"clients": [], "refused": {"count": 3, "last": {"client_id": "kiosk-<b>x", "user_id": "u1",
                         "reason": "user_cap"}, "limits": {"per_user": 10, "global": 100}}}, "tok", "n")
        self.assertIn("Enrollment requests refused", out)
        self.assertIn("3 request(s) were refused", out)
        self.assertIn("user cap", out)
        self.assertNotIn("<b>x", out)
        self.assertNotIn("refused", ce.render({"clients": [], "refused": {"count": 0}}, "tok", "n"))

    def test_never_renders_untrusted_markup_or_ids(self):
        rows = [{"client_id": "kiosk-<img src=x>", "status": "pending"},
                {"client_id": "kiosk-abc123", "status": "pending", "platform": "<script>x</script>", "user_id": "<b>"}]
        out = ce.render({"clients": rows}, "tok", "n0nce")
        self.assertNotIn("<img", out)
        self.assertNotIn("<script>x", out)
        self.assertEqual(out.count("<script"), 1, "only the nonce script")
        self.assertIn('<script nonce="n0nce">', out)

    def test_script_only_reads_local_id_and_sends_nothing(self):
        out = ce.render({"clients": ROWS}, "tok", "n")
        script = out[out.index("<script"):]
        self.assertIn('localStorage.getItem("horus_veritas_client")', script)
        for forbidden in ("fetch", "XMLHttpRequest", "sendBeacon", "submit(", "setItem", "hassTokens"):
            self.assertNotIn(forbidden, script)

    def test_csp_adds_only_a_nonce(self):
        policy = ce.csp("abc")
        self.assertIn("script-src 'nonce-abc'", policy)
        self.assertIn("default-src 'none'", policy)
        self.assertNotIn("unsafe-inline'; form", policy.split("script-src")[1])
        self.assertNotEqual(ce.nonce(), ce.nonce())


class Parse(unittest.TestCase):
    def test_on_device_requires_the_device_itself(self):
        cid = "kiosk-mx8e0qvn38hx"
        with self.assertRaises(ce.EnrollmentError):
            ce.parse("/client-approve", form(client_id=cid, method="on_device", device=""))
        with self.assertRaises(ce.EnrollmentError):
            ce.parse("/client-approve", form(client_id=cid, method="on_device", device="ipad-mx9k1whc0akk"))
        self.assertEqual(ce.parse("/client-approve", form(client_id=cid, method="on_device", device=cid)),
                         ("authorize_client", {"client_id": cid, "allow": True, "method": "on_device"}))

    def test_attested_requires_confirmation(self):
        cid = "iphone-4fdd6802840d"
        with self.assertRaises(ce.EnrollmentError):
            ce.parse("/client-approve", form(client_id=cid, method="attested", confirm="000000"))
        self.assertEqual(ce.parse("/client-approve", form(client_id=cid, method="attested", confirm="02840d"))[1]["method"], "attested")

    def test_no_method_no_approval_and_bad_input(self):
        with self.assertRaises(ce.EnrollmentError):
            ce.parse("/client-approve", form(client_id="kiosk-abc123"))
        with self.assertRaises(ce.EnrollmentError):
            ce.parse("/client-approve", form(client_id="kiosk-abc123", method="auto", device="kiosk-abc123"))
        with self.assertRaises(ce.EnrollmentError):
            ce.parse("/client-revoke", form(client_id="../etc"))
        with self.assertRaises(ce.EnrollmentError):
            ce.parse("/client-approve-all", form(client_id="kiosk-abc123"))
        self.assertEqual(ce.parse("/client-revoke", form(client_id="kiosk-abc123")),
                         ("authorize_client", {"client_id": "kiosk-abc123", "allow": False}))
        self.assertEqual(ce.parse("/client-forget", form(client_id="kiosk-abc123"))[0], "forget_client")

    def test_actor_from_ingress_headers(self):
        self.assertEqual(ce.actor({"X-Remote-User-Display-Name": "Horus\x00"}), "Horus")
        self.assertEqual(ce.actor({}), "DBM administrator")


class Handler(unittest.TestCase):
    def handler(self, path, body=b"", headers=None):
        h = manager.Handler.__new__(manager.Handler)
        h.allowed = Mock(return_value=True)
        h.path = path
        h.headers = {"Content-Length": str(len(body)), **(headers or {})}
        h.rfile = Mock(); h.rfile.read.return_value = body
        h.respond = Mock()
        return h

    def test_get_page_uses_nonce_csp(self):
        h = self.handler("/clients")
        with patch.object(manager, "ha_service", return_value={"clients": ROWS, "audit": []}) as svc:
            h.do_GET()
        svc.assert_called_once_with("horus_background", "get_client_requests", {})
        status, body = h.respond.call_args.args[:2]
        csp = h.respond.call_args.kwargs["csp"]
        nonce = csp.split("'nonce-")[1].split("'")[0]
        self.assertEqual(status, 200)
        self.assertIn(('<script nonce="' + nonce + '">').encode(), body)

    def test_post_approve_calls_service_with_actor(self):
        cid = "kiosk-mx8e0qvn38hx"
        body = urlencode({"csrf": manager.CSRF, "client_id": cid, "method": "on_device", "device": cid}).encode()
        h = self.handler("/client-approve", body, {"X-Remote-User-Display-Name": "Horus"})
        with patch.object(manager, "ha_service", return_value={"clients": [], "audit": []}) as svc:
            h.do_POST()
        svc.assert_any_call("horus_background", "authorize_client",
                            {"client_id": cid, "allow": True, "method": "on_device", "actor": "Horus"})
        self.assertEqual(h.respond.call_args.args[0], 200)

    def test_post_rejects_bad_csrf_and_unverified_device(self):
        cid = "kiosk-mx8e0qvn38hx"
        for fields in ({"csrf": "wrong", "client_id": cid, "method": "on_device", "device": cid},
                       {"csrf": manager.CSRF, "client_id": cid, "method": "on_device", "device": "ipad-x123"}):
            h = self.handler("/client-approve", urlencode(fields).encode())
            with patch.object(manager, "ha_service", return_value={"clients": []}) as svc:
                h.do_POST()
            self.assertNotIn("authorize_client", [c.args[1] for c in svc.call_args_list])
            self.assertEqual(h.respond.call_args.args[0], 409)

    def test_other_writes_still_refused(self):
        h = self.handler("/client-approve-everything", b"x=1")
        h.show = Mock()
        h.do_POST()
        self.assertEqual(h.show.call_args.args[0], 405)


if __name__ == "__main__":
    unittest.main()
