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
            rows=g.aic("Horace Pippin")[0]
            self.assertEqual([r["id"] for r in rows],["aic-1"])
    def test_network_scope(self):
        self.assertFalse(g.safe_url("https://www.artic.edu.evil.example/x",g.IMAGE_HOSTS))
        self.assertFalse(g.safe_url("http://www.artic.edu/x",g.IMAGE_HOSTS))
        self.assertFalse(g.safe_url("https://user@www.artic.edu/x",g.IMAGE_HOSTS))
        self.assertEqual(len(g.ARTISTS),40)


import json, tempfile, types, hashlib
JPEG=lambda tag=b"": b"\xff\xd8\xff"+bytes(2000)+tag+b"\xff\xd9"
class Env:
    """Isolated curator filesystem + fake ledger + fake museum sources."""
    def __init__(self):
        self.tmp=Path(tempfile.mkdtemp());www=self.tmp/"www"/"curated-gallery";www.mkdir(parents=True)
        self.ledger={};self.forgot=[]
        obs=types.SimpleNamespace(read=lambda:self.ledger,forget=lambda keys:self.forgot.extend(keys),prune=lambda active:0)
        self.p=[patch.object(g,"ROOT",www),patch.object(g,"STATUS",self.tmp/"status.json"),patch.object(g,"RETIRED",self.tmp/"retired.json"),
                patch.object(g,"JOURNAL",self.tmp/"journal.json"),patch.object(g,"PROGRESS",self.tmp/"progress.json"),patch.object(g,"QUARANTINE",self.tmp/"q"),
                patch.dict(sys.modules,{"gallery_observations":obs}),patch.object(g,"ARTISTS",["Horace Pippin"]),
                patch.object(g.assets,"atomic",side_effect=lambda p,b,*m:Path(p).write_bytes(b)),patch.object(g,"get",side_effect=self.fetch)]
        self.images={}
    def fetch(self,url,hosts,limit): return self.images.get(url,JPEG(url.encode()))
    def __enter__(self):
        for x in self.p: x.start()
        return self
    def __exit__(self,*a):
        for x in self.p: x.stop()
    def work(self,id,title=None,year="1940",shows=0,last=0):
        raw=JPEG(id.encode());(g.ROOT/(id+".jpg")).write_bytes(raw)
        r={"id":id,"artist":"Horace Pippin","title":title or id,"year":year,"source":"Art Institute of Chicago","image":"/local/horus/curated-gallery/"+id+".jpg","sha256":hashlib.sha256(raw).hexdigest()}
        if shows: self.ledger[r["image"]]={"displays":shows,"last_displayed":last}
        return r
def remote(id,title,year="1940"):
    return {"id":id,"artist":"Horace Pippin","title":title,"year":year,"source":"x","remote":"https://www.artic.edu/"+id+".jpg"}
def src(name,pages):
    """pages: {cursor: (records, next)}; records the cursors it was asked for."""
    calls=[]
    def f(artist,cursor=None):
        calls.append(cursor)
        recs,nxt=pages[cursor]
        return [dict(r) for r in recs],nxt
    f.__name__=name;f.calls=calls
    return f
