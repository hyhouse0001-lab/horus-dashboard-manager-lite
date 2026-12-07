import pathlib
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "horus_dashboard_manager"))
import manager


class NurseryAwakeTests(unittest.TestCase):
    def test_fixed_scope_and_unconditional_stop(self):
        c = manager.nursery_awake_config()
        self.assertEqual(c["triggers"], [{"trigger": "state", "entity_id": manager.NURSERY_STATUS, "to": "awake"}])
        self.assertIn("live_state_verified", c["conditions"][0]["value_template"])
        self.assertIn("trigger.from_state.state not in", c["conditions"][0]["value_template"])
        first = c["actions"][0]["parallel"]
        self.assertEqual([a["target"]["entity_id"] for a in first],
                         [manager.NURSERY_HELPER, manager.NURSERY_AC, manager.NURSERY_HATCH])
        self.assertEqual(first[2]["action"], "media_player.media_stop")
        self.assertTrue(all(a["continue_on_error"] for a in first))
        self.assertEqual(c["actions"][3]["state"], "off")
        self.assertEqual(c["actions"][4]["parallel"][0], first[2])

    def test_create_verify_and_record_once(self):
        c = manager.nursery_awake_config()
        live = {"state": "on", "attributes": {"id": manager.NURSERY_AWAKE_ID}}
        with tempfile.TemporaryDirectory() as d:
            marker = str(pathlib.Path(d) / "marker")
            with patch.object(manager, "NURSERY_AWAKE_MARKER", marker), patch.object(
                manager, "schlage_api", side_effect=[None, None, {}, c, live]
            ) as api:
                self.assertEqual(manager.install_nursery_awake_once(), "installed and enabled")
                self.assertEqual(api.call_count, 5)
                self.assertEqual(api.call_args_list[2].args, ("config/automation/config/" + manager.NURSERY_AWAKE_ID, "POST", c))
                self.assertEqual(manager.install_nursery_awake_once(), "already recorded")
                self.assertEqual(api.call_count, 5)

    def test_preserve_conflicting_owner_config(self):
        with tempfile.TemporaryDirectory() as d:
            with patch.object(manager, "NURSERY_AWAKE_MARKER", str(pathlib.Path(d) / "marker")), patch.object(
                manager, "schlage_api", return_value={"alias": "Owner edited"}
            ) as api:
                with self.assertRaisesRegex(manager.BridgeError, "differs"):
                    manager.install_nursery_awake_once()
                self.assertEqual(api.call_count, 1)

    def test_never_enable_disabled_existing_automation(self):
        c = manager.nursery_awake_config()
        live = {"state": "off", "attributes": {"id": manager.NURSERY_AWAKE_ID}}
        with tempfile.TemporaryDirectory() as d:
            with patch.object(manager, "NURSERY_AWAKE_MARKER", str(pathlib.Path(d) / "marker")), patch.object(
                manager, "schlage_api", side_effect=[c, c, live]
            ) as api:
                with self.assertRaisesRegex(manager.BridgeError, "not enabled"):
                    manager.install_nursery_awake_once()
                self.assertEqual(api.call_count, 3)
