"""Native timing and combined staging candidate tests."""
import importlib.util
import pathlib
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT=pathlib.Path(__file__).resolve().parents[1]/"horus_dashboard_manager"
sys.path.insert(0,str(ROOT))
import reflex_suite_install as suite
spec=importlib.util.spec_from_file_location("suite_timing",ROOT/"reflex_suite_payload"/"timing.py")
timing=importlib.util.module_from_spec(spec)
spec.loader.exec_module(timing)

class Timing(unittest.TestCase):
    def setUp(self):
        self.now=time.time()
        self.l=timing.Ledger()
        self.row=self.l.begin(at=self.now-.025,received=self.now,detector="local",
                              sample_at=self.now-.04,decision_at=self.now-.025,received_mono=10)
        self.l.publish(self.row,self.now+.01,10.01)
    def report(self, **kwargs):
        data=dict(event_id=self.row["id"],status="visible_live",reason="gallery_home",
                  stages=dict(kiosk_receipt=0,gallery_dismissed=10,background_selected=15,
                              home_rendered=20,first_paint=30,advancing_frame=40),
                  clock=dict(receipt_wall_ms=self.now*1000+10,offset_ms=5,rtt_ms=10))
        data.update(kwargs)
        return self.l.report(data,self.now+.1,10.1)
    def test_correlated_timing(self):
        row=self.report()
        self.assertEqual(row["publish_delay_ms"],10)
        self.assertAlmostEqual(row["server_to_visible_ms"],55,delta=1)
        self.assertAlmostEqual(row["detected_to_visible_ms"],80,delta=1)
        self.assertEqual(row["clock"]["uncertainty_ms"],5)
        with self.assertRaises(ValueError):self.report()
    def test_reject_invalid(self):
        for values in (dict(event_id="unknown"),dict(stages=dict(kiosk_receipt=0)),
                       dict(stages=dict(kiosk_receipt=0,background_selected=5,home_rendered=4,
                                        first_paint=6,advancing_frame=7))):
            with self.assertRaises(ValueError):self.report(**values)
        self.assertEqual(self.row["status"],"pending")
    def test_suppressed_not_visible(self):
        result=self.report(status="suppressed",reason="ineligible",stages=dict(kiosk_receipt=0))
        self.assertIsNone(result["server_to_visible_ms"])
    def test_synthetic_separate_and_expiry(self):
        other=self.l.begin(at=self.now,received=self.now,detector="test",synthetic=True)
        self.assertEqual(self.l.latest(False)["id"],self.row["id"])
        self.assertEqual(self.l.latest(True)["id"],other["id"])
        self.assertTrue(self.l.expire(self.now+61))
        self.assertEqual(other["status"],"timeout")
        for _ in range(200): self.l.begin(at=self.now,received=self.now,detector="test",synthetic=True)
        self.assertEqual(len(self.l.rows),timing.LIMIT)
    def test_restart_pending_is_timeout(self):
        restored=timing.Ledger(self.l.snapshot())
        self.assertEqual(restored.latest(False)["status"],"timeout")

class Installer(unittest.TestCase):
    def test_payload_and_pins(self):
        self.assertEqual(set(suite.candidate()),set(suite.FILES))
        self.assertEqual(suite.predecessor()[suite.NANIT],suite.reflex.pins(suite.reflex.candidate()))
        self.assertEqual(len(suite.ASSET["files"][0]["sha256"]),64)
    def test_two_component_swap_and_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=pathlib.Path(tmp); cfg=root/"configuration.yaml";cfg.write_bytes(b"test")
            before={"a":{"one":b"old-a"},"b":{"one":b"old-b"}}
            after={"a":{"one":b"new-a"},"b":{"one":b"new-b"}}
            targets={k:root/k for k in before}
            for k,target in targets.items():
                target.mkdir();(target/"one").write_bytes(before[k]["one"])
            bp={k:suite.reflex.pins(v) for k,v in before.items()}
            ap={k:suite.reflex.pins(v) for k,v in after.items()}
            suite.replace_all(targets,after,bp,ap,cfg,b"test")
            self.assertTrue(suite.matches(targets,ap))
            suite.replace_all(targets,before,ap,bp,cfg,b"test")
            self.assertTrue(suite.matches(targets,bp))
            real=suite.hw._swap
            def fail_second(target,replacement):
                if target==targets["b"]:raise OSError("simulated failure")
                return real(target,replacement)
            with patch.object(suite.hw,"_swap",side_effect=fail_second):
                with self.assertRaises(OSError):suite.replace_all(targets,after,bp,ap,cfg,b"test")
            self.assertTrue(suite.matches(targets,bp))
            self.assertEqual(cfg.read_bytes(),b"test")
    def test_frontend_gate(self):
        from threading import RLock
        with self.assertRaises(ValueError):suite.approve_frontend(None,None,RLock(),lambda:False)

    def test_approval_does_not_run_before_predecessor_verified(self):
        from threading import RLock
        from unittest.mock import Mock
        with patch.object(suite,"phase",return_value="recovery_required"), patch.object(suite,"stage") as stage:
            with self.assertRaises(ValueError):suite.apply(None,None,RLock(),Mock())
            stage.assert_not_called()

    def test_config_failure_rolls_back_native_before_frontend(self):
        from threading import RLock
        from unittest.mock import Mock
        with patch.object(suite,"phase",return_value="new"), patch.object(suite,"stage"), patch.object(suite,"rollback_native") as rollback, patch.object(suite,"approve_frontend") as frontend:
            with self.assertRaises(ValueError):suite.apply(None,None,RLock(),Mock(side_effect=ValueError("configuration invalid")))
            rollback.assert_called_once()
            frontend.assert_not_called()

if __name__=="__main__":unittest.main()
