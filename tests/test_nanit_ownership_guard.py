import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "horus_dashboard_manager"))
import nanit_ownership_guard as g

class Fake:
    def __init__(self, disabled=None, preload=True, relay_disabled=None):
        self.original = {"entity_id":g.ORIGINAL,"platform":"nanit","disabled_by":disabled}
        self.relay = {"entity_id":g.RELAY,"platform":"generic","disabled_by":relay_disabled}
        self.preload = preload
        self.writes = []
    def __call__(self, kind, entity, **fields):
        if kind == "config/entity_registry/get":
            return dict(self.original if entity == g.ORIGINAL else self.relay)
        if kind == "camera/get_prefs":
            return {"preload_stream":self.preload}
        self.writes.append((kind,entity,fields))
        if kind == "camera/update_prefs":
            self.preload = fields["preload_stream"]
        elif kind == "config/entity_registry/update":
            self.original["disabled_by"] = fields["disabled_by"]
        else:
            raise AssertionError(kind)
        return {}

class OwnershipTests(unittest.TestCase):
    def test_correct_only_original_then_idempotent(self):
        f=Fake()
        self.assertEqual(g.enforce(f),"corrected")
        self.assertEqual(f.writes,[("camera/update_prefs",g.ORIGINAL,{"preload_stream":False}),("config/entity_registry/update",g.ORIGINAL,{"disabled_by":"user"})])
        self.assertEqual(g.enforce(f),"already_disabled")
        self.assertEqual(len(f.writes),2)
    def test_manual_working_state_untouched(self):
        f=Fake(disabled="user",preload=False)
        self.assertEqual(g.enforce(f),"already_disabled")
        self.assertFalse(f.writes)
    def test_wrong_identity_or_disabled_relay_blocks(self):
        f=Fake(relay_disabled="user")
        self.assertEqual(g.enforce(f),"blocked_identity")
        f=Fake(); f.original["platform"]="generic"
        self.assertEqual(g.enforce(f),"blocked_identity")
        self.assertFalse(f.writes)
    def test_preload_off_avoids_unneeded_write(self):
        f=Fake(preload=False)
        self.assertEqual(g.enforce(f),"corrected")
        self.assertEqual(len(f.writes),1)
    def test_unknown_preference_never_disables(self):
        f=Fake(preload=None)
        self.assertEqual(g.enforce(f),"blocked_preferences")
        self.assertFalse(f.writes)

if __name__ == "__main__":
    unittest.main()
