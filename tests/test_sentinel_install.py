"""Project SENTINEL candidate: payload integrity, pins and exact two-component staging/rollback.

The end-to-end staging tests read the pinned blobs from a HORUS HOME OS checkout
(HORUS_HOME_OS=/path/to/horus-home-os) when one is available, and otherwise from the
exported fixtures in tests/fixtures/sentinel_sources (tests/export_sentinel_fixtures.py).
Either way the installer verifies every byte against its own git-blob pins, so these
tests no longer skip in CI or inside the ARM64 image.
"""
import base64
import shutil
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
FIXTURES = pathlib.Path(__file__).resolve().parent / "fixtures" / "sentinel_sources"
USE_GIT = bool(HOME_OS and pathlib.Path(HOME_OS, ".git").exists())
SOURCES_AVAILABLE = USE_GIT or FIXTURES.is_dir()


def pinned_source(ref, path):
    if USE_GIT:
        return subprocess.run(["git", "-C", HOME_OS, "show", "%s:%s" % (ref, path)], check=True,
                              capture_output=True).stdout
    return (FIXTURES / ref / path).read_bytes()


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
        self.assertEqual(set(after[s.hw.BLINK]), set(s.prev.BLINK_NEW) | {"health.py", "motion.py"})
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
                patch.object(s.illuminated, "stage") as brand, patch.object(s.illuminated, "unstage") as unbrand, \
                patch.object(s, "rollback_native") as rollback, patch.object(s, "approve_frontend") as frontend:
            with self.assertRaisesRegex(ValueError, "configuration invalid"):
                s.apply(None, None, RLock(), Mock(side_effect=ValueError("configuration invalid")))
            brand.assert_called_once()
            unbrand.assert_called_once()
            rollback.assert_called_once()
            frontend.assert_not_called()

    def test_apply_undo_runs_every_step_and_reports_incomplete_recovery(self):
        with patch.object(s, "phase", return_value="new"), patch.object(s, "stage"), \
                patch.object(s.illuminated, "stage"), \
                patch.object(s.illuminated, "unstage", side_effect=OSError("disk")), \
                patch.object(s, "rollback_native") as rollback, patch.object(s, "approve_frontend"):
            with self.assertRaisesRegex(ValueError, "Recovery required; do not restart"):
                s.apply(None, None, RLock(), Mock(side_effect=ValueError("configuration invalid")))
            rollback.assert_called_once()          # native undo still ran after the branding undo failed

    def test_apply_branding_failure_restores_native_only(self):
        with patch.object(s, "phase", return_value="new"), patch.object(s, "stage"), \
                patch.object(s.illuminated, "stage", side_effect=ValueError("pin mismatch")), \
                patch.object(s.illuminated, "unstage") as unbrand, \
                patch.object(s, "rollback_native") as rollback, patch.object(s, "approve_frontend") as frontend:
            with self.assertRaisesRegex(ValueError, "pin mismatch"):
                s.apply(None, None, RLock(), Mock())
            unbrand.assert_not_called()
            rollback.assert_called_once()
            frontend.assert_not_called()

    def test_rollback_restores_frontend_first_and_reports_partial_failure(self):
        order = []
        with patch.object(s, "phase", return_value="installed"), patch.object(s, "frontend_backup", return_value={}), \
                patch.object(s.assets, "check_restore"), \
                patch.object(s.assets, "restore", side_effect=lambda *a: order.append("frontend")), \
                patch.object(s, "frontend_preflight"), \
                patch.object(s, "rollback_native", side_effect=lambda *a: order.append("native")), \
                patch.object(s.illuminated, "unstage", side_effect=lambda *a: order.append("branding")):
            self.assertIn("restored", s.rollback_all(None, RLock()))
        self.assertEqual(order, ["frontend", "native", "branding"])
        with patch.object(s, "phase", return_value="installed"), patch.object(s, "frontend_backup", return_value={}), \
                patch.object(s.assets, "check_restore"), patch.object(s.assets, "restore", side_effect=OSError("x")), \
                patch.object(s, "rollback_native") as native, patch.object(s.illuminated, "unstage") as brand:
            with self.assertRaisesRegex(ValueError, r"restored: native, ILLUMINATED; failed: frontend"):
                s.rollback_all(None, RLock())
            native.assert_called_once(); brand.assert_called_once()

    def test_phase_requires_matching_branding_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(s, "layout", return_value=(None, None, {}, pathlib.Path(tmp) / "b")), \
                    patch.object(s, "predecessor", return_value={}), patch.object(s, "successor", return_value={}), \
                    patch.object(s, "frontend_backup", return_value=None), patch.object(s, "frontend_preflight"), \
                    patch.object(s.prev, "matches", return_value=True):
                with patch.object(s.illuminated, "installed", return_value="old"):
                    self.assertEqual(s.phase(None, branding_backup=pathlib.Path(tmp) / "none"), "new")
                with patch.object(s.illuminated, "installed", return_value="new"):
                    self.assertEqual(s.phase(None, branding_backup=pathlib.Path(tmp) / "none"), "recovery_required")

    def test_nanit_payload_matches_hard_pins(self):
        self.assertEqual(s.reflex.pins(s.reflex.read_set(s.PAYLOAD, s.NANIT_FILES)), s.NANIT_PINS)
        self.assertEqual(s.NANIT_PINS["services.yaml"], ("a320245fff5318160d8c8190f0aab7aa1631e079", 1265))


