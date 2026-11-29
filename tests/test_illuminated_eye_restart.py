import io
import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "horus_dashboard_manager"))
import manager

class EyeRestartTests(unittest.TestCase):
    def test_valid_config_restarts_once(self):
        calls=[]
        def request(req, timeout):
            calls.append(req.full_url)
            return io.BytesIO(json.dumps({"result":"valid"} if len(calls)==1 else []).encode())
        with patch.dict(os.environ, {"SUPERVISOR_TOKEN":"test-token"}), patch.object(manager,"urlopen",side_effect=request), patch.object(manager.threading,"Thread") as thread:
            self.assertIn("accepted", manager.validate_and_restart_eye())
            thread.return_value.start.assert_called_once()
        self.assertEqual([u.rsplit("/api/",1)[1] for u in calls], ["config/core/check_config","services/button/press","services/homeassistant/restart"])
    def test_invalid_config_does_not_restart(self):
        with patch.dict(os.environ, {"SUPERVISOR_TOKEN":"test-token"}), patch.object(manager,"urlopen",return_value=io.BytesIO(b'{"result":"invalid"}')) as request:
            with self.assertRaises(manager.BridgeError):
                manager.validate_and_restart_eye()
            self.assertEqual(request.call_count,1)
    def test_check_unavailable_does_not_restart(self):
        with patch.dict(os.environ, {"SUPERVISOR_TOKEN":"test-token"}), patch.object(manager,"urlopen",side_effect=OSError) as request:
            with self.assertRaises(manager.BridgeError):
                manager.validate_and_restart_eye()
            self.assertEqual(request.call_count,1)
