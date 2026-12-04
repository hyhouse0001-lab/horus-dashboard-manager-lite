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


class TransportTests(unittest.TestCase):
    def setUp(self):
        import threading
        class Socket:
            def __init__(self):
                self.sock = None
                self._stop = threading.Event()
                self._buf = bytearray()
                self.on_close = None
                self.is_alive = False
                self.starts = 0
                self.closes = 0
                self.heartbeat_interval_sec = 600
            def init(self): pass
            def send(self, data): self.last_outgoing = data
            def start(self): self.starts += 1
            def close(self, err=None):
                self.closes += 1
                self._stop.set()
                self.is_alive = False
                if self.on_close: self.on_close(err)
            def _on_data(self): self.decoded = bytes(self._buf)
        class Client:
            def __init__(self):
                self._socket = Socket()
                self._stop = threading.Event()
                self._reconnect_lock = threading.Lock()
                self._reconnector = None
                self.heartbeat_interval_sec = 600
            def _build_login_request_packet(self): return b"login"
            def _on_message(self, tag, msg): pass
            def _on_tag_internal(self, tag, name): pass
            def _set_status(self, status): pass
        self.clock = Mock(return_value=0)
        self.dial = Mock(side_effect=lambda: Mock())
        self.client = app.reliable_client_class(Client, Socket, self.dial, self.clock)()

    def test_each_connection_has_its_own_stop_flag(self):
        self.client._connect_and_start()
        old = self.client._socket
        old.on_close = None
        old.close()
        self.client._connect_and_start()
        new = self.client._socket
        self.assertIsNot(old, new)
        self.assertTrue(old._stop.is_set())
        self.assertFalse(new._stop.is_set())
        old.close()
        self.assertEqual(old.closes, 1)
        self.assertEqual(new.starts, 1)
        self.assertEqual(new.heartbeat_interval_sec, app.FCM_HEARTBEAT_S)
        self.client.close()
        self.assertTrue(new._stop.is_set())

    def test_watchdog_counts_inbound_not_outbound(self):
        self.client._connect_and_start()
        handler = self.client._socket
        handler.on_close = None
        self.clock.return_value = app.FCM_RECEIVE_DEADLINE_S + 1
        handler.send(b"ping")
        handler._stop.wait = Mock(return_value=False)
        handler._watchdog_loop()
        self.assertTrue(handler.closed)
        self.assertEqual(handler.closes, 1)

    def test_reader_drains_tls_pending_without_select(self):
        from unittest.mock import patch
        self.client._connect_and_start()
        handler = self.client._socket
        handler.on_close = None
        handler.sock.pending.return_value = 1
        handler.sock.recv.side_effect = [b"frame", b""]
        self.clock.return_value = 9
        with patch("select.select") as ready:
            handler._read_loop()
            ready.assert_not_called()
        self.assertEqual(handler.decoded, b"frame")
        self.assertEqual(handler.last_inbound, 9)
        self.assertTrue(handler.closed)

    def test_closed_socket_cannot_start_workers_again(self):
        self.client._connect_and_start()
        handler = self.client._socket
        handler.on_close = None
        handler.close()
        handler.start()
        self.assertEqual(handler.starts, 1)

    def test_shutdown_prevents_new_socket_workers(self):
        self.client.close()
        self.client._connect_and_start()
        self.assertTrue(self.client._stop.is_set())
        self.assertEqual(self.client._socket.starts, 0)


class VelocityTests(unittest.TestCase):
    def test_description_fallback_all_non_doorbell_cameras(self):
        for name, key in app.MOTION_CAMERAS.items():
            e = event(classification="other", event_type="smart_video_description",
                      camera_name=name, created_at=stamp(NOW-2))
            request = Mock()
            self.assertEqual(app.deliver_motion(e,NOW,request), key != "doorbell")
            if key != "doorbell":
                self.assertEqual(request.call_args.args[1]["signal_kind"], "description_fallback")
                self.assertEqual(request.call_args.args[1]["key"], key)
            else:
                request.assert_not_called()

    def test_dedup_fast_and_durable_and_related_description(self):
        dispatcher = app.MotionDispatcher()
        request = Mock()
        early = event(classification="camera_motion",event_type="pir",camera_name="Back Door",
                      created_at=stamp(NOW-1))
        description = dict(early,classification="other",event_type="smart_video_description",event_id="b"*64)
        self.assertTrue(dispatcher.send(early,NOW,request))
        self.assertFalse(dispatcher.send(early,NOW,request))
        self.assertFalse(dispatcher.send(description,NOW,request))
        request.assert_called_once()
        self.assertTrue(dispatcher.send(dict(early,event_id="c"*64),NOW,request))

    def test_failed_delivery_remains_retryable(self):
        dispatcher = app.MotionDispatcher()
        e = event(classification="camera_motion",event_type="pir",camera_name="Back Door",created_at=stamp(NOW))
        request = Mock(side_effect=[OSError("temporary"),None])
        with self.assertRaises(OSError):
            dispatcher.send(e,NOW,request)
        self.assertTrue(dispatcher.send(e,NOW,request))

    def test_timestamp_provenance_and_no_text(self):
        request = Mock()
        e = event(classification="other",event_type="smart_video_description",camera_name="Front of House",
                  provider_timestamp=stamp(NOW-2),description="private")
        self.assertTrue(app.deliver_motion(e,NOW,request))
        payload=request.call_args.args[1]
        self.assertEqual(payload["timestamp_kind"],"provider_sent")
        self.assertNotIn("description",payload)
        self.assertFalse(app.deliver_motion(dict(e,received_at=stamp(NOW-31)),NOW,request))

    def test_fast_capture_does_not_wait_for_durable_delivery(self):
        from types import SimpleNamespace
        dispatcher=Mock()
        class Capture:
            def __init__(self): self.durable=0
            def handle(self,message,client): self.durable+=1
        e=event(classification="camera_motion",event_type="pir",camera_name="Back Door",created_at=stamp(NOW))
        capture=app.fast_capture_class(Capture,lambda m: {},lambda p:"camera_motion",
                                      lambda record:e,lambda:stamp(NOW),dispatcher)()
        from unittest.mock import patch
        # Real upstream _on_data_message appends the persistent ID before raw callback.
        with patch.object(app.time, "time", return_value=NOW):
            capture.handle(SimpleNamespace(persistent_id="new",sent=NOW*1000),SimpleNamespace(persistent_ids=["new"]))
        capture.fast_queue.join()
        dispatcher.send.assert_called_once_with(e)
        self.assertEqual(capture.durable,1)
        e["created_at"] = stamp(NOW-61)
        with patch.object(app.time, "time", return_value=NOW):
            capture.handle(SimpleNamespace(persistent_id="old",sent=NOW*1000),SimpleNamespace(persistent_ids=["old"]))
        capture.fast_queue.join()
        dispatcher.send.assert_called_once()
        self.assertEqual(capture.durable,2)
