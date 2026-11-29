"""Approval-gated, fixed-target Supervisor options staging. No generic API proxy."""
import hashlib
import hmac
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
from urllib.request import Request, urlopen, build_opener, HTTPRedirectHandler

SLUG = "002bc97a_horus_nanit_relay"
NAME = "HORUS Nanit Relay"
PROPOSAL_PATH = "app_config/nanit_relay.proposal.json"
BACKUP = Path("/data/horus_app_config/nanit_relay.json")
KEYS = {"enabled", "relay_ip", "camera_ip", "baby_uid", "rtsp_password", "previous_preload_disabled"}

class ConfigError(Exception):
    pass

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None

def supervisor(method, endpoint, payload=None):
    allowed = (method == "GET" and endpoint == "info" and payload is None) or (
        method == "POST" and endpoint == "options" and isinstance(payload, dict)
        and set(payload) == {"options"} and set(payload["options"]) == KEYS)
    if not allowed:
        raise ConfigError("Unsupported app operation")
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        raise ConfigError("Supervisor authorization unavailable")
    req = Request("http://supervisor/addons/" + SLUG + "/" + endpoint,
                  method=method, data=None if payload is None else json.dumps(payload).encode(),
                  headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
    try:
        with build_opener(NoRedirect()).open(req, timeout=15) as response:
            raw = response.read(200001)
        if len(raw) > 200000:
            raise ValueError()
        body = json.loads(raw)
        if body.get("result") != "ok":
            raise ValueError()
        return body.get("data")
    except Exception:
        raise ConfigError("Supervisor request failed; check app permission and status") from None

def address(value):
    try:
        ip = ipaddress.IPv4Address(value)
    except (ValueError, TypeError):
        raise ConfigError("Invalid private IPv4 address") from None
    if not any(ip in ipaddress.IPv4Network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
        raise ConfigError("Only private LAN IPv4 addresses are supported")
    return str(ip)

def proposal(raw):
    if not isinstance(raw, dict) or set(raw) != {"schema", "target", "relay_ip", "camera_ip"} or raw["schema"] != 1 or raw["target"] != SLUG:
        raise ConfigError("Invalid fixed-target proposal")
    relay, camera = address(raw["relay_ip"]), address(raw["camera_ip"])
    if relay == camera:
        raise ConfigError("Host and camera addresses must differ")
    return {"relay_ip": relay, "camera_ip": camera}

def current(api=supervisor):
    info = api("GET", "info")
    if not isinstance(info, dict) or info.get("slug") != SLUG or info.get("name") != NAME:
        raise ConfigError("Installed relay identity mismatch")
    if info.get("version") != "0.1.3":
        raise ConfigError("This workflow requires validated relay v0.1.3")
    opts = info.get("options")
    if not isinstance(opts, dict) or set(opts) != KEYS:
        raise ConfigError("Relay options unavailable or schema changed")
    if opts["enabled"] is not False or opts["previous_preload_disabled"] is not False:
        raise ConfigError("Active or modified relay preserved; stop trial before staging")
    if any(not isinstance(opts[k], str) for k in KEYS - {"enabled", "previous_preload_disabled"}):
        raise ConfigError("Unexpected relay option type")
    if info.get("network") != {"1935/tcp": None}:
        raise ConfigError("RTMP port is already mapped or network schema changed; preserved")
    return opts

def fingerprint(opts, key):
    return hmac.new(key.encode(), json.dumps(opts, sort_keys=True, separators=(",", ":")).encode(), hashlib.sha256).hexdigest()

def preview(raw, revision, key, api=supervisor):
    desired = proposal(raw)
    if not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ConfigError("Invalid proposal revision")
    existing = current(api)
    if existing["baby_uid"]:
        raise ConfigError("Existing explicit baby UID preserved")
    return desired, fingerprint({"options": existing, "proposal": desired, "revision": revision}, key)

def backup_write(path, record):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.parent.is_symlink() or path.parent.stat().st_mode & 0o077:
        raise ConfigError("Private rollback folder required")
    # Exclusive creation: never overwrite an outstanding rollback.
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except FileExistsError:
        raise ConfigError("Existing rollback pending; restore or review before new staging") from None
    with os.fdopen(fd, "w") as f:
        json.dump(record, f)
        f.flush()
        os.fsync(f.fileno())

def apply(raw, revision, approved, key, api=supervisor, path=BACKUP):
    desired, expected = preview(raw, revision, key, api)
    if not hmac.compare_digest(expected, approved):
        raise ConfigError("Proposal or live options changed; preview again")
    before = current(api)
    if not hmac.compare_digest(fingerprint({"options": before, "proposal": desired, "revision": revision}, key), approved):
        raise ConfigError("Live options changed; preview again")
    # Preserve an existing valid secret, or generate it entirely locally.
    password = before["rtsp_password"] or secrets.token_urlsafe(32)
    if not re.fullmatch(r"[A-Za-z0-9_-]{24,128}", password):
        raise ConfigError("Existing RTSP password format differs; preserved")
    after = {**before, **desired, "rtsp_password": password}
    if before == after:
        return "Already configured; receiver remains disabled."
    backup_write(path, {"before": before, "after": after})
    api("POST", "options", {"options": after})
    if current(api) != after:
        raise ConfigError("Write not verified; rollback record retained")
    return "Saved and verified. Relay remains disabled; no port mapping, restart or camera change."

def rollback(key, approved, api=supervisor, path=BACKUP):
    record = read_backup(path)
    if not hmac.compare_digest(fingerprint(record, key), approved):
        raise ConfigError("Rollback approval expired; preview again")
    live = current(api)
    if live == record["before"]:
        path.unlink()
        return "Original options already present; rollback cleared."
    if live != record["after"]:
        raise ConfigError("Live options differ; no changes made")
    api("POST", "options", {"options": record["before"]})
    if current(api) != record["before"]:
        raise ConfigError("Rollback not verified; backup retained")
    path.unlink()
    return "Previous relay options restored and verified."

def read_backup(path=BACKUP):
    if not path.is_file() or path.is_symlink() or path.stat().st_mode & 0o077:
        raise ConfigError("No private rollback available")
    try:
        record = json.loads(path.read_text())
        if set(record) != {"before", "after"} or any(set(record[k]) != KEYS for k in record):
            raise ValueError()
        if any(record[k]["enabled"] is not False or record[k]["previous_preload_disabled"] is not False for k in record):
            raise ValueError()
        return record
    except Exception:
        raise ConfigError("Rollback record invalid; no changes made") from None
