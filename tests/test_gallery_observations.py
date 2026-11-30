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
