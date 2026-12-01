"""Approval-gated, independently reversible Sports standings and larger tipoff.

The existing asset_manager journal is the sole durable transaction record.
No duplicate deployment journal, camera stream, or Home Assistant restart.
"""
from pathlib import Path
import re
import asset_manager as assets

ASSET = {"ref": "6d01d9c25089e4e87a0d17c4a58ce63726621076", "files": [{
    "path": "horus-sports-data.js", "size": 22486,
    "sha256": "dc44ff0a39a5042530425e3589a2186b88e091788fda3eb01ca733fd92cc729f", "register": True}]}
PRIOR = "92adb006c016a05818948d90ddfe15aa5b8cb2258f46389340ee4143ff090d5b"
PRIOR_RESOURCE = {"url": "/local/horus/horus-sports-data.js?v=" + PRIOR[:16], "type": "module"}
OPERATION = "sports_record_upgrade"
RELEASE_ID = "sports-record-1.0.0@" + ASSET["ref"]

def predecessor(entry):
    # Only the exact verified deployed Instant Controls predecessor. Preserve actual resource identity.
    h=entry.get("before")
    old=entry.get("old") or {}
    # Exact known bytes are mandatory. The existing cache-buster need not
    # encode the content digest: the asset journal restores its exact URL.
    return h == PRIOR and old.get("type")=="module" and bool(re.fullmatch(r"/local/horus/horus-sports-data\.js(?:\?v=[A-Za-z0-9._-]{1,100})?",old.get("url","")))

def _installed_backup():
    matches = []
    for path in assets.JOURNALS.glob("*.json"):
        record = assets.load(path.stem)
        if record.get("context", {}).get("operation") != OPERATION:
            continue
        entries = record.get("entries", [])
        if (len(entries) == 1 and entries[0].get("item") == ASSET["files"][0]
                and predecessor(entries[0])):
            matches.append((path.stat().st_mtime_ns, path.stem, record["status"]))
    if not matches:
        return None
    _, name, status = max(matches)
    return name if status == "installed" else None

def effective(resource):
    if assets.pending():
        return "recovering", None
    entry = assets.plan(ASSET, resource)[0]
    if predecessor(entry):
        return "new", None
    if entry["before"] == ASSET["files"][0]["sha256"] and assets.same(entry["old"], entry["new"]):
        name = _installed_backup()
        if name is None:
            raise ValueError("Sports asset has no matching completed installation journal")
        assets.verify(ASSET, resource)
        return "installed", name
    return "waiting", None

def applied(resource):
    phase, _ = effective(resource)
    if phase == "recovering":
        raise ValueError("An unfinished asset transaction requires recovery")
    return phase == "installed"

def approve(fetch, resource, refresh, lock, prerequisite):
    with lock:
        phase, _ = effective(resource)
        if phase == "installed":
            return "Sports standings and larger tipoff already verified; no changes made."
        if phase != "new" or prerequisite() is not True:
            entry=assets.plan(ASSET,resource)[0]
            old=entry.get("old") or {}
            url=old.get("url","unregistered")
            # Only local asset identity is surfaced; no private URLs/tokens.
            if not re.fullmatch(r"/local/horus/horus-sports-data\.js(?:\?v=[A-Za-z0-9._-]{1,100})?",url): url="unrecognized registration"
            raise ValueError("Sports predecessor mismatch. Installed SHA256="+str(entry["before"])+"; resource="+url+"; type="+str(old.get("type","none"))+". No files changed.")
        plan = assets.plan(ASSET, resource)
        if not predecessor(plan[0]):
            raise ValueError("Predecessor changed; no changes made")
        try:
            backup = assets.install(ASSET, assets.digest(assets.canonical(plan)), fetch, resource,
                                    {"operation": OPERATION})
        except assets.AssetError as exc:
            raise ValueError(str(exc)) from exc
        try:
            assets.verify(ASSET, resource)
            assets.finish(backup)
        except Exception as exc:
            try:
                assets.restore(backup, resource)
            except Exception:
                raise ValueError("Sports install interrupted; use Recover assets or inspect journal") from exc
            raise ValueError("Sports did not verify; exact Sports predecessor restored") from exc
    if refresh is None:
        return "Sports standings and larger tipoff verified; kiosk refresh deferred."
    try:
        refreshed = bool(refresh())
    except Exception:
        refreshed = False
    return "Sports standings and larger tipoff verified. No Core restart required. Kiosk refresh " + ("accepted." if refreshed else "unconfirmed.")

def rollback(resource):
    phase, backup = effective(resource)
    if phase != "installed" or not backup:
        raise ValueError("No verified Sports installation to roll back")
    try:
        assets.restore(backup, resource)
        if effective(resource)[0] != "new":
            raise ValueError("Sports predecessor did not verify after rollback")
    except assets.AssetError as exc:
        raise ValueError(str(exc)) from exc
    return "Previous Sports frontend restored."
