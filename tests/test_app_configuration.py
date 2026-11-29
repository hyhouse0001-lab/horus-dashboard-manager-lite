import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "horus_dashboard_manager"))
import app_configuration as a

class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.options = dict(enabled=False, relay_ip="", camera_ip="", baby_uid="", rtsp_password="", previous_preload_disabled=False)
        self.raw = dict(schema=1,target=a.SLUG,relay_ip="192.168.1.208",camera_ip="192.168.1.157")
        self.rev = "a"*40
        self.calls=[]
        self.temp=TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path=Path(self.temp.name)/"rollback"/"config.json"
    def api(self, method, endpoint, payload=None):
        self.calls.append((method,endpoint))
        if method=="POST":
            self.options=dict(payload["options"])
        else:
            return dict(slug=a.SLUG,name=a.NAME,version="0.1.3",options=dict(self.options),network={"1935/tcp":None})
    def test_apply_rollback(self):
        _,proof=a.preview(self.raw,self.rev,"key",self.api)
        a.apply(self.raw,self.rev,proof,"key",self.api,self.path)
        self.assertEqual(self.options["camera_ip"],"192.168.1.157")
        self.assertFalse(self.options["enabled"])
        self.assertGreaterEqual(len(self.options["rtsp_password"]),24)
        self.assertEqual(self.path.stat().st_mode & 0o777,0o600)
        record=a.read_backup(self.path)
        a.rollback("key",a.fingerprint(record,"key"),self.api,self.path)
        self.assertEqual(self.options["camera_ip"],"")
        self.assertFalse(self.path.exists())
    def test_drift_and_tampering(self):
        _,proof=a.preview(self.raw,self.rev,"key",self.api)
        self.options["relay_ip"]="192.168.1.44"
        with self.assertRaises(a.ConfigError):
            a.apply(self.raw,self.rev,proof,"key",self.api,self.path)
        self.assertNotIn(("POST","options"),self.calls)
    def test_invalid(self):
        for raw in ({**self.raw,"enabled":True},{**self.raw,"target":"other"},{**self.raw,"camera_ip":"8.8.8.8"}):
            with self.assertRaises(a.ConfigError):
                a.preview(raw,self.rev,"key",self.api)
        self.options["enabled"]=True
        with self.assertRaises(a.ConfigError):
            a.preview(self.raw,self.rev,"key",self.api)
    def test_no_generic_proxy(self):
        for method,path in (("POST","restart"),("GET","../../info"),("POST","options")):
            with self.assertRaises(a.ConfigError):
                a.supervisor(method,path)
    def test_rollback_drift(self):
        _,proof=a.preview(self.raw,self.rev,"key",self.api)
        a.apply(self.raw,self.rev,proof,"key",self.api,self.path)
        record=a.read_backup(self.path)
        self.options["camera_ip"]="192.168.1.123"
        with self.assertRaises(a.ConfigError):
            a.rollback("key",a.fingerprint(record,"key"),self.api,self.path)
        self.assertTrue(self.path.exists())
