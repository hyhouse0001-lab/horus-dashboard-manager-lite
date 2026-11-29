"""Owner-approved staging of the pinned native household watchdogs.

Upgrades the installed, pinned HORUS Native Blink Recovery 1.0.0 to 1.1.0
(battery-replacement recovery sharing the stream watchdog's lock and ledger)
and adds horus_watchdogs 1.0.0 (Family Device Freshness, Newark pickup
reminder, centralized diagnostics). Every file is fetched from one immutable
commit and verified by git blob SHA-1 and size before anything is written.

Staging never restarts Home Assistant, never edits dashboards and never
enables an automation: both new watchdogs start in SHADOW mode.
"""
import base64
import hashlib
import json
from pathlib import Path
import re
import secrets
import shutil
import tempfile
import os

import blink_recovery_install

REF = "f71c305253e9bcef2cfb4f0d1edc9afe0f748e31"
BLINK = "horus_blink_recovery"
WATCHDOGS = "horus_watchdogs"
SOURCES = {BLINK: "home_assistant/custom_components/horus_blink_recovery/",
           WATCHDOGS: "home_assistant/custom_components/horus_watchdogs/"}
# Installed, owner-approved 1.0.0 (pinned by DBM 0.3.19) — must match exactly before upgrade.
BLINK_100 = {k: v for k, v in blink_recovery_install.FILES.items() if k != "configuration.fragment.yaml"}
BLINK_110 = {
    "manifest.json": ("7b6706de56303ebeca0a8978025c20b601532665", 299),
    "policy.py": ("9440e701dd88401931cb00590b6fe4e685d7205e", 2080),
    "__init__.py": ("6467fc367feab30c8216035e722535ce61dc0fa7", 41892),
    "battery.py": ("d5658f02e75ee35afe21ab90e1e86201cdcb755a", 11119),
    "discovery.py": ("2670213e189cd231f71a26999c5702d83b6b61ae", 2686),
    "services.yaml": ("4781a0acc668f5d98683964d16c33b4c7a6e0115", 1084),
}
WATCHDOG_FILES = {
    "manifest.json": ("c74be6a734e71d1cf18d96163e6bfaba3ef8ce40", 367),
    "__init__.py": ("04523aa6400c21e6b9da270e1c6ade8ac1ac2bf8", 24559),
    "config_schema.py": ("9145b326f95a3bfce7d5b84796acbdc132d5ae40", 2518),
    "freshness.py": ("458d23453aa570405379aada42d2940203c634fd", 3657),
    "pickup.py": ("cf6ce4af8941d88616642976b61e96dca59892bb", 2550),
    "sensor.py": ("376ac8e5caa6d9650f186d8c076a29598a856ee5", 2899),
    "select.py": ("c1094cef91815d3cc6e08cdefdbb1e30e152532a", 2716),
    "services.yaml": ("3acbc91e3d414143982258b7078c2d577a6ae294", 1242),
    "configuration.fragment.yaml": ("aac4a08755e15b1c29eed6e105c5f13cba7dc4f1", 17),
}
FRAGMENT = b"horus_watchdogs:\n"
BACKUP = Path("/data/household-watchdogs.before")
VERSIONS = {BLINK: "1.1.0", WATCHDOGS: "1.0.0"}


def blob(raw):
    return hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()


def download(fetch, component, files):
    result = {}
    for name, (sha, size) in files.items():
        record = fetch(SOURCES[component] + name, ref=REF)
        if not isinstance(record, dict) or record.get("encoding") != "base64" or record.get("sha") != sha:
            raise ValueError("Pinned %s file unavailable: %s" % (component, name))
        raw = base64.b64decode(record["content"])
        if len(raw) != size or blob(raw) != sha:
            raise ValueError("Pinned %s integrity mismatch: %s" % (component, name))
        result[name] = raw
    return result


def verify_payload(component, files):
    manifest = json.loads(files["manifest.json"])
    if manifest.get("domain") != component or manifest.get("version") != VERSIONS[component]:
        raise ValueError("Unexpected %s manifest" % component)
    for name, raw in files.items():
        if name.endswith(".py"):
            compile(raw, name, "exec")


