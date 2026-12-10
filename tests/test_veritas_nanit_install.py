"""VERITAS Nanit hotfix installer (horus_blink_recovery 1.5.3 -> 1.5.4): synthetic config tree,
actual pinned bytes from horus-home-os. The predecessor is produced by the real VELOCITY and
STABILIZATION installers, as in production."""
import base64
import unittest
from unittest.mock import patch

import test_stabilization_install as stab_test
import veritas_nanit_install as n
import manager


def fetch(path, ref):
    raw = stab_test.pinned_source(ref, path)
    return {"encoding": "base64", "content": base64.b64encode(raw).decode(), "sha": n.hw.blob(raw)}


@unittest.skipUnless(stab_test.velocity_test.p and stab_test.s, "sources unavailable")
class VeritasNanitInstall(stab_test.StabilizationInstall):
    def setUp(self):
        super().setUp()
        stab_test.s.apply(stab_test.fetch, None, lambda: None, self.root, self.sbackup)
        self.blink = self.targets[n.DOMAIN]
        self.nbackup = self.root / "nanit-backup"
        for m in (patch.object(n.prev, "phase", return_value="installed"),
                  patch.object(n, "layout", side_effect=lambda root=None, backup=None: (self.blink, n.Path(backup)))):
            m.start()
            self.addCleanup(m.stop)
        self.assertTrue(n.hw.installed_matches(self.blink, n.BEFORE))

    locals().update({k: None for k in dir(stab_test.StabilizationInstall) if k.startswith("test_")})

    def _bytes(self):
        return {p.name: p.read_bytes() for p in sorted(self.blink.iterdir()) if p.name != "__pycache__"}

    def test_pins_are_exactly_the_published_commit(self):
        for name, (sha, size) in n.CHANGED.items():
            raw = stab_test.pinned_source(n.REF, n.SOURCE + name)
            self.assertEqual((n.hw.blob(raw), len(raw)), (sha, size), name)
        self.assertIn(b'"version": "1.5.4"', stab_test.pinned_source(n.REF, n.SOURCE + "manifest.json"))
        self.assertIn(b"_NANIT_CONTAINERS", stab_test.pinned_source(n.REF, n.SOURCE + "veritas_runtime.py"))
        self.assertEqual(set(n.AFTER), set(n.BEFORE))          # no file added or removed

    def test_stage_then_restore_exact_bytes(self):
        before = self._bytes()
        cfg = self.cfg.read_bytes()
        self.assertEqual(n.phase(None, self.root, self.nbackup), "new")
        msg = n.apply(fetch, None, lambda: None, self.root, self.nbackup)
        self.assertIn("1.5.4", msg)
        self.assertEqual(n.phase(None, self.root, self.nbackup), "installed")
        self.assertTrue(n.hw.installed_matches(self.blink, n.AFTER))
        self.assertEqual(self.cfg.read_bytes(), cfg)           # configuration.yaml untouched
        changed = {k for k, v in self._bytes().items() if before[k] != v}
        self.assertEqual(changed, set(n.CHANGED))
        n.restore(None, self.root, self.nbackup)
        self.assertEqual(self._bytes(), before)
        self.assertEqual(n.phase(None, self.root, self.nbackup), "rolled_back")
        n.apply(fetch, None, lambda: None, self.root, self.nbackup)      # re-apply after rollback
        self.assertEqual(n.phase(None, self.root, self.nbackup), "installed")

    def test_failed_validation_restores_predecessor(self):
        before = self._bytes()
        def invalid():
            raise ValueError("config invalid")
        with self.assertRaises(ValueError):
            n.apply(fetch, None, invalid, self.root, self.nbackup)
        self.assertEqual(self._bytes(), before)
        self.assertEqual(n.phase(None, self.root, self.nbackup), "rolled_back")

    def test_wrong_bytes_refused_before_any_write(self):
        def tampered(path, ref):
            item = fetch(path, ref)
            if path.endswith("veritas_runtime.py"):
                item["content"] = base64.b64encode(b"x = 1\n").decode()
            return item
        before = self._bytes()
        with self.assertRaises(ValueError):
            n.apply(tampered, None, lambda: None, self.root, self.nbackup)
        self.assertEqual(self._bytes(), before)
        self.assertFalse(self.nbackup.exists())

    def test_modified_predecessor_refused(self):
        (self.blink / "veritas_runtime.py").write_bytes(b"# locally edited\n")
        self.assertEqual(n.phase(None, self.root, self.nbackup), "waiting")
        with self.assertRaises(ValueError):
            n.apply(fetch, None, lambda: None, self.root, self.nbackup)
        self.assertEqual((self.blink / "veritas_runtime.py").read_bytes(), b"# locally edited\n")

    def test_waits_for_stabilization(self):
        with patch.object(n.prev, "phase", return_value="new"):
            self.assertEqual(n.phase(None, self.root, self.nbackup), "waiting")

    def test_restore_refuses_unknown_files(self):
        n.apply(fetch, None, lambda: None, self.root, self.nbackup)
        (self.blink / "veritas_runtime.py").write_bytes(b"# edited after install\n")
        with self.assertRaises(ValueError):
            n.restore(None, self.root, self.nbackup)
        self.assertEqual(n.phase(None, self.root, self.nbackup), "recovery_required")


class ManagerWiring(unittest.TestCase):
    def test_release_is_first_and_routed(self):
        src = open(manager.__file__).read()
        self.assertLess(src.index("return VERITAS_NANIT_ADVANCED_RELEASE"), src.index("return STABILIZATION_ADVANCED_RELEASE"))
        self.assertEqual(src.count('"/veritas-nanit-apply", "/veritas-nanit-rollback", "/stabilization-apply"'), 2)
        self.assertIn("validate_and_restart_eye(clear_kiosk_cache=False)", src)

    def test_other_rollbacks_blocked_while_installed(self):
        with patch.object(manager, "veritas_nanit_phase", return_value="installed"):
            with self.assertRaises(manager.BridgeError):
                manager.require_current_advanced_action("/stabilization-rollback")

    def test_native_release_restart_skips_cache_clear(self):
        calls = []
        class R:
            def __init__(self, body): self.body = body
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self, n): return self.body
        def urlopen(req, timeout=None):
            calls.append(req.full_url)
            if req.full_url.endswith("check_config"):
                return R(b'{"result": "valid"}')
            return R(b'{}')
        with patch.dict(manager.os.environ, {"SUPERVISOR_TOKEN": "t"}), patch.object(manager, "urlopen", urlopen), \
                patch.object(manager.threading, "Thread") as thread:
            manager.validate_and_restart_eye(clear_kiosk_cache=False)
        self.assertFalse(any("button/press" in c for c in calls))
        self.assertTrue(any(c.endswith("homeassistant/restart") for c in calls))
        thread.return_value.start.assert_called_once()


if __name__ == "__main__":
    unittest.main()
