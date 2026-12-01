import importlib.util,pathlib,sys,unittest
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]/"horus_dashboard_manager"))
import nanit_watchdog_install as install
spec=importlib.util.spec_from_file_location("nanit_policy",install.PAYLOAD)
n=importlib.util.module_from_spec(spec);spec.loader.exec_module(n)
class NanitPolicyTests(unittest.TestCase):
    def test_fresh_repeat_only_and_cooldown(self):
        t=[0];p=n.Policy(lambda:t[0])
        t[0]=60;p.report("a","stalled")
        t[0]=65;p.report("a","stalled");self.assertIsNone(p.candidate())
        t[0]=70;p.report("a","stalled");self.assertEqual(p.candidate(),"a")
        p.attempted_now();self.assertIsNone(p.candidate())
        t[0]=71;p.report("a","live");self.assertIsNone(p.candidate())
        for v in (80,85,90):t[0]=v;p.report("a","stalled")
        self.assertIsNone(p.candidate())
    def test_healthy_viewer_veto_and_stale_reports(self):
        t=[0];p=n.Policy(lambda:t[0])
        for v in (60,65,70):t[0]=v;p.report("a","stalled")
        p.report("b","live");self.assertIsNone(p.candidate())
        t[0]=80;self.assertIsNone(p.candidate())
    def test_only_local_relay_source(self):
        self.assertTrue(n.valid_source("rtsp://heru_trial:pw@002bc97a-horus-nanit-relay:8554/nanit"))
        self.assertFalse(n.valid_source("rtsp://heru_trial:pw@example.com:8554/nanit"))
        self.assertFalse(n.valid_source("rtsp://heru_trial:pw@002bc97a-horus-nanit-relay:8554/other"))
        self.assertFalse(n.valid_source("http://002bc97a-horus-nanit-relay:8554/nanit"))

class NativeInstallTests(unittest.TestCase):
    def test_stage_preserves_configuration_and_rolls_back(self):
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        with TemporaryDirectory() as folder:
            root=pathlib.Path(folder)
            target=root/"custom_components"/install.hw.WATCHDOGS
            target.mkdir(parents=True)
            cfg=root/"configuration.yaml";cfg.write_bytes(b"horus_watchdogs:\n")
            original={"__init__.py":b"async def async_setup(hass,config):\n    await watchdogs.start()\n","manifest.json":b'{"version":"1.0.0"}'}
            for name,raw in original.items():(target/name).write_bytes(raw)
            with patch.object(install,"PINS",install._pins(original)):
                backup=root/"backup"
                install.stage(root,backup)
                self.assertTrue((target/"nanit_recovery.py").is_file())
                self.assertEqual(cfg.read_bytes(),b"horus_watchdogs:\n")
                self.assertIn("already staged",install.stage(root,backup))
                install.rollback(root,backup)
                self.assertEqual((target/"__init__.py").read_bytes(),original["__init__.py"])
                self.assertFalse((target/"nanit_recovery.py").exists())
