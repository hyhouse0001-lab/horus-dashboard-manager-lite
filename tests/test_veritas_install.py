"""PROJECT VERITAS installer, Background Activity diagnostics and manager wiring (synthetic data).

Staging runs against the exact pinned blobs (HORUS_HOME_OS checkout, or the exported fixtures
which the installer verifies against its own git-blob pins), starting from the exact SENTINEL
1.4.0 installation produced by sentinel_install.stage.
"""
import base64
import io
import json
import os
import pathlib
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "horus_dashboard_manager"))
os.environ.setdefault("GITHUB_TOKEN", "")
import sentinel_install as s
import veritas_install as v
import background_activity as bg
from test_sentinel_install import pinned_source, SOURCES_AVAILABLE, PREDECESSOR_REF


def fetch(path, ref):
    raw = pinned_source(ref, path)
    return {"encoding": "base64", "content": base64.b64encode(raw).decode(), "sha": s.hw.blob(raw)}


@unittest.skipUnless(SOURCES_AVAILABLE, "pinned sources unavailable")
class Staging(unittest.TestCase):
    def sentinel_home(self, tmp):
        """Exact SENTINEL-installed tree (the production predecessor of VERITAS)."""
        root = pathlib.Path(tmp) / "homeassistant"
        comps = root / "custom_components"
        blink, nanit = comps / s.hw.BLINK, comps / s.NANIT
        blink.mkdir(parents=True); nanit.mkdir()
        (root / "configuration.yaml").write_bytes(b"default_config:\n\nhorus_blink_recovery:\n\nhorus_nanit_motion:\n")
        for name in s.prev.BLINK_NEW:
            (blink / name).write_bytes(pinned_source(PREDECESSOR_REF, s.hw.SOURCES[s.hw.BLINK] + name))
        for name, raw in s.prev.candidate().items():
            (nanit / name).write_bytes(raw)
        with patch.object(s, "frontend_preflight"):
            s.stage(fetch, None, root, pathlib.Path(tmp) / "sentinel.before")
        return root, blink, comps / v.BACKGROUND

    def test_pins_cover_every_changed_file_and_versions(self):
        self.assertEqual(set(v.BLINK_AFTER) - set(v.BLINK_BEFORE), {"veritas.py", "veritas_sources.py", "veritas_runtime.py"})
        self.assertEqual(v.PRIOR, "1ffe89a4b40749e45e27f289256e9c50b9cdfae8814d32e8a46d1e5542efd5c6", "GUARDIAN Reflow frontend")
        self.assertEqual(v.BLINK_BEFORE, s.BLINK_NEW, "predecessor = installed SENTINEL 1.4.0")

    def test_stage_then_exact_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, blink, background = self.sentinel_home(tmp)
            backup = pathlib.Path(tmp) / "veritas.before"
            cfg = (root / "configuration.yaml").read_bytes()
            self.assertEqual(v.native_state(root, backup), "before")
            with patch.object(v, "frontend_preflight"):
                v.stage(fetch, None, root, backup)
            self.assertEqual(v.native_state(root, backup), "after")
            self.assertIn(b'"version": "1.5.0"', (blink / "manifest.json").read_bytes())
            self.assertIn(b'"horus_background"', (blink / "manifest.json").read_bytes())
            self.assertTrue((background / "services.yaml").is_file())
            self.assertEqual((root / "configuration.yaml").read_bytes(), cfg, "configuration.yaml untouched")
            with patch.object(v, "frontend_preflight"), self.assertRaises(ValueError):
                v.stage(fetch, None, root, backup)               # snapshot already used
            v.rollback_native(root, backup)
            self.assertEqual(v.native_state(root, backup), "before")
            self.assertTrue(s.hw.installed_matches(blink, s.BLINK_NEW), "byte-exact SENTINEL 1.4.0")
            self.assertFalse(background.exists())

    def test_tampered_or_unexpected_state_refused_without_writes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, blink, background = self.sentinel_home(tmp)
            backup = pathlib.Path(tmp) / "veritas.before"
            def tampered(path, ref):
                item = fetch(path, ref)
                if path.endswith("veritas.py"):
                    item["content"] = base64.b64encode(b"tampered").decode()
                return item
            with patch.object(v, "frontend_preflight"), self.assertRaises(ValueError):
                v.stage(tampered, None, root, backup)
            self.assertEqual(v.native_state(root, backup), "before")
            self.assertFalse(backup.exists())
            background.mkdir()                                   # unexpected pre-existing directory
            with patch.object(v, "frontend_preflight"), self.assertRaises(ValueError):
                v.stage(fetch, None, root, backup)
            self.assertTrue(s.hw.installed_matches(blink, s.BLINK_NEW))

    def test_apply_failure_restores_native_before_any_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, blink, background = self.sentinel_home(tmp)
            backup = pathlib.Path(tmp) / "veritas.before"
            import threading
            def bad_config():
                raise ValueError("Core configuration invalid")
            with patch.object(v, "phase", return_value="new"), patch.object(v, "frontend_preflight"):
                with self.assertRaises(ValueError):
                    v.apply(fetch, None, threading.Lock(), bad_config, root, backup)
            self.assertEqual(v.native_state(root, backup), "before")
            self.assertFalse(background.exists())


