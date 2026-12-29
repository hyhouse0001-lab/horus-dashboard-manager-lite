import unittest
from run import configuration, select_baby_uid, publisher_address
from media_probe import analyze_packets
from enroll import GATEWAY, login, EnrollmentError, Handler, CSRF, PENDING
import re
from unittest.mock import Mock
from urllib.parse import urlencode
from pathlib import Path
from tempfile import TemporaryDirectory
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
        self.assertEqual(cfg["streams"]["nanit"],"ffmpeg:rtmp://127.0.0.1:1935/local/example#input=nanit_input#video=copy#audio=opus")
        self.assertEqual(cfg["api"]["listen"],"127.0.0.1:1984")
        self.assertEqual(cfg["webrtc"]["listen"],"")
        self.assertEqual(cfg["ffmpeg"]["nanit_input"], "-fflags +genpts -i {input}")
    def test_alternate_host_port(self):
        opts = dict(self.options, publisher_port=1936)
        self.assertEqual(publisher_address(opts), "192.168.1.10:1936")
        self.assertEqual(configuration(opts)[3]["streams"]["nanit"], "ffmpeg:rtmp://127.0.0.1:1935/local/example#input=nanit_input#video=copy#audio=opus")
        for port in (True, "1936", 0, 65536):
            with self.assertRaises(ValueError):
                configuration(dict(opts, publisher_port=port))
    def test_invalid(self):
        for k,v in [("relay_ip","8.8.8.8"),("camera_ip","127.0.0.1"),
                    ("camera_ip","192.168.1.10"),("baby_uid","../x"),
                    ("rtsp_password","short"),("previous_preload_disabled",False)]:
            with self.subTest(k=k,v=v), self.assertRaises(ValueError):
                configuration(dict(self.options,**{k:v}))
    def test_select_baby_uid(self):
        self.assertEqual(select_baby_uid([{"uid":"baby-one","camera_uid":"camera-one"}, {"uid":"speaker-only"}]), "baby-one")
        for rows in ([], [{"uid":"a","camera_uid":"x"},{"uid":"b","camera_uid":"y"}]):
            with self.assertRaises(RuntimeError):
                select_baby_uid(rows)
    def test_gateway(self):
        self.assertEqual(GATEWAY,"172.30.32.2")

class OutputProbeTests(unittest.TestCase):
    def report(self):
        return {"streams": [{"index": 0, "codec_type": "video", "codec_name": "h264"},
                            {"index": 1, "codec_type": "audio", "codec_name": "opus"}],
                "packets": [{"stream_index": 0, "pts_time": "0"}] +
                    [{"stream_index": 1, "pts_time": str(i * .02)} for i in range(500)]}
    def test_clean_opus(self):
        self.assertTrue(analyze_packets(self.report())["sample_pass"])
    def test_gap(self):
        r = self.report()
        del r["packets"][100:120]
        self.assertFalse(analyze_packets(r)["sample_pass"])
        self.assertGreater(analyze_packets(r)["audio_steps_over_100ms"], 0)
    def test_missing_wrong_codec_or_nonmonotonic(self):
        for change in ("missing", "aac", "backwards", "no_video"):
            r = self.report()
            if change == "missing":
                r["packets"][50].pop("pts_time")
            elif change == "aac":
                r["streams"][1]["codec_name"] = "aac"
            elif change == "backwards":
                r["packets"][50]["pts_time"] = "0"
            else:
                r["packets"].pop(0)
            self.assertFalse(analyze_packets(r)["sample_pass"], change)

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

