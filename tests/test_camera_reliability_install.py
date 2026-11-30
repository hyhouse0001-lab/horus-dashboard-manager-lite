import base64
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "horus_dashboard_manager"))
import camera_reliability_install as p
import household_watchdogs_install as old

class PlaybackInstallTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.cfg=self.root/"configuration.yaml"
        self.original=b"default_config:\nhorus_blink_recovery:\n"
        self.cfg.write_bytes(self.original)
        self.target=self.root/"custom_components"/old.BLINK
        self.target.mkdir(parents=True)
        self.backup=self.root/"backup"
        self.before={"manifest.json":b'{"domain":"horus_blink_recovery","version":"1.2.3"}',"__init__.py":b"x=1\n","policy.py":b"x=3\n"}
        self.after={**self.before,"manifest.json":b'{"domain":"horus_blink_recovery","version":"1.2.4"}',"__init__.py":b"x=2\n"}
        for n,b in self.before.items(): (self.target/n).write_bytes(b)
        pins=lambda files:{n:(old.blob(b),len(b)) for n,b in files.items()}
        for key,value in (("PREVIOUS",pins(self.before)),("NEW",pins(self.after)),("CHANGED",pins({n:self.after[n] for n in ("manifest.json","__init__.py")}))):
            q=patch.object(p,key,value);q.start();self.addCleanup(q.stop)
    def fetch(self,path,ref):
        self.assertEqual(ref,p.REF)
        raw=self.after[path.removeprefix(old.SOURCES[old.BLINK])]
        return {"encoding":"base64","sha":old.blob(raw),"content":base64.b64encode(raw).decode()}
    def test_stage_and_rollback_no_config_write(self):
        p.stage(self.fetch,self.root,self.backup)
        self.assertEqual((self.target/"__init__.py").read_bytes(),b"x=2\n")
        self.assertEqual(self.cfg.read_bytes(),self.original)
        p.unstage(self.root,self.backup)
        self.assertEqual((self.target/"__init__.py").read_bytes(),b"x=1\n")
        self.assertEqual(self.cfg.read_bytes(),self.original)
    def test_refuses_unexpected_installed_version(self):
        (self.target/"policy.py").write_bytes(b"local edit")
        with self.assertRaises(ValueError): p.stage(self.fetch,self.root,self.backup)
        self.assertFalse(self.backup.exists())
    def test_refuses_corrupt_payload(self):
        self.after["__init__.py"]=b"tampered"
        with self.assertRaises(ValueError): p.stage(self.fetch,self.root,self.backup)
        self.assertEqual((self.target/"__init__.py").read_bytes(),b"x=1\n")
        self.assertFalse(self.backup.exists())
    def test_refuses_modified_rollback(self):
        p.stage(self.fetch,self.root,self.backup)
        (self.target/"policy.py").write_bytes(b"local edit")
        with self.assertRaises(ValueError): p.unstage(self.root,self.backup)
