import base64
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "horus_dashboard_manager"))
import nanit_latency_upgrade as upgrade

def spec(raw):
    return hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest(), len(raw)

class NanitLatencyUpgradeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.target = self.root / "custom_components" / upgrade.DOMAIN
        self.target.mkdir(parents=True)
        self.backup = self.root / "backup.json"
        self.old = {"__init__.py": b"x = 1\n", "manifest.json": b'{"version":"0.2.0"}', "model.py": b"x = 3\n"}
        self.new = {"__init__.py": b"x = 2\n", "manifest.json": json.dumps({"domain": upgrade.DOMAIN, "version":"0.2.1"}).encode()}
        for name, raw in self.old.items():
            (self.target / name).write_bytes(raw)
        self.cfg = self.root / "configuration.yaml"
        self.cfg.write_text("unchanged\n")
        for attr, data in (("BASE", self.old), ("NEW", self.new)):
            p = patch.object(upgrade, attr, {n: spec(v) for n,v in data.items()})
            p.start()
            self.addCleanup(p.stop)

    def fetch(self, path, ref):
        self.assertEqual(ref, upgrade.REF)
        raw = self.new[path.rsplit("/", 1)[-1]]
        return {"encoding":"base64", "sha":spec(raw)[0], "content":base64.b64encode(raw).decode()}

    def test_stage_and_restore(self):
        upgrade.stage(self.fetch, self.root, self.backup)
        for name, raw in self.new.items():
            self.assertEqual((self.target / name).read_bytes(), raw)
        self.assertEqual(self.cfg.read_text(), "unchanged\n")
        upgrade.unstage(self.root, self.backup)
        for name, raw in self.old.items():
            self.assertEqual((self.target / name).read_bytes(), raw)
        self.assertFalse(self.backup.exists())

    def test_modified_baseline_refuses_before_backup(self):
        (self.target / "__init__.py").write_text("changed")
        with self.assertRaises(ValueError):
            upgrade.stage(self.fetch, self.root, self.backup)
        self.assertFalse(self.backup.exists())

    def test_wrong_candidate_refuses_before_backup(self):
        def corrupt(path, ref):
            result = self.fetch(path, ref)
            result["content"] = base64.b64encode(b"corrupt").decode()
            return result
        with self.assertRaises(ValueError):
            upgrade.stage(corrupt, self.root, self.backup)
        self.assertFalse(self.backup.exists())

    def test_interrupted_stage_can_restore(self):
        upgrade.stage(self.fetch, self.root, self.backup)
        (self.target / "manifest.json").write_bytes(self.old["manifest.json"])
        upgrade.unstage(self.root, self.backup)
        self.assertEqual((self.target / "__init__.py").read_bytes(), self.old["__init__.py"])

    def test_rollback_refuses_unrelated_changes(self):
        upgrade.stage(self.fetch, self.root, self.backup)
        (self.target / "__init__.py").write_text("changed")
        with self.assertRaises(ValueError):
            upgrade.unstage(self.root, self.backup)
        self.assertTrue(self.backup.exists())

if __name__ == "__main__":
    unittest.main()
