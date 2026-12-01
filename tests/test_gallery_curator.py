import unittest,sys
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"horus_dashboard_manager"))
import gallery_curator as g
class CuratorTests(unittest.TestCase):
    def test_attribution(self):
        self.assertTrue(g.matches("Archibald J. Motley Jr.","Archibald Motley"))
        self.assertFalse(g.matches("After Archibald Motley","Archibald Motley"))
        self.assertTrue(g.matches("Lois Mailou Jones","Loïs Mailou Jones"))
    def test_rights_and_exact_artist(self):
        base={"id":1,"title":"Night","artist_title":"Horace Pippin","date_display":"1930","artwork_type_title":"Painting","image_id":"12345678-1234-1234-1234-123456789abc","is_public_domain":True}
        with patch.object(g,"query",return_value={"data":[base,dict(base,id=2,is_public_domain=False),dict(base,id=3,artist_title="Unknown")]}):
            rows=list(g.aic("Horace Pippin"))
            self.assertEqual([r["id"] for r in rows],["aic-1"])
    def test_network_scope(self):
        self.assertFalse(g.safe_url("https://www.artic.edu.evil.example/x",g.IMAGE_HOSTS))
        self.assertFalse(g.safe_url("http://www.artic.edu/x",g.IMAGE_HOSTS))
        self.assertFalse(g.safe_url("https://user@www.artic.edu/x",g.IMAGE_HOSTS))
        self.assertEqual(len(g.ARTISTS),40)

class ViewCapTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp=Path(tempfile.mkdtemp())
        self.patches=[patch.object(g,"ROOT",self.tmp/"www"/"curated-gallery"),patch.object(g,"STATUS",self.tmp/"status.json"),patch.object(g,"RETIRED",self.tmp/"retired.json")]
        for p in self.patches: p.start()
        g.ROOT.mkdir(parents=True)
    def tearDown(self):
        for p in self.patches: p.stop()
    def work(self,id,artist="Horace Pippin",title=None):
        import hashlib
        raw=b"\xff\xd8\xff"+bytes(2000)+id.encode()+b"\xff\xd9"
        (g.ROOT/(id+".jpg")).write_bytes(raw)
        return {"id":id,"artist":artist,"title":title or id,"image":"/local/horus/curated-gallery/"+id+".jpg","sha256":hashlib.sha256(raw).hexdigest()}
    def test_retire_split_is_exactly_at_three(self):
        rows=[self.work("aic-1"),self.work("aic-2"),self.work("aic-3")]
        ledger={rows[0]["image"]:{"displays":3},rows[1]["image"]:{"displays":2},rows[2]["image"]:{"displays":7}}
        retired={"ids":[],"works":[]}
        keep,gone=g.retire_overshown(rows,ledger,retired)
        self.assertEqual([r["id"] for r in keep],["aic-2"]);self.assertEqual({r["id"] for r in gone},{"aic-1","aic-3"})
        self.assertIn("aic-1",retired["ids"])
    def test_refresh_retires_removes_file_and_never_refetches(self):
        rows=[self.work("aic-1",title="Night"),self.work("aic-2",title="Day")]
        g.publish(rows)
        ledger={rows[0]["image"]:{"displays":3}}
        import types
        obs=types.SimpleNamespace(read=lambda:ledger,forgot=[]);obs.forget=lambda keys:obs.forgot.extend(keys)
        refetch={"id":"aic-1","artist":"Horace Pippin","title":"Night","remote":"https://www.artic.edu/x.jpg"}
        fresh={"id":"aic-9","artist":"Horace Pippin","title":"New","remote":"https://www.artic.edu/y.jpg"}
        def src(artist): yield dict(refetch); yield dict(fresh)
        src.__name__="aic"
        with patch.dict(sys.modules,{"gallery_observations":obs}),patch.object(g,"ARTISTS",["Horace Pippin"]),patch.object(g,"aic",src),patch.object(g,"cma",lambda a:iter(())),patch.object(g,"met",lambda a:iter(())),patch.object(g,"get",return_value=b"\xff\xd8\xff"+bytes(2000)+b"\xff\xd9"),patch.object(g.assets,"atomic",side_effect=lambda p,b,*m:Path(p).write_bytes(b)):
            g.refresh()
        ids={r["id"] for r in g.existing()}
        self.assertEqual(ids,{"aic-2","aic-9"},"shown-3x work retired, replaced, and not re-fetched")
        self.assertFalse((g.ROOT/"aic-1.jpg").exists())
        self.assertEqual(obs.forgot,["/local/horus/curated-gallery/aic-1.jpg"])
        self.assertIn("aic-1",g.read_retired()["ids"])
        self.assertEqual(g.read_status()["retired"],1)
    def test_ledger_unavailable_retires_nothing(self):
        rows=[self.work("aic-1")];g.publish(rows)
        import types
        def boom(): raise ValueError("x")
        obs=types.SimpleNamespace(read=boom,forget=lambda k:0)
        with patch.dict(sys.modules,{"gallery_observations":obs}),patch.object(g,"ARTISTS",[]),patch.object(g.assets,"atomic",side_effect=lambda p,b,*m:Path(p).write_bytes(b)):
            g.refresh()
        self.assertEqual([r["id"] for r in g.existing()],["aic-1"])
