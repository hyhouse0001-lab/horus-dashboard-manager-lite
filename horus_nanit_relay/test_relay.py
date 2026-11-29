import unittest
from run import configuration
from enroll import GATEWAY, login, EnrollmentError
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from io import BytesIO
import json

class RelayTests(unittest.TestCase):
    def setUp(self):
        self.options = dict(relay_ip="192.168.1.10",camera_ip="192.168.1.11",
            baby_uid="example",rtsp_password="x"*24,previous_preload_disabled=True)
    def test_exact_source(self):
        _,_,_,cfg = configuration(self.options)
        self.assertEqual(cfg["streams"]["nanit"],"ffmpeg:rtmp://127.0.0.1:1935/local/example")
        self.assertEqual(cfg["api"]["listen"],"127.0.0.1:1984")
        self.assertEqual(cfg["webrtc"]["listen"],"")
    def test_invalid(self):
        for k,v in [("relay_ip","8.8.8.8"),("camera_ip","127.0.0.1"),
                    ("camera_ip","192.168.1.10"),("baby_uid","../x"),
                    ("rtsp_password","short"),("previous_preload_disabled",False)]:
            with self.subTest(k=k,v=v), self.assertRaises(ValueError):
                configuration(dict(self.options,**{k:v}))
    def test_gateway(self):
        self.assertEqual(GATEWAY,"172.30.32.2")

class EnrollmentTests(unittest.TestCase):
    def response(self, code, body):
        return HTTPError("https://api.nanit.com/login", code, "test", {}, BytesIO(json.dumps(body).encode()))
    @patch("enroll.urlopen")
    def test_482_mfa_is_not_failure(self, request):
        request.side_effect = self.response(482, {"mfa_token": "fake"})
        self.assertEqual(login({"email":"test@example.invalid","password":"fake"}), {"mfa_token":"fake"})
        req = request.call_args.args[0]
        self.assertIn("Nanit/", req.get_header("User-agent"))
        self.assertEqual(json.loads(req.data), {"email":"test@example.invalid","password":"fake"})
    @patch("enroll.urlopen")
    def test_token_pair(self, request):
        request.return_value = self.response(200, {"access_token":"fake-access","refresh_token":"fake-refresh"})
        self.assertEqual(login({})["refresh_token"], "fake-refresh")
    @patch("enroll.urlopen")
    def test_rejection_and_rate_limit(self, request):
        for status in (401,429,403,500):
            request.side_effect = self.response(status, {"message":"secret must not leak"})
            with self.assertRaisesRegex(EnrollmentError, str(status)):
                login({})
    @patch("enroll.urlopen")
    def test_network(self, request):
        request.side_effect = URLError("secret must not leak")
        with self.assertRaisesRegex(EnrollmentError, "network or TLS"):
            login({})
    @patch("enroll.urlopen")
    def test_missing_challenge(self, request):
        request.side_effect = self.response(482, {})
        with self.assertRaisesRegex(EnrollmentError, "no challenge token"):
            login({})

if __name__=="__main__":
    unittest.main()
