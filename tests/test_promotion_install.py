"""Blink motion promotion (native 1.5.1 + promo.1) installer, manager wiring and Promotion Test.

Native staging runs against the exact pinned blobs (HORUS_HOME_OS checkout or the exported
fixtures, which the installer verifies against its own git-blob pins), starting from the exact
VERITAS installation produced by veritas_install.stage.
"""
import base64
import os
import pathlib
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "horus_dashboard_manager"))
os.environ.setdefault("GITHUB_TOKEN", "")
import asset_manager as a
import promotion_install as p
import veritas_install as v
import camera_presentation_upgrade as camui
import manager
from test_sentinel_install import pinned_source, SOURCES_AVAILABLE
from test_veritas_install import Staging as _VeritasStaging, fetch

_sentinel_home = _VeritasStaging.sentinel_home


@unittest.skipUnless(SOURCES_AVAILABLE, "pinned sources unavailable")
class NativeStaging(unittest.TestCase):
    def veritas_home(self, tmp):
        root, blink, background = _sentinel_home(self, tmp)
        with patch.object(v, "frontend_preflight"):
            v.stage(fetch, None, root, pathlib.Path(tmp) / "veritas.before")
        return root, blink, background

    def test_pins(self):
        self.assertEqual(p.BLINK_BEFORE, v.BLINK_AFTER, "predecessor = installed VERITAS 1.5.0")
        self.assertEqual(set(p.BLINK_CHANGED), {"__init__.py", "manifest.json", "services.yaml", "veritas.py", "veritas_runtime.py"})
        self.assertEqual(p.PRIOR, camui.ASSET["files"][0]["sha256"])
        self.assertEqual(p.PRIOR, "8fef4f7295e48685bd7fc50bbca01361eea639b3845df58997620c3a53ef14e6")

    def test_stage_then_exact_rollback_background_untouched(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, blink, background = self.veritas_home(tmp)
            backup = pathlib.Path(tmp) / "promotion.before"
            cfg = (root / "configuration.yaml").read_bytes()
            before = {n: (blink / n).read_bytes() for n in p.BLINK_BEFORE}
            bg = {n: (background / n).read_bytes() for n in v.BACKGROUND_FILES}
            with patch.object(v, "BACKUP", pathlib.Path(tmp) / "veritas.before"):
                self.assertEqual(p.native_state(root, backup), "before")
                with patch.object(p, "frontend_preflight"):
                    p.stage(fetch, None, root, backup)
                    self.assertEqual(p.native_state(root, backup), "after")
                    self.assertIn(b'"version": "1.5.1"', (blink / "manifest.json").read_bytes())
                    with self.assertRaises(ValueError):
                        p.stage(fetch, None, root, backup)          # second stage refused
                self.assertEqual((root / "configuration.yaml").read_bytes(), cfg)
                self.assertEqual({n: (background / n).read_bytes() for n in v.BACKGROUND_FILES}, bg)
                p.rollback_native(root, backup)
                self.assertEqual(p.native_state(root, backup), "before")
                self.assertEqual({n: (blink / n).read_bytes() for n in p.BLINK_BEFORE}, before)

    def test_tampered_pin_refused_without_writes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, blink, background = self.veritas_home(tmp)
            backup = pathlib.Path(tmp) / "promotion.before"
            bad = lambda path, ref: {**fetch(path, ref), "content": base64.b64encode(b"tampered").decode()}
            with patch.object(v, "BACKUP", pathlib.Path(tmp) / "veritas.before"), patch.object(p, "frontend_preflight"):
                with self.assertRaises(ValueError):
                    p.stage(bad, None, root, backup)
            self.assertFalse(backup.exists())
            self.assertTrue(all((blink / n).read_bytes() == pinned_source(v.REF, p.hw.SOURCES[p.hw.BLINK] + n)
                                for n in v.BLINK_CHANGED))

    def test_wrong_predecessor_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, blink, background = _sentinel_home(self, tmp)          # SENTINEL only, no VERITAS
            with patch.object(v, "BACKUP", pathlib.Path(tmp) / "veritas.before"), patch.object(p, "frontend_preflight"):
                self.assertEqual(p.native_state(root, pathlib.Path(tmp) / "promotion.before"), "unknown")
                with self.assertRaises(ValueError):
                    p.stage(fetch, None, root, pathlib.Path(tmp) / "promotion.before")
            (background := root / "custom_components" / v.BACKGROUND)
            self.assertFalse((pathlib.Path(tmp) / "promotion.before").exists())


class FrontendAndPhase(unittest.TestCase):
    """Frontend journal behaviour with the native side faked (synthetic bytes)."""
    def setUp(self):
        self.t = tempfile.TemporaryDirectory(); self.addCleanup(self.t.cleanup); self.addCleanup(patch.stopall)
        d = pathlib.Path(self.t.name)
        (d / "www/horus").mkdir(parents=True)
        patch.object(a, "ROOT", d / "www/horus").start()
        patch.object(a, "JOURNALS", d / "journals").start()
        self.prior, self.new = b"camui.1", b"promo.1"
        patch.object(p, "PRIOR", a.digest(self.prior)).start()
        patch.object(p, "PRIOR_RESOURCE", {"url": "/local/horus/horus-security-kiosk.js?v=" + a.digest(self.prior)[:16], "type": "module"}).start()
        patch.object(p, "ASSET", {"ref": "f" * 40, "files": [{"path": "horus-security-kiosk.js", "size": len(self.new), "sha256": a.digest(self.new), "register": True}]}).start()
        a.atomic(a.path("horus-security-kiosk.js"), self.prior)
        self.rows = [{"id": "r1", **p.PRIOR_RESOURCE}]
        self.fetch = Mock(side_effect=lambda path, ref: {"type": "file", "encoding": "base64", "content": base64.b64encode(self.new).decode()})
        self.native = "before"
        patch.object(p, "native_state", lambda root, backup: self.native).start()
        self.backup = d / "promotion.before"

    def resource(self, action, **kw):
        if action == "list":
            return [dict(r) for r in self.rows]
        if action == "update":
            self.rows[0] = {"id": kw["resource_id"], "url": kw["url"], "type": kw["res_type"]}

    def test_apply_verifies_native_then_frontend_and_failure_undoes_native(self):
        self.assertEqual(p.phase(self.resource, backup=self.backup), "new")
        staged = []
        def stage(fetch, resource, root, backup):
            staged.append(1); self.native = "after"; pathlib.Path(backup).mkdir()
        undone = []
        with patch.object(p, "stage", stage), patch.object(p, "rollback_native", lambda root, backup: (undone.append(1), setattr(self, "native", "before"))):
            with self.assertRaises(RuntimeError):
                p.apply(self.fetch, self.resource, threading.RLock(), Mock(side_effect=RuntimeError("config invalid")), backup=self.backup)
        self.assertEqual((staged, undone), ([1], [1]), "invalid Core config undoes the native swap before any restart")
        self.assertEqual(a.read("horus-security-kiosk.js"), self.prior)
        self.fetch.assert_not_called()

    def test_frontend_journal_round_trip(self):
        self.native = "after"
        j = p.approve_frontend(self.fetch, self.resource, threading.RLock(), lambda: True)
        self.assertEqual(a.read("horus-security-kiosk.js"), self.new)
        self.assertEqual(p.frontend_backup(self.resource), j)
        a.restore(j, self.resource)
        self.assertEqual(a.read("horus-security-kiosk.js"), self.prior)
        with self.assertRaises(ValueError):
            p.approve_frontend(self.fetch, self.resource, threading.RLock(), lambda: False)

    def test_candidate_without_journal_is_recovery(self):
        a.atomic(a.path("horus-security-kiosk.js"), self.new)
        self.rows[0]["url"] = "/local/horus/horus-security-kiosk.js?v=" + a.digest(self.new)[:16]
        self.native = "after"
        self.assertEqual(p.phase(self.resource, backup=self.backup), "recovery_required")


CHECKOUT = os.environ.get("HORUS_HOME_OS_CHECKOUT")


@unittest.skipUnless(CHECKOUT, "set HORUS_HOME_OS_CHECKOUT to verify the real frontend pins")
class RealFrontendPins(unittest.TestCase):
    def test_camui_to_promo_bytes(self):
        import hashlib, subprocess
        show = lambda ref: subprocess.check_output(["git", "-C", CHECKOUT, "show", ref + ":home_assistant/www/horus/horus-security-kiosk.js"])
        prior, new = show(camui.ASSET["ref"]), show(p.REF)
        self.assertEqual(hashlib.sha256(prior).hexdigest(), p.PRIOR)
        f = p.ASSET["files"][0]
        self.assertEqual((len(new), hashlib.sha256(new).hexdigest()), (f["size"], f["sha256"]))
        self.assertIn(b'-camui.1-promo.1";', new)


class ManagerWiring(unittest.TestCase):
    def test_card_selection_and_supersession(self):
        with patch.object(manager, "promotion_phase", return_value="new"), patch.object(manager, "camera_presentation_phase", return_value="installed"):
            self.assertIs(manager.current_advanced_release(), manager.PROMOTION_ADVANCED_RELEASE)
            self.assertIn('action="promotion-apply"', manager.promotion_card())
        with patch.object(manager, "promotion_phase", return_value="new"), patch.object(manager, "camera_presentation_phase", return_value="new"), \
                patch.object(manager, "veritas_phase", return_value="installed"):
            self.assertIsNot(manager.current_advanced_release(), manager.PROMOTION_ADVANCED_RELEASE, "camui must be installed first")
        with patch.object(manager, "promotion_phase", return_value="installed"):
            self.assertIs(manager.current_advanced_release(), manager.PROMOTION_ADVANCED_RELEASE)
            with patch.object(manager.camera_presentation_upgrade, "effective", return_value=("waiting", None)):
                self.assertEqual(manager.camera_presentation_phase(), "superseded")
            with patch.object(manager.veritas_install, "phase", return_value="recovery_required"), \
                    patch.object(manager.camera_presentation_upgrade, "effective", return_value=("waiting", None)):
                self.assertEqual(manager.veritas_phase(), "superseded")
        with patch.object(manager, "promotion_phase", return_value="recovery_required"), patch.object(p, "BACKUP", pathlib.Path("/nonexistent-backup")), \
                patch.object(manager, "camera_presentation_phase", return_value="installed"):
            self.assertIsNot(manager.current_advanced_release(), manager.PROMOTION_ADVANCED_RELEASE)

    def test_promotion_test_markup_separates_synthetic_and_genuine(self):
        def hist(kinds):
            return {"events": [{"event_source": "blink", "camera_key": "drivel", "synthetic": s, "final_outcome": o,
                                "stages": {"stream_request_to_first_frame": {"s": 6.2}, "total_estimated": {"s": 8.9}}} for s, o in kinds]}
        with patch.object(manager, "ha_service", return_value=hist([(True, "displayed")])):
            html = manager.promotion_test_markup()
            self.assertIn("Not yet operational: needs a confirmed genuine promotion", html)
            self.assertIn("6.2 s", html)
            for key, _ in manager.PROMOTION_KEYS:
                self.assertIn('name="key" value="%s"' % key, html)
        with patch.object(manager, "ha_service", return_value=hist([(True, "displayed"), (False, "displayed")])):
            self.assertIn("Pipeline operational", manager.promotion_test_markup())
        with patch.object(manager, "ha_service", return_value=hist([(False, "failed"), (True, "suppressed")])):
            self.assertIn("synthetic and a genuine", manager.promotion_test_markup())
        with patch.object(manager, "ha_service", side_effect=manager.BridgeError("VERITAS actions unavailable (URLError)")):
            self.assertIn("Ledger unavailable", manager.promotion_test_markup())

    def test_routes_are_gated(self):
        for action in ("/promotion-apply", "/promotion-rollback", "/promotion-test", "/promotion-cancel"):
            self.assertIn('action="%s"' % action.lstrip("/"), manager.form_button(action, "x"))
        with patch.object(manager, "current_advanced_release", return_value=manager.VERITAS_ADVANCED_RELEASE):
            with self.assertRaises(manager.BridgeError):
                manager.require_current_advanced_action("/promotion-apply")

    def test_version_and_dockerfile(self):
        root = HERE.parent / "horus_dashboard_manager"
        self.assertIn("version: 0.3.62", (root / "config.yaml").read_text())
        self.assertIn("COPY promotion_install.py /promotion_install.py", (root / "Dockerfile").read_text())
        self.assertEqual(p.RELEASE, "0.3.62")


del _VeritasStaging  # imported for its fixture builder only; its tests run in their own module

if __name__ == "__main__":
    unittest.main()
