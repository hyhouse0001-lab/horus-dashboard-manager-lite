"""STABILIZATION review R2 §8: single nursery device authority, reversible (synthetic HA API)."""
import copy
import pathlib
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "horus_dashboard_manager"))
import nursery_authority as na
import manager

ORIGINAL = manager.nursery_awake_config()


class FakeHA:
    def __init__(self, config=ORIGINAL, nursery=True, enabled="on"):
        self.config = copy.deepcopy(config)
        self.nursery, self.enabled, self.posts = nursery, enabled, []

    def __call__(self, path, method="GET", document=None, missing=False):
        if path == na.PATH:
            if method == "POST":
                self.posts.append(copy.deepcopy(document))
                self.config = copy.deepcopy(document)
                return {"result": "ok"}
            return None if self.config is None else {"id": na.AUTOMATION_ID, **self.config}
        if path == "states/" + na.NURSERY_SENSOR:
            return {"state": "idle", "attributes": {"component_version": "1.0.1"}} if self.nursery else None
        if path == "states/" + na.ENTITY:
            return {"state": self.enabled, "attributes": {"id": na.AUTOMATION_ID}}
        raise AssertionError(path)


class Authority(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.backup = pathlib.Path(self.tmp.name)

    def test_original_does_the_helper_transition(self):
        # Answer to review §8: the 0.3.76 automation *does* perform the automatic helper change.
        self.assertTrue(na._helper_action_present(ORIGINAL))

    def test_helper_only_preserves_trigger_condition_and_helper_action(self):
        cfg = na.helper_only(ORIGINAL)
        self.assertEqual(cfg["triggers"], ORIGINAL["triggers"])
        self.assertEqual(cfg["conditions"], ORIGINAL["conditions"], "verified-Nanit-only condition preserved")
        self.assertEqual(cfg["mode"], ORIGINAL["mode"])
        self.assertEqual(cfg["actions"], [{"action": "input_boolean.turn_off", "target": {"entity_id": na.HELPER}}])
        text = str(cfg["actions"])
        self.assertNotIn("media_player", text)
        self.assertNotIn("climate", text)

    def test_full_cycle_snapshot_complete_restore(self):
        ha = FakeHA()
        self.assertEqual(na.snapshot(ha, self.backup, ORIGINAL), "recorded")
        self.assertEqual(ha.posts, [], "apply changes nothing")
        self.assertEqual(na.status(ha, self.backup), "pending")
        self.assertEqual(na.complete(ha, self.backup), "migrated")
        self.assertEqual(na._config(ha(na.PATH)), na.helper_only(ORIGINAL))
        self.assertEqual(na.complete(ha, self.backup), "migrated", "idempotent")
        self.assertEqual(len(ha.posts), 1)
        self.assertEqual(na.restore(ha, self.backup), "restored")
        self.assertEqual(na._config(ha(na.PATH)), ORIGINAL)

    def test_waits_for_horus_nursery_no_gap(self):
        ha = FakeHA(nursery=False)
        na.snapshot(ha, self.backup, ORIGINAL)
        self.assertEqual(na.complete(ha, self.backup), "waiting_for_horus_nursery")
        self.assertEqual(ha.posts, [], "old automation keeps working until the backend runs")

    def test_owner_edits_are_never_touched(self):
        edited = copy.deepcopy(ORIGINAL); edited["alias"] = "My version"
        ha = FakeHA(config=edited)
        self.assertEqual(na.snapshot(ha, self.backup, ORIGINAL), "owner_modified")
        self.assertEqual(na.complete(ha, self.backup), "skipped_owner_modified")
        self.assertEqual(ha.posts, [])

    def test_edit_after_snapshot_or_migration_preserved(self):
        ha = FakeHA()
        na.snapshot(ha, self.backup, ORIGINAL)
        ha.config["alias"] = "edited before restart"
        self.assertEqual(na.complete(ha, self.backup), "skipped_owner_modified")
        ha2, b2 = FakeHA(), self.backup / "b2"
        b2.mkdir()
        na.snapshot(ha2, b2, ORIGINAL); na.complete(ha2, b2)
        ha2.config["description"] = "owner touched it"
        with self.assertRaises(na.AuthorityError):
            na.restore(ha2, b2)

    def test_disabled_automation_not_reenabled_or_claimed(self):
        ha = FakeHA(enabled="off")
        na.snapshot(ha, self.backup, ORIGINAL)
        with self.assertRaises(na.AuthorityError):
            na.complete(ha, self.backup)

    def test_absent_automation(self):
        ha = FakeHA(config=None)
        self.assertEqual(na.snapshot(ha, self.backup, ORIGINAL), "absent")
        self.assertEqual(na.complete(ha, self.backup), "skipped_absent")
        self.assertEqual(na.restore(ha, self.backup), "nothing_to_restore")

    def test_worker_retries_until_backend_runs_then_stops(self):
        ha = FakeHA(nursery=False)
        na.snapshot(ha, self.backup, ORIGINAL)
        sleeps = []

        def sleep(s):
            sleeps.append(s)
            if len(sleeps) == 3:
                ha.nursery = True
        with patch.object(manager, "stabilization_phase", return_value="installed"), \
             patch.object(manager, "schlage_api", ha), patch.object(manager.stabilization_install, "BACKUP", self.backup):
            self.assertEqual(manager.nursery_authority_worker(sleep=sleep, attempts=10), "migrated")
        self.assertEqual(len(sleeps), 3)
        with patch.object(manager, "stabilization_phase", return_value="new"):
            self.assertEqual(manager.nursery_authority_worker(sleep=lambda s: None), "not_installed")


if __name__ == "__main__":
    unittest.main()
