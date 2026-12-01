"""Project SENTINEL candidate: payload integrity, pins and exact two-component staging/rollback.

The end-to-end staging test needs the private HORUS HOME OS checkout to serve the
pinned blobs (set HORUS_HOME_OS=/path/to/horus-home-os); it is skipped otherwise.
"""
import base64
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from threading import RLock
from unittest.mock import Mock, patch

ROOT = pathlib.Path(__file__).resolve().parents[1] / "horus_dashboard_manager"
sys.path.insert(0, str(ROOT))
import sentinel_install as s

HOME_OS = os.environ.get("HORUS_HOME_OS")
PREDECESSOR_REF = "eec5b4dbadc56e67d1ff3a5e6029b8cfbae1a77c"


class Payload(unittest.TestCase):
    def test_nanit_candidate_only_adds_services_description(self):
        data = s.candidate()
        self.assertEqual(set(data), set(s.NANIT_FILES))
        old = s.prev.candidate()
        for name in ("__init__.py", "reflex.py", "timing.py"):
            self.assertEqual(data[name], old[name])
        self.assertIn(b'"version": "1.2.1"', data["manifest.json"])
        text = data["services.yaml"].decode()
        for service in s.SERVICES:
            self.assertIn(service + ":", text)
            self.assertIn('async_register(DOMAIN,"%s"' % service, data["__init__.py"].decode())

    def test_successor_pins(self):
        after = s.successor()
        self.assertEqual(set(after[s.hw.BLINK]), set(s.prev.BLINK_NEW) | {"health.py"})
        for name in ("policy.py", "battery.py", "discovery.py"):
            self.assertEqual(after[s.hw.BLINK][name], s.prev.BLINK_NEW[name], "unchanged files stay pinned")
        self.assertEqual(s.predecessor(), s.prev.successor())
        self.assertEqual(s.PRIOR, s.prev.ASSET["files"][0]["sha256"])
        self.assertEqual(len(s.REF), 40)
        self.assertEqual(len(s.ASSET["files"][0]["sha256"]), 64)

    def test_services_check_rejects_mismatch(self):
        good = s.reflex.read_set(s.PAYLOAD, s.NANIT_FILES)
        bad = dict(good, **{"services.yaml": b"test_motion:\n  name: x\n"})
        with patch.object(s.reflex, "read_set", return_value=bad):
            with self.assertRaises(ValueError):
                s.candidate()

    def test_frontend_gate_and_approval_order(self):
        with self.assertRaises(ValueError):
            s.approve_frontend(None, None, RLock(), lambda: False)
        with patch.object(s, "phase", return_value="recovery_required"), patch.object(s, "stage") as stage:
            with self.assertRaises(ValueError):
                s.apply(None, None, RLock(), Mock())
            stage.assert_not_called()
        with patch.object(s, "phase", return_value="new"), patch.object(s, "stage"), \
                patch.object(s, "rollback_native") as rollback, patch.object(s, "approve_frontend") as frontend:
            with self.assertRaises(ValueError):
                s.apply(None, None, RLock(), Mock(side_effect=ValueError("configuration invalid")))
            rollback.assert_called_once()
            frontend.assert_not_called()


@unittest.skipUnless(HOME_OS and pathlib.Path(HOME_OS, ".git").exists(), "HORUS_HOME_OS checkout not available")
class Staging(unittest.TestCase):
    def git(self, ref, path):
        return subprocess.run(["git", "-C", HOME_OS, "show", "%s:%s" % (ref, path)], check=True,
                              capture_output=True).stdout

    def fetch(self, path, ref):
        raw = self.git(ref, path)
        return {"encoding": "base64", "content": base64.b64encode(raw).decode(), "sha": s.hw.blob(raw)}

    def test_stage_then_exact_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp) / "homeassistant"
            comps = root / "custom_components"
            blink, nanit = comps / s.hw.BLINK, comps / s.NANIT
            blink.mkdir(parents=True); nanit.mkdir()
            cfg = root / "configuration.yaml"
            cfg.write_bytes(b"default_config:\n\nhorus_blink_recovery:\n\nhorus_nanit_motion:\n")
            for name in s.prev.BLINK_NEW:
                (blink / name).write_bytes(self.git(PREDECESSOR_REF, s.hw.SOURCES[s.hw.BLINK] + name))
            for name, raw in s.prev.candidate().items():
                (nanit / name).write_bytes(raw)
            backup = pathlib.Path(tmp) / "data" / "sentinel.before"
            backup.parent.mkdir()
            targets = {s.NANIT: nanit, s.hw.BLINK: blink}
            self.assertTrue(s.prev.matches(targets, s.predecessor()), "fixture equals installed REFLEX suite")
            original_cfg = cfg.read_bytes()
            with patch.object(s, "frontend_preflight"):
                s.stage(self.fetch, None, root, backup)
            self.assertTrue(s.prev.matches(targets, s.successor()))
            self.assertIn(b'"version": "1.3.0"', (blink / "manifest.json").read_bytes())
            self.assertTrue((nanit / "services.yaml").is_file())
            self.assertEqual(cfg.read_bytes(), original_cfg, "configuration.yaml untouched")
            with patch.object(s, "frontend_preflight"):
                with self.assertRaises(ValueError):
                    s.stage(self.fetch, None, root, backup)       # snapshot already used
            s.rollback_native(root, backup)
            self.assertTrue(s.prev.matches(targets, s.predecessor()))
            self.assertFalse((nanit / "services.yaml").exists())
            self.assertFalse((blink / "health.py").exists())

    def test_tampered_pin_is_refused_without_writes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp) / "homeassistant"
            comps = root / "custom_components"
            blink, nanit = comps / s.hw.BLINK, comps / s.NANIT
            blink.mkdir(parents=True); nanit.mkdir()
            (root / "configuration.yaml").write_bytes(b"horus_blink_recovery:\nhorus_nanit_motion:\n")
            for name in s.prev.BLINK_NEW:
                (blink / name).write_bytes(self.git(PREDECESSOR_REF, s.hw.SOURCES[s.hw.BLINK] + name))
            for name, raw in s.prev.candidate().items():
                (nanit / name).write_bytes(raw)
            backup = pathlib.Path(tmp) / "sentinel.before"
            def tampered(path, ref):
                item = self.fetch(path, ref)
                if path.endswith("health.py"):
                    item["content"] = base64.b64encode(b"tampered").decode()
                return item
            with patch.object(s, "frontend_preflight"):
                with self.assertRaises(ValueError):
                    s.stage(tampered, None, root, backup)
            self.assertTrue(s.prev.matches({s.NANIT: nanit, s.hw.BLINK: blink}, s.predecessor()))


if __name__ == "__main__":
    unittest.main()