class EnrollmentPageTests(unittest.TestCase):
    def handler(self):
        handler = Handler.__new__(Handler)
        handler.client_address = (GATEWAY, 12345)
        handler.wfile = BytesIO()
        handler.send_response = Mock()
        handler.send_header = Mock()
        handler.end_headers = Mock()
        return handler
    def submit(self, fields):
        h = self.handler()
        data = urlencode({"csrf": CSRF, **fields}).encode()
        h.headers = {"Content-Length": str(len(data))}
        h.rfile = BytesIO(data)
        h.do_POST()
        return h.wfile.getvalue().decode()
    def test_light_theme_and_nonce_all_steps(self):
        for step in (0, 1, 2):
            h = self.handler()
            h.page("<unsafe>", step)
            body = h.wfile.getvalue().decode()
            nonce = re.search(r'<style nonce="([^"]+)">', body).group(1)
            csp = [c.args[1] for c in h.send_header.call_args_list if c.args[0] == "Content-Security-Policy"][0]
            self.assertIn("style-src 'nonce-" + nonce + "'", csp)
            self.assertNotIn("unsafe-inline", csp)
            self.assertIn("script-src 'nonce-" + nonce + "'", csp)
            self.assertIn("home-assistant/subscribe-properties", body)
            self.assertIn("handleSafeArea: true", body)
            self.assertIn('target="_top"', body)
            self.assertIn("color-scheme: light", body)
            self.assertIn("background: #fff; color: #000", body)
            self.assertIn("border: 2px solid #000", body)
            self.assertIn("&lt;unsafe&gt;", body)
            if step == 2:
                self.assertIn('autocomplete="one-time-code"', body)
                self.assertIn("Verify and enroll", body)
    @patch("enroll.login")
    def test_complete_enrollment_flow(self, login_mock):
        PENDING.clear()
        self.addCleanup(PENDING.clear)
        login_mock.side_effect = [{"mfa_token": "fake-mfa"}, {"access_token": "fake-access", "refresh_token": "fake-refresh"}]
        with TemporaryDirectory() as folder, patch("enroll.SESSION", Path(folder)/"session.json"):
            page = self.submit({"step": "1", "email": "test@example.invalid", "password": "fake"})
            self.assertIn("Verify your identity", page)
            self.assertIn('name="code"', page)
            page = self.submit({"step": "2", "code": "012345"})
            self.assertIn("Enrollment saved locally", page)
            self.assertEqual(login_mock.call_args.args[0]["mfa_code"], "012345")
            self.assertEqual(json.loads((Path(folder)/"session.json").read_text())["authToken"], "fake-access")
            self.assertEqual((Path(folder)/"session.json").stat().st_mode & 0o777, 0o600)

