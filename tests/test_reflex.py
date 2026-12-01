import importlib.util,pathlib,sys,tempfile,unittest,shutil
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]/"horus_dashboard_manager"))
import reflex_install as i
spec=importlib.util.spec_from_file_location("reflex",i.PAYLOAD/"reflex.py")
r=importlib.util.module_from_spec(spec);spec.loader.exec_module(r)
class ReflexTests(unittest.TestCase):
    def test_source(self):
        self.assertTrue(r.valid_source("rtsp://heru_trial:example@002bc97a-horus-nanit-relay:8554/nanit"))
        for bad in ["rtsp://heru_trial:x@192.168.1.2:8554/nanit","http://002bc97a-horus-nanit-relay:8554/nanit","rtsp://heru_trial:x@002bc97a-horus-nanit-relay:8554/other",None]:
            self.assertFalse(r.valid_source(bad))
    def test_fast_repeated_motion_and_exposure(self):
        d=r.Detector();base=bytes([70])*(r.WIDTH*r.HEIGHT)
        for n in range(8):self.assertFalse(d.feed(base,n*.125))
        def patch(x):
            b=bytearray(base)
            for y in range(25,33):
                for k in range(x,x+8):b[y*r.WIDTH+k]=120
            return bytes(b)
        self.assertFalse(d.feed(patch(30),1.0))
        self.assertTrue(d.feed(patch(34),1.125))
        self.assertFalse(d.feed(patch(38),1.25))
        for n in range(12,20):d.feed(base,n*.125)
        self.assertFalse(d.feed(patch(45),2.5))
        self.assertTrue(d.feed(patch(49),2.625))
        self.assertFalse(d.feed(bytes([120])*len(base),2.75))
        self.assertFalse(d.feed(bytes([180])*len(base),2.875))
    def test_static_noise(self):
        d=r.Detector()
        for n in range(100):
            f=bytes(70+(k+n)%5 for k in range(r.WIDTH*r.HEIGHT))
            self.assertFalse(d.feed(f,n*.125))
    def test_stage_idempotent_rollback(self):
        with tempfile.TemporaryDirectory() as folder:
            root=pathlib.Path(folder);target=root/"custom_components"/i.old.DOMAIN
            target.mkdir(parents=True);backup=root/"before"
            for n,data in i.original().items():(target/n).write_bytes(data)
            cfg=root/"configuration.yaml";cfg.write_text("default_config:\nhorus_nanit_motion:\n")
            old=cfg.read_bytes()
            self.assertIn("staged",i.stage(root,backup))
            self.assertTrue((target/"reflex.py").is_file())
            self.assertIn("already",i.stage(root,backup))
            self.assertEqual(cfg.read_bytes(),old)
            i.rollback(root,backup)
            self.assertFalse((target/"reflex.py").exists())
            self.assertEqual(cfg.read_bytes(),old)
    def test_unknown_predecessor_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            root=pathlib.Path(folder);target=root/"custom_components"/i.old.DOMAIN
            target.mkdir(parents=True);backup=root/"before"
            (target/"__init__.py").write_text("foreign")
            with self.assertRaises(ValueError):i.stage(root,backup)
            self.assertEqual((target/"__init__.py").read_text(),"foreign")

    def test_worker_immediate_publish_and_single_relay(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        import threading
        url="rtsp://heru_trial:example@002bc97a-horus-nanit-relay:8554/nanit"
        base=bytes([70])*(r.WIDTH*r.HEIGHT)
        class Plane:
            line_size=r.WIDTH
            def __init__(self,data):self.data=data
            def __bytes__(self):return self.data
        def shifted(x):
            p=bytearray(base)
            for y in range(25,33):
                for k in range(x,x+8):p[y*r.WIDTH+k]=120
            return bytes(p)
        stop=threading.Event();at=[0.0];events=[];health=[]
        data=[base]*8+[shifted(30),shifted(34)]+[base]*3
        class Frame:
            time_base=.125
            def __init__(self,i,gray):self.pts=i;self.gray=gray
            def reformat(self,**kw):return SimpleNamespace(planes=[Plane(self.gray)])
        class Stream:
            codec_context=SimpleNamespace(thread_count=0)
        class Container:
            streams=SimpleNamespace(video=[Stream()])
            def __enter__(self):return self
            def __exit__(self,*a):pass
            def decode(self,stream):
                for j,gray in enumerate(data):
                    at[0]=j*.125
                    yield Frame(j,gray)
        opens=[]
        def open_relay(url,**kw):
            opens.append(url);return Container()
        with patch.dict(sys.modules,{"av":SimpleNamespace(open=open_relay)}):
            r.worker(url,stop,lambda *a:health.append((at[0],a[0])),events.append,clock=lambda:at[0],wall=lambda:100+at[0])
        self.assertEqual(opens,[url])
        self.assertEqual(events,[101.125])
        self.assertTrue(any(phase=="local_ready" and stamp<=1.125 for stamp,phase in health))
