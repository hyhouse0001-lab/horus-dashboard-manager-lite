import base64
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "horus_dashboard_manager"))
import illuminated_install as i

class IlluminatedTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cfg = self.root / "configuration.yaml"
        self.original = b"default_config:\n"
        self.cfg.write_bytes(self.original)
        (self.root / "custom_components").mkdir()
        self.target = self.root / "custom_components" / i.DOMAIN
        self.backup = self.root / "backup"
        self.payload = {"manifest.json": b'{"domain":"horus_branding","version":"1.0.0"}',
                        "__init__.py": b"pass\n", "frontend/engine.js": b"// overlay\n"}
        self.pins = {p: (i.blob(b), len(b)) for p, b in self.payload.items()}
        p = patch.object(i, "FILES", self.pins)
        p.start()
        self.addCleanup(p.stop)
    def fetch(self, name, ref):
        self.assertEqual(ref, i.REF)
        raw = self.payload[name.removeprefix(i.SOURCE)]
        return {"encoding":"base64","sha":i.blob(raw),"content":base64.b64encode(raw).decode()}
    def stage(self):
        return i.stage(self.fetch,self.root,self.backup)
    def test_stage_and_rollback(self):
        self.stage()
        self.assertEqual(self.cfg.read_bytes(),i.staged_config(self.original))
        self.assertEqual((self.backup/"configuration.yaml").read_bytes(),self.original)
        self.assertEqual((self.target/"frontend/engine.js").read_bytes(),self.payload["frontend/engine.js"])
        i.unstage(self.root,self.backup)
        self.assertEqual(self.cfg.read_bytes(),self.original)
    def test_corrupt_payload_no_writes(self):
        self.payload["frontend/engine.js"] = b"corrupt"
        with self.assertRaises(ValueError):
            self.stage()
        self.assertFalse(self.target.exists())
        self.assertFalse(self.backup.exists())
        self.assertEqual(self.cfg.read_bytes(),self.original)
    def test_refuse_existing_component(self):
        self.target.mkdir()
        with self.assertRaises(ValueError):
            self.stage()
        self.assertEqual(self.cfg.read_bytes(),self.original)
    def test_rollback_refuses_subsequent_config_changes(self):
        self.stage()
        changed = self.cfg.read_bytes()+b"other: true\n"
        self.cfg.write_bytes(changed)
        with self.assertRaises(ValueError):
            i.unstage(self.root,self.backup)
        self.assertEqual(self.cfg.read_bytes(),changed)
    def test_failed_config_write_cleans_staging(self):
        with patch.object(i,"atomic_config",side_effect=OSError("write failure")):
            with self.assertRaises(OSError):
                self.stage()
        self.assertFalse(self.target.exists())
        self.assertFalse(self.backup.exists())
        self.assertEqual(self.cfg.read_bytes(),self.original)
