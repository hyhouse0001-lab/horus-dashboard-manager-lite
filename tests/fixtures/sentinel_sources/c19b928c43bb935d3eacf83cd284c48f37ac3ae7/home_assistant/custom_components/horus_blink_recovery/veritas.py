"""PROJECT VERITAS: persistent background-activity ledger and source-to-display reconciliation.

Pure Python (stdlib sqlite3, no Home Assistant imports). Every call is synchronous and
is executed by the integration on one worker thread, never on the HA event loop, so
recording can never delay video promotion.

Event lifecycle (one row per motion event, correlated by event_id):
  1 source   independent provider record (Blink cloud clip, Nanit cloud event, Reolink
             recording index). Fetched by veritas_sources.py; never inferred from HA.
  2 ingest   Home Assistant receipt of the motion notification.
  3 horus    HORUS decision: accepted / suppressed (with exact reason) / rejected.
  4 display  per-client reports: background transition requested, first *advancing*
             frame shown, end, previous/next background, outcome.
A source record is matched to a HA event for the same camera within MATCH_S (bounded
timestamp matching) because providers do not share identifiers with HA.

Gallery transitions and default (Reolink) restorations are recorded as their own
display kinds and never counted as motion promotions.
"""
import contextlib
import csv
import hashlib
import io
import json
import math
import sqlite3
import statistics
import time

SCHEMA = 1
RETENTION_S = 30 * 86400
MATCH_S = 90.0                 # source <-> HA bounded matching window per camera
CLIENT_STALE_S = 600.0         # client with no heartbeat for 10 min: telemetry missing
BLINK_DISPLAY_GRACE_S = 360.0  # 300 s max episode plus reporting margin
DISPLAY_GRACE_S = 120.0        # a display must start within 2 min of HORUS acceptance
RESTORE_GRACE_S = 15.0         # default background must be verified within 15 s of an end
LATENCY_LIMIT_S = {"blink": 45.0, "heru": 3.0, "reolink": 10.0}
PAGE_MAX = 500
SOURCES = ("blink", "heru", "reolink")
CLIENT_KINDS = ("kiosk", "iphone", "ipad", "other")
CLIENT_ID_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_.")
PENDING_MAX = 100              # bounded untrusted enrollment requests (all users)
PENDING_PER_USER = 10          # one HA user cannot exhaust the global cap
REQUEST_TOUCH_S = 60.0         # at most one last-requested write per client per minute
CLIENT_ENROLL_STALE_S = 14 * 86400
AUDIT_MAX = 2000
CLIENT_SESSION_LIVE_S = 300    # VERITAS heartbeats every 60 s; five missed beats = not live
ENROLL_JOIN = ("SELECT a.*, e.first_requested, e.request_count, e.kind, e.origin, e.platform, e.app, e.version,"
               " e.approved_at, e.approved_by, e.revoked_at, e.last_report_ok FROM client_authorizations a"
               " LEFT JOIN client_enrollment e ON e.client_id=a.client_id")

# Legitimate suppressions are never playback failures (gray). Anything else that stops
# an event is unexplained (amber) or a failure (red).
LEGIT = {"duplicate", "stale", "quiet_period", "mode_off", "offline", "health_hold", "unavailable",
         "preempted_newer_motion", "preempted_heru", "preempted_reolink", "heru_not_asleep",
         "heru_ineligible", "client_not_home", "client_hidden", "gallery_owner_view", "alarm_active",
         "not_kiosk_layout", "max_duration", "client_disconnected", "heru_already_showing", "heru_window_ended",
         "motion_cleared"}

DISPLAY_OUTCOMES = ("confirmed", "frozen", "failed", "loading", "not_visible", "preempted", "interrupted",
                    "suppressed", "open")

_DDL = """
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS events(
  event_id TEXT PRIMARY KEY, short_id TEXT, kind TEXT NOT NULL, source TEXT NOT NULL,
  camera_key TEXT, entity TEXT, camera_name TEXT, synthetic INTEGER NOT NULL DEFAULT 0,
  source_at REAL, ha_received_at REAL, notified_at REAL, horus_at REAL,
  horus_outcome TEXT, horus_reason TEXT, duplicates INTEGER NOT NULL DEFAULT 0,
  source_ref TEXT, source_status TEXT, created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS events_time ON events(ha_received_at);
CREATE INDEX IF NOT EXISTS events_short ON events(short_id);
CREATE TABLE IF NOT EXISTS displays(
  display_id TEXT PRIMARY KEY, event_id TEXT, client_id TEXT NOT NULL, session_id TEXT,
  client_kind TEXT, target TEXT NOT NULL, kind TEXT NOT NULL, camera_key TEXT,
  requested_at REAL, first_frame_at REAL, ended_at REAL, previous_bg TEXT, next_bg TEXT,
  outcome TEXT NOT NULL, reason TEXT, frames INTEGER, synthetic INTEGER NOT NULL DEFAULT 0,
  updated_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS displays_time ON displays(requested_at);
CREATE INDEX IF NOT EXISTS displays_event ON displays(event_id);
CREATE TABLE IF NOT EXISTS source_events(
  source TEXT NOT NULL, source_id TEXT NOT NULL, camera_key TEXT, camera_name TEXT, at REAL NOT NULL,
  detail TEXT, fetched_at REAL NOT NULL, matched_event_id TEXT, PRIMARY KEY(source, source_id));
CREATE INDEX IF NOT EXISTS source_time ON source_events(at);
CREATE TABLE IF NOT EXISTS clients(
  client_id TEXT PRIMARY KEY, kind TEXT, layout TEXT, session_id TEXT, version TEXT,
  first_seen REAL, last_seen REAL, visible INTEGER, home INTEGER, connected INTEGER);
CREATE TABLE IF NOT EXISTS client_sessions(
  client_id TEXT NOT NULL, session_id TEXT NOT NULL, last_seen REAL NOT NULL,
  PRIMARY KEY(client_id,session_id));
CREATE TABLE IF NOT EXISTS client_authorizations(
  client_id TEXT PRIMARY KEY, user_id TEXT NOT NULL, authorized INTEGER NOT NULL, last_requested REAL NOT NULL);
CREATE TABLE IF NOT EXISTS client_enrollment(
  client_id TEXT PRIMARY KEY, first_requested REAL, request_count INTEGER, kind TEXT, origin TEXT, platform TEXT,
  app TEXT, version TEXT, approved_at REAL, approved_by TEXT, revoked_at REAL, last_report_ok REAL);
CREATE TABLE IF NOT EXISTS client_audit(at REAL NOT NULL, client_id TEXT NOT NULL, action TEXT NOT NULL, actor TEXT, detail TEXT);
CREATE INDEX IF NOT EXISTS client_audit_time ON client_audit(at);
CREATE TABLE IF NOT EXISTS client_beats(client_id TEXT NOT NULL, at REAL NOT NULL, visible INTEGER, home INTEGER,
  PRIMARY KEY(client_id, at));
CREATE TABLE IF NOT EXISTS context(at REAL NOT NULL, name TEXT NOT NULL, value TEXT, PRIMARY KEY(at, name));
CREATE TABLE IF NOT EXISTS runs(
  run_id INTEGER PRIMARY KEY AUTOINCREMENT, started REAL, finished REAL, window_start REAL, window_end REAL,
  trigger TEXT, status TEXT, coverage TEXT, counts TEXT, findings TEXT);
CREATE TABLE IF NOT EXISTS incidents(
  fingerprint TEXT PRIMARY KEY, kind TEXT, camera_key TEXT, client_id TEXT, severity TEXT,
  first_seen REAL, last_seen REAL, status TEXT, occurrences INTEGER, detail TEXT);
"""


def _now():
    return time.time()