@unittest.skipUnless(SOURCES_AVAILABLE, "pinned sources unavailable")
class Staging(unittest.TestCase):
    def git(self, ref, path):
        return pinned_source(ref, path)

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
            self.assertIn(b'"version": "1.4.0"', (blink / "manifest.json").read_bytes())
            self.assertTrue((blink / "motion.py").is_file(), "Standby motion record staged")
            self.assertTrue((nanit / "services.yaml").is_file())
            self.assertEqual(cfg.read_bytes(), original_cfg, "configuration.yaml untouched")
            with patch.object(s, "frontend_preflight"):
                with self.assertRaises(ValueError):
                    s.stage(self.fetch, None, root, backup)       # snapshot already used
            s.rollback_native(root, backup)
            self.assertTrue(s.prev.matches(targets, s.predecessor()))
            self.assertFalse((nanit / "services.yaml").exists())
            self.assertFalse((blink / "health.py").exists())
            self.assertFalse((blink / "motion.py").exists())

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


@unittest.skipUnless(SOURCES_AVAILABLE, "pinned sources unavailable")
class Illuminated(unittest.TestCase):
    """ILLUMINATED 1.0.8 -> 1.0.9 staging and exact rollback against the real pinned blobs."""
    OLD_REF = "f9f9296069083047fca5bf926a4e4b3c444fb68e"

    def fetch(self, path, ref):
        raw = pinned_source(ref, path)
        return {"encoding": "base64", "content": base64.b64encode(raw).decode(), "sha": s.hw.blob(raw)}

    def home(self, tmp):
        root = pathlib.Path(tmp) / "homeassistant"
        comps = root / "custom_components"
        comps.mkdir(parents=True)
        if USE_GIT:
            archive = subprocess.run(["git", "-C", HOME_OS, "archive", self.OLD_REF, "branding_engine/custom_components/horus_branding"],
                                     check=True, capture_output=True).stdout
            import io, tarfile
            with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
                tar.extractall(tmp, filter="data")
        else:
            shutil.copytree(FIXTURES / self.OLD_REF / "branding_engine", pathlib.Path(tmp) / "branding_engine")
        shutil.move(str(pathlib.Path(tmp) / "branding_engine/custom_components/horus_branding"), str(comps / "horus_branding"))
        shutil.rmtree(comps / "horus_branding/__pycache__", ignore_errors=True)
        (root / "configuration.yaml").write_bytes(b"default_config:\n" + s.illuminated.old.FRAGMENT)
        return root

    def test_stage_and_exact_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.home(tmp)
            backup = pathlib.Path(tmp) / "illuminated.before"
            self.assertEqual(s.illuminated.installed(root), "old")
            before = {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}
            s.illuminated.stage(self.fetch, root, backup)
            self.assertEqual(s.illuminated.installed(root), "new")
            engine = (root / "custom_components/horus_branding/frontend/horus-engine.js").read_text()
            self.assertIn('VERSION = "1.0.9"', engine)
            zero = root / "custom_components/horus_branding/frontend/zero-exposure.html"
            self.assertEqual(zero.read_bytes(), before[zero.relative_to(root)], "Zero Exposure untouched")
            with self.assertRaises(ValueError):
                s.illuminated.stage(self.fetch, root, backup)       # snapshot already used
            s.illuminated.unstage(root, backup)
            after = {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}
            self.assertEqual(after, before, "byte-exact rollback")

    def test_tampered_branding_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.home(tmp)
            def bad(path, ref):
                item = self.fetch(path, ref)
                if path.endswith("horus-engine.js"):
                    item["content"] = base64.b64encode(b"tampered").decode()
                return item
            with self.assertRaises(ValueError):
                s.illuminated.stage(bad, root, pathlib.Path(tmp) / "b")
            self.assertEqual(s.illuminated.installed(root), "old")


if __name__ == "__main__":
    unittest.main()
