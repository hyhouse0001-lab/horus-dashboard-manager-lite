"""One approval runs once: real HTTP requests against the real handler, with Home Assistant and GitHub replaced."""
import http.client
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from unittest.mock import patch
from urllib.parse import urlencode

sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "horus_dashboard_manager")]
import manager
from test_asset_apply import AssetApplyTests

SHA = "a" * 40


class Handler(manager.Handler):
    def allowed(self): return True
    def log_message(self, *args): pass


class OneTap(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(); self.addCleanup(folder.cleanup)
        self.live = {"title": "T", "views": [{"path": "home", "cards": [{"content": "old"}]}]}
        self.before = json.loads(json.dumps(self.live))
        self.target = {"title": "T", "views": [{"path": "home", "cards": [{"content": "new"}]}]}
        self.proposal = {"schema_version": 1, "dashboard": manager.PATH, "summary": "Test", "base_sha256": manager.digest(self.live), "config": self.target}
        self.saves, self.refreshes, self.hold, self.saving = [], [], None, threading.Event()
        for name, value in {"load_proposal": self.load, "read_dashboard": lambda: json.loads(json.dumps(self.live)), "save_dashboard": self.save,
                            "github_put": lambda *a: None, "refresh_kiosk_after_apply": lambda: self.refreshes.append(1) or True,
                            "ac_instant_phase": lambda: "waiting", "LOCK_WAIT": 1,
                            "STATE_PATH": os.path.join(folder.name, "state.json"), "BACKUPS_DIR": os.path.join(folder.name, "backups")}.items():
            p = patch.object(manager, name, value); p.start(); self.addCleanup(p.stop)
        p = patch.object(manager.assets, "pending", return_value=[]); p.start(); self.addCleanup(p.stop)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close); self.addCleanup(self.server.shutdown)

    def load(self):
        if self.proposal is None: raise manager.NothingWaiting("none")
        return self.proposal, SHA

    def save(self, config, restoring=False):
        self.saves.append(config); self.saving.set()
        if self.hold: self.hold.wait(10)
        self.live = json.loads(json.dumps(config))

    def request(self, method, path, **form):
        c = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=20)
        c.request(method, path, urlencode({"csrf": manager.CSRF, **form}) if method == "POST" else None)
        r = c.getresponse(); text = r.read().decode(); c.close()
        return r.status, text, r.headers

    def tap(self): return self.request("POST", "/apply", proposal_sha=SHA)[:2]
    def preview(self): return self.request("GET", "/preview")[:2]

    def test_ten_taps_apply_once_and_never_queue(self):
        self.hold = threading.Event(); results = []
        first = threading.Thread(target=lambda: results.append(self.tap())); first.start()
        self.assertTrue(self.saving.wait(5))
        started = time.monotonic()
        for _ in range(9):
            status, text = self.tap()
            self.assertEqual(status, 200); self.assertIn("Still working", text)
        status, text = self.preview()
        self.assertIn("Still working", text); self.assertIn('content="4;url=preview"', text)
        self.assertLess(time.monotonic() - started, 3)
        self.hold.set(); first.join(10)
        self.assertEqual(results[0][0], 200); self.assertIn("Dashboard updated", results[0][1])
        self.assertEqual((len(self.saves), len(self.refreshes)), (1, 1))
        for status, text in (self.tap(), self.preview()):
            self.assertEqual(status, 200); self.assertIn("Already applied. Nothing to do.", text); self.assertNotIn("Approve &amp; Apply", text)
        self.assertEqual(len(self.saves), 1)

    def test_a_failed_save_restores_and_can_be_tried_again(self):
        def broken(config, restoring=False):
            self.saves.append(config)
            raise manager.BridgeError("Home Assistant rejected the dashboard operation")
        with patch.object(manager, "save_dashboard", broken):
            status, text = self.tap()
        self.assertEqual(status, 409); self.assertIn("rejected", text)
        self.assertEqual(self.live, self.before); self.assertFalse(manager.APPLYING.locked())
        text = self.preview()[1]
        self.assertIn("Approve &amp; Apply", text); self.assertIn("The last approval did not finish:</strong> Home Assistant rejected", text)
        self.assertIn("Dashboard updated", self.tap()[1]); self.assertEqual(self.live, self.target); self.assertEqual(manager.LAST_FAILURE, {})

    def test_an_unexpected_error_releases_both_locks(self):
        with patch.object(manager, "apply_proposal", side_effect=RuntimeError("private detail")):
            status, text = self.tap()
        self.assertEqual(status, 409); self.assertNotIn("private detail", text)
        self.assertFalse(manager.APPLYING.locked()); self.assertIn("Dashboard updated", self.tap()[1])

    def test_a_restored_dashboard_can_be_approved_again(self):
        self.tap()
        with patch.object(manager.assets, "pending", return_value=[]): manager.rollback_last()
        self.assertEqual(self.live, self.before); self.assertIn("Approve &amp; Apply", self.preview()[1])
        self.assertIn("Dashboard updated", self.tap()[1])

    def test_a_dashboard_changed_elsewhere_is_never_overwritten(self):
        self.live["views"][0]["cards"][0]["content"] = "edited by hand"
        for status, text in (self.preview(), self.tap()):
            self.assertEqual(status, 409); self.assertIn("Dashboard changed", text); self.assertIn('action="sync"', text)
        self.assertEqual(self.saves, [])

    def test_an_edit_after_applying_does_not_bring_the_update_back(self):
        self.tap(); self.live["views"][0]["cards"][0]["content"] = "edited by hand"
        for status, text in (self.preview(), self.tap()): self.assertIn("Already applied", text)
        self.assertEqual(len(self.saves), 1)

    def test_nothing_waiting_is_not_an_error(self):
        self.proposal = None
        for status, text in (self.preview(), self.tap()):
            self.assertEqual(status, 200); self.assertIn("No update is waiting", text)

    def test_another_running_step_is_reported_instead_of_hanging(self):
        busy, done = threading.Event(), threading.Event()
        def other():
            with manager.LOCK: busy.set(); done.wait(10)
        t = threading.Thread(target=other); t.start(); busy.wait(5)
        try:
            self.assertIn("Still working", self.preview()[1])
            status, text = self.tap(); self.assertEqual(status, 409); self.assertIn("Nothing was changed", text)
        finally: done.set(); t.join()
        self.assertEqual(self.saves, []); self.assertIn("Dashboard updated", self.tap()[1])

    def test_a_replaced_proposal_and_a_foreign_form_are_refused(self):
        status, text = self.request("POST", "/apply", proposal_sha="b" * 40)[:2]
        self.assertEqual(status, 409); self.assertIn("changed since preview", text)
        status, text = self.request("POST", "/apply", proposal_sha=SHA, csrf="wrong")[:2]
        self.assertEqual(status, 409); self.assertEqual(self.saves, [])

    def test_the_script_is_nonce_locked(self):
        _, text, headers = self.request("GET", "/preview"); policy = headers["Content-Security-Policy"]
        nonce = text.split('<script nonce="', 1)[1].split('"', 1)[0]
        self.assertIn("script-src 'nonce-" + nonce + "';", policy); self.assertIn("form-action 'self'", policy)
        self.assertIn("[href=preview]", text); self.assertNotIn("background-export", text)     # export links may not leave the page
        self.assertEqual(text.count("<script"), 1); self.assertNotIn(nonce, self.request("GET", "/preview")[1])


