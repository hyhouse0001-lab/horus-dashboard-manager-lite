import hashlib
import json
from pathlib import Path
import unittest

class NativePinnedSourceTests(unittest.TestCase):
    def test_exact_source_blobs_and_compile(self):
        root = Path(__file__).resolve().parents[1]
        pin = json.loads((root / "tests/native_blink_validation_provenance.json").read_text())
        for path, expected in pin["files"].items():
            data = (root / path).read_bytes()
            actual = hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()
            self.assertEqual(expected, actual, path)
            if path.endswith(".py"):
                compile(data, path, "exec")
