"""The first screen: real HTTP requests, with Home Assistant, GitHub and the tablet replaced."""
import datetime
import os
import re
import sys
import threading
import time
import unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", "horus_dashboard_manager")]
import manager
import simple_home
import test_one_tap_approval as base


class Screen(base.OneTap):
    def setUp(self):
        super().setUp()
        self.synced = True; self.reloads = []
        for name, value in {"HOME": simple_home.Status(lambda: manager.home_status()), "github_token": lambda: "x", "dashboard_is_synced": lambda live: self.synced,
                            "refresh_kiosk_after_apply": self.reload, "RELOADED": {"at": None}, "ADVANCED": {"state": "complete"}}.items():
            p = patch.object(manager, name, value); p.start(); self.addCleanup(p.stop)
        self.accept = True

    def reload(self): self.reloads.append(1); return self.accept
    def home(self): return self.request("GET", "/")[1].split("</header>", 1)[1]
    def post(self, path): return self.request("POST", path)[:2]
    def undo(self): return self.request("GET", "/undo")[1].split("</header>", 1)[1]

    def test_it_says_what_it_is_and_offers_three_fixes_and_no_jargon(self):
        self.proposal = None; text = self.home()
        self.assertIn(simple_home.LEAD, text); self.assertIn("The dashboard is working", text); self.assertIn("No updates waiting.", text)
        rows = re.findall(r'class="control row".*?<b>(.*?)</b>', text)
        self.assertEqual(rows, ["The wall tablet is frozen", "The dashboard looks wrong", "Nothing is responding"])
        self.assertNotIn("control gold", text); self.assertNotIn('action="rollback"', text); self.assertNotIn('action="sync"', text)
        for word in ("GitHub", "proposal", "Core", "SENTINEL", "REFLEX", "VERITAS", "rollback", "Lovelace", "SHA"):
            self.assertNotIn(word, re.sub(r"<script.*?</script>|<[^>]+>", " ", text, flags=re.S))
        self.assertEqual(text.count("<div"), text.count("</div>") - 0)

    def test_one_gold_button_only_when_an_update_waits_and_it_goes_away(self):
        text = self.home(); self.assertIn("An update is ready", text); self.assertEqual(text.count("control gold"), 1); self.assertIn('href="preview"', text)
        self.assertIn("Dashboard updated", self.tap()[1]); text = self.home()
        self.assertIn("The dashboard is working", text); self.assertIn("Last updated just now.", text); self.assertNotIn("control gold", text)

    def test_every_other_state_is_plain_and_true(self):
        with patch.dict(manager.ADVANCED, state="pending"):
            text = self.home(); self.assertIn("A system update needs you", text); self.assertIn('href="advanced"', text); self.assertEqual(text.count("control gold"), 1)
        manager.HOME.changed()
        self.proposal = None
        with patch.dict(manager.ADVANCED, state=None): self.assertIn("Still checking for updates.", self.home())
        manager.HOME.changed()
        with patch.object(manager.assets, "pending", return_value=["a"]): text = self.home()
        self.assertIn("An update was interrupted", text); self.assertIn('action="recover-assets"', text); self.assertNotIn("is working", text)
        manager.HOME.changed()
        with patch.object(manager, "read_dashboard", side_effect=manager.BridgeError("down")): text = self.home()
        self.assertIn("reach Home Assistant", text); self.assertNotIn("is working", text)
        manager.HOME.changed()
        with patch.object(manager, "load_proposal", side_effect=manager.BridgeError("GitHub is unreachable")): text = self.home()
        self.assertIn("could not check for updates", text); self.assertNotIn("No updates waiting", text)

    def test_a_changed_dashboard_asks_for_a_copy_once(self):
        self.live["views"][0]["cards"][0]["content"] = "by hand"; self.synced = False
        self.assertIn('action="sync"', self.home())
        self.assertIn("Copy saved", self.post("/sync")[1]); self.synced = True
        self.assertNotIn('action="sync"', self.home())

    def test_a_slow_check_never_holds_the_screen(self):
        gate = threading.Event(); self.addCleanup(gate.set)
        with patch.object(manager, "read_dashboard", side_effect=lambda: gate.wait(10) and self.live):
            manager.HOME.wait = .3; started = time.monotonic(); text = self.home()
            self.assertLess(time.monotonic() - started, 2); self.assertIn("Checking", text); self.assertIn('http-equiv="refresh"', text)
            self.assertIn("The wall tablet is frozen", text)
            gate.set(); time.sleep(.2); self.assertNotIn('http-equiv="refresh"', self.home())

    def test_an_action_during_a_check_discards_the_old_answer(self):
        gate, seen = threading.Event(), []
        def compute():
            seen.append(1)
            if len(seen) == 1: gate.wait(5); return "old"
            return "new"
        s = simple_home.Status(compute, wait=.1); self.assertIsNone(s.get()); s.changed(); gate.set(); s.wait = 3
        self.assertEqual((s.get(), len(seen)), ("new", 2))

    def test_reload_sends_once_changes_nothing_and_tells_the_truth(self):
        for _ in range(4): self.assertIn("Reload sent", self.post("/kiosk-reload")[1])
        self.assertEqual((len(self.reloads), self.saves, self.live), (1, [], self.before))
        manager.RELOADED["at"] = None; self.accept = False
        status, text = self.post("/kiosk-reload"); self.assertEqual(status, 503); self.assertIn("did not answer", text)
        self.assertEqual(self.request("POST", "/kiosk-reload", csrf="wrong")[0], 409); self.assertEqual(len(self.reloads), 2)

    def test_going_back_explains_asks_once_and_works(self):
        self.assertIn("Nothing to undo", self.undo())
        self.tap(); text = self.undo()
        self.assertIn("Go back to the last version?", text); self.assertIn("What it undoes:</strong> Test", text); self.assertIn('action="rollback"', text)
        self.assertEqual(self.live, self.target)        # opening the page changes nothing
        self.assertIn("You are back on the version before the last update", self.post("/rollback")[1]); self.assertEqual(self.live, self.before)
        text = self.undo(); self.assertIn("Nothing to undo", text); self.assertNotIn('action="rollback"', text)

    def test_going_back_never_overwrites_a_change_made_by_hand(self):
        self.tap(); self.live["views"][0]["cards"][0]["content"] = "by hand"
        text = self.undo(); self.assertIn("will not overwrite it", text); self.assertNotIn('action="rollback"', text)

    def test_every_tool_is_still_reachable(self):
        with patch.object(manager, "entity_on", return_value=None): pages = [self.request("GET", p)[1] for p in ("/", "/operational", "/archive")]
        actions = set(re.findall(r'<form action="([\w-]+)"', "".join(pages)))
        self.assertLessEqual({"sync", "kiosk-reload", "schlage-enable", "schlage-disable", "reporting-enable", "reporting-disable", "nanit-motion-stage", "nanit-motion-rollback",
                              "reflex-stage", "reflex-rollback", "gallery-ingest-stage", "gallery-ingest-rollback", "final-enhancements-stage", "sports-record-rollback",
                              "gallery-ready-rollback", "nanit-watchdog-stage", "nanit-watchdog-rollback"}, actions)
        self.assertNotIn("-stage", pages[0] + pages[1])
        for link in ("operational", "undo", "test"): self.assertIn('href="' + link + '"', pages[0])
        for link in ("advanced", "archive", "gallery", "background", "clients"): self.assertIn('href="' + link + '"', pages[1])


