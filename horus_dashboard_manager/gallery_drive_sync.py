"""CURATOR: opt-in read-only Drive sync, append-only local gallery.

Only an explicit, hash-pinned owner catalog in the configured folder is eligible.
No arbitrary URL fetches, source writes/deletions, public sharing, or dashboard edits.
"""
import hashlib
import html
import io
import json
import re
import threading
import time
import zipfile
from pathlib import Path
from urllib.parse import urlencode, quote
from urllib.request import Request, build_opener, HTTPRedirectHandler

import asset_manager as assets
import manual_gallery as gallery

OPTIONS = Path("/data/options.json")
STATE = Path("/data/horus-gallery-drive-state.json")
INDEX = "HORUS Living Gallery Index.json"
INTERVAL = 900
MAX_RAW = 12_000_000
MAX_INDEX = 1_000_000
MAX_PER_RUN = 5
MAX_FILES = 2000
MAX_PIXELS = 20_000_000
ID = re.compile(r"[A-Za-z0-9_-]{10,200}")
SHA = re.compile(r"[a-f0-9]{64}")
MIMES = {"image/jpeg", "image/png", "image/webp"}
METADATA = gallery.FIELDS - {"sha256"}
EVENT = threading.Event()
RUN_LOCK = threading.Lock()
STATUS_LOCK = threading.Lock()
STATUS = {"state": "not_started"}
STARTED = False


class SyncError(ValueError):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise SyncError("Unexpected network redirect")


def bounded_request(url, limit, *, body=None, token=None):
    headers = {"Accept": "application/json" if body else "*/*"}
    if token:
        headers["Authorization"] = "Bearer " + token
    if body is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    req = Request(url, data=body, headers=headers)
    with build_opener(NoRedirect()).open(req, timeout=20) as response:
        raw = response.read(limit + 1)
    if len(raw) > limit:
        raise SyncError("Response exceeds configured limit")
    return raw