def _finite(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _clean_ts(v, now, past=RETENTION_S * 2, future=300.0):
    """Accept epoch seconds or ms within a sane window; anything else becomes None."""
    if not _finite(v):
        return None
    v = float(v)
    if v > 1e12:
        v /= 1000.0
    return v if now - past <= v <= now + future else None


def _txt(v, limit=120):
    if v is None:
        return None
    s = str(v)
    return "".join(c for c in s if c.isprintable())[:limit]


def short(event_id):
    return (event_id or "")[:12]


def percentile(values, p):
    vals = sorted(v for v in values if _finite(v))
    if not vals:
        return None
    k = (len(vals) - 1) * p
    lo, hi = math.floor(k), math.ceil(k)
    return vals[lo] if lo == hi else vals[lo] + (vals[hi] - vals[lo]) * (k - lo)


def latency_stats(values):
    vals = [v for v in values if _finite(v)]
    if not vals:
        return {"count": 0, "avg_s": None, "median_s": None, "p95_s": None, "max_s": None}
    r = lambda x: None if x is None else round(x, 3)
    return {"count": len(vals), "avg_s": r(sum(vals) / len(vals)), "median_s": r(statistics.median(vals)),
            "p95_s": r(percentile(vals, 0.95)), "max_s": r(max(vals))}


class Ledger:
    def __init__(self, path):
        self.path = str(path)
        self.db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.executescript(_DDL)
        # Additive migrations preserve a pre-existing draft ledger.
        for table, column in (("displays", "first_frame_received_at REAL"), ("incidents", "event_at REAL")):
            if column.split()[0] not in {row["name"] for row in self.db.execute(f"PRAGMA table_info({table})")}:
                self.db.execute(f"ALTER TABLE {table} ADD COLUMN {column}")
        with self._tx():
            self._migrate_enrollment()
        self.db.execute("INSERT OR IGNORE INTO meta(k,v) VALUES('schema',?)", (str(SCHEMA),))
        self.db.execute("INSERT OR IGNORE INTO meta(k,v) VALUES('created_at',?)", (str(_now()),))

    def _migrate_enrollment(self):
        # Set once, the first time 1.0.2+ opens this ledger. If it is already set, any approval or
        # revocation found without 1.0.2 bookkeeping was made by 1.0.1 during a rollback.
        seen_before = self.meta("enrollment_v2_since") is not None
        if not seen_before:
            self.meta("enrollment_v2_since", _now())
        # client_authorizations keeps exactly its 1.0.1 shape (4 columns, authorized 0/1): 1.0.1 inserts
        # into it positionally, so new enrollment details live in client_enrollment (review R2).
        self.db.execute("INSERT OR IGNORE INTO client_enrollment(client_id, first_requested, request_count)"
                        " SELECT client_id, last_requested, 1 FROM client_authorizations")
        # Any non-0/1 flag (e.g. a negative 'revoked' from a pre-release build) becomes 0 + revoked_at.
        self.db.execute("UPDATE client_enrollment SET revoked_at=COALESCE(revoked_at, (SELECT last_requested FROM"
                        " client_authorizations a WHERE a.client_id=client_enrollment.client_id)) WHERE client_id IN"
                        " (SELECT client_id FROM client_authorizations WHERE authorized NOT IN (0, 1))")
        self.db.execute("UPDATE client_authorizations SET authorized=0 WHERE authorized NOT IN (0, 1)")
        # Approvals made by 1.0.1 were explicit admin authorize_client calls: they keep trust and are
        # labelled for what they are — before 1.0.2 existed, or under 1.0.1 during a rollback. Neither
        # carries a verification method; the audit says so.
        label, action = (("approved under 1.0.1 during rollback", "rollback_approval_kept") if seen_before
                         else ("legacy approval (pre-1.0.2)", "legacy_approval_kept"))
        for row in self.db.execute("SELECT a.client_id, a.last_requested FROM client_authorizations a JOIN client_enrollment e"
                                   " ON e.client_id=a.client_id WHERE a.authorized=1 AND (e.approved_at IS NULL"
                                   " OR e.revoked_at IS NOT NULL)").fetchall():
            self.db.execute("UPDATE client_enrollment SET approved_at=?, approved_by=?, revoked_at=NULL WHERE client_id=?",
                            (row["last_requested"], label, row["client_id"]))
            self._audit(row["client_id"], action, "migration", "no verification method recorded")
        # A client 1.0.2 approved that is now authorized=0 without revoked_at was revoked by 1.0.1
        # during a rollback: it stays revoked (never shown as a fresh pending request).
        for row in self.db.execute("SELECT a.client_id FROM client_authorizations a JOIN client_enrollment e ON"
                                   " e.client_id=a.client_id WHERE a.authorized=0 AND e.approved_at IS NOT NULL"
                                   " AND e.revoked_at IS NULL").fetchall():
            self.db.execute("UPDATE client_enrollment SET revoked_at=? WHERE client_id=?", (_now(), row["client_id"]))
            self._audit(row["client_id"], "rollback_revocation_kept", "migration", "revoked under 1.0.1 during rollback")

    def close(self):
        self.db.close()

    @contextlib.contextmanager
    def _tx(self):
        """One atomic multi-statement change (the connection is in autocommit mode). Ledger calls are
        serialised on VeritasRuntime's single worker thread, so transactions never nest."""
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        self.db.execute("COMMIT")

    def meta(self, key, value=None):
        if value is not None:
            self.db.execute("INSERT OR REPLACE INTO meta(k,v) VALUES(?,?)", (key, str(value)))
            return value
        row = self.db.execute("SELECT v FROM meta WHERE k=?", (key,)).fetchone()
        return row["v"] if row else None

    # ------------------------------------------------------------------ client enrollment
    # client_authorizations keeps its exact 1.0.1 shape and meaning (authorized 0/1): 1.0.1, the
    # rollback target, inserts into it positionally and evaluates bool(authorized). Revocation is
    # authorized=0 with client_enrollment.revoked_at set; all other details live in client_enrollment.
    @staticmethod
    def _status(row):
        if row["authorized"] == 1:
            return "authorized"
        return "revoked" if row["revoked_at"] is not None else "pending"

    def _client_meta(self, client):
        client = client if isinstance(client, dict) else {}
        kind = client.get("kind") if client.get("kind") in CLIENT_KINDS else None
        origin = _txt(client.get("origin"), 80)
        if origin and not (origin.startswith("https://") or origin.startswith("http://")):
            origin = None
        return {"kind": kind, "origin": origin, "platform": _txt(client.get("platform"), 24),
                "app": _txt(client.get("app"), 24), "version": _txt(client.get("version"), 60)}

    def _audit(self, client_id, action, actor=None, detail=None, now=None):
        now = _now() if now is None else now
        self.db.execute("INSERT INTO client_audit(at,client_id,action,actor,detail) VALUES(?,?,?,?,?)",
                        (now, client_id, action, _txt(actor, 64), _txt(detail, 200)))
        # Bounded: the newest AUDIT_MAX rows are kept; enrollment history is low volume.
        self.db.execute("DELETE FROM client_audit WHERE rowid NOT IN (SELECT rowid FROM client_audit ORDER BY at DESC LIMIT ?)",
                        (AUDIT_MAX,))

    @staticmethod
    def _valid_id(client_id):
        # ASCII letters, digits, '-', '_' and '.' (every id 1.0.1 frontends generate, and any legacy
        # id with '_' or '.'), 4-64 characters. Never slashes, spaces, quotes or control characters.
        return isinstance(client_id, str) and 4 <= len(client_id) <= 64 and all(c in CLIENT_ID_CHARS for c in client_id)

    def client_status(self, client_id, user_id):
        """Read-only trust decision: never inserts or updates anything (safe for any caller).
        Returns 'authorized', 'pending', 'revoked', 'unknown', 'user_mismatch' or 'invalid'."""
        if not self._valid_id(client_id) or not isinstance(user_id, str) or not user_id:
            return "invalid"
        row = self.db.execute(ENROLL_JOIN + " WHERE a.client_id=?", (client_id,)).fetchone()
        if row is None:
            return "unknown"
        if row["user_id"] != user_id:
            return "user_mismatch"
        return self._status(row)

    def client_session_live(self, client_id, session, max_age=CLIENT_SESSION_LIVE_S, now=None):
        """Read-only: is `session` the page session this client is currently reporting VERITAS
        telemetry from (clients.session_id, refreshed by report_display heartbeats)?"""
        now = _now() if now is None else now
        if not isinstance(session, str) or not 4 <= len(session) <= 64:
            return False
        row = self.db.execute("SELECT session_id, last_seen FROM clients WHERE client_id=?", (client_id,)).fetchone()
        return (row is not None and row["session_id"] == session and row["last_seen"] is not None
                and now - row["last_seen"] <= max_age)

    def request_enrollment(self, client_id, user_id, client=None, now=None):
        """The only path that records an enrollment request (horus_background.enrollment_status).
        Bounded globally (PENDING_MAX) and per HA user (PENDING_PER_USER): at a cap the request is
        refused, never evicting anyone. Never authorizes."""
        now = _now() if now is None else now
        status = self.client_status(client_id, user_id)
        if status == "invalid":
            return "invalid"
        meta = self._client_meta(client)
        if status == "unknown":
            with self._tx():                               # cap check and insert are one atomic step
                return self._new_request(client_id, user_id, meta, now)
        if status == "user_mismatch":
            return "user_mismatch"          # a different HA user can never inherit or refresh an enrollment
        row = self.db.execute("SELECT last_requested FROM client_authorizations WHERE client_id=?", (client_id,)).fetchone()
        if now - (row["last_requested"] or 0) >= REQUEST_TOUCH_S:
            # Throttled write: keeps last-seen useful without a database write per call.
            with self._tx():
                self.db.execute("UPDATE client_authorizations SET last_requested=? WHERE client_id=?", (now, client_id))
                self.db.execute("INSERT OR IGNORE INTO client_enrollment(client_id, first_requested, request_count)"
                                " VALUES(?,?,0)", (client_id, now))
                self.db.execute(
                    "UPDATE client_enrollment SET request_count=COALESCE(request_count,0)+1, kind=COALESCE(?,kind),"
                    " origin=COALESCE(?,origin), platform=COALESCE(?,platform), app=COALESCE(?,app), version=COALESCE(?,version)"
                    " WHERE client_id=?", (meta["kind"], meta["origin"], meta["platform"], meta["app"], meta["version"], client_id))
        return status

    def _new_request(self, client_id, user_id, meta, now):
        pending = ("SELECT COUNT(*) FROM client_authorizations a LEFT JOIN client_enrollment e ON e.client_id=a.client_id"
                   " WHERE a.authorized=0 AND e.revoked_at IS NULL")
        total = self.db.execute(pending).fetchone()[0]
        mine = self.db.execute(pending + " AND a.user_id=?", (user_id,)).fetchone()[0]
        if total >= PENDING_MAX or mine >= PENDING_PER_USER:
            # Refused: nothing stored, nothing evicted, never trusted. The device is told "refused"
            # (it keeps re-asking on its bounded schedule) and the administrator sees the refusal
            # (get_client_requests "refused"). Bookkeeping is throttled per client.
            last = self.refused_requests()["last"] or {}
            if last.get("client_id") != client_id or not isinstance(last.get("at"), (int, float)) \
                    or not 0 <= now - last["at"] < REQUEST_TOUCH_S:
                self.db.execute("INSERT INTO meta(k,v) VALUES('refused_requests','1') ON CONFLICT(k) DO UPDATE SET"
                                " v=CAST(CAST(v AS INTEGER)+1 AS TEXT)")
                self.db.execute("INSERT OR REPLACE INTO meta(k,v) VALUES('last_refused', ?)",
                                (json.dumps({"client_id": client_id, "user_id": user_id, "at": now,
                                             "reason": "global_cap" if total >= PENDING_MAX else "user_cap"}),))
            return "refused"
        self.db.execute("INSERT INTO client_authorizations(client_id,user_id,authorized,last_requested) VALUES(?,?,0,?)",
                        (client_id, user_id, now))
        self.db.execute("INSERT OR REPLACE INTO client_enrollment(client_id,first_requested,request_count,kind,origin,"
                        "platform,app,version) VALUES(?,?,1,?,?,?,?,?)",
                        (client_id, now, meta["kind"], meta["origin"], meta["platform"], meta["app"], meta["version"]))
        self._audit(client_id, "requested", user_id, meta["origin"], now)
        return "pending"

    def client_authorized(self, client_id, user_id, now=None):
        """Backward-compatible boolean gate used by report_display. Read-only (review R2):
        an unknown client calling report_display no longer creates a pending row."""
        return self.client_status(client_id, user_id) == "authorized"

    def authorize_client(self, client_id, user_id=None, allow=True, now=None, actor=None, method=None, claimed=None):
        """Administrator decision. Approval requires an existing enrollment request from that client
        and binds to *that request's* HA user (device ownership is verified by the administrator, never
        inferred). allow=False revokes. `actor` is the authenticated identity; `claimed` is an optional
        human label (e.g. the DBM ingress user) recorded separately in the audit detail."""
        now = _now() if now is None else now
        if not self._valid_id(client_id):
            raise ValueError("client_id required")
        if not isinstance(allow, bool):              # never a revocation (or approval) by type coercion
            raise ValueError("allow must be true or false")
        row = self.db.execute(ENROLL_JOIN + " WHERE a.client_id=?", (client_id,)).fetchone()
        if row is None:
            raise ValueError("No enrollment request from this client")
        if user_id is not None and user_id != row["user_id"]:
            raise ValueError("Client belongs to a different Home Assistant user")
        if allow is True and method not in ("on_device", "attested"):
            raise ValueError("Verification method required")
        label = "".join(c for c in str(claimed) if c.isprintable())[:40] if claimed else None
        with self._tx():                                  # every check above runs before any write
            self.db.execute("INSERT OR IGNORE INTO client_enrollment(client_id, first_requested, request_count) VALUES(?,?,0)",
                            (client_id, row["last_requested"]))
            self._decide(client_id, allow, now, actor, method, label)
        return {"client_id": client_id, "authorized": allow is True}

    def _decide(self, client_id, allow, now, actor, method, label):
        if allow is True:
            self.db.execute("UPDATE client_authorizations SET authorized=1 WHERE client_id=?", (client_id,))
            self.db.execute("UPDATE client_enrollment SET approved_at=?, approved_by=?, revoked_at=NULL WHERE client_id=?",
                            (now, _txt(actor, 64), client_id))
            self._audit(client_id, "approved", actor, method + ("; claimed_by=" + label if label else ""), now)
        else:
            self.db.execute("UPDATE client_authorizations SET authorized=0 WHERE client_id=?", (client_id,))
            self.db.execute("UPDATE client_enrollment SET revoked_at=? WHERE client_id=?", (now, client_id))
            self._audit(client_id, "revoked", actor, "claimed_by=" + label if label else None, now)

    def forget_client(self, client_id, actor=None, now=None):
        """Remove a pending or revoked request (stale/duplicate cleanup). Approved clients must be revoked first."""
        row = self.db.execute("SELECT authorized FROM client_authorizations WHERE client_id=?", (client_id,)).fetchone()
        if row is None:
            raise ValueError("Unknown client")
        if row["authorized"] == 1:
            raise ValueError("Revoke an approved client before removing it")
        with self._tx():
            self.db.execute("DELETE FROM client_authorizations WHERE client_id=?", (client_id,))
            self.db.execute("DELETE FROM client_enrollment WHERE client_id=?", (client_id,))
            self._audit(client_id, "removed", actor, None, now)
        return {"client_id": client_id, "removed": True}

    def mark_report_ok(self, client_id, now=None):
        now = _now() if now is None else now
        # Throttled like last_requested: at most one write per client per REQUEST_TOUCH_S.
        self.db.execute("UPDATE client_enrollment SET last_report_ok=? WHERE client_id=? AND (last_report_ok IS NULL OR"
                        " ? - last_report_ok >= ? OR last_report_ok > ?) AND client_id IN"
                        " (SELECT client_id FROM client_authorizations WHERE authorized=1)",
                        (now, client_id, now, REQUEST_TOUCH_S, now))

    def client_requests(self, now=None):
        """Enrollment view for administrators: requests, decisions, freshness and likely duplicates."""
        now = _now() if now is None else now
        rows = [dict(r) for r in self.db.execute(
            ENROLL_JOIN.replace(" FROM ", ", c.last_seen AS telemetry_last_seen FROM ", 1)
            + " LEFT JOIN clients c ON c.client_id=a.client_id"
            # Approved clients first, so a trusted device never drops out of the administrator's view.
            " ORDER BY a.authorized DESC, a.last_requested DESC LIMIT 200")]
        for r in rows:
            prefix = r["client_id"].split("-", 1)[0]
            r["kind"] = r.get("kind") or (prefix if prefix in CLIENT_KINDS else "other")
        out = []
        for r in rows:
            status = self._status(r)
            last = max(x for x in (r.get("last_requested"), r.get("last_report_ok"), r.get("telemetry_last_seen"), 0) if x is not None)
            peers = [o["client_id"] for o in rows if o["client_id"] != r["client_id"] and o["user_id"] == r["user_id"]
                     and o["kind"] == r["kind"] and r["kind"] != "other"]
            out.append({"client_id": r["client_id"], "user_id": r["user_id"], "authorized": r["authorized"], "status": status,
                        "kind": r["kind"], "origin": r.get("origin"),
                        "platform": r.get("platform"), "app": r.get("app"), "version": r.get("version"),
                        "first_requested": r.get("first_requested"), "last_requested": r.get("last_requested"),
                        "request_count": r.get("request_count"), "approved_at": r.get("approved_at"),
                        "approved_by": r.get("approved_by"), "revoked_at": r.get("revoked_at"),
                        "last_report_ok": r.get("last_report_ok"),
                        "stale": bool(last) and now - last > CLIENT_ENROLL_STALE_S,
                        "possible_duplicates": peers})
        return out

    def refused_requests(self):
        rows = {r["k"]: r["v"] for r in self.db.execute("SELECT k, v FROM meta WHERE k IN ('refused_requests','last_refused')")}
        try:
            last = json.loads(rows["last_refused"]) if "last_refused" in rows else None
        except ValueError:
            last = None
        return {"count": int(rows.get("refused_requests") or 0), "last": last,
                "limits": {"global": PENDING_MAX, "per_user": PENDING_PER_USER}}

    def client_audit(self, limit=100):
        limit = max(1, min(int(limit or 100), AUDIT_MAX))
        return [dict(r) for r in self.db.execute("SELECT at,client_id,action,actor,detail FROM client_audit ORDER BY at DESC LIMIT ?", (limit,))]

    # ------------------------------------------------------------------ stage 2/3
    def record_event(self, event_id, *, source, kind="motion", camera_key=None, entity=None, camera_name=None,
                     source_at=None, ha_received_at=None, notified_at=None, horus_at=None, horus_outcome=None,
                     horus_reason=None, synthetic=False, now=None):
        """Insert or update one motion event. A repeated event_id counts a duplicate and
        never overwrites the first receipt (so delayed duplicates stay observable)."""
        now = _now() if now is None else now
        if not event_id or source not in SOURCES:
            raise ValueError("event_id and a known source are required")
        event_id = _txt(event_id, 80)
        row = self.db.execute("SELECT * FROM events WHERE event_id=?", (event_id,)).fetchone()
        if row is None:
            self.db.execute(
                "INSERT INTO events(event_id,short_id,kind,source,camera_key,entity,camera_name,synthetic,source_at,"
                "ha_received_at,notified_at,horus_at,horus_outcome,horus_reason,created_at,updated_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (event_id, short(event_id), kind, source, _txt(camera_key, 40), _txt(entity, 120), _txt(camera_name, 60),
                 int(bool(synthetic)), _clean_ts(source_at, now), _clean_ts(ha_received_at, now), _clean_ts(notified_at, now),
                 _clean_ts(horus_at, now), _txt(horus_outcome, 30), _txt(horus_reason, 80), now, now))
            return "inserted"
        if horus_outcome == "duplicate":
            self.db.execute("UPDATE events SET duplicates=duplicates+1, updated_at=? WHERE event_id=?", (now, event_id))
            return "duplicate"
        updates = {k: v for k, v in (("horus_at", _clean_ts(horus_at, now)), ("horus_outcome", _txt(horus_outcome, 30)),
                                     ("horus_reason", _txt(horus_reason, 80))) if v is not None}
        if updates:
            sets = ", ".join(f"{k}=?" for k in updates)
            self.db.execute(f"UPDATE events SET {sets}, updated_at=? WHERE event_id=?", (*updates.values(), now, event_id))
        return "updated"

    def record_context(self, name, value, at=None):
        at = _now() if at is None else at
        self.db.execute("INSERT OR REPLACE INTO context(at,name,value) VALUES(?,?,?)", (at, _txt(name, 40), _txt(value, 60)))

    def context_at(self, name, at):
        row = self.db.execute("SELECT value FROM context WHERE name=? AND at<=? ORDER BY at DESC LIMIT 1", (name, at)).fetchone()
        return row["value"] if row else None

    def context_values(self, name, start, end):
        values = {self.context_at(name, start)}
        values |= {r["value"] for r in self.db.execute("SELECT value FROM context WHERE name=? AND at>? AND at<=?", (name, start, end))}
        return {v for v in values if v is not None}

    # ------------------------------------------------------------------ stage 4
    def record_client(self, client, now=None):
        """client: {id, kind, layout, session, version, visible, home, connected}"""
        now = _now() if now is None else now
        cid = _txt(client.get("id"), 64)
        if not cid:
            raise ValueError("client id required")
        kind = client.get("kind") if client.get("kind") in CLIENT_KINDS else "other"
        visible, home = int(client.get("visible") is True), int(client.get("home") is True)
        session = _txt(client.get("session"), 40)
        if session:
            # A second tab is a distinct display session, not evidence that the first tab reloaded.
            self.db.execute("INSERT INTO client_sessions(client_id,session_id,last_seen) VALUES(?,?,?)"
                            " ON CONFLICT(client_id,session_id) DO UPDATE SET last_seen=excluded.last_seen", (cid,session,now))
            self.db.execute("UPDATE displays SET outcome='interrupted', reason='session_stale', ended_at=COALESCE(ended_at,?),updated_at=?"
                            " WHERE client_id=? AND outcome='open' AND session_id IN (SELECT session_id FROM client_sessions WHERE client_id=? AND last_seen<?)",
                            (now,now,cid,cid,now-CLIENT_STALE_S))
        self.db.execute(
            "INSERT INTO clients(client_id,kind,layout,session_id,version,first_seen,last_seen,visible,home,connected)"
            " VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(client_id) DO UPDATE SET kind=excluded.kind, layout=excluded.layout,"
            " session_id=excluded.session_id, version=excluded.version, last_seen=excluded.last_seen, visible=excluded.visible,"
            " home=excluded.home, connected=excluded.connected",
            (cid, kind, _txt(client.get("layout"), 20), session, _txt(client.get("version"), 60), now, now, visible, home,
             int(client.get("connected") is not False)))
        self.db.execute("INSERT OR REPLACE INTO client_beats(client_id,at,visible,home) VALUES(?,?,?,?)",
                        (cid, round(now, 1), visible, home))
        return cid

    def record_display(self, cid, session, kind_of_client, rec, now=None, synthetic=False):
        """Upsert one display episode reported by a client (open, then closed)."""
        now = _now() if now is None else now
        did = _txt(rec.get("id"), 80)
        target = _txt(rec.get("target"), 40)
        kind = rec.get("kind") if rec.get("kind") in ("motion", "gallery", "default", "tile") else None
        outcome = rec.get("outcome") if rec.get("outcome") in DISPLAY_OUTCOMES else None
        if not did or not target or kind is None or outcome is None:
            raise ValueError("display record needs id, target, kind and a known outcome")
        camera = target.split(":", 1)[1] if ":" in target else None
        vals = dict(event_id=_txt(rec.get("event_id"), 80), client_id=cid, session_id=_txt(session, 40),
                    client_kind=kind_of_client, target=target, kind=kind, camera_key=_txt(camera, 40),
                    requested_at=_clean_ts(rec.get("requested_at"), now), first_frame_at=_clean_ts(rec.get("first_frame_at"), now),
                    ended_at=_clean_ts(rec.get("ended_at"), now), previous_bg=_txt(rec.get("previous"), 40),
                    next_bg=_txt(rec.get("next"), 40), outcome=outcome, reason=_txt(rec.get("reason"), 80),
                    frames=int(rec["frames"]) if _finite(rec.get("frames")) else None, synthetic=int(bool(synthetic or rec.get("synthetic"))),
                    updated_at=now, first_frame_received_at=now if rec.get("first_frame_at") is not None else None)
        # Inherit synthetic provenance from the authoritative event, not the browser.
        event = self.db.execute("SELECT synthetic FROM events WHERE event_id=?", (vals["event_id"],)).fetchone()
        if event and event["synthetic"]:
            vals["synthetic"] = 1
        if outcome == "confirmed" and (vals["first_frame_at"] is None or
                (vals["requested_at"] is not None and vals["first_frame_at"] < vals["requested_at"] and kind != "tile")):
            raise ValueError("confirmed display requires advancing-frame evidence")
        existing = self.db.execute("SELECT outcome, client_id, session_id, first_frame_received_at FROM displays WHERE display_id=?", (did,)).fetchone()
        if existing is None:
            cols = ",".join(vals)
            self.db.execute(f"INSERT INTO displays(display_id,{cols}) VALUES(?,{','.join('?' * len(vals))})", (did, *vals.values()))
        else:
            if existing["client_id"] != cid or existing["session_id"] != vals["session_id"]:
                raise ValueError("display id belongs to another session")
            # A closed record is final; later duplicates of it are ignored.
            if existing["outcome"] != "open":
                return "final"
            if existing["first_frame_received_at"] is not None:
                vals["first_frame_received_at"] = existing["first_frame_received_at"]
            keep = {k: v for k, v in vals.items() if v is not None}
            self.db.execute(f"UPDATE displays SET {', '.join(f'{k}=?' for k in keep)} WHERE display_id=?", (*keep.values(), did))
        return did

    # ------------------------------------------------------------------ stage 1
    def record_source(self, source, source_id, camera_key, at, camera_name=None, detail=None, now=None):
        now = _now() if now is None else now
        at = _clean_ts(at, now)
        if source not in SOURCES or not source_id or at is None:
            return False
        self.db.execute("INSERT OR IGNORE INTO source_events(source,source_id,camera_key,camera_name,at,detail,fetched_at)"
                        " VALUES(?,?,?,?,?,?,?)", (source, _txt(source_id, 80), _txt(camera_key, 40), _txt(camera_name, 60), at,
                                                   _txt(detail, 60), now))
        return True

    # ------------------------------------------------------------------ queries
    def _filters(self, start, end, camera=None, client=None, source=None, synthetic=None):
        where, args = ["COALESCE(e.ha_received_at, e.created_at) BETWEEN ? AND ?"], [start, end]
        if camera:
            where.append("e.camera_key=?"); args.append(camera)
        if source:
            where.append("e.source=?"); args.append(source)
        if synthetic is not None:
            where.append("e.synthetic=?"); args.append(int(bool(synthetic)))
        if client:
            where.append("EXISTS(SELECT 1 FROM displays d WHERE d.event_id=e.event_id AND d.client_id=?)"); args.append(client)
        return " AND ".join(where), args

    def displays_for(self, event_id):
        # Exact id; a 12-character report (legacy short id) matches by prefix only.
        rows = self.db.execute("SELECT * FROM displays WHERE event_id=? OR (synthetic=1 AND length(event_id)=12 AND event_id=?)"
                               " ORDER BY requested_at", (event_id, short(event_id))).fetchall()
        return [dict(r) for r in rows]

    def history(self, start, end, camera=None, client=None, source=None, synthetic=None, offset=0, limit=100,
                include_backgrounds=True):
        """Chronological ledger rows (motion events joined with their display records), plus
        gallery/default background records when requested. Bounded pagination."""
        limit = max(1, min(int(limit), PAGE_MAX))
        offset = max(0, int(offset))
        where, args = self._filters(start, end, camera, client, source, synthetic)
        total = self.db.execute(f"SELECT COUNT(*) FROM events e WHERE {where}", args).fetchone()[0]
        rows = self.db.execute(f"SELECT e.* FROM events e WHERE {where} ORDER BY COALESCE(e.ha_received_at,e.created_at)"
                               f" LIMIT ? OFFSET ?", (*args, limit, offset)).fetchall()
        out = [self.entry(dict(r)) for r in rows]
        backgrounds = []
        if include_backgrounds:
            bw, ba = ["requested_at BETWEEN ? AND ?", "kind IN ('gallery','default')"], [start, end]
            if client:
                bw.append("client_id=?"); ba.append(client)
            if synthetic is not None:
                bw.append("synthetic=?"); ba.append(int(bool(synthetic)))
            backgrounds = [dict(r) for r in self.db.execute(
                f"SELECT * FROM displays WHERE {' AND '.join(bw)} ORDER BY requested_at LIMIT ?", (*ba, PAGE_MAX))]
        return {"start": start, "end": end, "total": total, "offset": offset, "limit": limit,
                "next_offset": offset + len(out) if offset + len(out) < total else None,
                "events": out, "backgrounds": backgrounds}

    def entry(self, e):
        """One ledger entry with every field the owner contract lists."""
        displays = self.displays_for(e["event_id"])
        motion = [d for d in displays if d["kind"] == "motion"]
        best = next((d for d in motion if d["outcome"] in ("confirmed", "open") and d["first_frame_at"] is not None), motion[0] if motion else None)
        source_at = e["source_at"]
        src = self.db.execute("SELECT * FROM source_events WHERE matched_event_id=? LIMIT 1", (e["event_id"],)).fetchone()
        if src is not None:
            source_at = src["at"]
        first = best["first_frame_at"] if best else None
        duration = (best["ended_at"] - first) if best and first and best["ended_at"] else None
        e2e_from = source_at if source_at else e["ha_received_at"]
        return {
            "event_id": e["event_id"], "camera_key": e["camera_key"], "camera_name": e["camera_name"], "entity": e["entity"],
            "event_source": e["source"], "synthetic": bool(e["synthetic"]),
            "source_motion_at": source_at, "ha_received_at": e["ha_received_at"], "horus_processed_at": e["horus_at"],
            "horus_outcome": e["horus_outcome"], "suppression_reason": e["horus_reason"], "duplicates": e["duplicates"],
            "background_transition_at": best["requested_at"] if best else None,
            "first_advancing_frame_at": first, "playback_duration_s": round(duration, 3) if duration else None,
            "previous_background": best["previous_bg"] if best else None,
            "subsequent_background": best["next_bg"] if best else None,
            "client_device": best["client_id"] if best else None, "client_kind": best["client_kind"] if best else None,
            "final_outcome": self.final_outcome(e, displays),
            "end_to_end_latency_s": round(first - e2e_from, 3) if e["synthetic"] and first and e2e_from else None,
            "display_latency_s": round(first - e["ha_received_at"], 3) if e["synthetic"] and first and e["ha_received_at"] else None,
            "client_transition_latency_s": round(first - best["requested_at"], 3) if first and best and best["requested_at"] and first >= best["requested_at"] else None,
            "cross_clock_latency_status": "synthetic_shared_clock" if e["synthetic"] else "unverified_clock",
            "display_latency_upper_bound_s": round(best["first_frame_received_at"] - e["ha_received_at"], 3) if best and best["first_frame_received_at"] and e["ha_received_at"] and best["first_frame_received_at"] >= e["ha_received_at"] else None,
            "source_reconciliation": e["source_status"] or ("matched" if src is not None else "pending"),
            "source_ref": e["source_ref"] or (src["source_id"] if src is not None else None),
            "displays": [{k: d[k] for k in ("client_id", "client_kind", "target", "kind", "requested_at", "first_frame_at", "ended_at",
                                            "previous_bg", "next_bg", "outcome", "reason")} for d in displays],
        }

    @staticmethod
    def final_outcome(e, displays):
        if e["horus_outcome"] is None:
            return "unprocessed"
        if e["horus_outcome"] in ("ineligible", "duplicate", "stale", "quiet_period", "suppressed"):
            return "suppressed"
        if e["horus_outcome"] == "invalid":
            return "rejected"
        if e["source"] == "reolink" and e["horus_reason"] == "default_background_source":
            return "source_only"
        motion = [d for d in displays if d["kind"] in ("motion", "tile")]
        if any(d["outcome"] in ("confirmed", "open") and d["first_frame_at"] is not None for d in motion if d["kind"] == "motion"):
            return "displayed"
        if any(d["outcome"] == "frozen" for d in motion):
            return "frozen"
        if any(d["outcome"] in ("failed", "not_visible") for d in motion):
            return "failed"
        if any(d["outcome"] == "suppressed" for d in motion):
            return "suppressed_on_client"
        if any(d["outcome"] == "confirmed" for d in motion):
            return "tile_only"
        if any(d["outcome"] == "open" for d in motion):
            return "in_progress"
        return "no_display_report"

    # ------------------------------------------------------------------ summary
    def summary(self, start, end, camera=None, client=None):
        where, args = self._filters(start, end, camera, client)
        events = [dict(r) for r in self.db.execute(f"SELECT e.* FROM events e WHERE {where}", args)]
        entries = [self.entry(e) for e in events]
        by = lambda key: sum(1 for x in entries if x["final_outcome"] == key)
        srcw, srca = ["at BETWEEN ? AND ?"], [start, end]
        if camera:
            srcw.append("camera_key=?"); srca.append(camera)
        src_counts = {r["source"]: r["n"] for r in self.db.execute(
            f"SELECT source, COUNT(*) n FROM source_events WHERE {' AND '.join(srcw)} GROUP BY source", srca)}
        latency = {s: latency_stats([x["display_latency_s"] for x in entries if x["event_source"] == s and not x["synthetic"]]) for s in SOURCES}
        latency["all"] = latency_stats([x["display_latency_s"] for x in entries if not x["synthetic"]])
        latency["client_transition"] = latency_stats([x["client_transition_latency_s"] for x in entries if not x["synthetic"]])
        run = self.last_run()
        bgw, bga = ["requested_at BETWEEN ? AND ?"], [start, end]
        if client:
            bgw.append("client_id=?"); bga.append(client)
        bg = {r["kind"]: r["n"] for r in self.db.execute(
            f"SELECT kind, COUNT(*) n FROM displays WHERE {' AND '.join(bgw)} AND kind IN ('gallery','default') GROUP BY kind", bga)}
        return {"start": start, "end": end, "camera": camera, "client": client,
                "source_events": src_counts, "ha_received": len(entries),
                "real_events": sum(1 for x in entries if not x["synthetic"]),
                "synthetic_events": sum(1 for x in entries if x["synthetic"]),
                "promotions_confirmed": by("displayed"), "failed": by("failed") + by("frozen"),
                "frozen": by("frozen"), "suppressed": by("suppressed") + by("suppressed_on_client"),
                "unprocessed": by("unprocessed"), "no_display_report": by("no_display_report"),
                "tile_only": by("tile_only"), "in_progress": by("in_progress"),
                "missing_from_ha": self.db.execute("SELECT COUNT(*) FROM source_events WHERE at BETWEEN ? AND ? AND matched_event_id IS NULL"
                                                   + (" AND camera_key=?" if camera else ""), [start, end] + ([camera] if camera else [])).fetchone()[0],
                "gallery_transitions": bg.get("gallery", 0), "default_restorations": bg.get("default", 0),
                "latency": latency, "last_reconciliation": run, "clients": self.clients(end)}

    def clients(self, now=None):
        now = _now() if now is None else now
        return [{"client_id": r["client_id"], "kind": r["kind"], "layout": r["layout"], "version": r["version"],
                 "last_seen": r["last_seen"], "age_s": round(now - r["last_seen"], 1) if r["last_seen"] else None,
                 "visible": bool(r["visible"]), "home": bool(r["home"]),
                 "telemetry": "fresh" if r["last_seen"] and now - r["last_seen"] <= CLIENT_STALE_S else "stale"}
                for r in self.db.execute("SELECT * FROM clients ORDER BY kind, client_id")]

    def client_active_at(self, cid, at, after=DISPLAY_GRACE_S + 60):
        """Active for one event: visible on Home just before it AND still reporting visible on Home
        after it. A client that went quiet (asleep, disconnected, reloading) is never judged."""
        before = self.db.execute("SELECT 1 FROM client_beats WHERE client_id=? AND at BETWEEN ? AND ? AND visible=1 AND home=1 LIMIT 1",
                                 (cid, at - 90, at)).fetchone()
        later = self.db.execute("SELECT 1 FROM client_beats WHERE client_id=? AND at BETWEEN ? AND ? AND visible=1 AND home=1 LIMIT 1",
                                (cid, at, at + after)).fetchone()
        return before is not None and later is not None

    def client_active(self, cid, start, end):
        """Active = visible on Home with a heartbeat inside (or within 2 min of) the window."""
        rows = self.db.execute("SELECT at, visible, home FROM client_beats WHERE client_id=? AND at BETWEEN ? AND ? ORDER BY at",
                               (cid, start - 120, end + 120)).fetchall()
        return any(r["visible"] and r["home"] for r in rows)

    def last_run(self):
        r = self.db.execute("SELECT * FROM runs ORDER BY run_id DESC LIMIT 1").fetchone()
        if r is None:
            return None
        return {"run_id": r["run_id"], "started": r["started"], "finished": r["finished"], "window_start": r["window_start"],
                "window_end": r["window_end"], "trigger": r["trigger"], "status": r["status"],
                "coverage": json.loads(r["coverage"] or "{}"), "counts": json.loads(r["counts"] or "{}")}

    def run_detail(self, run_id=None):
        r = (self.db.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone() if run_id
             else self.db.execute("SELECT * FROM runs ORDER BY run_id DESC LIMIT 1").fetchone())
        if r is None:
            return None
        d = self.last_run() if run_id is None else None
        d = d or {"run_id": r["run_id"], "started": r["started"], "finished": r["finished"], "window_start": r["window_start"],
                  "window_end": r["window_end"], "trigger": r["trigger"], "status": r["status"],
                  "coverage": json.loads(r["coverage"] or "{}"), "counts": json.loads(r["counts"] or "{}")}
        d["findings"] = json.loads(r["findings"] or "[]")
        d["incidents"] = self.incidents()
        return d

    def incidents(self, status=None):
        q = "SELECT * FROM incidents" + (" WHERE status=?" if status else "") + " ORDER BY last_seen DESC LIMIT 200"
        return [dict(r) for r in self.db.execute(q, (status,) if status else ())]

    # ------------------------------------------------------------------ retention
    def purge(self, now=None):
        now = _now() if now is None else now
        cut = now - RETENTION_S
        n = 0
        for sql in ("DELETE FROM events WHERE COALESCE(ha_received_at, created_at) < ?",
                    "DELETE FROM displays WHERE COALESCE(requested_at, updated_at) < ?",
                    "DELETE FROM source_events WHERE at < ?", "DELETE FROM client_beats WHERE at < ?",
                    "DELETE FROM context WHERE at < ?", "DELETE FROM runs WHERE started < ?",
                    "DELETE FROM client_sessions WHERE last_seen < ?",
                    "DELETE FROM incidents WHERE status='recovered' AND last_seen < ?"):
            n += self.db.execute(sql, (cut,)).rowcount
        # Keep the latest context value of each name so the state at the window edge stays known.
        return n

    # ------------------------------------------------------------------ export
    def export(self, start, end, fmt="json", **filters):
        rows, offset = [], 0
        while True:
            page = self.history(start, end, offset=offset, limit=PAGE_MAX, include_backgrounds=offset == 0, **filters)
            rows.extend(page["events"])
            if offset == 0:
                backgrounds = page["backgrounds"]
            if page["next_offset"] is None:
                break
            offset = page["next_offset"]
        if fmt == "json":
            return json.dumps({"start": start, "end": end, "events": rows, "backgrounds": backgrounds}, indent=1, sort_keys=True)
        buf = io.StringIO()
        cols = ["event_id", "camera_name", "camera_key", "entity", "event_source", "synthetic", "source_motion_at", "ha_received_at",
                "horus_processed_at", "horus_outcome", "suppression_reason", "background_transition_at", "first_advancing_frame_at",
                "playback_duration_s", "previous_background", "subsequent_background", "client_device", "client_kind",
                "final_outcome", "end_to_end_latency_s", "display_latency_s", "source_reconciliation", "source_ref"]
        w = csv.writer(buf)
        w.writerow(cols)
        for r in rows:
            w.writerow([r.get(c) for c in cols])
        return buf.getvalue()