class Diagnostics(unittest.TestCase):
    def test_routes_are_strictly_validated(self):
        self.assertEqual(bg.parse_route("/background_24h_back_kiosk-ab12cd"), ("24h", "back", "kiosk-ab12cd"))
        self.assertEqual(bg.parse_route("/background_7d_all_all"), ("7d", None, None))
        for bad in ("/background_2h_all_all", "/background_24h_bogus_all", "/background_24h_all_<script>", "/background_24h_all_all/x",
                    "/background_24h_all_" + "a" * 41, "/background_24h_all_all?x=1"):
            self.assertIsNone(bg.parse_route(bad), bad)
        self.assertEqual(bg.parse_export("/background-export_30d_heru_all.csv"), ("30d", "heru", None, "csv"))
        self.assertIsNone(bg.parse_export("/background-export_30d_heru_all.xml"))
        self.assertEqual(bg.query("7d", "side", "kiosk-1abc"), {"hours": 168, "camera": "side", "client": "kiosk-1abc"})

    def render(self, rec_status="incomplete"):
        summary = {"source_events": {"blink": 4}, "ha_received": 5, "promotions_confirmed": 3, "failed": 1, "missing_from_ha": 1,
                   "suppressed": 1, "real_events": 4, "synthetic_events": 1, "gallery_transitions": 2, "default_restorations": 3,
                   "latency": {"blink": {"count": 3, "avg_s": 8.1, "median_s": 7.9, "p95_s": 12.4, "max_s": 13.0}},
                   "clients": [{"client_id": "kiosk-ab12cd"}, {"client_id": "<bad>"}]}
        history = {"total": 2, "next_offset": None, "events": [
            {"event_id": "a" * 64, "camera_key": "back", "event_source": "blink", "ha_received_at": 1.8e9, "horus_outcome": "accepted",
             "final_outcome": "displayed", "display_latency_s": 7.9, "client_device": "kiosk-ab12cd", "source_reconciliation": "matched"},
            {"event_id": "b" * 64, "camera_key": "side", "event_source": "blink", "ha_received_at": 1.8e9 + 60, "horus_outcome": "ineligible",
             "suppression_reason": "mode_off", "final_outcome": "suppressed", "synthetic": True, "source_reconciliation": "<x>"}],
            "backgrounds": [{"kind": "gallery", "client_id": "kiosk-ab12cd", "outcome": "confirmed", "requested_at": 1.8e9}]}
        rec = {"status": rec_status, "finished": 1.8e9, "coverage": {"blink": {"status": "rate_limited", "detail": "429"}},
               "findings": [{"kind": "transition_failed", "severity": "red", "detail": "<b>x</b>"}, {"kind": "suppression_legitimate", "severity": "gray", "detail": "mode_off"}],
               "incidents": [{"status": "new", "kind": "transition_failed", "severity": "red", "occurrences": 1, "detail": "d", "first_seen": 1.8e9}]}
        return bg.render(summary, history, rec, "24h", None, None, "<form>RECONCILE</form>")

    def test_render_colours_counts_and_escaping(self):
        out = self.render()
        for needle in ("Confirmed promotions", "Unmatched provider records", "Legitimate suppressions", "P95", "12.4 s", "RECONCILE",
                       "Export JSON", "background-export_24h_all_all.csv", "background_7d_all_all", "kiosk-ab12cd", "(synthetic)",
                       "var(--boxwood)", "var(--signal)", "var(--slate)", "var(--lantern)", "Open incidents"):
            self.assertIn(needle, out)
        self.assertNotIn("<b>x</b>", out); self.assertNotIn("<bad>", out); self.assertNotIn("<x>", out)
        self.assertIn("Home Assistant data alone never counts", out)
        self.assertNotIn("never counts", self.render("reconciled"))
        self.assertIn("No motion events", bg.render({}, {}, {}, "1h", None, None, ""))

    def test_export_formats(self):
        events = [{"event_id": "e1", "camera_key": "back", "final_outcome": "displayed", "display_latency_s": 1.5}]
        body, media = bg.export(events, [], "csv", {})
        self.assertEqual(media, "text/csv; charset=utf-8")
        lines = body.decode().strip().splitlines()
        self.assertEqual(lines[0].split(",")[:3], ["event_id", "camera_name", "camera_key"])
        self.assertIn("displayed", lines[1])
        body, media = bg.export(events, [{"kind": "gallery"}], "json", {"window": "1h"})
        doc = json.loads(body)
        self.assertEqual((media, doc["window"], len(doc["events"]), len(doc["backgrounds"])), ("application/json", "1h", 1, 1))


