"""Project SENTINEL DBM wiring: single Advanced slot, completed REFLEX hidden, read-only diagnostics."""
import io
import json
import os
import pathlib
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "horus_dashboard_manager"))
import manager


class Wiring(unittest.TestCase):
    def test_sentinel_replaces_completed_reflex_in_advanced_slot(self):
        with patch.object(manager, "sentinel_phase", return_value="new"), patch.object(manager, "reflex_suite_phase", return_value="installed"):
            release = manager.current_advanced_release()
        self.assertIs(release, manager.SENTINEL_ADVANCED_RELEASE)
        self.assertEqual(release["actions"], ("/sentinel-apply",))
        self.assertIn("Core restart", release["render"]())

    def test_reflex_suite_shown_until_its_successor_is_verified(self):
        with patch.object(manager, "sentinel_phase", return_value="unverified"), patch.object(manager, "reflex_suite_phase", return_value="new"):
            self.assertIs(manager.current_advanced_release(), manager.REFLEX_SUITE_ADVANCED_RELEASE)

    def test_partial_sentinel_state_stays_visible_without_actions(self):
        with patch.object(manager, "sentinel_phase", return_value="recovery_required"), \
                patch.object(manager, "sentinel_started", return_value=True):
            self.assertIs(manager.current_advanced_release(), manager.SENTINEL_ADVANCED_RELEASE)
            card = manager.sentinel_card()
        self.assertIn("recovery required", card)
        self.assertIn("Do not restart", card)
        self.assertNotIn("<form", card)
        with patch.object(manager, "sentinel_phase", return_value="recovery_required"), \
                patch.object(manager, "sentinel_started", return_value=False), \
                patch.object(manager, "reflex_suite_phase", return_value="installed"):
            self.assertIs(manager.current_advanced_release(), manager.REFLEX_SUITE_ADVANCED_RELEASE)

    def test_form_actions_are_allow_listed(self):
        self.assertIn("sentinel-apply", manager.form_button("/sentinel-apply", "Approve & Apply"))
        self.assertIn("sentinel-rollback", manager.form_button("/sentinel-rollback", "Restore", danger=True))

    def test_health_markup_reads_state_only(self):
        payload = {"state": "attention", "attributes": {
            "cameras": {"camera.back_of_house_back_door_live": {"state": "suspected_battery_depletion", "suspend_playback": True,
                                                                "circuit": "closed", "last_verified_playback": None,
                                                                "recent_stream_errors": 0}},
            "reload_budget": {"hour": 1, "hour_limit": 3, "day": 2, "day_limit": 10},
            "suppressed_duplicate_logs": {"camera.back_of_house_back_door_live": 12}}}
        class Response(io.BytesIO):
            def __enter__(self): return self
            def __exit__(self, *a): return False
        motion = {"state": "active", "attributes": {"mode": "standby", "cameras": {"back": {"entity": "camera.back_of_house_back_door_live"}},
                                                   "counts": {"accepted": 4, "duplicate": 2, "stale": 1, "cleared": 3}}}
        seen = []
        def fake(req, timeout):
            seen.append((req.get_method(), req.full_url))
            return Response(json.dumps(motion if req.full_url.endswith("horus_blink_motion") else payload).encode())
        with patch.dict(os.environ, {"SUPERVISOR_TOKEN": "t"}), patch.object(manager, "urlopen", side_effect=fake):
            html = manager.sentinel_health_markup()
        # Read-only: two state GETs, no service calls, no camera wake-ups.
        self.assertEqual(seen, [("GET", "http://supervisor/core/api/states/sensor.horus_blink_camera_health"),
                                ("GET", "http://supervisor/core/api/states/sensor.horus_blink_motion")])
        self.assertIn("Standby motion: mode <strong>standby</strong> | active: back | accepted 4, duplicates 2, stale 1, released 3", html)
        self.assertIn("suspected battery depletion", html)
        self.assertIn("paused", html)
        self.assertIn("1/3 this hour", html)

    def test_health_markup_unavailable(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertIn("not installed or unavailable", manager.sentinel_health_markup())


class WatchdogLifecycle(unittest.TestCase):
    def test_bounded_backoff(self):
        self.assertEqual([manager.watchdog_backoff(n) for n in (1, 2, 3, 4, 5, 50)], [5, 10, 20, 40, 60, 60])

    def test_reconnect_failures_deduplicated_then_restoration_logged(self):
        calls, attempts = [], []
        def fake_connect(*a, **k):
            attempts.append(1)
            if len(attempts) > 25:
                raise KeyboardInterrupt
            raise ConnectionRefusedError()
        import types
        websockets = types.ModuleType("websockets"); sync = types.ModuleType("websockets.sync"); client = types.ModuleType("websockets.sync.client")
        client.connect = fake_connect
        with patch.dict(sys.modules, {"websockets": websockets, "websockets.sync": sync, "websockets.sync.client": client}), \
                patch.dict(os.environ, {"SUPERVISOR_TOKEN": "t"}), patch.object(manager.time, "sleep", side_effect=lambda s: calls.append(s)), \
                self.assertLogs(manager.LOG, level="WARNING") as logs:
            with self.assertRaises(KeyboardInterrupt):
                manager.watchdog_worker()
        self.assertEqual(calls[:6], [5, 10, 20, 40, 60, 60])
        self.assertEqual(len([l for l in logs.output if "Kiosk watchdog connection unavailable" in l]), 1)


if __name__ == "__main__":
    unittest.main()


class RefusalLogging(unittest.TestCase):
    """SENTINEL ledger: HTTP 409 staging conflicts are diagnosable from the add-on log."""
    def handler(self, body):
        h = object.__new__(manager.Handler)
        h.client_address, h.path = ("172.30.32.2", 0), "/sentinel-apply"
        h.headers, h.rfile = {"Content-Length": str(len(body))}, io.BytesIO(body)
        h.shown = []
        h.show = lambda status, title, text: h.shown.append((status, title, text))
        return h

    def test_guarded_refusal_reason_is_logged(self):
        h = self.handler(b"csrf=stale")
        with self.assertLogs(manager.LOG, level="WARNING") as logs:
            h.do_POST()
        self.assertEqual(h.shown[0][0], 409)
        self.assertIn("Action /sentinel-apply refused (HTTP 409): BridgeError: Approval form expired", logs.output[0])

    def test_unexpected_error_logs_type_only(self):
        h = self.handler(b"csrf=" + manager.CSRF.encode())
        with patch.object(manager, "require_current_advanced_action", side_effect=RuntimeError("secret /data/token")):
            with self.assertLogs(manager.LOG, level="WARNING") as logs:
                h.do_POST()
        self.assertEqual(h.shown[0][0], 409)
        self.assertIn("RuntimeError: unexpected", logs.output[0])
        self.assertNotIn("secret", logs.output[0])
