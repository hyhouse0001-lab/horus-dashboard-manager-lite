"""PROJECT STABILIZATION (Dec 7 2026): Workstreams A, A2 and B as one approval-gated release.

  horus_blink_recovery 1.5.2 -> 1.5.3   VERITAS enrollment ledger + kiosk playback_health
  horus_background     1.0.1 -> 1.0.2   enrollment_status / authorize_client / forget_client
  horus_nursery        new      1.0.1   backend-authoritative Heru sleep transitions
  configuration.yaml   + "horus_nursery:" (own entry, so a nursery fault cannot stop SENTINEL)
  frontend             nursery.5 -> nursery.5-enroll.1-playhealth.1-nurseryctl.1 (3 pinned deltas)
  awake automation     converted to helper-only after restart (nursery_authority), restored on rollback

Every file comes from one immutable horus-home-os commit and is verified by git blob SHA-1
and size before anything is written. Exact predecessors are required; the rollback snapshot
(native files + configuration.yaml) is written and verified first. Any failure before the
end restores everything. No client is authorized and no nursery device is commanded by
staging. Core configuration check, then one Core restart (owner approval) activates it.
"""
import base64
import os
import shutil
import tempfile
from pathlib import Path

import asset_manager as assets
import household_watchdogs_install as hw
import nursery_authority
import nursery_no_tv_upgrade as prior_frontend
import promotion_test_install as velocity
import veritas_install as v

REF = "527b988851d02c56fdf888f784b3f164122bb345"
RELEASE_ID = "stabilization-ab@" + REF
OPERATION = "stabilization_ab"
BACKUP = Path("/data/horus-stabilization.before")
NURSERY = "horus_nursery"
NURSERY_SOURCE = "home_assistant/custom_components/horus_nursery/"
FRAGMENT = b"horus_nursery:\n"
ASSET = {"ref": REF, "files": [{"path": "horus-security-kiosk.js", "size": 508052,
    "sha256": "ecf4348d54144c41007a0de9914b92a4be941b239aea2fe682dac68b9c130552", "register": True}]}
PRIOR = prior_frontend.ASSET["files"][0]

BEFORE = velocity.AFTER                     # installed VELOCITY natives: blink 1.5.2, background 1.0.1
CHANGED = {
    hw.BLINK: {
        "__init__.py": ("a67532571e79e07a66528b03ce108b51a485ba45", 113107),
        "manifest.json": ("3f0f80485f6cecbef64de78d3e8f5e91ca9dab68", 325),
        "services.yaml": ("ae3270373647700b1e00ed8bb3eceaf99eb12535", 3984),
        "veritas.py": ("54783bf2b948d38c85447019cbd4589434f47cfa", 69156),
    },
    v.BACKGROUND: {
        "__init__.py": ("27233e72bdee82080f16d5d42b368feb680c910e", 10208),
        "manifest.json": ("154be0a19bca8a47de5e8443fbfc0c236655422b", 248),
        "services.yaml": ("5dd3f5f0dc94497c7aed2e22fc7fea60c19a394d", 5885),
    },
}
AFTER = {d: {**pins, **CHANGED[d]} for d, pins in BEFORE.items()}
NURSERY_FILES = {
    "__init__.py": ("e995fe57da1c8a68e50ca695265dd49b06d6d216", 11943),
    "controller.py": ("284e1bfcdcd76db48ce8a30601cb2538aec2d935", 25612),
    "reconcile.py": ("e2c4d11f2b175f38bab8601aa2133bc09a4d8404", 5260),
    "transition.py": ("d09e49ea35539cabf59b41b90614638f63575114", 2918),
    "manifest.json": ("205c399163c543340d59a4183041bccc577b0e62", 305),
    "services.yaml": ("67121b148a5262c1928249f36b2a1dea435fa0a8", 986),
}
FRAGMENT_PIN = ("5cf0caf335af9de98326526357b2054f20210328", 15)
VERSIONS = {hw.BLINK: "1.5.3", v.BACKGROUND: "1.0.2", NURSERY: "1.0.1"}
SOURCES = {**velocity.SOURCES, NURSERY: NURSERY_SOURCE}


def layout(root, backup):
    cfg, targets, backup = velocity.layout(root, backup)
    nursery = targets[hw.BLINK].parent / NURSERY
    if nursery.is_symlink():
        raise ValueError("Unsafe horus_nursery path")
    return cfg, targets, nursery, backup


def _matches(targets, pins):
    return all(hw.installed_matches(targets[d], pins[d]) for d in pins)


def _expected_config(original):
    return original.rstrip(b"\n") + b"\n\n" + FRAGMENT


def snapshot_ok(backup):
    return (backup.is_dir() and not backup.is_symlink() and (backup / "configuration.yaml").is_file()
            and _matches({d: backup / d for d in BEFORE}, BEFORE))