# ====================================================================== reconciliation
def _finding(kind, severity, detail, *, camera=None, event_id=None, client=None, at=None):
    return {"kind": kind, "severity": severity, "camera_key": camera, "event_id": event_id, "client_id": client,
            "at": at, "detail": detail}


def fingerprint(f):
    # Recurring problems share a fingerprint (kind + camera + client), not an event id.
    return hashlib.sha1(f"{f['kind']}|{f.get('camera_key')}|{f.get('client_id')}".encode()).hexdigest()[:16]


def reconcile(ledger, window_start, window_end, sources, now=None, trigger="hourly", heartbeat_sources=("kiosk",)):
    """Reconcile one window.

    sources: {"blink": SourceResult, "heru": SourceResult, "reolink": SourceResult} where a
    SourceResult is {"status": ok|unavailable|error|rate_limited|deferred|not_configured,
    "detail": str, "events": [{"source_id","camera_key","camera_name","at","detail"}],
    "covered_until": epoch|None}.
    Overall status is "reconciled" only when Blink's independent history is available
    *and* display telemetry from an active kiosk exists; it is never "reconciled" from
    Home Assistant data alone.
    """
    now = _now() if now is None else now
    db = ledger.db
    findings = []
    coverage = {}
    for name in SOURCES:
        res = sources.get(name) or {"status": "not_configured", "detail": "no adapter result", "events": []}
        stored = 0
        for ev in res.get("events") or ():
            stored += ledger.record_source(name, ev.get("source_id"), ev.get("camera_key"), ev.get("at"),
                                          ev.get("camera_name"), ev.get("detail"), now)
        coverage[name] = {"status": res.get("status"), "detail": _txt(res.get("detail"), 160), "fetched": len(res.get("events") or ()),
                          "new": stored, "covered_until": res.get("covered_until")}
        if res.get("status") != "ok":
            sev = "info" if res.get("status") == "not_configured" else "amber"
            findings.append(_finding("source_history_unavailable", sev, f"{name}: {res.get('status')} — {res.get('detail')}", camera=name))

    # ---- stage 1 <-> 2: bounded timestamp matching per camera (each event used once)
    unmatched_src = db.execute("SELECT * FROM source_events WHERE matched_event_id IS NULL AND at BETWEEN ? AND ? ORDER BY at",
                               (window_start - MATCH_S, window_end)).fetchall()
    for s in unmatched_src:
        if (s["camera_key"] or "").startswith("unmapped:"):
            continue
        cand = db.execute(
            "SELECT event_id, COALESCE(source_at, ha_received_at) t FROM events WHERE source=? AND camera_key=? AND kind='motion'"
            " AND source_ref IS NULL AND COALESCE(source_at, ha_received_at) BETWEEN ? AND ? ORDER BY ABS(COALESCE(source_at, ha_received_at)-?) LIMIT 1",
            (s["source"], s["camera_key"], s["at"] - MATCH_S, s["at"] + MATCH_S, s["at"])).fetchone()
        if cand is not None:
            db.execute("UPDATE source_events SET matched_event_id=? WHERE source=? AND source_id=?", (cand["event_id"], s["source"], s["source_id"]))
            db.execute("UPDATE events SET source_ref=?, source_status='matched', updated_at=? WHERE event_id=?",
                       (s["source_id"], now, cand["event_id"]))
        elif window_start <= s["at"] <= min(window_end, now - MATCH_S):
            findings.append(_finding("source_event_not_received", "red",
                                     f"{s['source']} recorded motion on {s['camera_name'] or s['camera_key']} that Home Assistant never received",
                                     camera=s["camera_key"], at=s["at"]))

    db.execute("UPDATE events SET source_status='synthetic_no_provider_record' WHERE synthetic=1 AND source_ref IS NULL AND kind='motion'"
               " AND COALESCE(ha_received_at, created_at) BETWEEN ? AND ?", (window_start, window_end))
    # Events whose source history was available for their time but which had no source record.
    for e in db.execute("SELECT * FROM events WHERE kind='motion' AND synthetic=0 AND source_ref IS NULL AND"
                        " COALESCE(ha_received_at, created_at) BETWEEN ? AND ?", (window_start, window_end)).fetchall():
        res = coverage.get(e["source"], {})
        if res.get("status") == "ok" and (res.get("covered_until") is None or (e["ha_received_at"] or 0) <= res["covered_until"]):
            # Allow for source processing lag: only judge events older than MATCH_S.
            if (e["ha_received_at"] or 0) < now - MATCH_S:
                db.execute("UPDATE events SET source_status='no_source_record', updated_at=? WHERE event_id=?", (now, e["event_id"]))
                findings.append(_finding("no_independent_source_record", "amber",
                                         f"HA received {e['source']} motion on {e['camera_name'] or e['camera_key']} with no matching provider record",
                                         camera=e["camera_key"], event_id=e["event_id"], at=e["ha_received_at"]))
        else:
            db.execute("UPDATE events SET source_status=?, updated_at=? WHERE event_id=?",
                       ("source_" + (res.get("status") or "unavailable"), now, e["event_id"]))

    # ---- stage 2 -> 3 -> 4
    kiosks = [r["client_id"] for r in db.execute("SELECT client_id FROM clients WHERE kind IN ('kiosk')")]
    active_kiosks_window = [c for c in kiosks if ledger.client_active(c, window_start, window_end)]
    events = db.execute("SELECT * FROM events WHERE kind='motion' AND COALESCE(ha_received_at, created_at) BETWEEN ? AND ?",
                        (window_start, window_end)).fetchall()
    counts = {"events": len(events), "real": 0, "synthetic": 0, "displayed": 0, "suppressed": 0, "failed": 0, "frozen": 0,
              "unprocessed": 0, "unverified": 0, "incorrect_camera": 0, "slow": 0, "pending": 0}
    latencies = []
    for e in events:
        counts["synthetic" if e["synthetic"] else "real"] += 1
        cam = e["camera_name"] or e["camera_key"]
        if e["horus_outcome"] is None:
            if (e["ha_received_at"] or now) < now - 30:
                counts["unprocessed"] += 1
                findings.append(_finding("received_not_processed", "red", f"{cam}: received by HA but never evaluated by HORUS",
                                         camera=e["camera_key"], event_id=e["event_id"], at=e["ha_received_at"]))
            continue
        if e["horus_outcome"] in ("ineligible", "duplicate", "stale", "quiet_period", "suppressed", "invalid"):
            reason = e["horus_reason"] or e["horus_outcome"]
            legit = reason in LEGIT or e["horus_outcome"] in LEGIT
            counts["suppressed"] += 1
            findings.append(_finding("suppression_legitimate" if legit else "suppression_unexplained", "gray" if legit else "amber",
                                     f"{cam}: {e['horus_outcome']} ({reason})", camera=e["camera_key"], event_id=e["event_id"],
                                     at=e["horus_at"]))
            continue
        if e["source"] == "reolink" and e["horus_reason"] == "default_background_source":
            continue  # Reolink is a source event; default playback is audited separately.
        displays = ledger.displays_for(e["event_id"])
        motion = [d for d in displays if d["kind"] == "motion"]
        # Incorrect camera: a display tied to this event that showed another camera.
        for d in motion:
            if d["camera_key"] and e["camera_key"] and d["camera_key"] != e["camera_key"] and e["source"] == "blink":
                counts["incorrect_camera"] += 1
                findings.append(_finding("incorrect_camera", "red", f"{cam}: client {d['client_id']} showed {d['target']}",
                                         camera=e["camera_key"], event_id=e["event_id"], client=d["client_id"], at=d["requested_at"]))
        for d in motion:
            if d["outcome"] == "frozen":
                counts["frozen"] += 1
                findings.append(_finding("frozen_background", "red", f"{cam}: background video froze on {d['client_id']} ({d['reason']})",
                                         camera=e["camera_key"], event_id=e["event_id"], client=d["client_id"], at=d["ended_at"]))
            elif d["outcome"] in ("failed", "not_visible"):
                counts["failed"] += 1
                findings.append(_finding("transition_failed", "red", f"{cam}: background promotion failed on {d['client_id']} ({d['reason']})",
                                         camera=e["camera_key"], event_id=e["event_id"], client=d["client_id"], at=d["requested_at"]))
            elif d["outcome"] == "suppressed":
                legit = d["reason"] in LEGIT
                findings.append(_finding("suppression_legitimate" if legit else "suppression_unexplained", "gray" if legit else "amber",
                                         f"{cam}: client {d['client_id']} did not promote ({d['reason']})", camera=e["camera_key"],
                                         event_id=e["event_id"], client=d["client_id"], at=d["requested_at"]))
            if e["synthetic"] and d["outcome"] == "confirmed" and d["first_frame_at"] and e["ha_received_at"]:
                lat = d["first_frame_at"] - e["ha_received_at"]
                latencies.append(lat)
                if lat > LATENCY_LIMIT_S.get(e["source"], 30.0):
                    counts["slow"] += 1
                    findings.append(_finding("excessive_latency", "amber", f"{cam}: first advancing frame {lat:.1f} s after receipt",
                                             camera=e["camera_key"], event_id=e["event_id"], client=d["client_id"], at=d["first_frame_at"]))
        confirmed = [d for d in motion if d["outcome"] in ("confirmed", "open") and d["first_frame_at"] is not None]
        if confirmed:
            counts["displayed"] += 1
            continue
        if any(d["outcome"] in ("frozen", "failed", "not_visible", "suppressed", "preempted", "interrupted") for d in motion):
            continue
        # Accepted but no motion display: was any kiosk active (Home, visible) during the episode?
        horus_at = e["horus_at"] or e["ha_received_at"] or 0
        active = [c for c in kiosks if ledger.client_active_at(c, horus_at)]
        grace = BLINK_DISPLAY_GRACE_S if e["source"] == "blink" else DISPLAY_GRACE_S
        if horus_at > now - grace:
            counts["pending"] += 1
            continue  # still inside its display window
        if active:
            counts["failed"] += 1
            findings.append(_finding("eligible_not_displayed", "red",
                                     f"{cam}: accepted by HORUS but never shown on active kiosk {', '.join(active)}",
                                     camera=e["camera_key"], event_id=e["event_id"], client=active[0], at=horus_at))
        else:
            counts["unverified"] += 1
            findings.append(_finding("display_unverified_no_active_client", "amber",
                                     f"{cam}: accepted; no kiosk was active on Home to show it (not a display failure)",
                                     camera=e["camera_key"], event_id=e["event_id"], at=horus_at))

    # ---- default background restoration
    for d in db.execute("SELECT * FROM displays WHERE kind='motion' AND ended_at BETWEEN ? AND ? AND outcome IN ('confirmed','frozen','failed')",
                        (window_start, min(window_end, now - RESTORE_GRACE_S))).fetchall():
        nxt = d["next_bg"] or ""
        if nxt.startswith("front") or nxt.startswith("default"):
            ok = db.execute("SELECT 1 FROM displays WHERE client_id=? AND session_id IS ? AND kind='default' AND requested_at BETWEEN ? AND ?"
                            " AND outcome IN ('confirmed','open') AND first_frame_at IS NOT NULL AND first_frame_at<=?", (d["client_id"], d["session_id"], d["ended_at"] - 1, d["ended_at"] + RESTORE_GRACE_S, d["ended_at"] + RESTORE_GRACE_S)).fetchone()
            if not ok:
                findings.append(_finding("default_restore_unverified", "red",
                                         f"default Reolink background not verified within {RESTORE_GRACE_S:.0f} s after {d['target']} on {d['client_id']}",
                                         camera="front", client=d["client_id"], at=d["ended_at"]))
    for d in db.execute("SELECT * FROM displays WHERE kind='default' AND requested_at BETWEEN ? AND ? AND outcome IN ('frozen','failed')",
                        (window_start, window_end)).fetchall():
        findings.append(_finding("frozen_background" if d["outcome"] == "frozen" else "default_restore_failed", "red",
                                 f"default Reolink background {d['outcome']} on {d['client_id']} ({d['reason']})",
                                 camera="front", client=d["client_id"], at=d["requested_at"]))

    # ---- client telemetry
    for c in ledger.clients(now):
        if c["kind"] == "kiosk" and c["telemetry"] == "stale":
            findings.append(_finding("client_telemetry_missing", "amber",
                                     f"kiosk {c['client_id']} last reported {int(c['age_s'] or 0)} s ago", client=c["client_id"]))
    if not kiosks:
        findings.append(_finding("client_telemetry_missing", "amber", "no kiosk has reported display telemetry yet"))

    # ---- overall status: never "reconciled" from HA data alone
    blink_ok = coverage.get("blink", {}).get("status") == "ok" and (coverage["blink"].get("covered_until") or 0) >= window_end
    pending_window = window_end > now - max(MATCH_S, DISPLAY_GRACE_S)
    # Display verification is complete only when an active kiosk reported, no accepted event went
    # unverified for lack of an active client, and no kiosk's telemetry is stale.
    stale_kiosk = any(c["kind"] == "kiosk" and c["telemetry"] == "stale" for c in ledger.clients(now))
    display_ok = (bool(active_kiosks_window) or counts["events"] == 0 and bool(kiosks)) and counts["unverified"] == 0 and not stale_kiosk
    problems = [f for f in findings if f["severity"] == "red"]
    if not blink_ok and all(coverage.get(s, {}).get("status") != "ok" for s in SOURCES):
        status = "unavailable"
    elif not blink_ok or not display_ok or pending_window or counts["pending"]:
        status = "incomplete"
    elif problems:
        status = "issues"
    else:
        status = "reconciled"
    counts["latency"] = latency_stats(latencies)
    counts["findings"] = {sev: sum(1 for f in findings if f["severity"] == sev) for sev in ("red", "amber", "gray", "info")}
    counts["display_telemetry"] = "active" if active_kiosks_window else "none_active" if kiosks else "never_reported"

    # ---- incidents: new / ongoing / recovered (deduplicated by fingerprint)
    actionable = [f for f in findings if f["severity"] in ("red", "amber") and f["kind"] != "suppression_legitimate"]
    seen = set()
    transitions = {"new": [], "ongoing": [], "recovered": []}
    for f in actionable:
        fp = fingerprint(f)
        if fp in seen:
            if f.get("at") is not None:
                db.execute("UPDATE incidents SET event_at=MAX(COALESCE(event_at,?),?) WHERE fingerprint=?", (f["at"], f["at"], fp))
            continue
        seen.add(fp)
        row = db.execute("SELECT status FROM incidents WHERE fingerprint=?", (fp,)).fetchone()
        if row is None or row["status"] == "recovered":
            db.execute("INSERT OR REPLACE INTO incidents(fingerprint,kind,camera_key,client_id,severity,first_seen,last_seen,status,occurrences,detail,event_at)"
                       " VALUES(?,?,?,?,?,?,?,?,?,?,?)", (fp, f["kind"], f.get("camera_key"), f.get("client_id"), f["severity"], now, now, "new", 1, f["detail"], f.get("at")))
            transitions["new"].append(fp)
        else:
            db.execute("UPDATE incidents SET last_seen=?, status='ongoing', occurrences=occurrences+1, severity=?, detail=?, event_at=MAX(COALESCE(event_at,0),COALESCE(?,0)) WHERE fingerprint=?",
                       (now, f["severity"], f["detail"], f.get("at"), fp))
            transitions["ongoing"].append(fp)
    for r in db.execute("SELECT * FROM incidents WHERE status IN ('new','ongoing')").fetchall():
        if r["fingerprint"] in seen:
            continue
        # A different or incomplete historical window is not proof of recovery.
        if r["kind"] == "source_history_unavailable":
            source = coverage.get(r["camera_key"], {})
            recovered = source.get("status") == "ok"
        elif r["kind"] == "client_telemetry_missing":
            recovered = any(c["kind"] == "kiosk" and c["telemetry"] == "fresh" and
                            (r["client_id"] is None or c["client_id"] == r["client_id"]) for c in ledger.clients(now))
        else:
            recovered = (not pending_window and blink_ok and display_ok and r["event_at"] is not None
                         and window_start <= r["event_at"] <= window_end)
        if recovered:
            db.execute("UPDATE incidents SET status='recovered', last_seen=? WHERE fingerprint=?", (now, r["fingerprint"]))
            transitions["recovered"].append(r["fingerprint"])
    counts["incidents"] = {k: len(v) for k, v in transitions.items()}

    db.execute("INSERT INTO runs(started,finished,window_start,window_end,trigger,status,coverage,counts,findings) VALUES(?,?,?,?,?,?,?,?,?)",
               (now, _now(), window_start, window_end, trigger, status, json.dumps(coverage), json.dumps(counts), json.dumps(findings[:500])))
    run_id = db.execute("SELECT last_insert_rowid()").fetchone()[0]
    return {"run_id": run_id, "status": status, "window_start": window_start, "window_end": window_end, "coverage": coverage,
            "counts": counts, "findings": findings, "incident_transitions": transitions}
