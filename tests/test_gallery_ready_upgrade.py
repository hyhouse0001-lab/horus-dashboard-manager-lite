import pathlib,sys,tempfile,unittest,base64,threading
from unittest.mock import patch,Mock
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]/"horus_dashboard_manager"))
import asset_manager as a
import gallery_ready_upgrade as g

class GalleryReadyTransaction(unittest.TestCase):
    def test_exact_predecessor_and_rollback(self):
        with tempfile.TemporaryDirectory() as folder:
            p=pathlib.Path(folder);(p/"assets").mkdir()
            prior=b"native watchdog";after=b"readiness"
            manifest={"ref":"a"*40,"files":[{"path":"horus-security-kiosk.js","size":len(after),"sha256":a.digest(after),"register":True}]}
            old={"url":"/local/horus/horus-security-kiosk.js?v="+a.digest(prior)[:16],"type":"module"}
            rows=[{"id":"r1",**old}]
            def resource(op,**kw):
                if op=="list":return [dict(r) for r in rows]
                if op=="update":rows[0]={"id":kw["resource_id"],"url":kw["url"],"type":kw["res_type"]}
            fetch=Mock(return_value={"type":"file","encoding":"base64","content":base64.b64encode(after).decode()})
            with patch.object(a,"ROOT",p/"assets"),patch.object(a,"JOURNALS",p/"journals"),patch.object(g,"PRIOR",a.digest(prior)),patch.object(g,"PRIOR_RESOURCE",old),patch.object(g,"ASSET",manifest):
                a.atomic(a.path("horus-security-kiosk.js"),prior)
                with self.assertRaises(ValueError):g.approve(fetch,resource,None,threading.RLock(),lambda:False)
                fetch.assert_not_called()
                self.assertIn("deferred",g.approve(fetch,resource,None,threading.RLock(),lambda:True))
                self.assertTrue(g.applied(resource))
                self.assertIn("already verified",g.approve(fetch,resource,None,threading.RLock(),lambda:False))
                g.rollback(resource)
                self.assertEqual(a.read("horus-security-kiosk.js"),prior)
                self.assertEqual(rows[0]["url"],old["url"])
