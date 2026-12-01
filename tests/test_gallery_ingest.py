import base64,hashlib,importlib.util,pathlib,sys,tempfile,unittest
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]/"horus_dashboard_manager"))
import gallery_ingest_install as i
spec=importlib.util.spec_from_file_location("gallery_transport",i.PAYLOAD/"transport.py")
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
class TransferTest(unittest.TestCase):
    def test_resume_auth_integrity(self):
        raw=b"x"*96000+b"y"*13
        sha=hashlib.sha256(raw).hexdigest()
        t=m.Transfer()
        self.assertEqual(t.begin("owner",sha,len(raw)),0)
        with self.assertRaises(m.TransferError):t.begin("other",sha,len(raw))
        with self.assertRaises(m.TransferError):t.append("other",sha,0,base64.b64encode(raw[:96000]).decode())
        with self.assertRaises(m.TransferError):t.append("owner",sha,1,"eA==")
        data=base64.b64encode(raw[:96000]).decode()
        self.assertEqual(t.append("owner",sha,0,data),1)
        self.assertEqual(t.append("owner",sha,0,data),1)
        with self.assertRaises(m.TransferError):t.commit("owner",sha)
        self.assertEqual(t.begin("owner",sha,len(raw)),1)
        t.append("owner",sha,1,base64.b64encode(raw[96000:]).decode())
        self.assertEqual(t.commit("owner",sha),raw)
        t.clear("owner",sha)
        self.assertIsNone(t.session)
    def test_checksum_and_expiry(self):
        now=[0];t=m.Transfer(lambda:now[0]);sha="a"*64
        t.begin("owner",sha,1);t.append("owner",sha,0,"eA==")
        with self.assertRaises(m.TransferError):t.commit("owner",sha)
        now[0]=901;self.assertTrue(t.expire())
    def test_stage_and_rollback(self):
        with tempfile.TemporaryDirectory() as temp:
            root=pathlib.Path(temp);(root/"custom_components").mkdir()
            cfg=root/"configuration.yaml";cfg.write_bytes(b"default_config:\n")
            backup=root/"before.json";i.stage(root,backup)
            self.assertIn(b"horus_gallery_ingest:",cfg.read_bytes())
            for f in i.FILES:self.assertTrue((root/"custom_components"/i.DOMAIN/f).is_file())
            installed=(root/"custom_components"/i.DOMAIN/"manual_gallery.py").read_text()
            self.assertIn("from . import gallery_assets as assets",installed)
            self.assertIn("fcntl.flock",installed)
            i.rollback(root,backup);self.assertEqual(cfg.read_bytes(),b"default_config:\n")
