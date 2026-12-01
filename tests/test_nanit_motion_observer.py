import pathlib,sys,tempfile,unittest,importlib.util
from types import SimpleNamespace
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]/"horus_dashboard_manager"))
import nanit_motion_install as i
spec=importlib.util.spec_from_file_location("observer",i.PAYLOAD/"__init__.py")
o=importlib.util.module_from_spec(spec);spec.loader.exec_module(o)
class ObserverTest(unittest.TestCase):
    def event(self,stamp,kind="MOTION"):return SimpleNamespace(event_type=kind,timestamp=stamp)
    def test_distinct_unlimited(self):
        last,emit=o.advance(None,[self.event(99)],100,False)
        self.assertFalse(emit)
        for n in range(100):
            at=110+n*30
            last,emit=o.advance(last,[self.event(at),self.event(at+1,"SOUND")],at+2,True)
            self.assertTrue(emit)
            self.assertEqual(last,at)
            self.assertFalse(o.advance(last,[self.event(at)],at+3,True)[1])
        self.assertFalse(o.advance(last,[self.event(last+1)],last+100,True)[1])
    def test_stage_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=pathlib.Path(tmp);(root/"custom_components").mkdir()
            cfg=root/"configuration.yaml";cfg.write_bytes(b"default_config:\n")
            backup=root/"before.json"
            i.stage(root,backup)
            self.assertIn(b"horus_nanit_motion:",cfg.read_bytes())
            self.assertTrue((root/"custom_components"/i.DOMAIN/"manifest.json").is_file())
            with self.assertRaises(ValueError):i.stage(root,backup)
            i.rollback(root,backup)
            self.assertEqual(cfg.read_bytes(),b"default_config:\n")
