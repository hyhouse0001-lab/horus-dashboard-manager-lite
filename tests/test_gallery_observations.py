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
        def aic(artist): raise TimeoutError()
        def cma(artist): return []
        def met(artist): return []
        with tempfile.TemporaryDirectory() as tmp, patch.object(c,"STATUS",Path(tmp)/"status.json"),patch.object(c,"ARTISTS",["Ernie Barnes"]),patch.object(c,"existing",return_value=[]),patch.object(c,"publish"),patch.object(c,"aic",aic),patch.object(c,"cma",cma),patch.object(c,"met",met):
            c.refresh()
            status=c.read_status()
            self.assertEqual(status["phase"],"completed_with_errors")
            self.assertEqual(status["errors"],1)
            self.assertEqual(status["cached"],0)
            self.assertEqual(status["artists"]["Ernie Barnes"]["sources"]["aic"]["result"],"error")

    def test_met_falls_back_only_for_retired_endpoint(self):
        from urllib.error import HTTPError
        error=HTTPError("https://collectionapi.metmuseum.org/public/collection/v1.1/search",404,"Not Found",{},None)
        with patch.object(c,"query",side_effect=[error,{"objectIDs":[]}]) as q:
            self.assertEqual(list(c.met("Archibald Motley")),[])
            self.assertTrue(q.call_args_list[1].args[0].endswith("/v1/search"))
        with patch.object(c,"query",side_effect=HTTPError("https://collectionapi.metmuseum.org",429,"Too Many Requests",{},None)) as q:
            with self.assertRaises(HTTPError): list(c.met("Archibald Motley"))
            self.assertEqual(q.call_count,1)

    def test_aic_uses_allowlisted_iiif_configuration(self):
        row={"id":1,"title":"Test","artist_title":"Archibald Motley","is_public_domain":True,"image_id":"01234567-1234-1234-1234-123456789abc","artwork_type_title":"Painting"}
        with patch.object(c,"query",return_value={"data":[row],"config":{"iiif_url":"https://iiif.artic.edu/iiif/2"}}):
            self.assertTrue(list(c.aic("Archibald Motley"))[0]["remote"].startswith("https://iiif.artic.edu/"))
        with patch.object(c,"query",return_value={"data":[row],"config":{"iiif_url":"https://unapproved.example"}}):
            with self.assertRaises(ValueError): list(c.aic("Archibald Motley"))
