"""Replace only the verified, staged 1.0.0 observer. No YAML or restart."""
import json
import shutil
from pathlib import Path
import household_watchdogs_install as hw
import nanit_motion_install as old

BACKUP=Path("/data/horus-reflex-before")
PAYLOAD=Path(__file__).with_name("reflex_payload")
FILES=("__init__.py","manifest.json","reflex.py")
def pins(files):return {n:(hw.blob(raw),len(raw)) for n,raw in files.items()}
def read_set(root,names):return {n:old.read(root/n) for n in names}
def original():return read_set(old.PAYLOAD,old.FILES)
def candidate():
    files=read_set(PAYLOAD,FILES)
    for n,raw in files.items():
        if n.endswith(".py"):compile(raw,n,"exec")
    if json.loads(files["manifest.json"])["version"]!="1.1.0":raise ValueError("REFLEX manifest mismatch")
    return files
def checked(root,backup):
    target=Path(root)/"custom_components"/old.DOMAIN;backup=Path(backup)
    if any(p.is_symlink() for p in (target,*target.parents,backup,*backup.parents)):raise ValueError("Unsafe REFLEX path")
    return target,backup
def stage(root=Path("/homeassistant"),backup=BACKUP):
    target,backup=checked(root,backup);before=original();after=candidate()
    if backup.exists():
        if hw.installed_matches(backup,pins(before)) and hw.installed_matches(target,pins(after)):
            return "REFLEX already staged."
        raise ValueError("REFLEX backup requires review")
    if not hw.installed_matches(target,pins(before)):raise ValueError("Exact Nanit observer 1.0.0 predecessor required")
    replacement=hw._write_dir(target.parent,".horus-reflex-",after)
    displaced=None
    try:
        backup.mkdir(mode=0o700)
        for n,raw in before.items():(backup/n).write_bytes(raw)
        if not hw.installed_matches(backup,pins(before)) or not hw.installed_matches(target,pins(before)):raise ValueError("Observer changed during staging")
        displaced=hw._swap(target,replacement)
        if not hw.installed_matches(target,pins(after)):raise ValueError("REFLEX installation did not verify")
    except Exception:
        if displaced is not None:
            failed=hw._swap(target,displaced);shutil.rmtree(failed);displaced=None
        if backup.is_dir() and hw.installed_matches(target,pins(before)):shutil.rmtree(backup)
        raise
    finally:
        if replacement.exists():shutil.rmtree(replacement)
        if displaced is not None:shutil.rmtree(displaced)
    return "Project REFLEX staged. Validate Core and restart once when nursery monitoring backup is available."
def rollback(root=Path("/homeassistant"),backup=BACKUP):
    target,backup=checked(root,backup);before=original();after=candidate()
    if not hw.installed_matches(backup,pins(before)) or not hw.installed_matches(target,pins(after)):raise ValueError("REFLEX rollback predecessor mismatch")
    replacement=hw._write_dir(target.parent,".horus-reflex-restore-",before)
    displaced=hw._swap(target,replacement)
    shutil.rmtree(displaced);shutil.rmtree(backup)
    return "Original cloud-only motion observer restored; Core restart required."
