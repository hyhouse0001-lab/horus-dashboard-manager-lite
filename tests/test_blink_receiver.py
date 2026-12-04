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
                camera_name=camera, created_at=stamp(NOW-1)), NOW, request, {}, app.Stats(Path("/nonexistent/s"))))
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
            app._UNMAPPED_SENT.clear()
            self.assertFalse(app.deliver_motion(event(**args), NOW, request, {}, app.Stats(Path("/nonexistent/s"))))
            # 0.1.2: an unknown camera is never delivered as motion; it raises only the unmapped diagnostic.
            self.assertTrue(all(c.args[0] == "/events/horus_blink_motion_unmapped" for c in request.call_args_list))
            if "camera_name" not in extra:
                request.assert_not_called()
    def test_motion_without_timestamp_is_observation_only(self):
        request=Mock()
        self.assertTrue(app.deliver_motion(event(classification="camera_motion",event_type="pir",camera_name="Front of House"),NOW,request,{},app.Stats(Path("/nonexistent/s"))))
        self.assertIsNone(request.call_args.args[1]["occurred_at"])


class MotionPromotionTests(unittest.TestCase):
    """Receiver 0.1.2: every upstream motion type, tolerant names, owner map, never-silent rejects."""
    def setUp(self):
        app._UNMAPPED_SENT.clear()
        self.stats = app.Stats(Path("/nonexistent/stats.json"))  # writes are best-effort

    def motion(self, **extra):
        args = dict(classification="camera_motion", event_type="cam2sm_motion", camera_name="Driveway 1",
                    created_at=stamp(NOW-2), provider_timestamp=stamp(NOW-1))
        args.update(extra)
        return event(**args)

    def test_every_upstream_motion_type_is_forwarded(self):
        for kind in ("pir", "cv_motion", "cam2sm_motion", "cloud_motion"):
            request = Mock()
            self.assertTrue(app.deliver_motion(self.motion(event_type=kind), NOW, request, {}, self.stats), kind)
            self.assertEqual(request.call_args.args[1]["event_type"], kind)

    def test_stage_timestamps_forwarded(self):
        request = Mock()
        app.deliver_motion(self.motion(), NOW, request, {}, self.stats)
        path, payload = request.call_args.args
        self.assertEqual(path, "/events/horus_blink_motion_observed")
        self.assertEqual((payload["key"], payload["occurred_at"], payload["created_at"], payload["provider_at"], payload["received_at"]),
                         ("drivel", stamp(NOW-2), stamp(NOW-2), stamp(NOW-1), stamp(NOW)))
        self.assertIsNotNone(app.epoch(payload["forwarded_at"]))
        # Provider time is the fallback occurrence when Blink omits created_at.
        app.deliver_motion(self.motion(created_at=None), NOW, request, {}, self.stats)
        self.assertEqual(request.call_args.args[1]["occurred_at"], stamp(NOW-1))

    def test_names_are_case_space_and_punctuation_tolerant(self):
        for name, key in (("SIDE OF HOUSE", "side"), ("Side  Of House 2", "side"), ("front-door bell", "doorbell"),
                          ("Back of House", "backhouse"), ("Driveway 2", "driver")):
            request = Mock()
            self.assertTrue(app.deliver_motion(self.motion(camera_name=name), NOW, request, {}, self.stats), name)
            self.assertEqual(request.call_args.args[1]["key"], key)

    def test_owner_map_by_id_then_name_overrides_builtins(self):
        overrides = app.owner_map(["123456=cellar", "Garage Cam=back", "bad", "x=notakey", "a=b=c"])
        self.assertEqual(overrides, {"123456": "cellar", "garage cam": "back"})
        request = Mock()
        self.assertTrue(app.deliver_motion(self.motion(camera_name="Driveway 1", camera_id="123456"), NOW, request, overrides, self.stats))
        self.assertEqual(request.call_args.args[1]["key"], "cellar")
        self.assertTrue(app.deliver_motion(self.motion(camera_name="Garage Cam"), NOW, request, overrides, self.stats))
        self.assertEqual(request.call_args.args[1]["key"], "back")
        self.assertEqual(app.owner_map("not json"), {})

    def test_unmapped_is_reported_once_per_window_never_delivered(self):
        request = Mock()
        e = self.motion(camera_name="Mystery Camera", camera_id="999")
        self.assertFalse(app.deliver_motion(e, NOW, request, {}, self.stats))
        self.assertEqual(request.call_args.args[0], "/events/horus_blink_motion_unmapped")
        self.assertEqual((request.call_args.args[1]["camera_name"], request.call_args.args[1]["camera_id"]), ("Mystery Camera", "999"))
        self.assertFalse(app.deliver_motion(e, NOW + 5, request, {}, self.stats))
        request.assert_called_once()
        self.assertEqual(self.stats.data["rejected"]["unmapped_camera"], 2)
        later = NOW + app.UNMAPPED_REPEAT
        app.deliver_motion(self.motion(camera_name="Mystery Camera", camera_id="999", received_at=stamp(later)), later, request, {}, self.stats)
        self.assertEqual(request.call_count, 2, "re-reported after the window")

    def test_unnamed_media_pir_is_the_doorbell_only(self):
        request = Mock()
        self.assertTrue(app.deliver_motion(self.motion(camera_name=None, category="media", event_type="pir"), NOW, request, {}, self.stats))
        self.assertEqual(request.call_args.args[1]["key"], "doorbell")
        request = Mock()
        self.assertFalse(app.deliver_motion(self.motion(camera_name=None, category="motion", event_type="cam2sm_motion"), NOW, request, {}, self.stats))
        self.assertEqual(request.call_args.args[0], "/events/horus_blink_motion_unmapped")

    def test_rejections_are_counted_with_reasons(self):
        request = Mock()
        for extra, reason in (({"event_type": "button_press"}, "not_motion"), ({"event_id": "bad"}, "malformed_id"),
                              ({"received_at": stamp(NOW-31)}, "stale_receipt")):
            self.assertFalse(app.deliver_motion(self.motion(**extra), NOW, request, {}, self.stats))
            self.assertEqual(self.stats.data["last"]["reason"], reason)
        request.assert_not_called()

    def test_stats_file_is_written_for_the_setup_page(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            stats = app.Stats(Path(d) / "s.json")
            app.deliver_motion(self.motion(), NOW, Mock(), {}, stats)
            import json
            data = json.loads((Path(d) / "s.json").read_text())
            self.assertEqual((data["received"], data["delivered"], data["last"]["key"]), (1, 1, "drivel"))

    def test_owner_options_loaded_safely(self):
        import tempfile, json
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "options.json"
            f.write_text(json.dumps({"camera_map": ["Side Of House 2=side"]}))
            self.assertEqual(app.load_options(f), ["Side Of House 2=side"])
            f.write_text("{")
            self.assertEqual(app.load_options(f), [])
            self.assertEqual(app.load_options(Path(d) / "missing.json"), [])

    def test_config_schema_and_upstream_pin(self):
        root = Path(__file__).resolve().parents[1] / "horus_blink_event_receiver"
        cfg = (root / "config.yaml").read_text()
        self.assertIn("version: 0.1.2", cfg)
        self.assertIn("camera_map", cfg)
        self.assertIn("ha-blink-live-events:v0.1.6", (root / "Dockerfile").read_text())