def frontend_journal():
    found = []
    for path in assets.JOURNALS.glob("*.json"):
        record = assets.load(path.stem)
        es = record.get("entries", [])
        if (record.get("context", {}).get("operation") == OPERATION and record.get("status") == "installed"
                and len(es) == 1 and es[0].get("item") == ASSET["files"][0] and es[0].get("before") == PRIOR["sha256"]
                and assets.same(es[0].get("old"), assets.desired(PRIOR))):
            found.append((path.stat().st_mtime_ns, path.stem))
    return max(found)[1] if found else None


def phase(resource, root=Path("/homeassistant"), backup=BACKUP):
    try:
        cfg, targets, nursery, backup = layout(root, backup)
        text = cfg.read_bytes()
        keyed = hw._key_present(text, NURSERY)
        if assets.pending():
            return "recovering" if any(assets.load(n).get("context", {}).get("operation") == OPERATION
                                       for n in assets.pending()) else "waiting"
        journal = frontend_journal()
        if (journal and _matches(targets, AFTER) and hw.installed_matches(nursery, NURSERY_FILES) and keyed
                and snapshot_ok(backup)):
            assets.verify(ASSET, resource)
            return "installed"
        if journal or _matches(targets, AFTER) or (nursery.exists() and not snapshot_ok(backup)):
            return "recovery_required"
        if prior_frontend.phase(resource) != "installed":
            return "waiting"
        if _matches(targets, BEFORE) and not nursery.exists() and not keyed:
            if snapshot_ok(backup):
                return "rolled_back"
            if not backup.exists() and not backup.is_symlink():
                return "new"
        return "recovery_required" if backup.exists() else "waiting"
    except (ValueError, OSError, assets.AssetError, KeyError):
        return "recovery_required" if Path(backup).exists() else "waiting"


def _fetch_exact(fetch, source, name, pin):
    item = fetch(source + name, ref=REF)
    if not isinstance(item, dict) or item.get("encoding") != "base64" or item.get("sha") != pin[0]:
        raise ValueError("Pinned stabilization file unavailable: " + source + name)
    raw = base64.b64decode(item["content"], validate=False)
    if len(raw) != pin[1] or hw.blob(raw) != pin[0]:
        raise ValueError("Pinned stabilization file mismatch: " + source + name)
    return raw


def candidates(fetch, targets):
    result = {}
    for d, pins in AFTER.items():
        files = {}
        for name, pin in pins.items():
            files[name] = (_fetch_exact(fetch, SOURCES[d], name, pin) if name in CHANGED[d]
                           else (targets[d] / name).read_bytes())
            if len(files[name]) != pin[1] or hw.blob(files[name]) != pin[0]:
                raise ValueError("Installed predecessor changed: " + d + "/" + name)
        v.sentinel.prev.verify(files, d, VERSIONS[d])
        result[d] = files
    nursery = {name: _fetch_exact(fetch, NURSERY_SOURCE, name, pin) for name, pin in NURSERY_FILES.items()}
    if _fetch_exact(fetch, NURSERY_SOURCE, "configuration.fragment.yaml", FRAGMENT_PIN) != FRAGMENT:
        raise ValueError("Unexpected horus_nursery configuration fragment")
    for name, raw in nursery.items():
        if name.endswith(".py"):
            compile(raw, name, "exec")
    import json
    manifest = json.loads(nursery["manifest.json"])
    if manifest.get("domain") != NURSERY or manifest.get("version") != VERSIONS[NURSERY]:
        raise ValueError("Unexpected horus_nursery manifest")
    return result, nursery


