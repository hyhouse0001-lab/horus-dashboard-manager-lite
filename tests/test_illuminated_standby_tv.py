import base64
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "horus_dashboard_manager"))
import illuminated_standby_tv as p
import illuminated_renderer_guard as previous
import illuminated_install as old

class ProgressTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cfg = self.root / "configuration.yaml"
        self.cfg.write_bytes(old.FRAGMENT)
        self.target = self.root / "custom_components" / old.DOMAIN
        self.target.mkdir(parents=True)
        self.backup = self.root / "backup"
        self.before = {"__init__.py":b"pass\n","frontend/engine.js":b"old"}
        self.after = {"__init__.py":b"x=1\n","frontend/engine.js":b"new"}
        for name, raw in self.before.items():
            q = self.target / name
            q.parent.mkdir(parents=True,exist_ok=True)
            q.write_bytes(raw)
        pins = lambda values: {n:(old.blob(b),len(b)) for n,b in values.items()}
        for module, key, value in [(previous,"NEW",pins(self.before)),(p,"CHANGED",pins(self.after)),(p,"NEW",pins(self.after))]:
            patcher=patch.object(module,key,value);patcher.start();self.addCleanup(patcher.stop)
    def fetch(self,name,ref):
        self.assertEqual(ref,p.REF)
        raw=self.after[name.removeprefix(old.SOURCE)]
        return {"encoding":"base64","sha":old.blob(raw),"content":base64.b64encode(raw).decode()}
    def test_upgrade_and_restore(self):
        p.stage(self.fetch,self.root,self.backup)
        self.assertEqual((self.target/"frontend/engine.js").read_bytes(),b"new")
        self.assertEqual(self.cfg.read_bytes(),old.FRAGMENT)
        p.unstage(self.root,self.backup)
        self.assertEqual((self.target/"frontend/engine.js").read_bytes(),b"old")
    def test_wrong_revision_refused(self):
        (self.target/"frontend/engine.js").write_bytes(b"tampered")
        with self.assertRaises(ValueError):
            p.stage(self.fetch,self.root,self.backup)
        self.assertFalse(self.backup.exists())
    def test_invalid_download_no_write(self):
        self.after["frontend/engine.js"]=b"corrupt"
        with self.assertRaises(ValueError):
            p.stage(self.fetch,self.root,self.backup)
        self.assertEqual((self.target/"frontend/engine.js").read_bytes(),b"old")
        self.assertFalse(self.backup.exists())
