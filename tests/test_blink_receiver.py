import importlib.util
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock

spec = importlib.util.spec_from_file_location("horus_blink_app", Path(__file__).resolve().parents[1] / "horus_blink_event_receiver" / "app.py")
app = importlib.util.module_from_spec(spec)
spec.loader.exec_module(app)

NOW = 1795830000
def stamp(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat()
def event(**extra):
    return {"schema_version": 1, "source": "blink_live_events", "classification": "doorbell_press",
            "event_type": "button_press", "event_id": "a"*64, "received_at": stamp(NOW), **extra}

class ReceiverTests(unittest.TestCase):
    def test_press_calls_only_existing_script(self):
        request = Mock(side_effect=[{"entity_id": app.SCRIPT, "state":"off", "attributes":{}}, []])
        self.assertTrue(app.deliver(event(), NOW, request))
        self.assertEqual(request.call_args_list[1].args, ("/services/script/turn_on", {"entity_id": app.SCRIPT}))
    def test_motion_other_camera_stale_malformed_rejected(self):
        for e in (event(classification="camera_motion"), event(event_type="pir"), event(camera_name="other"),
                  event(received_at=stamp(NOW-31)), event(provider_timestamp=stamp(NOW-31)), event(event_id="bad")):
            request = Mock()
            self.assertFalse(app.deliver(e, NOW, request))
            request.assert_not_called()
    def test_duplicate_alexa_or_running_script(self):
        for state, last in (("off", NOW-3), ("on", NOW-20)):
            request = Mock(return_value={"entity_id":app.SCRIPT,"state":state,"attributes":{"last_triggered":stamp(last)}})
            self.assertFalse(app.deliver(event(), NOW, request))
            request.assert_called_once()
    def test_missing_script_retries(self):
        request = Mock(return_value={"entity_id":app.SCRIPT,"state":"unavailable"})
        with self.assertRaises(OSError):
            app.deliver(event(), NOW, request)
    def test_no_other_webhook(self):
        with self.assertRaises(ValueError):
            app.DirectDelivery("https://example.com/api/webhook/anything")

    def test_motion_observes_without_camera_or_script_calls(self):
        request = Mock()
        for camera, key in app.MOTION_CAMERAS.items():
            request.reset_mock()
            self.assertTrue(app.deliver_motion(event(classification="camera_motion", event_type="pir",
                camera_name=camera, created_at=stamp(NOW-1)), NOW, request))
            request.assert_called_once()
            path, payload = request.call_args.args
            self.assertEqual(path, "/events/horus_blink_motion_observed")
            self.assertEqual(payload["key"], key)
            self.assertEqual(payload["occurred_at"], stamp(NOW-1))
    def test_motion_unknown_and_stale_rejected(self):
        for extra in ({"camera_name":"unknown"}, {"received_at":stamp(NOW-31)}, {"event_id":"bad"}, {"event_type":"button_press"}):
            args = dict(classification="camera_motion", event_type="pir", camera_name="Front of House")
            args.update(extra)
            request=Mock()
            self.assertFalse(app.deliver_motion(event(**args), NOW, request))
            request.assert_not_called()
    def test_motion_without_timestamp_is_observation_only(self):
        request=Mock()
        self.assertTrue(app.deliver_motion(event(classification="camera_motion",event_type="pir",camera_name="Front of House"),NOW,request))
        self.assertIsNone(request.call_args.args[1]["occurred_at"])

    def test_push_diagnostics_distinguish_description_without_leaking_text(self):
        e = event(classification="other", event_type="smart_video_description",
                  camera_name="Front Door Bell", title="private title", description="private description")
        diagnostic = app.push_diagnostic(e, NOW)
        self.assertEqual(diagnostic, "class=other type=smart_video_description camera=doorbell reason=not_supported_motion")
        request = Mock()
        self.assertFalse(app.deliver_motion(e, NOW, request))
        request.assert_not_called()

    def test_push_diagnostics_classify_rejections(self):
        e = event(classification="camera_motion", event_type="pir", camera_name="Front Door Bell", created_at=stamp(NOW))
        for change, reason in (({}, "motion_ready"), ({"camera_name":"private unknown"}, "unknown_camera"),
                               ({"event_id":"bad"}, "invalid_event_id"),
                               ({"received_at":stamp(NOW-31)}, "stale_receipt"),
                               ({"created_at":None}, "missing_provider_time")):
            diagnostic = app.push_diagnostic(dict(e, **change), NOW)
            self.assertIn("reason="+reason, diagnostic)
            self.assertNotIn("private unknown", diagnostic)

    def test_unrecognized_metadata_not_logged(self):
        diagnostic = app.push_diagnostic(event(classification="private class", event_type="private type",
                                                camera_name="private name"), NOW)
        self.assertEqual(diagnostic, "class=unknown type=unknown camera=unknown reason=not_supported_motion")
