import importlib.util
from pathlib import Path
import sys
import unittest

path = Path(__file__).resolve().parents[1] / "home_assistant/custom_components/horus_blink_recovery/policy.py"
spec = importlib.util.spec_from_file_location("blink_policy", path)
p = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = p
spec.loader.exec_module(p)
CELLAR = "camera.cellar_doors_cellar_doors_live"
SIDE = "camera.side_of_the_house_side_of_house_2"

class PolicyTest(unittest.TestCase):
    def test_exact_error_and_scope(self):
        for message in p.ERRORS:
            self.assertEqual(p.matching_camera(p.PREFIX + CELLAR, message), CELLAR)
            self.assertIsNone(p.matching_camera(p.PREFIX + "camera.nanit", message))
        self.assertIsNone(p.matching_camera(p.PREFIX + CELLAR, "unrelated"))
    def test_thresholds(self):
        w = p.Policy()
        self.assertIsNone(w.error(CELLAR, 100))
        self.assertIsNone(w.error(CELLAR, 109.99))
        self.assertEqual(w.error(CELLAR, 110), "refresh")
        self.assertIsNone(w.error(CELLAR, 119.99))
        self.assertEqual(w.error(CELLAR, 120), "reload")
    def test_recovery_cancels(self):
        w = p.Policy()
        w.error(CELLAR, 100)
        w.error(CELLAR, 110)
        w.recovered(CELLAR)
        self.assertIsNone(w.error(CELLAR, 120))
    def test_incident_dedup(self):
        w = p.Policy()
        w.error(CELLAR, 100)
        w.error(CELLAR, 110)
        w.error(CELLAR, 120)
        w.incidents[CELLAR].attempted = True
        self.assertIsNone(w.error(CELLAR, 140))
        self.assertIsNone(w.error(CELLAR, 261))
    def test_other_camera_not_evidence(self):
        w = p.Policy()
        w.error(CELLAR, 100)
        self.assertIsNone(w.error(SIDE, 110))
        self.assertEqual(w.error(CELLAR, 111), "refresh")
    def test_quiet_gap(self):
        w = p.Policy()
        w.error(CELLAR, 100)
        self.assertIsNone(w.error(CELLAR, 221))

if __name__ == "__main__":
    unittest.main()
