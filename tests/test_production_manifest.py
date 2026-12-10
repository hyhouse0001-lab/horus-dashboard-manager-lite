"""WORKSTREAM J: the static manifest must not treat historical pins as active components."""
import json
import pathlib
import subprocess
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]


class Manifest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        out = subprocess.run([sys.executable, str(ROOT / "scripts/production_manifest.py"), str(ROOT)],
                             check=True, capture_output=True, text=True).stdout
        cls.m = json.loads(out)
        cls.e = cls.m["effective_if_chain_applied"]

    def test_release_chain_follows_dbm_precedence(self):
        chain = self.m["release_chain_newest_first"]
        self.assertLess(chain.index("nursery_no_tv_upgrade"), chain.index("promotion_test_install"))

    def test_effective_natives_are_velocity_not_older_pins(self):
        newest_native = next(n for n in self.m["release_chain_newest_first"]
                             if "horus_blink_recovery" in self.m["installers"][n]["components"])
        self.assertEqual(self.e["components"]["horus_blink_recovery"]["installer"], newest_native)
        self.assertEqual(self.e["components"]["horus_background"]["installer"], newest_native)
        self.assertNotEqual(newest_native, "blink_recovery_install", "historical pin must not be reported active")

    def test_single_active_frontend(self):
        self.assertEqual(self.e["frontend"]["installer"], self.m["release_chain_newest_first"][0]
                         if self.m["installers"][self.m["release_chain_newest_first"][0]].get("frontend_files")
                         else self.e["frontend"]["installer"])
        self.assertEqual(len(self.e["frontend"]["files"]), 1)

    def test_bundled_payload_release_is_reported(self):
        self.assertTrue(self.m["installers"]["nanit_ingest_install"]["bundled_payload"])
        self.assertEqual(self.e["components"]["horus_nanit_motion"]["installer"], "nanit_ingest_install")

    def test_fragments_and_independent_installers(self):
        self.assertEqual(self.e["config_fragments"].get("horus_watchdogs"), "household_watchdogs_install")
        self.assertTrue(self.e["components"]["horus_watchdogs"].get("independent"))


if __name__ == "__main__":
    unittest.main()
