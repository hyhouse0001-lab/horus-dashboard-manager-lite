"""Approval-only upgrade of the exact installed Nanit Insights 0.2.0."""
import base64
import hashlib
import json
import os
from pathlib import Path
import tempfile

from nanit_install import FILES as BASE, SOURCE, DOMAIN

REF = "359c6ddf1cafb1b19838191d52798915e035b23d"
NEW = {
    "__init__.py": ("05358f1222a2e731f38dacf6a00c4bd80f570fbf", 5312),
    "manifest.json": ("8064892bfc05942a7b11fa1bafa45d6c13064126", 288),
}
BACKUP = Path("/data/nanit-latency-020.before.json")

def verify(raw, spec):
    sha, size = spec
    if len(raw) != size or hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest() != sha:
        raise ValueError("Nanit companion file integrity mismatch")
    return raw

def read_regular(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError("Unexpected Nanit component layout")
    return path.read_bytes()

def atomic_write(path, data):
    fd, name = tempfile.mkstemp(prefix=".nanit-latency-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        os.chmod(name, path.stat().st_mode & 0o777 if path.exists() else 0o600)
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)

def component(root):
    parent = Path(root) / "custom_components"
    target = parent / DOMAIN
    if parent.is_symlink() or target.is_symlink() or not target.is_dir():
        raise ValueError("Existing Nanit companion required")
    verify(read_regular(target / "model.py"), BASE["model.py"])
    return target

def stage(fetch, root=Path("/homeassistant"), backup=BACKUP):
    target = component(root)
    backup = Path(backup)
    if backup.exists() or backup.is_symlink():
        raise ValueError("Existing rollback backup; review or restore first")
    original = {name: verify(read_regular(target / name), BASE[name]) for name in NEW}
    candidate = {}
    for name, spec in NEW.items():
        record = fetch(SOURCE + name, ref=REF)
        if not isinstance(record, dict) or record.get("encoding") != "base64" or record.get("sha") != spec[0]:
            raise ValueError("Pinned latency candidate unavailable")
        candidate[name] = verify(base64.b64decode(record["content"]), spec)
    compile(candidate["__init__.py"], "__init__.py", "exec")
    manifest = json.loads(candidate["manifest.json"])
    if manifest.get("domain") != DOMAIN or manifest.get("version") != "0.2.1":
        raise ValueError("Unexpected latency candidate manifest")
    if any(read_regular(target / name) != raw for name, raw in original.items()):
        raise ValueError("Installed files changed during preparation")
    with backup.open("xb") as out:
        backup.chmod(0o600)
        out.write(json.dumps({n: base64.b64encode(v).decode("ascii") for n,v in original.items()}).encode())
        out.flush()
        os.fsync(out.fileno())
    try:
        for name, raw in candidate.items():
            atomic_write(target / name, raw)
        for name, spec in NEW.items():
            verify(read_regular(target / name), spec)
    except Exception:
        for name, raw in original.items():
            atomic_write(target / name, raw)
        raise
    return "Nanit Insights 0.2.1 files staged; Core validation and separately approved restart required."

def unstage(root=Path("/homeassistant"), backup=BACKUP):
    target = component(root)
    backup = Path(backup)
    saved = json.loads(read_regular(backup))
    if set(saved) != set(NEW):
        raise ValueError("Unexpected rollback contents")
    old = {n: verify(base64.b64decode(saved[n]), BASE[n]) for n in NEW}
    for name in NEW:
        current = read_regular(target / name)
        try:
            verify(current, NEW[name])
        except ValueError:
            verify(current, BASE[name])
    for name, raw in old.items():
        atomic_write(target / name, raw)
        verify(read_regular(target / name), BASE[name])
    backup.unlink()
    return "Nanit Insights 0.2.0 restored; separately approved Core restart required."