for name in [n for n in dir(base.OneTap) if n.startswith("test_")]: setattr(Screen, name, None)      # they run in their own file


class Parts(unittest.TestCase):
    def test_ago(self):
        now = datetime.datetime(2026, 1, 20, 12, tzinfo=datetime.timezone.utc)
        for hours, text in ((0, "just now"), (1, "1 hour ago"), (5, "5 hours ago"), (24, "1 day ago"), (24 * 13, "13 days ago"), (24 * 15, "2 weeks ago")):
            self.assertEqual(simple_home.ago((now - datetime.timedelta(hours=hours)).isoformat(), now), text)
        for bad in (None, "", "x", (now + datetime.timedelta(hours=1)).isoformat()): self.assertEqual(simple_home.ago(bad, now), "")

    def test_text_is_escaped(self):
        self.assertNotIn("<b>x", simple_home.state("good", "<b>x", "<b>x"))

    def test_system_updates_are_checked_at_start_and_after_actions(self):
        seen = []
        class Stop(BaseException): pass
        def check():
            seen.append(1)
            if len(seen) == 1: manager.ADVANCED_CHECK.set(); return "unverified"
            if len(seen) == 2: manager.ADVANCED_CHECK.set(); return "pending"
            raise Stop
        with patch.object(manager, "advanced_release_state", check), patch.dict(manager.ADVANCED, state=None):
            with self.assertRaises(Stop): manager.advanced_worker()
            self.assertEqual(manager.ADVANCED["state"], "pending")


if __name__ == "__main__":
    unittest.main()
