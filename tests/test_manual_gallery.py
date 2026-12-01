import io,json,struct,tempfile,unittest,zipfile,pathlib,sys
from unittest.mock import patch
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]/"horus_dashboard_manager"))
import manual_gallery as m
import asset_manager as a

def pack(data=None, name=None, title="Test artwork", extra=None, description=""):
    body=b"WEBPVP8L"+struct.pack("<I",6)+b"\x2f\x00\x00\x00\x00\x00"
    data=data if data is not None else b"RIFF"+struct.pack("<I",len(body))+body
    sha=a.digest(data)
    buffer=io.BytesIO()
    with zipfile.ZipFile(buffer,"w") as z:
        z.writestr("manifest.json",json.dumps({"schema":1,"works":[{"sha256":sha,"title":title,"artist":"Unknown","description":description}]}))
        z.writestr(name or sha+".webp",data)
        if extra:z.writestr(extra,b"bad")
    return buffer.getvalue()
class PrivateGalleryTest(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory();self.addCleanup(folder.cleanup)
        root=pathlib.Path(folder.name)/"manual";self.addCleanup(patch.stopall);patch.object(m,"ROOT",root).start()
    def test_append_and_idempotence(self):
        self.assertEqual(m.install(pack()),1);self.assertEqual(m.install(pack()),1)
        self.assertEqual(len(m.read_catalog()),1)
        self.assertTrue((m.ROOT/"catalog.json").is_file())
    def test_no_path_traversal_or_fake_image(self):
        for raw in (pack(name="../escape.webp"),pack(data=b"<html>evil</html>"),pack(extra="bad.js")):
            with self.assertRaises(a.AssetError):m.install(raw)
        self.assertFalse((m.ROOT/"catalog.json").exists())
    def test_metadata_conflict_preserves_catalog(self):
        m.install(pack());before=(m.ROOT/"catalog.json").read_bytes()
        with self.assertRaises(a.AssetError):m.install(pack(title="Different"))
        self.assertEqual((m.ROOT/"catalog.json").read_bytes(),before)

    def test_short_interpretive_description(self):
        description="The artist depicts a gathering. Music connects the figures. The scene celebrates community."
        self.assertEqual(m.install(pack(description=description)),1)
        self.assertEqual(m.read_catalog()[0]["description"],description)
        with self.assertRaises(a.AssetError): m.install(pack(description="Only one sentence."))
        with self.assertRaises(a.AssetError): m.install(pack(description="One. Two. Three. Four. Five. Six."))