def read_options():
    try:
        data = json.loads(OPTIONS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def configured(options):
    return (options.get("gallery_drive_enabled") is True
            and isinstance(options.get("gallery_drive_folder_id"), str)
            and ID.fullmatch(options["gallery_drive_folder_id"]) is not None
            and all(isinstance(options.get("gallery_drive_" + k), str)
                    and 0 < len(options["gallery_drive_" + k]) <= 8192
                    for k in ("client_id", "client_secret", "refresh_token")))


class Drive:
    def __init__(self, options):
        self.folder = options["gallery_drive_folder_id"]
        if not ID.fullmatch(self.folder):
            raise SyncError("Invalid folder")
        body = urlencode({"grant_type": "refresh_token",
                          "client_id": options["gallery_drive_client_id"],
                          "client_secret": options["gallery_drive_client_secret"],
                          "refresh_token": options["gallery_drive_refresh_token"],
                          "scope": "https://www.googleapis.com/auth/drive.readonly"}).encode()
        result = json.loads(bounded_request("https://oauth2.googleapis.com/token", 65536, body=body))
        self.token = result.get("access_token")
        if not isinstance(self.token, str) or not self.token or len(self.token) > 8192 or any(c.isspace() for c in self.token):
            raise SyncError("Invalid OAuth response")
        scopes = result.get("scope", "").split()
        if scopes and ("https://www.googleapis.com/auth/drive.readonly" not in scopes
                       or any(s not in {"https://www.googleapis.com/auth/drive.readonly"} for s in scopes)):
            raise SyncError("Use a dedicated read-only OAuth grant")

    def list(self):
        out = {}
        page = None
        seen = set()
        for _ in range(20):
            q = {"q": "'" + self.folder + "' in parents and trashed = false",
                 "pageSize": 100, "fields": "nextPageToken,files(id,name,mimeType,size,sha256Checksum,parents,trashed)",
                 "spaces": "drive"}
            if page:
                q["pageToken"] = page
            response = json.loads(bounded_request("https://www.googleapis.com/drive/v3/files?" + urlencode(q),
                                                   1_000_000, token=self.token))
            for f in response["files"]:
                fid = f.get("id")
                if (not isinstance(fid, str) or not ID.fullmatch(fid) or fid in out
                        or self.folder not in f.get("parents", []) or f.get("trashed") is not False):
                    raise SyncError("Unexpected folder listing")
                out[fid] = f
                if len(out) > MAX_FILES:
                    raise SyncError("Folder exceeds configured limit")
            page = response.get("nextPageToken")
            if not page:
                return out
            if not isinstance(page, str) or len(page) > 4096 or page in seen:
                raise SyncError("Invalid pagination")
            seen.add(page)
        raise SyncError("Folder listing incomplete")

    def download(self, fid, limit):
        if not isinstance(fid, str) or not ID.fullmatch(fid):
            raise SyncError("Invalid file identifier")
        return bounded_request("https://www.googleapis.com/drive/v3/files/" + quote(fid, safe="") + "?alt=media",
                               limit, token=self.token)


def parse_index(raw, files):
    if len(raw) > MAX_INDEX:
        raise SyncError("Index exceeds configured limit")
    data = json.loads(raw)
    if not isinstance(data, dict) or set(data) != {"schema", "works"} or type(data["schema"]) is not int or data["schema"] != 1:
        raise SyncError("Invalid index schema")
    if not isinstance(data["works"], list) or len(data["works"]) > gallery.MAX_WORKS:
        raise SyncError("Invalid index artwork count")
    seen = set()
    rows = []
    for item in data["works"]:
        if not isinstance(item, dict) or set(item) - (METADATA | {"file_id", "source_sha256"}):
            raise SyncError("Unexpected index field")
        fid, sha = item.get("file_id"), item.get("source_sha256")
        if (not isinstance(fid, str) or not ID.fullmatch(fid) or fid in seen
                or not isinstance(sha, str) or not SHA.fullmatch(sha)):
            raise SyncError("Invalid or duplicate source")
        file = files.get(fid)
        if not file or file.get("mimeType") not in MIMES:
            raise SyncError("Approved source missing or not a supported image")
        try:
            size = int(file["size"])
        except (KeyError, ValueError, TypeError):
            raise SyncError("Source size unknown") from None
        if not 1 <= size <= MAX_RAW:
            raise SyncError("Source image exceeds bound")
        if file.get("sha256Checksum") and file["sha256Checksum"] != sha:
            raise SyncError("Source differs from approved checksum")
        meta = gallery.row({"sha256": "0" * 64, **{k: v for k, v in item.items() if k in METADATA}})
        if not meta["description"] or not meta["source"]:
            raise SyncError("Approved source and educational description required")
        del meta["sha256"]
        seen.add(fid)
        rows.append((fid, sha, meta, size))
    return rows


def encode(raw):
    from PIL import Image, ImageOps
    # Pillow checks compressed-image dimensions before decode; reject animations and unknown formats.
    Image.MAX_IMAGE_PIXELS = MAX_PIXELS
    with Image.open(io.BytesIO(raw)) as img:
        if img.format not in {"JPEG", "PNG", "WEBP"} or getattr(img, "n_frames", 1) != 1:
            raise SyncError("Unsupported or animated image")
        if img.width * img.height > MAX_PIXELS:
            raise SyncError("Image pixel limit exceeded")
        img.verify()
    with Image.open(io.BytesIO(raw)) as img:
        img = ImageOps.exif_transpose(img)
        img.load()
        img.thumbnail((1920, 1920), Image.Resampling.LANCZOS)
        img = img.convert("RGBA" if "A" in img.getbands() or "transparency" in img.info else "RGB")
        for quality in (88, 78, 65, 50):
            buf = io.BytesIO()
            img.save(buf, format="WEBP", quality=quality, method=4)
            out = buf.getvalue()
            if len(out) <= gallery.MAX_IMAGE and gallery.webp(out):
                with Image.open(io.BytesIO(out)) as verified:
                    verified.load()
                return out
    raise SyncError("Optimized artwork exceeds local limit")


def encoder_smoke_test():
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (32, 32), (43, 27, 16)).save(buf, "PNG")
    assert gallery.webp(encode(buf.getvalue()))


def read_state():
    if STATE.is_symlink():
        raise SyncError("Unsafe cache state")
    if not STATE.exists():
        return {}
    if not STATE.is_file() or STATE.stat().st_size > MAX_INDEX:
        raise SyncError("Invalid cache state")
    state = json.loads(STATE.read_bytes())
    if not isinstance(state, dict) or len(state) > gallery.MAX_WORKS:
        raise SyncError("Invalid cache state")
    for fid, entry in state.items():
        if (not ID.fullmatch(fid) or not isinstance(entry, dict)
                or set(entry) != {"source_sha256", "webp_sha256"}
                or any(not isinstance(v, str) or not SHA.fullmatch(v) for v in entry.values())):
            raise SyncError("Invalid cache state entry")
    return state


def publish(data, row):
    sha = row["sha256"]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as z:
        z.writestr("manifest.json", json.dumps({"schema": 1, "works": [row]}, ensure_ascii=False))
        z.writestr(sha + ".webp", data)
    return gallery.install(buf.getvalue())


