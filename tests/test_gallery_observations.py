import sys,time,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"horus_dashboard_manager"))
import gallery_observations as g
import gallery_curator as c
class GalleryObservationTests(unittest.TestCase):
    def test_persistent_history_and_dedup(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(g,"PATH",Path(tmp)/"ledger.json"):
            key=next(iter(g.ORIGINALS))
            key+="?v="+g.ORIGINALS[key]
            at=int(time.time()*1000)
            row={"key":key,"version":1,"at":at,"outcome":"failed"}
            self.assertTrue(g.record(row))
            self.assertFalse(g.record(row))
            self.assertTrue(g.record(dict(row,at=at+1,outcome="displayed")))
            self.assertEqual(g.read()[key]["displays"],1)
            self.assertEqual(g.read()[key]["failures"],1)
            self.assertFalse(g.read()[key]["retry_pending"])
            self.assertFalse(g.record(dict(row,key="/local/other.jpg")))
    def test_curator_status_persists_even_with_source_failure(self):
        def aic(artist,cursor=None): raise TimeoutError()
        def cma(artist,cursor=None): return [],None
        def met(artist,cursor=None): return [],None
        with tempfile.TemporaryDirectory() as tmp, patch.object(c,"STATUS",Path(tmp)/"status.json"),patch.object(c,"RETIRED",Path(tmp)/"r.json"),patch.object(c,"JOURNAL",Path(tmp)/"j.json"),patch.object(c,"PROGRESS",Path(tmp)/"p.json"),patch.object(c,"QUARANTINE",Path(tmp)/"q"),patch.object(c,"_ledger",return_value={}),patch.object(c.assets,"atomic",side_effect=lambda p,b,*m:Path(p).write_bytes(b)),patch.object(c,"ARTISTS",["Ernie Barnes"]),patch.object(c,"existing",return_value=[]),patch.object(c,"publish"),patch.object(c,"SOURCES",(aic,cma,met)):
            c.refresh()
            status=c.read_status()
            self.assertEqual(status["phase"],"completed_with_errors")
            self.assertEqual(status["errors"],1)
            self.assertEqual(status["cached"],0)
            self.assertEqual(status["artists"]["Ernie Barnes"]["aic"]["result"],"error")

    def test_met_falls_back_only_for_retired_endpoint(self):
        from urllib.error import HTTPError
        error=HTTPError("https://collectionapi.metmuseum.org/public/collection/v1.1/search",404,"Not Found",{},None)
        with patch.object(c,"query",side_effect=[error,{"objectIDs":[]}]) as q:
            self.assertEqual(c.met("Archibald Motley"),([],None))
            self.assertTrue(q.call_args_list[1].args[0].endswith("/v1/search"))
        with patch.object(c,"query",side_effect=HTTPError("https://collectionapi.metmuseum.org",429,"Too Many Requests",{},None)) as q:
            with self.assertRaises(HTTPError): c.met("Archibald Motley")
            self.assertEqual(q.call_count,1)

    def test_aic_uses_allowlisted_iiif_configuration(self):
        row={"id":1,"title":"Test","artist_title":"Archibald Motley","is_public_domain":True,"image_id":"01234567-1234-1234-1234-123456789abc","artwork_type_title":"Painting"}
        with patch.object(c,"query",return_value={"data":[row],"config":{"iiif_url":"https://iiif.artic.edu/iiif/2"}}):
            self.assertTrue(c.aic("Archibald Motley")[0][0]["remote"].startswith("https://iiif.artic.edu/"))
        with patch.object(c,"query",return_value={"data":[row],"config":{"iiif_url":"https://unapproved.example"}}):
            with self.assertRaises(ValueError): list(c.aic("Archibald Motley"))


class ExposureTests(unittest.TestCase):
    def test_idempotent_per_exposure_and_late_delivery(self):
        import tempfile,time as T
        from unittest.mock import patch as P
        tmp=Path(tempfile.mkdtemp())/"ledger.json"
        with P.object(g,"PATH",tmp),P.object(g.assets,"atomic",side_effect=lambda p,b,*m:Path(p).write_bytes(b)):
            key="/local/horus/curated-gallery/aic-1.jpg";at=int(T.time()*1000)-3600_000
            ev={"version":2,"key":key,"outcome":"displayed","at":at,"exposure":key+"@"+str(at)}
            self.assertTrue(g.record(ev));self.assertTrue(g.record(dict(ev)));self.assertTrue(g.record(dict(ev)))
            self.assertEqual(g.read()[key]["displays"],1,"refresh/reconnect/retry of the same showing counts once")
            self.assertTrue(g.record(dict(ev,at=at+600000,exposure=key+"@"+str(at+600000))))
            self.assertEqual(g.read()[key]["displays"],2)
            self.assertFalse(g.record(dict(ev,exposure="/local/horus/curated-gallery/aic-2.jpg@1")),"exposure must belong to the key")
            self.assertEqual(g.prune(set()),1);self.assertEqual(g.read(),{})


class SentinelListenerLogging(unittest.TestCase):
    """Project SENTINEL: reconnect backoff and deduplicated listener warnings."""
    def test_backoff_bounded(self):
        import gallery_observations as g
        self.assertEqual([g.backoff(n) for n in (1, 2, 3, 6, 50)], [10, 20, 40, 300, 300])

    def test_reporter_dedupes_and_summarises(self):
        import gallery_observations as g
        now = [0.0]
        r = g.Reporter(window=600, clock=lambda: now[0])
        with self.assertLogs("horus-gallery-observations", level="INFO") as logs:
            self.assertTrue(r.report("listener", "Gallery observation listener unavailable: %s", "OSError"))
            for _ in range(30):
                now[0] += 10
                self.assertFalse(r.report("listener", "Gallery observation listener unavailable: %s", "OSError"))
            now[0] = 700
            self.assertTrue(r.report("listener", "Gallery observation listener unavailable: %s", "OSError"))
            r.clear("listener", "Gallery observation listener reconnected")
        self.assertEqual(len(logs.output), 3)
        self.assertIn("30 similar suppressed", logs.output[1])
        self.assertIn("reconnected", logs.output[2])
