import sys
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"horus_dashboard_manager"))
import camera_reliability_workflow as w

class CameraWorkflowTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)/"journal.json"
        p=patch.object(w,"STATE",self.path);p.start();self.addCleanup(p.stop)
        self.args=(Mock(),Mock(),Mock(),threading.RLock())

    def test_config_failure_does_not_restart(self):
        with patch.object(w,"version_ready",return_value=True), patch.object(w.assets,"pending",return_value=[]), patch.object(w,"prior_plan",return_value="plan"), patch.object(w.assets,"fetch_bytes"), patch.object(w.native,"stage"), patch.object(w,"verify_config",side_effect=ValueError("bad config")), patch.object(w,"core") as core:
            with self.assertRaises(ValueError):
                w.approve(*self.args)
            core.assert_not_called()
        self.assertEqual(w.status()["phase"],"staging_blocked")

    def test_restart_intent_written_before_request_and_not_retried(self):
        def core(path,method):
            self.assertEqual(w.status()["phase"],"restart_requested")
            raise TimeoutError()
        with patch.object(w,"core",side_effect=core) as request, patch.object(w,"resume",return_value="verifying") as resume:
            self.assertEqual(w.request_restart({"phase":"restart_requested","plan":"pin"},*self.args),"verifying")
            request.assert_called_once_with("services/homeassistant/restart","POST")
            resume.assert_called_once()

    def test_activation_checks_native_before_assets(self):
        w.save({"phase":"restart_requested","plan":"pin"})
        with patch.object(w,"version_ready",return_value=False), patch.object(w.time,"monotonic",side_effect=[0,0,241]), patch.object(w.time,"sleep"), patch.object(w.assets,"install") as install:
            w.wait_and_activate(*self.args)
            install.assert_not_called()
        self.assertEqual(w.status()["phase"],"restart_requested")

    def test_exact_native_readiness_allows_verified_asset_install(self):
        w.save({"phase":"restart_requested","plan":"pin"})
        with patch.object(w,"version_ready",return_value=True) as ready, patch.object(w.assets,"plan_hash",return_value="pin"), patch.object(w.assets,"install",return_value="backup") as install, patch.object(w.assets,"finish") as finish, patch.object(w.assets,"verify") as verify:
            w.wait_and_activate(*self.args)
            ready.assert_called_once_with("1.2.4")
            install.assert_called_once()
            finish.assert_called_once_with("backup")
            verify.assert_called_once()
        self.assertEqual(w.status()["phase"],"installed")
        self.assertEqual(w.status()["asset_backup"],"backup")

    def test_unexpected_dashboard_state_blocks_activation(self):
        w.save({"phase":"restart_requested","plan":"pin"})
        with patch.object(w,"version_ready",return_value=True), patch.object(w.assets,"plan_hash",return_value="changed"), patch.object(w.assets,"install") as install:
            w.wait_and_activate(*self.args)
            install.assert_not_called()
        self.assertEqual(w.status()["phase"],"activation_blocked")