def sync(drive, encoder=encode):
    files = drive.list()
    matches = [f for f in files.values() if f.get("name") == INDEX]
    if len(matches) != 1 or matches[0].get("mimeType") not in {"application/json", "application/octet-stream", "text/plain"}:
        raise SyncError("Exactly one approved JSON index is required")
    idx = matches[0]
    try:
        size = int(idx["size"])
    except (KeyError, ValueError, TypeError):
        raise SyncError("Index size unavailable") from None
    if not 1 <= size <= MAX_INDEX:
        raise SyncError("Index size outside bound")
    raw_index = drive.download(idx["id"], MAX_INDEX)
    if len(raw_index) != size or (idx.get("sha256Checksum") and hashlib.sha256(raw_index).hexdigest() != idx["sha256Checksum"]):
        raise SyncError("Index changed during read")
    rows = parse_index(raw_index, files)
    state = read_state()
    known = {r["sha256"]: r for r in gallery.read_catalog()}
    cached = added = pending = 0
    for fid, source_sha, meta, size in rows:
        previous = state.get(fid)
        if previous:
            # Never silently replace a previously approved source or its attribution.
            if previous["source_sha256"] != source_sha:
                raise SyncError("Previously imported source changed; manual review required")
            output_sha = previous["webp_sha256"]
            expected = gallery.row({"sha256": output_sha, **meta})
            if output_sha in known and known[output_sha] != expected:
                raise SyncError("Previously imported metadata changed; manual review required")
            p = gallery.safe(output_sha + ".webp")
            if (known.get(output_sha) == expected and p.is_file() and p.stat().st_nlink == 1
                    and p.stat().st_size <= gallery.MAX_IMAGE and assets.digest(p.read_bytes()) == output_sha):
                cached += 1
                continue
        if added >= MAX_PER_RUN:
            pending += 1
            continue
        raw = drive.download(fid, MAX_RAW)
        if len(raw) != size or hashlib.sha256(raw).hexdigest() != source_sha:
            raise SyncError("Downloaded image differs from approved checksum")
        data = encoder(raw)
        output_sha = assets.digest(data)
        if previous and previous["webp_sha256"] != output_sha:
            raise SyncError("Recovery encoding differs; manual review required")
        row = gallery.row({"sha256": output_sha, **meta})
        publish(data, row)
        known[output_sha] = row
        state[fid] = {"source_sha256": source_sha, "webp_sha256": output_sha}
        if len(state) > gallery.MAX_WORKS:
            raise SyncError("Cache state capacity reached")
        assets.atomic(STATE, json.dumps(state, sort_keys=True).encode(), 0o600)
        added += 1
    return {"cached": cached, "imported": added, "pending": pending,
            "catalog_count": len(gallery.read_catalog())}


def receipt(state, **attrs):
    global STATUS
    with STATUS_LOCK:
        STATUS = {"state": state, "at": int(time.time()), **attrs}


def status():
    with STATUS_LOCK:
        return dict(STATUS)


def run_once():
    if not RUN_LOCK.acquire(blocking=False):
        return
    try:
        opt = read_options()
        if opt.get("gallery_drive_enabled") is not True:
            receipt("disabled")
            return
        if not configured(opt):
            receipt("configuration_required")
            return
        receipt("syncing")
        counts = sync(Drive(opt))
        receipt("pending" if counts["pending"] else "up_to_date", **counts)
    except Exception:
        # Never expose OAuth responses, credentials, Drive IDs, or remote text in logs/UI.
        receipt("sync_failed", note="Existing verified gallery retained; check credentials, index, network and catalog conflicts.")
    finally:
        RUN_LOCK.release()


def worker():
    while True:
        run_once()
        EVENT.wait(INTERVAL)
        EVENT.clear()


def start():
    global STARTED
    if not STARTED:
        STARTED = True
        threading.Thread(target=worker, name="horus-curator-drive", daemon=True).start()


def request_sync():
    if not configured(read_options()):
        raise SyncError("Drive sync not configured")
    EVENT.set()


def panel(csrf):
    detail = html.escape(json.dumps(status(), ensure_ascii=False, indent=2))
    return ('<h2>Project CURATOR — Drive sync</h2><p>Read-only, explicit approved index; local cache is retained offline. '
            'Automatic sourcing remains independent. Up to five new images per 15-minute run.</p><pre>' + detail +
            '</pre><form method="post" action="gallery-drive-sync"><input type="hidden" name="csrf" value="' +
            html.escape(csrf, quote=True) + '"><button type="submit">Sync Gallery</button></form>')