class SupervisorTests(unittest.TestCase):
    """v0.1.8: a child exit restarts only that child, with bounded backoff, never a storm."""
    def setUp(self):
        from run import Supervisor
        self.now = [0.0]
        self.events = []
        self.spawned = []
        class Proc:
            def __init__(p, name): p.name, p.returncode = name, None
            def poll(p): return p.returncode
            def terminate(p): p.returncode = -15
            def kill(p): p.returncode = -9
        def spawn(args, env=None):
            proc = Proc(args[0]); self.spawned.append(proc); return proc
        self.sup = Supervisor({"nanit": (["nanit"], {"X": "1"}), "go2rtc": (["go2rtc"], None)}, spawn=spawn,
                              clock=lambda: self.now[0], log=lambda e, **f: self.events.append((e, f)))
        self.sup.start_all()

    def kill(self, name, code=1):
        self.sup.procs[name].returncode = code

    def test_only_failed_child_restarts_after_backoff(self):
        self.now[0] = 30; self.kill("nanit"); self.sup.tick()
        self.assertEqual(self.events[-1][0], "child_exited")
        self.assertEqual(self.events[-1][1]["restart_in_s"], 5)
        self.now[0] = 34; self.sup.tick(); self.assertEqual(len(self.spawned), 2)
        self.now[0] = 35; self.sup.tick(); self.assertEqual(len(self.spawned), 3)
        self.assertEqual(self.spawned[-1].name, "nanit")
        self.assertIsNone(self.sup.procs["go2rtc"].returncode)

    def test_backoff_grows_and_caps(self):
        steps = []
        for _ in range(9):
            self.kill("nanit"); self.sup.tick(); steps.append(self.events[-1][1]["restart_in_s"])
            self.now[0] = self.sup.due["nanit"]; self.sup.tick(); self.now[0] += 1
        self.assertEqual(steps[:6], [5, 15, 30, 60, 120, 300])
        self.assertTrue(all(s <= 300 for s in steps))

    def test_stable_run_resets_backoff(self):
        self.kill("nanit"); self.sup.tick(); self.now[0] = self.sup.due["nanit"]; self.sup.tick()
        self.now[0] += 600
        self.kill("nanit"); self.sup.tick()
        self.assertEqual(self.events[-1][1]["restart_in_s"], 5)

    def test_rolling_hour_cap_resumes_after_six_hour_outage(self):
        for _ in range(12):
            self.kill("go2rtc"); self.sup.tick()
            self.now[0] = self.sup.due["go2rtc"]; self.sup.tick()
        self.kill("go2rtc"); self.sup.tick()
        self.assertEqual(len(self.sup.history["go2rtc"]), 12)
        due = self.sup.due["go2rtc"]
        self.now[0] = due - .1; self.sup.tick()
        self.assertIsNotNone(self.sup.procs["go2rtc"].returncode)
        self.now[0] = due; self.sup.tick()
        self.assertIsNone(self.sup.procs["go2rtc"].returncode)
        for _ in range(21600):
            self.kill("go2rtc"); self.sup.tick()
            self.now[0] += 1
            self.sup.tick()
            self.assertLessEqual(len(self.sup.history["go2rtc"]), 12)
        if "go2rtc" in self.sup.due:
            self.now[0] = self.sup.due["go2rtc"]; self.sup.tick()
        self.assertIsNone(self.sup.procs["go2rtc"].returncode)

    def test_live_but_silent_output_escalates_one_child(self):
        self.now[0] = 60; self.sup.note_probe(False); self.sup.tick()
        self.now[0] = 120; self.sup.note_probe(False); self.sup.tick()
        self.assertEqual(self.events[-1][0], "media_silence_recovery")
        self.assertEqual(self.events[-1][1]["child"], "go2rtc")
        self.assertIsNone(self.sup.procs["nanit"].returncode)
        self.sup.tick()
        self.now[0] = self.sup.due["go2rtc"]; self.sup.tick()
        self.now[0] = 180; self.sup.note_probe(False); self.sup.tick()
        self.now[0] = 250; self.sup.note_probe(False); self.sup.tick()
        self.assertEqual(self.events[-1][1]["child"], "nanit")
        self.assertIsNone(self.sup.procs["go2rtc"].returncode)

    def test_fresh_video_cancels_silence_recovery(self):
        self.now[0] = 60; self.sup.note_probe(False); self.sup.tick()
        self.now[0] = 120; self.sup.note_probe(True); self.sup.tick()
        self.now[0] = 180; self.sup.note_probe(False); self.sup.tick()
        self.assertEqual(len(self.spawned), 2)
        self.assertFalse(self.sup.terminating)

    def test_silence_restart_is_quick_and_other_child_gets_full_window(self):
        self.now[0] = 60; self.sup.note_probe(False); self.sup.tick()
        self.now[0] = 120; self.sup.note_probe(False); self.sup.tick(); self.sup.tick()
        self.assertEqual(self.events[-1][1]["restart_in_s"], 5)
        self.sup.note_probe(False); self.sup.note_probe(False)  # sampled while go2rtc was down
        self.now[0] = 125; self.sup.tick()
        self.assertEqual(self.events[-1][0], "child_started")
        self.assertFalse(self.sup.terminating)
        self.now[0] = 244; self.sup.note_probe(False); self.sup.note_probe(False); self.sup.tick()
        self.assertFalse(self.sup.terminating)
        self.now[0] = 245; self.sup.tick()
        self.assertIn("nanit", self.sup.terminating)

    def simulate(self, outage_end, until):
        """Video needs upstream back and both children up for 10 s. Probe about every 47 s.

        Earlier incidents leave both children at maximum crash backoff, as in the
        real outage; v0.1.8 then never has both children up together again.
        """
        self.sup.failures = {"nanit": 6, "go2rtc": 6}
        good, both_since = None, 0
        for t in range(1, until):
            self.now[0] = t
            self.sup.tick()
            up = all(p.returncode is None for p in self.sup.procs.values())
            both_since = both_since if up else None
            if up and both_since is None:
                both_since = t
            if t % 47 == 0:
                ok = t >= outage_end and up and t - both_since >= 10
                self.sup.note_probe(ok)
                if ok and good is None:
                    good = t
                elif good is not None:
                    self.assertTrue(ok, "video lost again at %s" % t)
        return good

    def test_recovers_after_five_minute_upstream_outage(self):
        good = self.simulate(300, 7200)
        self.assertIsNotNone(good, "both children never stayed up together")
        self.assertLessEqual(good, 300 + 120)

    def test_recovers_after_long_outage_without_a_restart_storm(self):
        good = self.simulate(6 * 3600, 8 * 3600)
        self.assertIsNotNone(good)
        self.assertLessEqual(good, 6 * 3600 + 120)
        stops = [f for e, f in self.events if e == "media_silence_recovery"]
        self.assertLessEqual(len(stops), 6 * 6 + 4)

    def test_silence_window_is_bounded(self):
        windows = []
        for n in (0, 1, 2, 3, 4, 5000):
            self.sup.escalation = n; windows.append(self.sup._silence_window())
        self.assertEqual(windows, [120, 120, 240, 480, 600, 600])

    def test_diag_lines_are_json_and_credential_free(self):
        from run import diag
        import io, contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            diag("child_exited", child="nanit", code=1, secret=None)
        line = buf.getvalue().strip()
        self.assertTrue(line.startswith("HORUS_NANIT "))
        row = json.loads(line[len("HORUS_NANIT "):])
        self.assertEqual(row["event"], "child_exited")
        self.assertNotIn("secret", row)