def installed_matches(target, pins):
    """Exact pinned file set (ignoring Python bytecode caches)."""
    if target.is_symlink() or not target.is_dir():
        return False
    names = {p.name for p in target.iterdir() if p.name != "__pycache__"}
    if names != set(pins):
        return False
    for name, (sha, size) in pins.items():
        path = target / name
        if path.is_symlink() or not path.is_file():
            return False
        raw = path.read_bytes()
        if len(raw) != size or blob(raw) != sha:
            return False
    return True


def _key_present(text, key):
    return re.search(rb"(?m)^\s*['\"]?" + key.encode() + rb"['\"]?\s*:", text) is not None


def _write_dir(parent, prefix, files):
    temp = Path(tempfile.mkdtemp(prefix=prefix, dir=parent))
    for name, raw in files.items():
        (temp / name).write_bytes(raw)
    temp.chmod(0o755)
    return temp


def _swap(target, replacement):
    """Atomic same-filesystem directory replacement; returns the displaced directory."""
    old = target.parent / (".horus-old-" + target.name + "-" + secrets.token_hex(4))
    target.rename(old)
    try:
        replacement.rename(target)
    except Exception:
        old.rename(target)
        raise
    return old


def stage(fetch, root=Path("/homeassistant"), backup=BACKUP):
    root, backup = Path(root), Path(backup)
    cfg = root / "configuration.yaml"
    parent = root / "custom_components"
    blink_dir, wd_dir = parent / BLINK, parent / WATCHDOGS
    if not root.is_dir() or cfg.is_symlink() or not cfg.is_file() or parent.is_symlink() or not parent.is_dir():
        raise ValueError("Unexpected configuration layout; no writes made")
    wd_pins = {k: v for k, v in WATCHDOG_FILES.items() if k != "configuration.fragment.yaml"}
    # An identical, inactive copy left by a previous rollback may be reused; anything else is refused.
    leftover = wd_dir.exists() or wd_dir.is_symlink()
    if leftover and not installed_matches(wd_dir, wd_pins):
        raise ValueError("horus_watchdogs already present and not the pinned 1.0.0; review before retry; no writes made")
    if not installed_matches(blink_dir, BLINK_100):
        raise ValueError("Installed Blink recovery is not the exact pinned 1.0.0; no writes made")
    if backup.exists() or backup.is_symlink():
        raise ValueError("Previous household watchdog backup exists; review before retry")
    original = cfg.read_bytes()
    if len(original) > 2_000_000:
        raise ValueError("Configuration size exceeds limit")
    if not _key_present(original, BLINK):
        raise ValueError("horus_blink_recovery is not configured; stage DBM 0.3.19 native recovery first")
    if _key_present(original, WATCHDOGS):
        raise ValueError("horus_watchdogs configuration already present")
    blink_files = download(fetch, BLINK, BLINK_110)
    wd_files = download(fetch, WATCHDOGS, WATCHDOG_FILES)
    if wd_files.pop("configuration.fragment.yaml") != FRAGMENT:
        raise ValueError("Unexpected fixed configuration fragment")
    verify_payload(BLINK, blink_files)
    verify_payload(WATCHDOGS, wd_files)
    previous = {name: (blink_dir / name).read_bytes() for name in BLINK_100}
    new_blink = new_wd = config_temp = displaced = None
    swapped = placed = False
    try:
        # 1. Rollback snapshot first (exact 1.0.0 files and configuration.yaml).
        backup.mkdir(mode=0o700)
        (backup / BLINK).mkdir(mode=0o700)
        for name, raw in previous.items():
            (backup / BLINK / name).write_bytes(raw)
        with (backup / "configuration.yaml").open("xb") as handle:
            handle.write(original)
        (backup / "manifest.json").write_text(json.dumps(
            {"ref": REF, "blink_1_0_0": {k: v[0] for k, v in BLINK_100.items()},
             "configuration_sha1": blob(original)}, sort_keys=True))
        # 2. Prepare complete new directories next to their targets.
        new_blink = _write_dir(parent, ".horus-blink-110-", blink_files)
        new_wd = None if leftover else _write_dir(parent, ".horus-watchdogs-", wd_files)
        fd, path = tempfile.mkstemp(prefix=".horus-watchdogs-config-", dir=root)
        config_temp = Path(path)
        with os.fdopen(fd, "wb") as handle:
            handle.write(original.rstrip(b"\n") + b"\n\n" + FRAGMENT)
        config_temp.chmod(cfg.stat().st_mode & 0o777)
        # 3. Re-check nothing changed, then swap.
        if (cfg.read_bytes() != original or wd_dir.exists() != leftover
                or not installed_matches(blink_dir, BLINK_100)):
            raise ValueError("Configuration changed during installation")
        displaced = _swap(blink_dir, new_blink)
        swapped, new_blink = True, None
        if not leftover:
            new_wd.rename(wd_dir)
            placed, new_wd = True, None
        os.replace(config_temp, cfg)   # commit point: everything before this is undone on failure
        config_temp = None
        return ("Blink recovery 1.1.0 and household watchdogs 1.0.0 staged in SHADOW mode. Run the Core "
                "configuration check, then separately approve a Core restart to activate. Nothing was restarted.")
    except Exception:
        if placed and wd_dir.is_dir() and not wd_dir.is_symlink():
            shutil.rmtree(wd_dir)
        if swapped and displaced is not None:
            failed = _swap(blink_dir, displaced)
            displaced = None
            shutil.rmtree(failed)
        # configuration.yaml is untouched on every failure path; drop the snapshot so a retry is possible.
        if backup.is_dir() and not backup.is_symlink():
            shutil.rmtree(backup)
        raise
    finally:
        for temp in (new_blink, new_wd, displaced):
            if temp is not None and temp.exists():
                shutil.rmtree(temp, ignore_errors=True)
        if config_temp is not None and config_temp.exists():
            config_temp.unlink()


