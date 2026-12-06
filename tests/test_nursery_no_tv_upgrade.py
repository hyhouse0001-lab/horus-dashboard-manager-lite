"""Nursery installer transaction checks, no Home Assistant calls."""
import base64
import pathlib
import sys
import tempfile
import unittest
from unittest.mock import patch, Mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "horus_dashboard_manager"))
import nursery_no_tv_upgrade as u
import manager

class Nursery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(patch.stopall)
        root = pathlib.Path(tmp.name)
        (root / "www/horus").mkdir(parents=True)
        a = u.assets
        patch.object(a, "ROOT", root / "www/horus").start()
        patch.object(a, "JOURNALS", root / "journal").start()
        self.old, self.new, self.sports = b"fullpage", b"nursery", b"sports"
        def spec(name, data):
            return {"path":name,"size":len(data),"sha256":a.digest(data),"register":True}
        prior = spec("horus-security-kiosk.js", self.old)
        new = spec(prior["path"], self.new)
        sports = spec("horus-sports-data.js", self.sports)
        patch.object(u, "PRIOR", prior).start()
        patch.object(u, "ASSET", {"ref":"a"*40,"files":[new]}).start()
        patch.object(u, "SPORTS", {"ref":"b"*40,"files":[sports]}).start()
        patch.object(u.prior,"phase",side_effect=lambda r:"installed" if a.read(prior["path"])==self.old and a.read(sports["path"])==self.sports else "waiting").start()
        patch.object(u.fullpage.security.velocity,"native_intact",return_value=True).start()
        a.atomic(a.path(prior["path"]),self.old)
        a.atomic(a.path(sports["path"]),self.sports)
        self.rows=[{"id":"1",**a.desired(prior)},{"id":"2",**a.desired(sports)}]
        self.fetch=Mock(return_value={"type":"file","encoding":"base64","content":base64.b64encode(self.new).decode()})
    def resource(self, action, **kw):
        if action=="list":
            return [dict(x) for x in self.rows]
        if action=="update":
            for i,r in enumerate(self.rows):
                if r["id"]==kw["resource_id"]:
                    self.rows[i]={"id":r["id"],"url":kw["url"],"type":kw["res_type"]}
                    return
        raise AssertionError(action)
    def test_transaction_and_rollback(self):
        original=self.resource("list")
        self.assertEqual(u.phase(self.resource),"new")
        u.apply(self.fetch,self.resource)
        self.assertEqual(u.phase(self.resource),"installed")
        self.assertEqual(u.assets.read("horus-sports-data.js"),self.sports)
        u.restore(self.resource)
        self.assertEqual(u.phase(self.resource),"new")
        self.assertEqual(self.resource("list"),original)
        u.apply(self.fetch,self.resource)
        self.assertEqual(u.phase(self.resource),"installed")
    def test_wrong_predecessor_refuses(self):
        u.assets.atomic(u.assets.path("horus-security-kiosk.js"),b"unknown")
        with self.assertRaises(ValueError):
            u.apply(self.fetch,self.resource)
        self.fetch.assert_not_called()
    def test_failed_finish_restores(self):
        original=self.resource("list")
        with patch.object(u.assets,"finish",side_effect=OSError("disk")):
            with self.assertRaises(OSError):
                u.apply(self.fetch,self.resource)
        self.assertEqual(self.resource("list"),original)
        self.assertEqual(u.assets.read("horus-security-kiosk.js"),self.old)
    def test_manager_guard(self):
        with patch.object(manager,"nursery_no_tv_phase",return_value="new"):
            self.assertIs(manager.current_advanced_release(),manager.NURSERY_NO_TV_ADVANCED_RELEASE)
        with patch.object(manager,"nursery_no_tv_phase",return_value="installed"):
            for route in ("/nursery-paired-rollback","/hatch-player-rollback","/nursery-polish-rollback","/nursery-rollback","/fullpage-rollback","/security-center-rollback","/sports-record-rollback"):
                with self.assertRaises(manager.BridgeError):
                    manager.require_current_advanced_action(route)

class ExactNurseryPins(unittest.TestCase):
    def test_exact_review_candidate_pin(self):
        self.assertEqual(u.REF, "fb9d1e9f5b26515c6735803da92fb82041cee80f")
        self.assertEqual(u.ASSET["files"], [{"path":"horus-security-kiosk.js","size":491793,"sha256":"f166595ec46b88d54602c5c1f116473e03564c3ef0fa0b824add0f4cb22cd5b1","register":True}])
