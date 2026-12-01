"""Stage both native services; no restart, no camera commands. Sports is independently reversible."""
import re
from pathlib import Path
import nanit_motion_install as nanit
import gallery_ingest_install as gallery

def _stage(module,root,backup):
    cfg=root/"configuration.yaml"
    data=module.read(cfg)
    matches=re.findall(rb"(?m)^"+module.DOMAIN.encode()+rb"\s*:",data)
    if not matches:
        return module.stage(root,backup)
    # Do not silently accept a foreign/manual integration configuration.
    if len(matches)!=1 or not backup.is_file() or backup.is_symlink():
        raise ValueError("Existing native configuration requires review: "+module.DOMAIN)
    target=root/"custom_components"/module.DOMAIN
    for name in module.FILES:
        module.read(target/name)
    return module.DOMAIN+" already staged; retained."

def stage(apply_sports,root=Path("/homeassistant"),nanit_backup=nanit.BACKUP,gallery_backup=gallery.BACKUP):
    root=Path(root)
    # Sports first: exact resource predecessor required; no native change on mismatch.
    sports=apply_sports()
    results=[sports]
    for mod,backup in ((nanit,nanit_backup),(gallery,gallery_backup)):
        try: results.append(_stage(mod,root,Path(backup)))
        except Exception as exc:
            raise ValueError("Sports may be applied; native staging stopped at "+mod.DOMAIN+". No Core restart. Review Operational Controls. "+str(exc)) from exc
    return " ".join(results)+" Validate Core and restart once when safe."