class Files(AssetApplyTests):
    """The same real pages, with real files, resource rows and journals; the proposal changes only a file."""
    def setUp(self):
        super().setUp()
        self.after = self.before; self.proposal.update(config=self.before)
        for name, value in {"refresh_kiosk_after_apply": lambda: True, "ac_instant_phase": lambda: "waiting"}.items(): patch.object(manager, name, value).start()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close); self.addCleanup(self.server.shutdown)

    page = OneTap.request
    def view(self): return self.page("GET", "/preview")[1]
    def tap(self): return self.page("POST", "/apply", proposal_sha="proposal", asset_hash=self.preview())[1]

    def test_only_installed_files_count_as_applied(self):
        self.assertIn("Approve &amp; Apply", self.view()); self.assertIn("Dashboard updated", self.tap())
        self.assertIn("Already applied", self.view())
        manager.assets.path("horus-demo.js").unlink(); self.rows.clear()        # a partial restore in Home Assistant
        self.assertIn("Approve &amp; Apply", self.view()); self.assertIn("Dashboard updated", self.tap())
        self.assertIn("Already applied", self.view())

    def test_an_interrupted_restore_asks_for_recovery(self):
        self.tap(); manager.assets.mark_pending(manager.state_read()["asset_backup"])
        text = self.view()
        self.assertIn("Unfinished asset transaction", text); self.assertNotIn("Already applied", text)


for name in [n for n in dir(AssetApplyTests) if n.startswith("test_")]: setattr(Files, name, None)      # they run in their own file


class Guard(unittest.TestCase):
    def test_only_an_open_ac_journal_refuses_a_proposal_and_nothing_else_is_asked(self):
        others = [n for n in dir(manager) if n.endswith(("_phase", "_guards")) and n != "ac_instant_phase"] + ["current_advanced_release", "advanced_release_state"]
        patches = [patch.object(manager, n, side_effect=AssertionError(n)) for n in others]
        for p in patches: p.start(); self.addCleanup(p.stop)
        for action in ("/apply", "/rollback"):
            for state in ("new", "waiting", "blocked"):
                with patch.object(manager, "ac_instant_phase", return_value=state): manager.require_current_advanced_action(action)
            for state in ("installed", "recovery_required", "superseded", "unowned"):
                with patch.object(manager, "ac_instant_phase", return_value=state), self.assertRaises(manager.BridgeError):
                    manager.require_current_advanced_action(action)
        with patch.object(manager, "ac_instant_phase", side_effect=AssertionError): manager.require_current_advanced_action("/sync")


del AssetApplyTests

if __name__ == "__main__":
    unittest.main()
