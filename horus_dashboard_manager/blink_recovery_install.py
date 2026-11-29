"""Fixed, owner-approved staging of the pinned native Blink recovery integration."""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile

REF = "adc534c25fc35fb27942af0e631822a4606d8a01"
SOURCE = "home_assistant/custom_components/horus_blink_recovery/"
FILES = {
    "manifest.json": ("d122ab75f44d42c3e2dc25e4d14fd266c601d025", 299),
    "policy.py": ("9440e701dd88401931cb00590b6fe4e685d7205e", 2080),
    "__init__.py": ("ffefacc332525c2e71a63fc45717b6d4419a0034", 12221),
    "configuration.fragment.yaml": ("d96f98ef91022b12b0606292f984f4d0cc7f3c53", 22),
}
DOMAIN = "horus_blink_recovery"

def download(fetch):
    result = {}
    for name, (sha, size) in FILES.items():
        record = fetch(SOURCE + name, ref=REF)
        if not isinstance(record, dict) or record.get("encoding") != "base64" or record.get("sha") != sha:
            raise ValueError("Pinned Blink recovery integration file unavailable")
        raw = base64.b64decode(record["content"])
        blob = hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()
        if len(raw) != size or blob != sha:
            raise ValueError("Pinned Blink recovery integration integrity mismatch")
        result[name] = raw
    return result

def stage(fetch, root=Path("/homeassistant"), backup=Path("/data/blink-recovery-config.before")):
    root = Path(root)
    cfg = root / "configuration.yaml"
    parent = root / "custom_components"
    target = parent / DOMAIN
    if not root.is_dir() or cfg.is_symlink() or not cfg.is_file() or parent.is_symlink() or not parent.is_dir() or target.exists() or target.is_symlink():
        raise ValueError("Existing Blink recovery integration or unexpected configuration layout; no writes made")
    if backup.exists() or backup.is_symlink():
        raise ValueError("Previous installation backup exists; review before retry")
    original = cfg.read_bytes()
    if len(original) > 2_000_000:
        raise ValueError("Configuration size exceeds limit")
    if re.search(rb"(?m)^\s*['\"]?horus_blink_recovery['\"]?\s*:", original):
        raise ValueError("Companion configuration already present")
    files = download(fetch)
    fragment = files.pop("configuration.fragment.yaml")
    if fragment != b"horus_blink_recovery:\n":
        raise ValueError("Unexpected fixed configuration fragment")
    manifest = json.loads(files["manifest.json"])
    if manifest.get("domain") != DOMAIN:
        raise ValueError("Unexpected Blink recovery integration domain")
    for name in ("policy.py", "__init__.py"):
        compile(files[name], name, "exec")
    # No arbitrary paths or code supplied by web requests; immutable pinned files only.
    temp = Path(tempfile.mkdtemp(prefix=".horus-blink-", dir=parent))
    config_temp = None
    created = False
    try:
        for name, raw in files.items():
            (temp / name).write_bytes(raw)
        temp.chmod(0o755)
        with backup.open("xb") as handle:
            handle.write(original)
        backup.chmod(0o600)
        fd, path = tempfile.mkstemp(prefix=".horus-blink-config-", dir=root)
        config_temp = Path(path)
        with os.fdopen(fd, "wb") as handle:
            handle.write(original.rstrip(b"\n") + b"\n\n" + fragment)
        config_temp.chmod(cfg.stat().st_mode & 0o777)
        if cfg.read_bytes() != original or target.exists() or target.is_symlink():
            raise ValueError("Configuration changed during installation")
        temp.rename(target)
        created = True
        os.replace(config_temp, cfg)
        return "Native Blink recovery files and configuration staged. Run Core configuration check and separately approve a Core restart to activate."
    except Exception:
        if created and target.is_dir() and not target.is_symlink():
            shutil.rmtree(target)
        raise
    finally:
        if temp.exists():
            shutil.rmtree(temp)
        if config_temp is not None and config_temp.exists():
            config_temp.unlink()

def unstage(root=Path("/homeassistant"), backup=Path("/data/blink-recovery-config.before")):
    """Undo only the exact staged config; preserve any later user edits by refusing."""
    root, backup = Path(root), Path(backup)
    cfg = root / "configuration.yaml"
    target = root / "custom_components" / DOMAIN
    if cfg.is_symlink() or not cfg.is_file() or backup.is_symlink() or not backup.is_file() or target.is_symlink() or not target.is_dir():
        raise ValueError("No safe rollback snapshot available")
    original = backup.read_bytes()
    expected = original.rstrip(b"\n") + b"\n\nhorus_blink_recovery:\n"
    if cfg.read_bytes() != expected:
        raise ValueError("Configuration changed since staging; preserve edits and remove only the Blink integration key manually")
    # Leave the pinned integration files in place (inactive after next Core restart).
    # This avoids deleting files used by a running Core process.
    fd, path = tempfile.mkstemp(prefix=".horus-blink-rollback-", dir=root)
    temp = Path(path)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(original)
        temp.chmod(cfg.stat().st_mode & 0o777)
        if cfg.read_bytes() != expected:
            raise ValueError("Configuration changed during rollback")
        os.replace(temp, cfg)
        return "Configuration restored. Core check and separately approved restart are required to deactivate the watcher."
    finally:
        if temp.exists():
            temp.unlink()