class Manager(unittest.TestCase):
    def setUp(self):
        import manager
        self.m = manager

    def test_reconcile_and_page_use_only_read_only_actions(self):
        calls = []
        def fake(domain, service, data, timeout=20):
            calls.append((domain, service))
            return {"status": "incomplete", "coverage": {}, "events": [], "next_offset": None}
        with patch.object(self.m, "ha_service", side_effect=fake):
            html = self.m.background_page("24h", None, None)
        self.assertIn("Background Activity", html)
        self.assertEqual(calls, [("horus_background", "get_summary"), ("horus_background", "get_history"),
                                 ("horus_background", "get_reconciliation")])
        self.assertIn('action="veritas-reconcile"', html)

    def test_page_reports_unavailable_without_raising(self):
        with patch.object(self.m, "ha_service", side_effect=self.m.BridgeError("VERITAS actions unavailable (URLError)")):
            self.assertIn("Background Activity unavailable", self.m.background_page("1h", "back", None))

    def test_export_is_bounded_and_paginated(self):
        pages = []
        def fake(domain, service, data, timeout=20):
            pages.append(data["offset"])
            return {"events": [{"event_id": str(data["offset"])}], "backgrounds": [], "next_offset": data["offset"] + 500}
        with patch.object(self.m, "ha_service", side_effect=fake):
            body, media = self.m.background_export("30d", None, None, "json")
        self.assertEqual(len(pages), 40, "never unbounded")
        self.assertEqual(len(json.loads(body)["events"]), 40)

    def test_get_routes_and_download_headers(self):
        h = object.__new__(self.m.Handler)
        h.client_address, h.path = ("172.30.32.2", 0), "/background-export_1h_all_all.csv"
        sent = {}
        h.respond = lambda status, body, media="", headers=None: sent.update(status=status, media=media, headers=headers)
        with patch.object(self.m, "background_export", return_value=(b"x", "text/csv; charset=utf-8")):
            h.do_GET()
        self.assertEqual(sent["status"], 200)
        self.assertIn('attachment; filename="horus-background-1h-all-all.csv"', sent["headers"]["Content-Disposition"])
        shown = []
        h.show = lambda status, title, text: shown.append((status, title))
        h.path = "/background_24h_all_all?x=1"
        h.do_GET()
        self.assertEqual(shown[-1][0], 400, "query strings stay rejected")

    def test_veritas_is_current_release_only_after_reflow(self):
        with patch.object(self.m, "guardian_reflow_phase", return_value="installed"), patch.object(self.m, "veritas_phase", return_value="new"):
            self.assertIs(self.m.current_advanced_release(), self.m.VERITAS_ADVANCED_RELEASE)
        with patch.object(self.m, "guardian_reflow_phase", return_value="new"), patch.object(self.m, "veritas_phase", return_value="waiting"):
            self.assertIsNot(self.m.current_advanced_release(), self.m.VERITAS_ADVANCED_RELEASE)
        with patch.object(self.m, "veritas_phase", return_value="new"):
            self.assertIn("Approve &amp; Apply", self.m.veritas_card().replace("Approve & Apply", "Approve &amp; Apply"))
        with patch.object(self.m, "veritas_phase", return_value="recovery_required"):
            self.assertNotIn("Approve &amp; Apply", self.m.veritas_card())


if __name__ == "__main__":
    unittest.main()