def apply(fetch, resource, validate, root=Path("/homeassistant"), backup=BACKUP, api=None, automation=None):
    if phase(resource, root, backup) != "new":
        raise ValueError("Exact VELOCITY native + nursery.5 frontend predecessor required")
    cfg, targets, nursery_dir, backup = layout(root, backup)
    original = cfg.read_bytes()
    entry = assets.plan(ASSET, resource)[0]
    if entry["before"] != PRIOR["sha256"] or not assets.same(entry["old"], assets.desired(PRIOR)):
        raise ValueError("Exact nursery.5 frontend required")
    natives, nursery = candidates(fetch, targets)
    if not _matches(targets, BEFORE) or cfg.read_bytes() != original:
        raise ValueError("Configuration changed before snapshot")
    # 1. Rollback snapshot first: exact natives and configuration.yaml.
    backup.mkdir(mode=0o700)
    for d, pins in BEFORE.items():
        (backup / d).mkdir(mode=0o700)
        for name in pins:
            (backup / d / name).write_bytes((targets[d] / name).read_bytes())
    with (backup / "configuration.yaml").open("xb") as handle:
        handle.write(original)
    if not snapshot_ok(backup):
        raise ValueError("Stabilization rollback snapshot did not verify")
    # Review R2 §8: record (only) the existing awake automation; it is converted to helper-only
    # after the restart, once horus_nursery is running (nursery_authority.complete).
    authority = nursery_authority.snapshot(api, backup, automation) if api is not None else "not_checked"
    config_temp = new_nursery = None
    try:
        # 2. Natives (both directories prepared before either swap).
        velocity.replace_exact(targets, natives, BEFORE, AFTER)
        # 3. New nursery component, then the configuration entry (atomic replace).
        new_nursery = hw._write_dir(nursery_dir.parent, ".horus-nursery-", nursery)
        new_nursery.rename(nursery_dir)
        new_nursery = None
        fd, path = tempfile.mkstemp(prefix=".horus-nursery-config-", dir=cfg.parent)
        config_temp = Path(path)
        with os.fdopen(fd, "wb") as handle:
            handle.write(_expected_config(original))
        config_temp.chmod(cfg.stat().st_mode & 0o777)
        if cfg.read_bytes() != original:
            raise ValueError("Configuration changed during staging")
        os.replace(config_temp, cfg)
        config_temp = None
        if not (_matches(targets, AFTER) and hw.installed_matches(nursery_dir, NURSERY_FILES)):
            raise ValueError("Stabilization native install did not verify")
        # 4. Core configuration check, then the frontend transaction.
        validate()
        journal = assets.install(ASSET, assets.digest(assets.canonical([entry])), fetch, resource, {"operation": OPERATION})
        try:
            assets.verify(ASSET, resource)
            assets.finish(journal)
        except Exception:
            assets.restore(journal, resource)
            raise
    except Exception as exc:
        try:
            restore(resource, root, backup)
        except Exception as undo:
            raise ValueError("Stabilization apply interrupted; rollback incomplete; do not restart: " + str(undo)) from exc
        raise
    finally:
        if config_temp is not None and config_temp.exists():
            config_temp.unlink()
        if new_nursery is not None and new_nursery.exists():
            shutil.rmtree(new_nursery)
    return ("Stabilization A/A2/B staged and verified (blink 1.5.3, background 1.0.2, nursery " + VERSIONS[NURSERY] + ", "
            "frontend nurseryctl.1). No client was authorized. Awake automation: " + authority + " (converted to helper-only "
            "after restart). Core restart required to activate.")


def restore(resource, root=Path("/homeassistant"), backup=BACKUP, api=None):
    """Exact predecessor: VELOCITY natives, no horus_nursery, original configuration.yaml, nursery.5 frontend.
    Refuses (changing nothing) if configuration.yaml was edited after staging."""
    cfg, targets, nursery_dir, backup = layout(root, backup)
    if not snapshot_ok(backup):
        raise ValueError("Exact stabilization rollback snapshot required")
    original = (backup / "configuration.yaml").read_bytes()
    current = cfg.read_bytes()
    if current not in (original, _expected_config(original)):
        raise ValueError("configuration.yaml changed since staging; preserve edits and remove only the horus_nursery key manually")
    # The original awake automation comes back first (refuses, changing nothing, if edited).
    automation = nursery_authority.restore(api, backup) if api is not None else "not_checked"
    journal = frontend_journal()
    if journal:
        assets.check_restore(journal, resource)
        assets.restore(journal, resource)
    if not _matches(targets, BEFORE):
        if not all(hw.installed_matches(targets[d], AFTER[d]) or hw.installed_matches(targets[d], BEFORE[d]) for d in BEFORE):
            raise ValueError("Installed natives are neither the staged nor the predecessor files; manual review required")
        payload = {d: {n: (backup / d / n).read_bytes() for n in BEFORE[d]} for d in BEFORE}
        prepared, displaced = {}, {}
        try:
            for d, files in payload.items():
                prepared[d] = hw._write_dir(targets[d].parent, ".horus-stab-undo-", files)
            for d in prepared:
                displaced[d] = hw._swap(targets[d], prepared[d])
        finally:
            for p in prepared.values():
                if p.exists():
                    shutil.rmtree(p)
        for old in displaced.values():
            shutil.rmtree(old)
    if nursery_dir.exists():
        if not hw.installed_matches(nursery_dir, NURSERY_FILES):
            raise ValueError("horus_nursery was modified after staging; manual review required")
        shutil.rmtree(nursery_dir)
    if current != original:
        fd, path = tempfile.mkstemp(prefix=".horus-nursery-rollback-", dir=cfg.parent)
        temp = Path(path)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(original)
            temp.chmod(cfg.stat().st_mode & 0o777)
            os.replace(temp, cfg)
        finally:
            if temp.exists():
                temp.unlink()
    if not _matches(targets, BEFORE):
        raise ValueError("Predecessor natives did not verify after rollback")
    return ("VELOCITY natives, configuration.yaml, nursery.5 frontend and awake automation (" + automation +
            ") restored; snapshot retained. Core restart required.")