def unstage(root=Path("/homeassistant"), backup=BACKUP):
    """Restore Blink recovery 1.0.0 and the exact pre-staging configuration.yaml.

    Refuses (and changes nothing) if configuration.yaml was edited after
    staging or the staged files were modified. horus_watchdogs files remain on
    disk but are inactive once its configuration key is gone and Core restarts.
    """
    root, backup = Path(root), Path(backup)
    cfg = root / "configuration.yaml"
    blink_dir = root / "custom_components" / BLINK
    if (cfg.is_symlink() or not cfg.is_file() or backup.is_symlink() or not backup.is_dir()
            or not (backup / "configuration.yaml").is_file()):
        raise ValueError("No safe household watchdog rollback snapshot available")
    original = (backup / "configuration.yaml").read_bytes()
    expected = original.rstrip(b"\n") + b"\n\n" + FRAGMENT
    if cfg.read_bytes() != expected:
        raise ValueError("Configuration changed since staging; preserve edits and remove only the horus_watchdogs key manually")
    if not installed_matches(blink_dir, BLINK_110):
        raise ValueError("Installed Blink recovery is not the staged 1.1.0; manual review required")
    if not installed_matches(backup / BLINK, BLINK_100):
        raise ValueError("Backup of Blink recovery 1.0.0 failed verification; manual review required")
    parent = blink_dir.parent
    restored = _write_dir(parent, ".horus-blink-100-", {n: (backup / BLINK / n).read_bytes() for n in BLINK_100})
    fd, path = tempfile.mkstemp(prefix=".horus-watchdogs-rollback-", dir=root)
    temp = Path(path)
    displaced = None
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(original)
        temp.chmod(cfg.stat().st_mode & 0o777)
        if cfg.read_bytes() != expected:
            raise ValueError("Configuration changed during rollback")
        displaced = _swap(blink_dir, restored)
        restored = None
        os.replace(temp, cfg)          # commit point
        old, displaced = displaced, None
        shutil.rmtree(old, ignore_errors=True)
        try:
            backup.rename(backup.with_name(backup.name + ".restored-" + secrets.token_hex(4)))
        except OSError:
            pass   # restored; a leftover snapshot only blocks a re-stage until reviewed
        return ("Blink recovery 1.0.0 and the pre-staging configuration restored. Core check and a separately "
                "approved restart are required to deactivate the household watchdogs.")
    except Exception:
        if displaced is not None:
            failed = _swap(blink_dir, displaced)
            shutil.rmtree(failed)
            displaced = None
        raise
    finally:
        if restored is not None and restored.exists():
            shutil.rmtree(restored)
        if temp.exists():
            temp.unlink()