NOW=2_000_000_000
@patch.object(g,"STRICT_VIEW_CAP",True)
class ThreeShowingsTests(unittest.TestCase):
    def test_retirement_threshold_and_on_wall_protection(self):
        with Env() as e:
            rows=[e.work("aic-1",shows=3,last=0),e.work("aic-2",shows=2),e.work("aic-3",shows=3,last=NOW*1000-60_000)]
            self.assertEqual([r["id"] for r in g.select_retirements(rows,e.ledger,NOW*1000)],["aic-1"],"3rd showing retires; a work shown 1 min ago may be on the wall")
    def test_cycle_retires_transactionally_replaces_and_never_refetches(self):
        with Env() as e:
            rows=[e.work("aic-1",title="Night",shows=3),e.work("aic-2",title="Day")];g.publish(rows)
            s=src("aic",{None:([remote("aic-1","Night"),remote("met-7","The Night","1940"),remote("aic-9","New")],None)})
            with patch.object(g,"SOURCES",(s,)),patch.object(g,"RESERVE_LOW",5),patch.object(g,"RESERVE_FILL",5):
                st=g.cycle(now_s=NOW)
            ids={r["id"] for r in g.existing()}
            self.assertEqual(ids,{"aic-2","aic-9"},"retired id and its cross-museum copy are never fetched; replacement added")
            self.assertEqual((st["retired"],st["duplicates"]),(1,1))
            self.assertFalse((g.ROOT/"aic-1.jpg").exists());self.assertTrue((g.QUARANTINE/"aic-1.jpg").exists(),"file quarantined, not destroyed")
            h=g.read_retired()["works"]["aic-1"];self.assertEqual((h["displays"],h["key"]),(3,"horace pippin|night|1940"))
            self.assertFalse(g.JOURNAL.exists());self.assertEqual(e.forgot,["/local/horus/curated-gallery/aic-1.jpg"])
            cat=json.loads((g.ROOT/"catalog.json").read_text());self.assertEqual(cat["shown"],{"/local/horus/curated-gallery/aic-1.jpg":3})
    def test_history_is_never_evicted_and_corruption_fails_closed(self):
        with Env() as e:
            g.save_retired({"schema":2,"works":{f"aic-{i}":{"key":f"k{i}"} for i in range(30000)}})
            self.assertEqual(len(g.read_retired()["works"]),30000,"no eviction")
            g.RETIRED.write_text("{corrupt");g.RETIRED.with_suffix(".json.bak").unlink(missing_ok=True)
            rows=[e.work("aic-1",shows=3)];g.publish(rows)
            s=src("aic",{None:([remote("aic-5","X")],None)})
            with patch.object(g,"SOURCES",(s,)):
                st=g.cycle(now_s=NOW)
            self.assertEqual(st["phase"],"blocked");self.assertEqual(s.calls,[],"no fetching while history is unreadable")
            self.assertTrue((g.ROOT/"aic-1.jpg").exists(),"nothing retired while history is unreadable")
    def test_corrupt_history_uses_last_good_backup(self):
        with Env() as e:
            g.save_retired({"schema":2,"works":{"aic-1":{"key":"a"}}});g.save_retired({"schema":2,"works":{"aic-1":{"key":"a"},"aic-2":{"key":"b"}}})
            g.RETIRED.write_text("garbage")
            d=g.read_retired();self.assertTrue(d["restored_from_backup"]);self.assertIn("aic-1",d["works"])
    def test_interrupted_retirement_rolls_forward(self):
        with Env() as e:
            rows=[e.work("aic-1",shows=3),e.work("aic-2")];g.publish(rows)
            with patch.object(g,"_apply",side_effect=OSError("power loss")):
                with self.assertRaises(OSError): g.retire(rows,[rows[0]],e.ledger)
            self.assertTrue(g.JOURNAL.exists());self.assertIn("aic-1",{r["id"] for r in g.existing()})
            self.assertTrue(g.recover());self.assertEqual({r["id"] for r in g.existing()},{"aic-2"})
            self.assertIn("aic-1",g.read_retired()["works"]);self.assertFalse(g.JOURNAL.exists())
            self.assertFalse(g.recover(),"idempotent")
    def test_restore_is_reversible_and_keeps_history_and_count(self):
        with Env() as e:
            rows=[e.work("aic-1",shows=3)];g.publish(rows);g.retire(rows,rows,e.ledger)
            self.assertEqual(g.restore(["aic-1"]),["aic-1"])
            self.assertIn("aic-1",{r["id"] for r in g.existing()})
            h=g.read_retired()["works"]["aic-1"];self.assertIn("restored_at",h);self.assertEqual(h["displays"],3)
    def test_paging_progress_persists_and_exhaustion_recorded(self):
        with Env() as e:
            g.publish([])
            s=src("aic",{None:([remote("aic-1","A")],2),2:([remote("aic-2","B")],None)})
            with patch.object(g,"SOURCES",(s,)),patch.object(g,"RESERVE_LOW",10),patch.object(g,"RESERVE_FILL",10),patch.object(g,"PER_ARTIST",10):
                g.cycle(now_s=NOW);g.cycle(now_s=NOW+900);g.cycle(now_s=NOW+1800)
            self.assertEqual(s.calls,[None,2],"resumes at page 2, then stops: exhausted")
            self.assertIn("aic|horace pippin",g.read_progress()["exhausted"])
            self.assertEqual({r["id"] for r in g.existing()},{"aic-1","aic-2"})
    def test_rate_limit_backs_off_per_source(self):
        with Env() as e:
            g.publish([])
            def limited(artist,cursor=None): limited.n+=1;raise g.RateLimited(600)
            limited.n=0;limited.__name__="cma"
            with patch.object(g,"SOURCES",(limited,)):
                st=g.cycle(now_s=NOW);g.cycle(now_s=NOW+300);g.cycle(now_s=NOW+700)
            self.assertEqual(st["rate_limited"],{"cma":600});self.assertEqual(limited.n,2,"no call during the 600 s cooldown")
    def test_reserve_is_proactive(self):
        with Env() as e:
            rows=[e.work(f"aic-{i}") for i in range(5)];g.publish(rows)
            s=src("aic",{None:([remote("aic-50","Z")],None)})
            with patch.object(g,"SOURCES",(s,)),patch.object(g,"RESERVE_LOW",5),patch.object(g,"RESERVE_FILL",6),patch.object(g,"PER_ARTIST",10):
                g.cycle(now_s=NOW);self.assertEqual(s.calls,[],"reserve healthy: no API traffic")
                e.ledger[rows[0]["image"]]={"displays":2,"last_displayed":0}
                e.ledger[rows[1]["image"]]={"displays":3,"last_displayed":0}
                g.cycle(now_s=NOW+900);self.assertEqual(s.calls,[None],"replenished before exhaustion")
    def test_roster_is_fixed(self):
        self.assertEqual(len(g.ARTISTS),40)
        with Env() as e:
            g.publish([])
            s=src("aic",{None:([dict(remote("aic-3","Q"),artist="Someone Else")],None)})
            with patch.object(g,"SOURCES",(s,)),patch.object(g,"RESERVE_LOW",5):
                g.cycle(now_s=NOW)
            self.assertEqual([r["artist"] for r in g.existing()],["Horace Pippin"],"records are attributed to the approved roster artist queried")

