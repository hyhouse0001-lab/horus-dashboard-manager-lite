import base64
import json
import pathlib
import tempfile
import sys
import unittest
from unittest.mock import patch, Mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "horus_dashboard_manager"))
import manager


class ScopeTests(unittest.TestCase):
    def test_sync_replaces_snapshot_without_inline_content(self):
        document = {"config": {"views": [{"title": "Café"}]}}
        metadata = {"encoding": "none", "content": "", "sha": "existing"}
        with patch.object(manager, "github_request", side_effect=[metadata, {}]) as request:
            manager.github_put(manager.SNAPSHOT_PATH, document, "Sync")
        path, method, payload = request.call_args.args
        self.assertEqual((path, method), (manager.SNAPSHOT_PATH, "PUT"))
        self.assertEqual(payload["sha"], "existing")
        raw = base64.b64decode(payload["content"]).decode()
        self.assertEqual(json.loads(raw), document)
        self.assertEqual(raw.count("\n"), 1)

    def test_large_proposal_reads_exact_git_blob(self):
        document = {"config": {"art": "x" * 1_400_000}}
        raw = json.dumps(document).encode("utf-8")
        sha = manager.hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()
        metadata = {"encoding": "none", "content": "", "sha": sha, "size": len(raw)}
        blob = {"encoding": "base64", "content": base64.b64encode(raw).decode(), "sha": sha}
        with patch.object(manager, "github_request", side_effect=[metadata, blob]) as request:
            self.assertEqual(manager.github_get(manager.PROPOSAL_PATH), (document, sha))
        request.assert_called_with(manager.PROPOSAL_PATH, blob_sha=sha)

    def test_inline_proposal_checks_blob_integrity(self):
        raw = b'{"config":{}}'
        sha = manager.hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()
        record = {"encoding": "base64", "content": base64.b64encode(raw).decode(), "sha": sha, "size": len(raw)}
        with patch.object(manager, "github_request", return_value=record):
            self.assertEqual(manager.github_get(manager.PROPOSAL_PATH), ({"config": {}}, sha))
        record["content"] = base64.b64encode(b'{"config":[]}').decode()
        with patch.object(manager, "github_request", return_value=record):
            with self.assertRaisesRegex(manager.BridgeError, "integrity"):
                manager.github_get(manager.PROPOSAL_PATH)

    def test_missing_pinned_blob_fails_closed(self):
        metadata = {"encoding": "none", "content": "", "sha": "a" * 40, "size": 1_400_000}
        with patch.object(manager, "github_request", side_effect=[metadata, None]):
            with self.assertRaisesRegex(manager.BridgeError, "Pinned"):
                manager.github_get(manager.PROPOSAL_PATH)

    def test_oversize_document_refused_before_network(self):
        with patch.object(manager, "github_request") as request:
            with self.assertRaisesRegex(manager.BridgeError, "size limit"):
                manager.github_put(manager.SNAPSHOT_PATH, {"art": "x" * manager.GITHUB_DOCUMENT_LIMIT}, "Sync")
            request.assert_not_called()

    def test_blob_request_fixed_document_scope(self):
        with patch.object(manager, "github_token", return_value="test"), patch.object(manager, "urlopen") as request:
            with self.assertRaises(manager.BridgeError):
                manager.github_request("other/path", blob_sha="a" * 40)
            with self.assertRaises(manager.BridgeError):
                manager.github_request(manager.PROPOSAL_PATH, blob_sha="../../bad")
            request.assert_not_called()

    def test_advanced_empty_after_dedicated_dbm_update(self):
        with patch.object(manager, "ACTIVE_ADVANCED_RELEASE", None):
            self.assertEqual(manager.advanced_install_cards(), [])
            self.assertIn("No pending updates", manager.advanced_install_markup())
            self.assertNotIn("ILLUMINATED", manager.advanced_install_markup())

    def test_continuity_card_is_only_pending_release(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch.object(manager, "ADVANCED_RECEIPTS_PATH", str(pathlib.Path(folder) / "receipts.json")), patch.object(manager.camera_continuity_workflow, "status", return_value={"phase":"new"}):
                cards = manager.advanced_install_cards()
                self.assertEqual(len(cards), 1)
                self.assertIn("Continuous Camera Intelligence", cards[0])
                self.assertIn("Approve &amp; Apply", cards[0])
                self.assertNotIn("ILLUMINATED", cards[0])

    def test_single_release_disappears_only_after_verified_completion(self):
        applied = Mock(return_value=False)
        release = {"id": "candidate-unique-id", "actions": ("/illuminated-mystery-stage",), "render": lambda: "ONLY NEW CARD", "applied": applied}
        with tempfile.TemporaryDirectory() as folder:
            with patch.object(manager, "ADVANCED_RECEIPTS_PATH", str(pathlib.Path(folder) / "receipts.json")), patch.object(manager, "ACTIVE_ADVANCED_RELEASE", release):
                self.assertEqual(manager.advanced_install_cards(), ["ONLY NEW CARD"])
                self.assertEqual(manager.advanced_install_markup(), "ONLY NEW CARD")
                manager.require_current_advanced_action("/illuminated-mystery-stage")
                applied.return_value = True
                self.assertIn("No pending updates", manager.advanced_install_markup())
                applied.return_value = False
                self.assertEqual(manager.advanced_install_cards(), [])
                with self.assertRaisesRegex(manager.BridgeError, "already applied"):
                    manager.require_current_advanced_action("/illuminated-mystery-stage")

    def test_unverified_release_never_offers_approval(self):
        release = {"id": "unknown", "actions": ("/illuminated-mystery-stage",), "render": lambda: "NEVER SHOW", "applied": Mock(side_effect=OSError)}
        with tempfile.TemporaryDirectory() as folder:
            with patch.object(manager, "ADVANCED_RECEIPTS_PATH", str(pathlib.Path(folder) / "receipts.json")), patch.object(manager, "ACTIVE_ADVANCED_RELEASE", release):
                self.assertEqual(manager.advanced_install_cards(), [])
                self.assertIn("status unavailable", manager.advanced_install_markup())
                with self.assertRaises(manager.BridgeError):
                    manager.require_current_advanced_action("/illuminated-mystery-stage")

    def test_archived_actions_are_blocked_but_normal_operations_remain(self):
        for action in manager.ARCHIVED_ADVANCED_ACTIONS:
            with self.assertRaisesRegex(manager.BridgeError, "archived"):
                manager.require_current_advanced_action(action)
        for action in ("/apply", "/rollback", "/sync", "/watchdog-enable"):
            manager.require_current_advanced_action(action)

    def test_single_dashboard_path(self):
        self.assertEqual(manager.PATH, "fuller-family-test")

    def test_wrong_target_rejected_before_token_check(self):
        with self.assertRaises(manager.BridgeError):
            manager.ha_call("lovelace/config/save", url_path="other-dashboard", config={"views":[{"title":"x"}]})

    def test_disallowed_commands_rejected(self):
        with self.assertRaises(manager.BridgeError):
            manager.ha_call("lock/unlock", entity_id="lock.front_door")

    def test_empty_dashboard_rejected(self):
        with self.assertRaises(manager.BridgeError):
            manager.check_config({"views":[]})

    def test_malformed_dashboard_rejected(self):
        with self.assertRaises(manager.BridgeError):
            manager.check_config({"title":"Missing views"})

    def test_confirmed_exact_front_door_unlock_is_allowed(self):
        action = {
            "action": "perform-action",
            "perform_action": "lock.unlock",
            "target": {"entity_id": "lock.front_of_house_front_door"},
            "confirmation": {"text": "Unlock the front door?"}
        }
        config = {"views": [{"title": "Home", "cards": [{"type": "button", "tap_action": action}]}]}
        self.assertEqual(manager.check_config(config), config)

    def test_confirmed_exact_back_door_unlock_is_allowed(self):
        action = {
            "action": "perform-action",
            "perform_action": "lock.unlock",
            "target": {"entity_id": "lock.back_door"},
            "confirmation": {"text": "Unlock the back door?"}
        }
        config = {"views": [{"title": "Security", "cards": [{"type": "button", "tap_action": action}]}]}
        self.assertEqual(manager.check_config(config), config)

    def test_back_door_unlock_without_confirmation_rejected(self):
        action = {
            "action": "perform-action",
            "perform_action": "lock.unlock",
            "target": {"entity_id": "lock.back_door"}
        }
        with self.assertRaises(manager.BridgeError):
            manager.check_config({"views": [{"cards": [{"tap_action": action}]}]})

    def test_both_door_unlocks_with_confirmation_allowed(self):
        actions = [
            {"action": "perform-action", "perform_action": "lock.unlock",
             "target": {"entity_id": entity},
             "confirmation": {"text": "Confirm unlocking this door?"}}
            for entity in ("lock.front_of_house_front_door", "lock.back_door")
        ]
        config = {"views": [{"cards": [{"tap_action": action} for action in actions]}]}
        self.assertEqual(manager.check_config(config), config)

    def test_other_lock_or_multi_target_unlock_rejected(self):
        for target in (
            {"entity_id": "lock.other_door"},
            {"entity_id": ["lock.front_of_house_front_door", "lock.back_door"]},
            {"area_id": "house"},
            {"entity_id": "all"},
        ):
            action = {"action": "perform-action", "perform_action": "lock.unlock",
                      "target": target, "confirmation": {"text": "Confirm unlock?"}}
            with self.subTest(target=target), self.assertRaises(manager.BridgeError):
                manager.check_config({"views": [{"cards": [{"tap_action": action}]}]})

    def test_blank_confirmation_and_legacy_service_unlock_rejected(self):
        for entity in ("lock.front_of_house_front_door", "lock.back_door"):
            for confirmation in (None, {}, {"text": "   "}):
                action = {"action": "perform-action", "perform_action": "lock.unlock",
                          "target": {"entity_id": entity}, "confirmation": confirmation}
                with self.subTest(entity=entity, confirmation=confirmation), self.assertRaises(manager.BridgeError):
                    manager.check_config({"views": [{"cards": [{"tap_action": action}]}]})
            legacy = {"action": "call-service", "service": "lock.unlock",
                      "target": {"entity_id": entity}, "confirmation": {"text": "Unlock?"}}
            with self.assertRaises(manager.BridgeError):
                manager.check_config({"views": [{"cards": [{"tap_action": legacy}]}]})

    def test_streaming_helper_create_allowlist(self):
        for name in ("HORUS Living Room Streaming", "HORUS Bedroom Streaming"):
            with patch.object(manager.os.environ, "get", return_value=None):
                with self.assertRaisesRegex(manager.BridgeError, "Supervisor token unavailable"):
                    manager.helper_command("input_boolean/create", name=name,
                                           icon="mdi:television-play")
        with self.assertRaisesRegex(manager.BridgeError, "Unapproved helper create"):
            manager.helper_command("input_boolean/create", name="Other streaming",
                                   icon="mdi:television-play")

    def test_missing_streaming_helper_prevents_preview(self):
        config = {"views": [{"cards": [{"type": "conditional",
                  "conditions": [{"entity": "input_boolean.horus_bedroom_streaming",
                                  "state": "on"}]}]}]}
        with patch.object(manager, "helper_command", return_value=[]):
            with self.assertRaises(manager.MissingControls):
                manager.validate_required_controls(config)

    def test_unlock_without_confirmation_rejected(self):
        action = {
            "action": "perform-action",
            "perform_action": "lock.unlock",
            "target": {"entity_id": "lock.front_of_house_front_door"},
        }
        with self.assertRaises(manager.BridgeError):
            manager.check_config({"views": [{"cards": [{"tap_action": action}]}]})

    def test_unlock_of_any_other_lock_rejected(self):
        action = {
            "action": "perform-action",
            "perform_action": "lock.unlock",
            "target": {"entity_id": "lock.other_door"},
            "confirmation": {"text": "Unlock?"}
        }
        with self.assertRaises(manager.BridgeError):
            manager.check_config({"views": [{"cards": [{"tap_action": action}]}]})

    def test_direct_lock_unlock_shortcut_rejected(self):
        config = {"views":[{"cards":[{"tap_action":{"action":"call-service","service":"lock.unlock"}}]}]}
        with self.assertRaises(manager.BridgeError):
            manager.check_config(config)

    def test_disarm_shortcut_rejected(self):
        config = {"views":[{"cards":[{"tap_action":{"perform_action":"alarm_control_panel.alarm_disarm"}}]}]}
        with self.assertRaises(manager.BridgeError):
            manager.check_config(config)

    def test_valid_dashboard_accepted(self):
        config = {"title":"Fuller Family", "views":[{"title":"Home","cards":[{"type":"entities","entities":["sensor.a"]}]}]}
        self.assertEqual(manager.check_config(config), config)

    def test_stale_proposal_rejected(self):
        live = {"views":[{"title":"Home"}]}
        proposal = {"base_sha256":"0"*64,"config":{"views":[{"title":"Other"}]}}
        with self.assertRaises(manager.BridgeError):
            manager.require_fresh(proposal, live)

    def test_noop_proposal_rejected(self):
        live = {"views":[{"title":"Home"}]}
        proposal = {"base_sha256":manager.digest(live),"config":live}
        with self.assertRaises(manager.BridgeError):
            manager.require_fresh(proposal, live)

    def test_valid_proposal_accepted(self):
        live = {"views":[{"title":"Home"}]}
        proposal = {"base_sha256":manager.digest(live),"config":{"views":[{"title":"Changed"}]}}
        manager.require_fresh(proposal, live)


    def test_form_actions_stay_inside_home_assistant_ingress(self):
        for action in ("/sync", "/apply", "/rollback", "/household-watchdogs-stage", "/household-watchdogs-rollback"):
            markup = manager.form_button(action, "Action")
            self.assertIn('action="' + action.lstrip("/") + '"', markup)
            self.assertNotIn('action="/', markup)


    def test_sidebar_uses_short_name_and_panel_title(self):
        manifest = (ROOT / "horus_dashboard_manager" / "config.yaml").read_text(encoding="utf-8")
        self.assertIn("name: Horus DBM", manifest)
        self.assertIn("panel_title: Horus DBM", manifest)
        self.assertIn("version: 0.3.89", manifest)

    def test_manager_links_are_styled_buttons(self):
        preview = manager.action_link("preview", "Preview")
        test = manager.action_link("test", "Test")
        self.assertIn('class="control primary"', preview)
        self.assertIn('class="control primary"', test)
        self.assertIn('href="preview"', preview)
        self.assertNotIn('href="/preview"', preview)
        html_content = manager.page("Dashboard Manager", preview).decode("utf-8")
        self.assertIn("HORUS / FULLER FAMILY", html_content)
        self.assertIn("radial-gradient", html_content)

    def test_dashboard_home_and_gallery_routes_render(self):
        handler = manager.Handler.__new__(manager.Handler)
        handler.allowed = Mock(return_value=True)
        handler.show = Mock()
        handler.path = "/"
        with patch.object(manager, "github_token", return_value="test"), patch.object(manager, "state_read", return_value={}), patch.object(manager.assets, "pending", return_value=False), patch.object(manager, "ACTIVE_ADVANCED_RELEASE", None):
            handler.do_GET()
        status, title, markup = handler.show.call_args.args
        self.assertEqual(status, 200)
        self.assertIn('<details class="control-disclosure"><summary class="control primary">Advanced setup &amp; maintenance</summary>', markup)
        self.assertIn('href="operational"', markup)
        self.assertNotIn('href="gallery"', markup)
        self.assertIn('<form class="gallery-upload" method="post" action="manual-gallery-import" enctype="multipart/form-data">', markup)
        self.assertIn('<label class="control primary gallery-picker" for="home-gallery-file">Add Artwork to Gallery</label>', markup)
        self.assertIn('required type="file" name="artwork" accept=".zip,application/zip,application/x-zip-compressed"', markup)
        self.assertIn('Import selected artwork', markup)
        upload = markup.split('<form class="gallery-upload"', 1)[1].split('</form>', 1)[0]
        self.assertIn('name="csrf"', upload)
        self.assertNotIn('action="gallery-import"', upload)

        self.assertNotIn("Schlage fast reporting trial", markup)
        self.assertNotIn("HORUS Kiosk Health", markup)
        self.assertNotIn("Device Reporting Watchdog", markup)
        advanced = markup.split('<summary class="control primary">Advanced setup &amp; maintenance</summary>', 1)[1].split("</details>", 1)[0]
        self.assertIn("No pending updates", advanced)
        self.assertNotIn("<form", advanced)
        self.assertNotIn("Gallery", advanced)
        self.assertNotIn("ILLUMINATED", markup)
        handler.path = "/operational"
        handler.do_GET()
        status, title, markup = handler.show.call_args.args
        self.assertEqual((status, title), (200, "Operational Controls"))
        self.assertIn('href="gallery"', markup)
        self.assertIn('href="./"', markup)
        for label in ("Schlage fast reporting trial", "HORUS Kiosk Health", "Device Reporting Watchdog"):
            self.assertIn(label, markup)
        for action in ("schlage-enable", "schlage-disable", "watchdog-enable", "watchdog-disable", "reporting-enable", "reporting-disable"):
            self.assertIn('action="' + action + '"', markup)
        self.assertNotIn("<details", markup)
        handler.path = "/gallery"
        with patch.object(manager.gallery_import, "count", return_value=5), patch.object(manager.manual_gallery, "read_catalog", return_value=[]):
            handler.do_GET()
        status, title, markup = handler.show.call_args.args
        self.assertEqual(status, 200)
        self.assertIn("5 / 5", markup)
        self.assertIn('action="gallery-import"', markup)

    def test_gallery_import_refreshes_only_after_commit(self):
        for imported, refresh_result in ((True, True), (True, False), (True, RuntimeError("offline")), (False, True)):
            with self.subTest(imported=imported, refresh_result=refresh_result):
                handler = manager.Handler.__new__(manager.Handler)
                handler.allowed = Mock(return_value=True)
                handler.path = "/manual-gallery-import"
                handler.headers = {"Content-Length": "3", "Content-Type": "multipart/form-data"}
                handler.connection = Mock()
                handler.rfile = Mock()
                handler.rfile.read.return_value = b"zip"
                handler.show = Mock()
                calls = []
                def install(raw):
                    calls.append("install")
                    if not imported:
                        raise manager.assets.AssetError("Invalid artwork")
                    return 10
                def refresh():
                    calls.append("refresh")
                    if isinstance(refresh_result, Exception):
                        raise refresh_result
                    return refresh_result
                with patch.object(manager.gallery_import, "parse_form", return_value=b"zip"), patch.object(manager.manual_gallery, "install", side_effect=install), patch.object(manager, "refresh_kiosk_after_apply", side_effect=refresh):
                    handler.do_POST()
                status, title, markup = handler.show.call_args.args
                self.assertEqual(calls, ["install", "refresh"] if imported else ["install"])
                self.assertEqual(status, 200 if imported else 409)
                if imported:
                    self.assertEqual(title, "Private artwork added")
                    self.assertIn("Kiosk refresh accepted." if refresh_result is True else "kiosk refresh unconfirmed", markup)
                else:
                    self.assertEqual(title, "Gallery import failed")

    def test_home_controls_share_geometry_and_accessible_disclosures(self):
        handler = manager.Handler.__new__(manager.Handler)
        handler.allowed = Mock(return_value=True)
        handler.show = Mock()
        handler.path = "/"
        for state in ({}, {"backup": "verified"}):
            with patch.object(manager, "github_token", return_value="test"), patch.object(manager, "state_read", return_value=state), patch.object(manager.assets, "pending", return_value=False):
                handler.do_GET()
            status, title, markup = handler.show.call_args.args
            self.assertEqual(status, 200)
            self.assertEqual(markup.count('class="actions home-actions"'), 1)
            self.assertEqual(markup.count('<details class="control-disclosure">'), 1)
            self.assertEqual(markup.count('<summary class="control primary">'), 1)
            self.assertIn('<a class="control primary" href="operational">Operational controls</a>', markup)
            self.assertIn('class="control danger"', markup)
            for label in ("Sync dashboard to GitHub", "Preview proposed update", "Test connection", "Restore previous dashboard", "Operational controls", "Advanced setup &amp; maintenance"):
                self.assertIn(label, markup)
            self.assertEqual(markup.count("<div"), markup.count("</div>"))
            self.assertEqual(markup.count("<details"), markup.count("</details>"))
        css = manager.page("test", "").decode("utf-8")
        self.assertIn(".home-actions > .control,.home-actions > form > .control,", css)
        self.assertIn(".home-actions > .control-disclosure > .control", css)
        self.assertIn("height:var(--home-control-height);min-height:var(--home-control-height)", css)
        self.assertIn("font:600 15px/1.35 var(--sans)", css)
        self.assertIn("--home-control-height:58px", css)
        self.assertIn("--home-control-height:64px", css)
        self.assertIn('.gallery-upload input[type=file]{position:absolute;', css)
        self.assertIn('.gallery-upload:has(input[type=file]:focus-visible) .gallery-picker', css)
        self.assertIn('.gallery-upload:has(input[type=file]:valid) .gallery-confirm{display:block}', css)
        self.assertNotIn('.gallery-upload:has(input[type=file]:valid) .gallery-picker{height:auto', css)
        self.assertIn('height:var(--home-control-height);opacity:0;cursor:pointer', css)


        self.assertIn("summary.control::-webkit-details-marker{display:none}", css)
        self.assertIn("details:not(.control-disclosure)[open] summary", css)
        self.assertIn(".control-disclosure > summary.control:after", css)
        self.assertIn(".control-disclosure[open] > summary.control:after", css)

    def test_manager_still_rejects_unlisted_navigation(self):
        with self.assertRaises(ValueError):
            manager.action_link("https://example.com", "External")
        with self.assertRaises(ValueError):
            manager.form_button("/unlock", "Unlock")

    def test_private_repo_and_paths(self):
        self.assertEqual(manager.PRIVATE_REPO, "hyhouse0001-lab/horus-home-os")
        self.assertEqual(manager.SNAPSHOT_PATH, "dashboard_sync/fuller-family-test.current.json")
        self.assertEqual(manager.PROPOSAL_PATH, "dashboard_sync/fuller-family-test.proposal.json")


class DeploymentTests(unittest.TestCase):
    def test_happy_path_requires_matching_review_and_backs_up(self):
        before = {"views": [{"title": "Before"}]}
        after = {"views": [{"title": "After"}]}
        candidate = {
            "schema_version": 1, "dashboard": manager.PATH,
            "base_sha256": manager.digest(before),
            "summary": "Change the view title", "config": after,
        }
        live = [before]
        def read():
            return live[0]
        def save(value):
            live[0] = value
        with patch.object(manager, "load_proposal", return_value=(candidate, "abc123")), \
             patch.object(manager, "read_dashboard", side_effect=read), \
             patch.object(manager, "save_dashboard", side_effect=save), \
             patch.object(manager, "backup", return_value="backup.json") as backup, \
             patch.object(manager, "state_write") as state_write, \
             patch.object(manager, "github_put") as github_put:
            result = manager.apply_proposal("abc123")
        backup.assert_called_once_with(before)
        self.assertEqual(result["views"], 1)
        self.assertEqual(live[0], after)
        self.assertTrue(result["synced"])
        self.assertEqual(state_write.call_args.args[0]["before_sha256"], manager.digest(before))
        self.assertEqual(state_write.call_args.args[0]["after_sha256"], manager.digest(after))
        github_put.assert_called_once()

    def test_changed_proposal_never_saves(self):
        before = {"views": [{"title": "Before"}]}
        candidate = {
            "schema_version": 1, "dashboard": manager.PATH,
            "base_sha256": manager.digest(before),
            "summary": "Change view", "config": {"views": [{"title": "After"}]},
        }
        with patch.object(manager, "load_proposal", return_value=(candidate, "new-sha")), \
             patch.object(manager, "read_dashboard") as read, \
             patch.object(manager, "save_dashboard") as save:
            with self.assertRaises(manager.BridgeError):
                manager.apply_proposal("old-sha")
        read.assert_not_called()
        save.assert_not_called()

    def test_external_edit_blocks_rollback(self):
        deployed = {"views": [{"title": "After"}]}
        current = {"views": [{"title": "Changed elsewhere"}]}
        state = {
            "backup": "backup.json", "rolled_back": False,
            "after_sha256": manager.digest(deployed),
        }
        with patch.object(manager, "state_read", return_value=state), \
             patch.object(manager, "read_dashboard", return_value=current), \
             patch.object(manager, "save_dashboard") as save:
            with self.assertRaises(manager.BridgeError):
                manager.rollback_last()
        save.assert_not_called()

    def test_restore_may_recover_existing_lock_button(self):
        previous = {"views": [{"cards": [{"tap_action": {"service": "lock.unlock"}}]}]}
        self.assertEqual(manager.check_config(previous, restoring=True), previous)
        with self.assertRaises(manager.BridgeError):
            manager.check_config(previous)


class FamilyControlsTests(unittest.TestCase):
    def test_presets_only_touch_selected_entities(self):
        p = manager.preset_scripts()
        self.assertEqual(len(p), 20)
        self.assertEqual(p["horus_heru_sleep"]["sequence"][0]["data"]["volume_level"], 0.1)
        self.assertEqual(p["horus_heru_awake"]["sequence"][0]["data"]["volume_level"], 0.7)
        def collect_targets(node):
            if isinstance(node, dict):
                targets = set()
                if "target" in node:
                    targets.add(node["target"]["entity_id"])
                for value in node.values():
                    targets.update(collect_targets(value))
                return targets
            if isinstance(node, list):
                return set().union(*(collect_targets(value) for value in node))
            return set()
        touched = collect_targets(p)
        self.assertEqual(touched, {"media_player.bedroom_master_bdrm_spot",
                                   "input_boolean.horus_heru_sleeping",
                                   "humidifier.basement_dehumidifier",
                                   "climate.nest_learning_thermostat_4th_gen",
                                   "climate.living_room_living_room_ac",
                                   "climate.bedroom_my_bedroom_ac",
                                   "climate.dining_room_dining_room_ac",
                                   "climate.herus_room_herus_ac",
                                   "climate.guest_bedroom_guest_room_ac",
                                   "media_player.living_room_the_tv_in_the_living_room",
                                   "media_player.living_room_the_tv_in_the_living_room_3",
                                   "remote.living_room_the_tv_in_the_living_room",
                                   "switch.entryway_fuller_family_kiosk_screen"})
        self.assertIn(" | min | int", p["horus_nest_temp_up"]["sequence"][0]["data"]["temperature"])
        self.assertIn(" | max | int", p["horus_nest_temp_down"]["sequence"][0]["data"]["temperature"])
        self.assertEqual(p["horus_nest_temp_up"]["sequence"][0]["action"], "climate.set_temperature")
        self.assertEqual(p["horus_nest_temp_down"]["sequence"][0]["action"], "climate.set_temperature")
    def test_script_id_restriction(self):
        with self.assertRaises(manager.BridgeError):
            manager.script_request("someone_else_script", "POST", {})
    def test_helper_restriction(self):
        with self.assertRaises(manager.BridgeError):
            manager.helper_command("input_boolean/create", name="Other Helper")


class RingAlarmPermissionTests(unittest.TestCase):
    def check(self, action):
        manager.check_config({"views":[{"title":"Home","cards":[{"type":"button","tap_action":action}]}]})

    def test_ring_mqtt_disarm_requires_confirmation(self):
        act={"action":"perform-action","perform_action":"alarm_control_panel.alarm_disarm",
             "target":{"entity_id":"alarm_control_panel.home_alarm"},"confirmation":{"text":"Disarm Ring?"}}
        self.check(act)
        act.pop("confirmation")
        with self.assertRaises(manager.BridgeError):
            self.check(act)

    def test_arm_home_and_away_only_ring(self):
        for name in ("alarm_control_panel.alarm_arm_home","alarm_control_panel.alarm_arm_away"):
            valid={"action":"perform-action","perform_action":name,
                   "target":{"entity_id":"alarm_control_panel.home_alarm"}}
            self.check(valid)
            valid["target"]={"entity_id":"alarm_control_panel.some_other_alarm"}
            with self.assertRaises(manager.BridgeError):
                self.check(valid)

    def test_disarm_cannot_target_other_alarm(self):
        bad={"action":"perform-action","perform_action":"alarm_control_panel.alarm_disarm",
             "target":{"entity_id":"alarm_control_panel.blink_home"},
             "confirmation":{"text":"Disarm?"}}
        with self.assertRaises(manager.BridgeError):
            self.check(bad)



class PreviewDiffTests(unittest.TestCase):
    def test_large_svg_has_readable_preview_and_full_exact_diff(self):
        from urllib.parse import quote
        artwork = "<svg xmlns='http://www.w3.org/2000/svg'><text>RING ALARM</text>" + ("x" * 150000) + "</svg>"
        original = "data:image/svg+xml," + quote(artwork)
        updated = original.replace("RING%20ALARM", "RING%20SECURITY")
        before = {"views":[{"title":"Home","cards":[{"type":"picture-elements","image":original}]}]}
        after = {"views":[{"title":"Home","cards":[{"type":"picture-elements","image":updated}]}]}
        compact = manager.compare_dashboard_configs(before, after, compact=True)
        exact = manager.compare_dashboard_configs(before, after, compact=False)
        self.assertIn("SHA256", compact)
        self.assertIn("RING ALARM", compact)
        self.assertIn("RING SECURITY", compact)
        self.assertLess(len(compact), 10000)
        self.assertGreater(len(exact), 110000)
        self.assertIn("data:image/svg+xml,", exact)
        self.assertEqual(before["views"][0]["cards"][0]["image"], original)
        self.assertEqual(after["views"][0]["cards"][0]["image"], updated)
        self.assertIn('href="full-diff"', manager.action_link("full-diff", "Full diff"))

    def test_svg_changes_are_detected_even_when_labels_match(self):
        from urllib.parse import quote
        first = "data:image/svg+xml," + quote('<svg><text>HOME</text><rect fill="blue"/></svg>')
        second = "data:image/svg+xml," + quote('<svg><text>HOME</text><rect fill="red"/></svg>')
        before = {"views":[{"cards":[{"image":first}]}]}
        after = {"views":[{"cards":[{"image":second}]}]}
        compact = manager.compare_dashboard_configs(before, after, compact=True)
        self.assertIn("SHA256", compact)
        self.assertIn("HOME", compact)
        self.assertNotEqual(manager.review_representation(before),
                            manager.review_representation(after))


    def test_whole_deleted_pages_are_summarized_only_in_the_compact_preview(self):
        page = lambda path, n: {"path": path, "title": path.title(), "cards": [{"type": "markdown", "content": "row %d" % i} for i in range(n)]}
        before = {"title": "T", "views": [page("home", 3), page("old", 9000), page("last", 2)]}
        saved = json.loads(json.dumps(before))
        after = {"title": "T", "views": [page("home", 3), page("last", 2)]}
        compact = manager.compare_dashboard_configs(before, after)
        exact = manager.compare_dashboard_configs(before, after, compact=False)
        self.assertLess(len(compact), 2000)
        self.assertIn("whole_page_deleted", compact)
        self.assertIn(manager.digest(page("old", 9000)), compact)
        self.assertIn("row 8999", exact)
        self.assertNotIn("whole_page_deleted", exact)
        self.assertEqual(before, saved)
        notice = manager.removed_views_notice(before, after)
        self.assertIn("Pages this deletes: 1", notice)
        self.assertIn("(old)", notice)
        self.assertEqual(manager.removed_views_notice(before, before), "")

    def test_changes_beside_a_deleted_page_and_ambiguous_paths_stay_fully_visible(self):
        before = {"views": [{"path": "home", "cards": [{"content": "before"}]}, {"path": "old", "cards": []},
                            {"cards": [{"content": "nameless"}]}, {"path": "twin", "cards": [{"content": "twin one"}]},
                            {"path": "twin", "cards": [{"content": "twin two"}]}]}
        after = {"views": [{"path": "home", "cards": [{"content": "after"}]}, {"path": "new", "cards": [{"content": "added"}]}]}
        compact = manager.compare_dashboard_configs(before, after)
        for text in ("before", "after", "added", "nameless", "twin one", "twin two"):
            self.assertIn(text, compact)
        self.assertEqual([v["path"] for v in manager.removed_views(before, after)], ["old"])

    def test_deleted_page_names_are_escaped(self):
        before = {"views": [{"path": "a<b", "title": "<script>x</script>"}, {"path": "home"}]}
        self.assertNotIn("<script>", manager.removed_views_notice(before, {"views": [{"path": "home"}]}))


class ACControlsTests(unittest.TestCase):
    def test_each_frigidaire_unit_has_two_bounded_scripts(self):
        presets = manager.preset_scripts()
        for room, entity in manager.AC_UNITS.items():
            for direction in ("up", "down"):
                name = "horus_ac_" + room + "_" + direction
                self.assertIn(name, presets)
                script = presets[name]
                self.assertEqual(script["sequence"][0]["action"], "climate.set_temperature")
                self.assertEqual(script["sequence"][0]["target"], {"entity_id": entity})
                expr = script["sequence"][0]["data"]["temperature"]
                self.assertIn(" | max] | min | int }}", expr)
                self.assertIn("state_attr('" + entity + "', 'temperature')", expr)
                self.assertIn("+ 1" if direction == "up" else "- 1", expr)

    def test_missing_nest_scripts_are_reported_as_setup_prerequisite(self):
        config = {"views": [{"cards": [
            {"tap_action": {"perform_action": "script.turn_on",
                            "target": {"entity_id": "script.horus_nest_temp_up"}}}]}]}
        with patch.object(manager, "script_request", return_value=None):
            with self.assertRaises(manager.MissingControls) as ctx:
                manager.validate_required_controls(config)
        self.assertIn("horus_nest_temp_up", str(ctx.exception))

    def test_only_referenced_scripts_are_checked(self):
        config = {"views": [{"cards": [
            {"tap_action": {"perform_action": "script.turn_on",
                            "target": {"entity_id": "script.horus_nest_temp_up"}}}]}]}
        preset = manager.preset_scripts()["horus_nest_temp_up"]
        with patch.object(manager, "script_request", return_value=preset) as request:
            manager.validate_required_controls(config)
        request.assert_called_once_with("horus_nest_temp_up")

    def test_unknown_horus_script_rejected(self):
        config = {"views":[{"cards":[{"tap_action":{
            "perform_action":"script.turn_on",
            "target":{"entity_id":"script.horus_unrelated"} }}]}]}
        with self.assertRaises(manager.BridgeError):
            manager.required_preset_ids(config)

    def test_air_conditioner_can_only_use_cool_off_on_approved_entities(self):
        for entity in manager.AC_UNITS.values():
            for mode in ("cool", "off"):
                action={"action":"perform-action","perform_action":"climate.set_hvac_mode",
                        "target":{"entity_id":entity},"data":{"hvac_mode":mode}}
                manager.check_config({"views":[{"cards":[{"tap_action":action}]}]})
            for mode in ("heat","dry"):
                bad={"action":"perform-action","perform_action":"climate.set_hvac_mode",
                     "target":{"entity_id":entity},"data":{"hvac_mode":mode}}
                with self.assertRaises(manager.BridgeError):
                    manager.check_config({"views":[{"cards":[{"tap_action":bad}]}]})

    def test_hvac_other_targets_disallowed_and_nest_heat_preserved(self):
        nest={"action":"perform-action","perform_action":"climate.set_hvac_mode",
              "target":{"entity_id":manager.NEST},"data":{"hvac_mode":"heat"}}
        manager.check_config({"views":[{"cards":[{"tap_action":nest}]}]})
        unknown={**nest,"target":{"entity_id":"climate.some_other_device"}}
        with self.assertRaises(manager.BridgeError):
            manager.check_config({"views":[{"cards":[{"tap_action":unknown}]}]})




class QuietExitTests(unittest.TestCase):
    def test_fixed_scope_and_schedule(self):
        cfg = manager.quiet_exit_config()
        self.assertEqual(cfg["triggers"], [{"trigger": "state", "entity_id": "event.bedroom_master_bdrm_spot_voice_event", "to": None}])
        self.assertEqual(cfg["conditions"][0], {"condition": "time", "after": "05:31:00", "before": "06:30:00", "weekday": ["mon", "tue", "wed", "thu", "fri"]})
        self.assertEqual(cfg["conditions"][1], {"condition": "state", "entity_id": "input_boolean.horus_heru_sleeping", "state": "on"})
        self.assertEqual(cfg["actions"], [{"action": "media_player.volume_set", "target": {"entity_id": "media_player.bedroom_master_bdrm_spot"}, "data": {"volume_level": 0.1}}])

    def test_installer_respects_one_time_marker(self):
        with patch.object(manager.os.path, "exists", return_value=True), patch.object(manager, "urlopen") as request:
            manager.install_quiet_exit_once()
        request.assert_not_called()


class DoorbellLiveViewTests(unittest.TestCase):
    def test_fixed_kiosk_only(self):
        cfg = manager.preset_scripts()[manager.DOORBELL_SCRIPT_ID]
        self.assertEqual(cfg["mode"], "single")
        self.assertEqual(cfg["sequence"], [
            {"if": [{"condition": "state", "entity_id": "switch.entryway_fuller_family_kiosk_screen", "state": "off"}], "then": [{"action": "switch.turn_on", "target": {"entity_id": "switch.entryway_fuller_family_kiosk_screen"}}]},
            {"delay": "00:00:05"}])
        self.assertNotIn("load_url", json.dumps(cfg))

    def test_exact_legacy_migration_preserves_id(self):
        expected = manager.preset_scripts()[manager.DOORBELL_SCRIPT_ID]
        with patch.object(manager.os.path, "exists", return_value=False), patch.object(manager, "script_request", side_effect=[manager.previous_doorbell_config(), {}, expected]) as request, patch("builtins.open"):
            manager.install_doorbell_once()
        self.assertEqual(request.call_args_list[1].args, (manager.DOORBELL_SCRIPT_ID, "POST", expected))

    def test_removed_old_script_not_recreated(self):
        with patch.object(manager.os.path, "exists", side_effect=[False, True]), patch.object(manager, "script_request", return_value=None) as request:
            manager.install_doorbell_once()
        request.assert_called_once_with(manager.DOORBELL_SCRIPT_ID)

    def test_marker_prevents_reinstall(self):
        with patch.object(manager.os.path, "exists", return_value=True), patch.object(manager, "script_request") as request:
            manager.install_doorbell_once()
        request.assert_not_called()

    def test_existing_different_script_not_overwritten(self):
        with patch.object(manager.os.path, "exists", return_value=False), patch.object(manager, "script_request", return_value={"alias": "owner script"}) as request:
            manager.install_doorbell_once()
        request.assert_called_once_with(manager.DOORBELL_SCRIPT_ID)

if __name__ == "__main__":
    unittest.main()

class KioskRefreshTests(unittest.TestCase):
    def run_refresh(self, fail=()):
        calls=[]
        def opened(req,timeout):
            data=json.loads(req.data)
            action=req.full_url.split("/api/services/")[1]
            calls.append((action,data))
            if data.get("url",data.get("entity_id")) in fail:
                raise OSError("temporary failure")
            return unittest.mock.MagicMock()
        with patch.dict(manager.os.environ,{"SUPERVISOR_TOKEN":"test"}), patch.object(manager,"urlopen",side_effect=opened), patch.object(manager.time,"sleep",side_effect=lambda seconds:calls.append(seconds)):
            result=manager.refresh_kiosk_after_apply()
        return result,calls

    def test_confirmed_navigation_sequence(self):
        result,calls=self.run_refresh()
        self.assertTrue(result)
        self.assertEqual(calls,[
            ("button/press",{"entity_id":"button.entryway_fuller_family_kiosk_clear_browser_cache"}),2,
            ("fully_kiosk/load_url",{"device_id":manager.KIOSK_DEVICE,"url":"about:blank"}),2,
            ("fully_kiosk/load_url",{"device_id":manager.KIOSK_DEVICE,"url":manager.KIOSK_URL})])

    def test_blank_failure_still_returns_to_dashboard(self):
        result,calls=self.run_refresh(("about:blank",))
        self.assertFalse(result)
        self.assertEqual(calls[-1],("fully_kiosk/load_url",{"device_id":manager.KIOSK_DEVICE,"url":manager.KIOSK_URL}))

    def test_return_failure_falls_back_to_start_url(self):
        result,calls=self.run_refresh((manager.KIOSK_URL,))
        self.assertTrue(result)
        self.assertEqual(calls[-1],("button/press",{"entity_id":"button.entryway_fuller_family_kiosk_load_start_url"}))

    def test_cache_failure_still_returns_to_dashboard(self):
        result,calls=self.run_refresh(("button.entryway_fuller_family_kiosk_clear_browser_cache",))
        self.assertFalse(result)
        self.assertEqual(calls[-1][1]["url"],manager.KIOSK_URL)

class SchlagePollTests(unittest.TestCase):
    def test_read_only_shared_coordinator(self):
        cfg=manager.schlage_poll_config()
        self.assertEqual(cfg["triggers"],[{"trigger":"time_pattern","seconds":"/10"}])
        self.assertEqual(cfg["actions"],[{"action":"homeassistant.update_entity","target":{"entity_id":"lock.front_of_house_front_door"}}])
        self.assertEqual(cfg["mode"],"single")
        self.assertIn("lock.back_door",cfg["conditions"][0]["value_template"])

    def test_create_only_after_approval(self):
        with patch.object(manager,"schlage_poll_existing",side_effect=[None,manager.schlage_poll_config()]), patch.object(manager,"schlage_poll_state",side_effect=["not installed","on","on"]), patch.object(manager,"schlage_api") as api:
            self.assertEqual(manager.set_schlage_polling(True),"on")
            api.assert_called_once_with("config/automation/config/"+manager.SCHLAGE_POLL_ID,"POST",manager.schlage_poll_config())

    def test_disable_does_not_touch_locks(self):
        with patch.object(manager,"schlage_poll_existing",return_value=manager.schlage_poll_config()), patch.object(manager,"schlage_poll_state",side_effect=["on","on","off"]), patch.object(manager,"schlage_api") as api:
            self.assertEqual(manager.set_schlage_polling(False),"off")
            api.assert_called_once_with("services/automation/turn_off","POST",{"entity_id":manager.SCHLAGE_POLL_ENTITY})

    def test_preserve_existing_changed_automation(self):
        with patch.object(manager,"schlage_api",return_value={"alias":"different"}) as api:
            with self.assertRaises(manager.BridgeError):
                manager.set_schlage_polling(True)
            api.assert_called_once()

class KioskWatchdogTests(unittest.TestCase):
    def test_camera_failure_confirmed_frontend_escalates_immediately(self):
        w=manager.KioskWatchdog()
        self.assertTrue(w.beat("camera_stale",100))
        self.assertEqual(w.reason(100),"camera_stale")
        w.beat("healthy",102)
        self.assertIsNone(w.reason(102))

    def test_persisted_recovery_cooldown(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as temp, patch.object(manager,"WATCHDOG_LEDGER",str(Path(temp)/"recovery.json")):
            with patch.object(manager.time,"time",return_value=1000):
                self.assertTrue(manager.watchdog_reserve_recovery())
                self.assertFalse(manager.watchdog_reserve_recovery())
            with patch.object(manager.time,"time",return_value=1301):
                self.assertTrue(manager.watchdog_reserve_recovery())

    def test_household_helper_independent_and_idempotent(self):
        with patch.object(manager,"helper_command",side_effect=[[],{"id":"horus_household_sleeping"}]) as request:
            self.assertTrue(manager.install_household_sleep_helper())
            request.assert_called_with("input_boolean/create",name="HORUS Household Sleeping",icon="mdi:sleep")
        with patch.object(manager,"helper_command",return_value=[{"id":"horus_household_sleeping","name":"HORUS Household Sleeping"}]) as request:
            self.assertFalse(manager.install_household_sleep_helper())
            request.assert_called_once_with("input_boolean/list")

    def test_heartbeat_missing_and_cooldown(self):
        w=manager.KioskWatchdog()
        self.assertIsNone(w.reason(100))
        self.assertTrue(w.beat("healthy",100))
        self.assertIsNone(w.reason(114))
        self.assertEqual(w.reason(115),"missing heartbeat")
        w.recovered(115)
        self.assertIsNone(w.reason(414))
        self.assertEqual(w.reason(415),"missing heartbeat")

    def test_protected_and_explicit_stale(self):
        w=manager.KioskWatchdog()
        w.beat("protected",100)
        self.assertIsNone(w.reason(1000))
        w.beat("main_stale",1005)
        self.assertIsNone(w.reason(1005))
        w.beat("main_stale",1010)
        self.assertEqual(w.reason(1010),"main_stale")
        w.beat("healthy",1015)
        self.assertIsNone(w.reason(1015))

    def test_hourly_recovery_cap(self):
        w=manager.KioskWatchdog()
        w.beat("healthy",1)
        for now in (20,320,620):
            w.recovered(now)
        self.assertIsNone(w.reason(920))
        self.assertEqual(w.reason(3621),"missing heartbeat")

    def test_invalid_and_duplicate_events(self):
        w=manager.KioskWatchdog()
        self.assertFalse(w.beat("invalid",1))
        self.assertTrue(w.beat("main_stale",5))
        self.assertFalse(w.beat("main_stale",6))
        self.assertIsNone(w.reason(6))

    def test_guard_sleep(self):
        with patch.object(manager,"schlage_api",return_value={"state":"off"}) as api:
            self.assertFalse(manager.watchdog_guard())
            api.assert_called_once_with("states/switch.entryway_fuller_family_kiosk_screen")

    def test_no_enable_without_heartbeat(self):
        with patch.object(manager,"WATCHDOG_STATUS",{"connected":True,"last_heartbeat":None}),patch("builtins.open") as op:
            with self.assertRaises(manager.BridgeError):
                manager.set_watchdog(True)
            op.assert_not_called()


class MobileRestartTests(unittest.TestCase):
    def test_apply_never_requests_core_restart(self):
        source = (ROOT / "horus_dashboard_manager" / "manager.py").read_text(encoding="utf-8")
        # Only the separately approved Eye installer may restart Core. Ordinary dashboard Apply must not.
        import inspect
        self.assertNotIn("homeassistant/" + "restart", inspect.getsource(manager.apply_proposal))
        self.assertNotIn("homeassistant/" + "restart", inspect.getsource(manager.refresh_kiosk_after_apply))
        apply_route = source.split("    def approve_update(self, data):", 1)[1].split("    def do_GET", 1)[0]
        self.assertNotIn("validate_and_restart_eye", apply_route)
        self.assertEqual(source.count('post("services/homeassistant/restart")'), 1)
        self.assertEqual(source.count("status = status + \" \" + validate_and_restart_eye()"), 7)
        mystery_route = source.split('elif route.path in ("/illuminated-mystery-stage", "/illuminated-mystery-rollback"):', 1)[1].split("                elif ", 1)[0]
        self.assertIn("illuminated_mystery.stage(github_request)", mystery_route)
        self.assertIn("illuminated_mystery.unstage()", mystery_route)
        self.assertIn("validate_and_restart_eye()", mystery_route)
        early_route = source.split('elif route.path in ("/illuminated-early-stage", "/illuminated-early-rollback"):', 1)[1].split("                elif ", 1)[0]
        self.assertIn("illuminated_early_progress.stage(github_request)", early_route)
        self.assertIn("illuminated_early_progress.unstage()", early_route)
        self.assertIn("validate_and_restart_eye()", early_route)
        continuous_route = source.split('elif route.path in ("/illuminated-continuous-stage", "/illuminated-continuous-rollback"):', 1)[1].split("                elif ", 1)[0]
        self.assertIn("illuminated_continuous.stage(github_request)", continuous_route)
        self.assertIn("illuminated_continuous.unstage()", continuous_route)
        self.assertIn("validate_and_restart_eye()", continuous_route)
        readiness_route = source.split('elif route.path in ("/illuminated-readiness-stage", "/illuminated-readiness-rollback"):', 1)[1].split("                elif ", 1)[0]
        self.assertIn("illuminated_readiness.stage(github_request)", readiness_route)
        self.assertIn("illuminated_readiness.unstage()", readiness_route)
        self.assertIn("validate_and_restart_eye()", readiness_route)
        standby_route = source.split('elif route.path in ("/illuminated-standby-stage", "/illuminated-standby-rollback"):', 1)[1].split("                elif ", 1)[0]
        self.assertIn('if route.path == "/illuminated-standby-stage":\n                        status = status + " " + validate_and_restart_eye()', standby_route)
        self.assertIn("illuminated_standby_tv.unstage()", standby_route)
        self.assertFalse(hasattr(manager, "request_mobile_core_" + "restart"))
        self.assertIn("Core stays running", source)
        self.assertIn("refreshed = refresh_kiosk_after_apply()", source)
