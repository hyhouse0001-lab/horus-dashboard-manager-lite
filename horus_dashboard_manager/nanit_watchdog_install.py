"""Exact-predecessor household watchdog extension. No YAML or Core restart."""
import json
from pathlib import Path
import shutil
import tempfile
import household_watchdogs_install as hw

PAYLOAD=Path(__file__).with_name("nanit_watchdog_payload")/"nanit_recovery.py"
BACKUP=Path("/data/horus-nanit-watchdog-before")
PINS={k:v for k,v in hw.WATCHDOG_FILES.items() if k!="configuration.fragment.yaml"}

def _candidate(original):
    marker=b"    await watchdogs.start()\n"
    if original["__init__.py"].count(marker)!=1:raise ValueError("Unexpected native watchdog startup")
    files=dict(original)
    files["__init__.py"]=original["__init__.py"].replace(marker,marker+b"    from . import nanit_recovery\n    await nanit_recovery.setup(hass)\n")
    manifest=json.loads(original["manifest.json"])
    if manifest.get("version")!="1.0.0":raise ValueError("Unexpected native watchdog version")
    manifest["version"]="1.0.1"
    files["manifest.json"]=(json.dumps(manifest,sort_keys=True,indent=2)+"\n").encode()
    files["nanit_recovery.py"]=PAYLOAD.read_bytes()
    for name,raw in files.items():
        if name.endswith(".py"):compile(raw,name,"exec")
    return files

def _pins(files):
    return {n:(hw.blob(raw),len(raw)) for n,raw in files.items()}

def stage(root=Path("/homeassistant"),backup=BACKUP):
    target=Path(root)/"custom_components"/hw.WATCHDOGS
    backup=Path(backup)
    if any(p.is_symlink() for p in (target,*target.parents,backup,*backup.parents)):
        raise ValueError("Unsafe native watchdog path")
    if backup.exists():
        if not hw.installed_matches(backup,PINS):raise ValueError("Watchdog backup mismatch")
        files=_candidate({n:(backup/n).read_bytes() for n in PINS})
        if hw.installed_matches(target,_pins(files)):return "Native Nanit watchdog already staged."
        raise ValueError("Existing native watchdog backup requires review")
    if not hw.installed_matches(target,PINS):raise ValueError("Native household watchdog predecessor mismatch")
    original={n:(target/n).read_bytes() for n in PINS}
    files=_candidate(original)
    replacement=hw._write_dir(target.parent,".horus-nanit-watchdog-",files)
    displaced=None
    try:
        backup.mkdir(mode=0o700)
        for n,raw in original.items():(backup/n).write_bytes(raw)
        if not hw.installed_matches(backup,PINS) or not hw.installed_matches(target,PINS):
            raise ValueError("Native watchdog changed during staging")
        displaced=hw._swap(target,replacement)
        if not hw.installed_matches(target,_pins(files)):raise ValueError("Native watchdog installation did not verify")
    except Exception:
        if displaced is not None:
            failed=hw._swap(target,displaced);shutil.rmtree(failed);displaced=None
        if backup.is_dir() and hw.installed_matches(target,PINS):shutil.rmtree(backup)
        raise
    finally:
        if replacement.exists():shutil.rmtree(replacement)
        if displaced is not None:shutil.rmtree(displaced)
    return "Nanit recovery added to native household watchdog. Validate and restart Core once."

def rollback(root=Path("/homeassistant"),backup=BACKUP):
    target=Path(root)/"custom_components"/hw.WATCHDOGS;backup=Path(backup)
    if not hw.installed_matches(backup,PINS):raise ValueError("Watchdog rollback backup missing or unverified")
    original={n:(backup/n).read_bytes() for n in PINS}
    if not hw.installed_matches(target,_pins(_candidate(original))):raise ValueError("Native watchdog changed; no rollback")
    replacement=hw._write_dir(target.parent,".horus-nanit-watchdog-restore-",original)
    displaced=hw._swap(target,replacement)
    shutil.rmtree(displaced);shutil.rmtree(backup)
    return "Previous native household watchdog restored. Core restart required."
