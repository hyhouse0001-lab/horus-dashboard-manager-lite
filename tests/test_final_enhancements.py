import pathlib,sys,tempfile,unittest
from unittest.mock import Mock,patch
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]/"horus_dashboard_manager"))
import final_enhancements as f
class CombinedTest(unittest.TestCase):
    def test_sports_failure_blocks_native(self):
        with patch.object(f,"_stage") as stage:
            with self.assertRaises(ValueError): f.stage(Mock(side_effect=ValueError("wrong predecessor")))
            stage.assert_not_called()
    def test_native_staged_together_and_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=pathlib.Path(tmp);(root/"custom_components").mkdir()
            cfg=root/"configuration.yaml";cfg.write_bytes(b"default_config:\n")
            n=root/"n.json";g=root/"g.json"
            self.assertIn("restart once",f.stage(lambda:"Sports verified.",root,n,g))
            self.assertIn(b"horus_nanit_motion:",cfg.read_bytes())
            self.assertIn(b"horus_gallery_ingest:",cfg.read_bytes())
            before=cfg.read_bytes()
            self.assertIn("already staged",f.stage(lambda:"Sports already verified.",root,n,g))
            self.assertEqual(cfg.read_bytes(),before)
