"""Mocked two-asset transaction and approval guards (no live Home Assistant)."""
import base64
import pathlib
import sys
import tempfile
import unittest
from unittest.mock import patch, Mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "horus_dashboard_manager"))
import fullpage_upgrade as u
import manager

class Fullpage(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(patch.stopall)
        p = pathlib.Path(tmp.name)
        (p / "www/horus").mkdir(parents=True)
        a = u.assets
        patch.object(a, "ROOT", p / "www/horus").start()
        patch.object(a, "JOURNALS", p / "journals").start()
        self.before = {i["path"]: ("prior-" + i["path"]).encode() for i in u.ASSET["files"]}
        self.after = {k: b"candidate-" + v for k, v in self.before.items()}
        def spec(k, v):
            return {"path": k, "size": len(v), "sha256": a.digest(v), "register": True}
        prior = {k: spec(k,v) for k,v in self.before.items()}
        patch.object(u, "PRIOR", prior).start()
        patch.object(u, "ASSET", {"ref": "a"*40, "files": [spec(k,v) for k,v in self.after.items()]}).start()
        patch.object(u.security, "phase", return_value="installed").start()
        patch.object(u.sports, "effective", return_value=("installed","prior")).start()
        patch.object(u.security.velocity, "native_intact", return_value=True).start()
        self.rows = []
        for i,(k,v) in enumerate(self.before.items()):
            a.atomic(a.path(k), v)
            self.rows.append({"id": str(i), **a.desired(prior[k])})
        self.fetch = Mock(side_effect=lambda path, ref: {"type":"file","encoding":"base64","content":base64.b64encode(self.after[path.rsplit("/",1)[-1]]).decode()})

    def resource(self, action, **kw):
        if action == "list":
            return [dict(x) for x in self.rows]
        if action == "update":
            for i, r in enumerate(self.rows):
                if r["id"] == kw["resource_id"]:
                    self.rows[i] = {"id":r["id"],"url":kw["url"],"type":kw["res_type"]}
                    return
        raise AssertionError(action)

    def test_atomic_two_file_apply_rollback_reapply(self):
        old = self.resource("list")
        self.assertEqual(u.phase(self.resource), "new")
        u.apply(self.fetch, self.resource)
        self.assertEqual(u.phase(self.resource), "installed")
        self.assertEqual({k:u.assets.read(k) for k in self.after}, self.after)
        u.restore(self.resource)
        self.assertEqual(u.phase(self.resource), "new")
        self.assertEqual({k:u.assets.read(k) for k in self.before}, self.before)
        self.assertEqual(self.resource("list"), old)
        u.apply(self.fetch, self.resource)
        self.assertEqual(u.phase(self.resource), "installed")

    def test_wrong_sports_predecessor_refuses(self):
        u.assets.atomic(u.assets.path("horus-sports-data.js"), b"unknown")
        self.assertEqual(u.phase(self.resource), "waiting")
        with self.assertRaises(ValueError):
            u.apply(self.fetch, self.resource)
        self.fetch.assert_not_called()

    def test_failed_finish_restores_both_files_and_resources(self):
        old = self.resource("list")
        with patch.object(u.assets, "finish", side_effect=OSError("disk")):
            with self.assertRaises(OSError):
                u.apply(self.fetch, self.resource)
        self.assertEqual({k:u.assets.read(k) for k in self.before}, self.before)
        self.assertEqual(self.resource("list"), old)

    def test_guard_and_card(self):
        with patch.object(manager, "fullpage_phase", return_value="new"):
            self.assertIs(manager.current_advanced_release(), manager.FULLPAGE_ADVANCED_RELEASE)
            self.assertIn("Approve &amp; Apply", manager.fullpage_card())
        with patch.object(manager, "fullpage_phase", return_value="installed"):
            for route in ("/security-center-rollback", "/sports-record-rollback", "/gallery-ready-rollback"):
                with self.assertRaises(manager.BridgeError):
                    manager.require_current_advanced_action(route)

class ExactPins(unittest.TestCase):
    def test_utf8_byte_lengths_and_digest(self):
        self.assertEqual(u.REF, "3329ec4844980f6a51a512cf0e41ae541a81f7fb")
        self.assertEqual([(i["path"], i["size"], i["sha256"]) for i in u.ASSET["files"]], [
            ("horus-security-kiosk.js", 466725, "f94012ecae0d7c706ad5a2b820fd2385ecf8fe7213159d4de24d545b93e02a10"),
            ("horus-sports-data.js", 24548, "acb913f3512dac9c2c3d463f01de09ceba8578ac8cc10fc5b01462ae65d04e4d")])