class OutageAlertTests(unittest.TestCase):
    def setUp(self):
        from run import OutageAlert
        self.now, self.silence, self.results, self.calls = [0.0], [0.0], [], []
        def send():
            self.calls.append(self.now[0])
            return self.results.pop(0) if self.results else True
        self.alert = OutageAlert(lambda: self.silence[0], send, clock=lambda: self.now[0], log=lambda *a, **k: None)

    def at(self, now, silence):
        self.now[0], self.silence[0] = now, silence
        self.alert.check()

    def test_one_alert_per_outage_after_ten_minutes(self):
        self.at(599, 599); self.assertEqual(self.calls, [])
        self.at(600, 600); self.at(700, 700); self.at(9000, 9000)
        self.assertEqual(self.calls, [600])
        self.at(9100, 5); self.at(9695, 600)
        self.assertEqual(self.calls, [600, 9695])

    def test_failed_send_retries_each_minute(self):
        self.results = [False, True]
        self.at(600, 600); self.at(630, 630); self.at(660, 660); self.at(800, 800)
        self.assertEqual(self.calls, [600, 660])

    def test_send_targets_only_the_notify_service_and_hides_failures(self):
        from run import send_alert
        import http.client
        from unittest.mock import MagicMock
        opener = MagicMock(); opener.return_value.__enter__.return_value.status = 200
        self.assertTrue(send_alert("mobile_app_test", "tok", opener))
        request = opener.call_args.args[0]
        self.assertEqual(request.full_url, "http://supervisor/core/api/services/notify/mobile_app_test")
        self.assertNotIn(b"tok", request.data)
        self.assertFalse(send_alert("mobile_app_test", "tok", MagicMock(side_effect=OSError("tok"))))
        self.assertFalse(send_alert("mobile_app_test", "tok", MagicMock(side_effect=http.client.BadStatusLine("x"))))

    def test_service_name_is_validated(self):
        from run import alert_service
        self.assertEqual(alert_service({}), "")
        self.assertEqual(alert_service({"alert_service": "mobile_app_x"}), "mobile_app_x")
        for bad in ("../lock/unlock", "mobile_app_x/../y", "mobile_app_X", "persistent_notification", "mobile_app_x\n"):
            self.assertEqual(alert_service({"alert_service": bad}), "")


if __name__ == '__main__':
    unittest.main()
