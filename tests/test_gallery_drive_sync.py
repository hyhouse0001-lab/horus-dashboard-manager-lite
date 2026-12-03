import hashlib
import io
import json
import pathlib
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch

root = pathlib.Path(__file__).resolve().parents[1] / "horus_dashboard_manager"
sys.path.insert(0, str(root if root.is_dir() else pathlib.Path("/")))
import gallery_drive_sync as c
import manual_gallery as m


def fixture():
    body = b"WEBPVP8L" + struct.pack("<I", 6) + b"\x2f\x00\x00\x00\x00\x00"
    return b"RIFF" + struct.pack("<I", len(body)) + body


class FakeDrive:
    fid = "image_source_01"
    idx = "index_source_01"
    def __init__(self):
        self.image = b"original image"
        self.meta = {"file_id": self.fid, "source_sha256": hashlib.sha256(self.image).hexdigest(),
                     "title": "Example", "artist": "Unknown", "source": "Owner submission",
                     "description": "A figure appears. Light defines the scene. The composition suggests dignity."}
        self.calls = []
    def index(self):
        return json.dumps({"schema": 1, "works": [self.meta]}).encode()
    def list(self):
        return {self.fid: {"id": self.fid, "name": "image.jpg", "mimeType": "image/jpeg", "size": str(len(self.image))},
                self.idx: {"id": self.idx, "name": c.INDEX, "mimeType": "application/json", "size": str(len(self.index()))}}
    def download(self, fid, limit):
        self.calls.append(fid)
        return self.index() if fid == self.idx else self.image


class CuratorTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = pathlib.Path(tmp.name)
        self.addCleanup(patch.stopall)
        patch.object(m, "ROOT", path / "manual").start()
        patch.object(c, "STATE", path / "state.json").start()
        self.drive = FakeDrive()
    def sync(self):
        return c.sync(self.drive, encoder=lambda _: fixture())
    def test_idempotent_and_cache_no_redownload(self):
        self.assertEqual(self.sync()["imported"], 1)
        self.drive.calls.clear()
        self.assertEqual(self.sync()["cached"], 1)
        self.assertEqual(self.drive.calls, [self.drive.idx])
        self.assertEqual(len(m.read_catalog()), 1)
    def test_network_failure_preserves_catalog(self):
        self.sync()
        before = (m.ROOT / "catalog.json").read_bytes()
        with patch.object(self.drive, "list", side_effect=OSError("offline")):
            with self.assertRaises(OSError):
                self.sync()
        self.assertEqual((m.ROOT / "catalog.json").read_bytes(), before)
    def test_changed_source_and_metadata_do_not_replace(self):
        self.sync()
        before = (m.ROOT / "catalog.json").read_bytes()
        self.drive.meta["title"] = "Changed"
        with self.assertRaises(c.SyncError):
            self.sync()
        self.drive.meta["title"] = "Example"
        self.drive.meta["source_sha256"] = "a" * 64
        with self.assertRaises(c.SyncError):
            self.sync()
        self.assertEqual((m.ROOT / "catalog.json").read_bytes(), before)
    def test_reject_unverified_hash(self):
        self.drive.meta["source_sha256"] = "a" * 64
        with self.assertRaises(c.SyncError):
            self.sync()
        self.assertFalse((m.ROOT / "catalog.json").exists())
    def test_unindexed_images_are_not_downloaded(self):
        original = self.drive.list
        with patch.object(self.drive, "list", side_effect=lambda: {**original(), "unlisted_image_1": {"id":"unlisted_image_1","mimeType":"image/jpeg","size":"4"}}):
            self.sync()
        self.assertNotIn("unlisted_image_1", self.drive.calls)
    def test_missing_index_preserves_catalog(self):
        self.sync()
        before = (m.ROOT / "catalog.json").read_bytes()
        with patch.object(self.drive, "list", return_value={}):
            with self.assertRaises(c.SyncError):
                self.sync()
        self.assertEqual((m.ROOT / "catalog.json").read_bytes(), before)
    def test_disabled_no_network(self):
        with patch.object(c, "read_options", return_value={}), patch.object(c, "Drive") as drive:
            c.run_once()
            drive.assert_not_called()
            self.assertEqual(c.status()["state"], "disabled")
    def test_encoder_when_pillow_available(self):
        try:
            import PIL
        except ImportError:
            self.skipTest("Pillow tested in ARM64 image")
        c.encoder_smoke_test()
        with self.assertRaises(Exception):
            c.encode(b"not an image")


if __name__ == "__main__":
    unittest.main()