class DiscoveryWithoutCapTests(unittest.TestCase):
    def test_repeats_allowed_and_discovery_continues(self):
        with Env() as e:
            rows=[e.work("aic-1",title="Night",shows=7)]
            g.publish(rows)
            source=src("aic",{None:([remote("aic-2","Day")],2),2:([remote("aic-3","Dusk")],None)})
            with patch.object(g,"SOURCES",(source,)),patch.object(g,"MAX_WORKS",3),patch.object(g,"PER_ARTIST",3):
                first=g.cycle(now_s=NOW)
                last=g.cycle(now_s=NOW+900)
            self.assertEqual(source.calls,[None,2])
            self.assertEqual({r["id"] for r in g.existing()},{"aic-1","aic-2","aic-3"})
            self.assertEqual(first["retired"],0)
            self.assertFalse(last["view_cap_enabled"])
            self.assertTrue(last["catalog_full"])
            self.assertTrue((g.ROOT/"aic-1.jpg").exists())
            self.assertFalse(g.RETIRED.exists())

    def test_broken_display_ledger_does_not_block_discovery(self):
        with Env() as e:
            source=src("aic",{None:([remote("aic-7","New")],None)})
            with patch.object(g,"SOURCES",(source,)),patch.object(g,"_ledger",side_effect=ValueError("bad ledger")):
                status=g.cycle(now_s=NOW)
            self.assertEqual(status["added"],1)
            self.assertFalse(status["view_cap_enabled"])
