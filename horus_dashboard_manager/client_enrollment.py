"""STABILIZATION Workstream A: VERITAS display-telemetry client enrollment page.

Lists pending / approved / revoked dashboard clients from horus_background.get_client_requests
and lets the administrator approve, revoke or remove them. Nothing is ever approved
automatically. Approval requires verified device ownership, by one of:

  on_device  The administrator opens this page *on the device itself* through the same Home
             Assistant address the dashboard uses. Ingress is same-origin with the dashboard,
             so a nonce-locked script reads that device's own client ID from localStorage and
             marks the matching row "This device". The form posts that ID; the server requires
             it to equal the client being approved.
  attested   The administrator confirms they have physically checked the device and types the
             last six characters of its client ID. Recorded as such in the audit history.

Pure module: rendering and form validation only. manager.py performs the HA calls.
"""
import html
import re
import secrets
from datetime import datetime, timezone

ID_RE = re.compile(r"^[a-z0-9-]{4,64}$")
ACTIONS = {"/client-approve", "/client-revoke", "/client-forget"}
KIND_LABEL = {"kiosk": "Wall kiosk", "iphone": "iPhone", "ipad": "iPad", "other": "Other browser"}
STATUS_TONE = {"authorized": "good", "pending": "alert", "revoked": "danger"}
STORAGE_KEY = "horus_veritas_client"


class EnrollmentError(ValueError):
    pass


def nonce():
    return secrets.token_urlsafe(18)


def csp(script_nonce):
    # Same policy as every DBM page plus exactly one nonce-locked inline script.
    return ("default-src 'none'; style-src 'unsafe-inline'; script-src 'nonce-" + script_nonce +
            "'; form-action 'self'; base-uri 'none'")


def _ts(value):
    if not isinstance(value, (int, float)) or value <= 0:
        return "—"
    return datetime.fromtimestamp(value, timezone.utc).astimezone().strftime("%b %d %H:%M")


def origin_label(origin):
    if not isinstance(origin, str) or not origin:
        return "address not reported (older dashboard)"
    if origin.startswith("https://"):
        return "secure address " + origin[8:]
    return "local address " + origin[7:]


def label(row):
    parts = [KIND_LABEL.get(row.get("kind"), "Other browser")]
    for key in ("platform", "app"):
        if row.get(key) and row.get(key) != "Unknown":
            parts.append(str(row[key]))
    return " · ".join(dict.fromkeys(parts))


def actor(headers):
    """Name of the HA user behind the admin-only ingress session (Supervisor sets these)."""
    for key in ("X-Remote-User-Display-Name", "X-Remote-User-Name"):
        value = headers.get(key) if headers is not None else None
        if isinstance(value, str) and value.strip():
            return "".join(c for c in value.strip() if c.isprintable())[:40]
    return "DBM administrator"


def _form(action, csrf, client_id, button, danger=False, extra=""):
    return ('<form action="' + action.lstrip("/") + '" method="post">'
            '<input type="hidden" name="csrf" value="' + html.escape(csrf, quote=True) + '">'
            '<input type="hidden" name="client_id" value="' + html.escape(client_id, quote=True) + '">' + extra +
            '<button class="control ' + ("danger" if danger else "primary") + '" type="submit">' + html.escape(button) +
            '</button></form>')


def render(data, csrf, script_nonce, notice=None):
    clients = data.get("clients") if isinstance(data, dict) else None
    clients = clients if isinstance(clients, list) else []
    audit = data.get("audit") if isinstance(data, dict) and isinstance(data.get("audit"), list) else []
    pending = sum(1 for c in clients if c.get("status") == "pending")
    out = ['<div class="module"><h2>Display telemetry devices</h2><p>Dashboards ask to report what they '
           'actually showed (VERITAS). Nothing is approved automatically. To verify a device, open this page '
           '<strong>on that device</strong> through the same Home Assistant address its dashboard uses; '
           'its row is then marked <strong>This device</strong>. ' + str(pending) + ' waiting for approval.</p></div>']
    refused = data.get("refused") if isinstance(data, dict) and isinstance(data.get("refused"), dict) else {}
    if isinstance(refused.get("count"), int) and refused["count"] > 0:
        last = refused.get("last") if isinstance(refused.get("last"), dict) else {}
        limits = refused.get("limits") if isinstance(refused.get("limits"), dict) else {}
        out.append('<div class="module alert"><h2>Enrollment requests refused</h2><p>' + html.escape(
            "%d request(s) were refused because a pending limit was reached (%s per HA user, %s in total). Last: %s by %s (%s). "
            "Remove stale or duplicate requests below so the device can ask again."
            % (refused["count"], limits.get("per_user", "?"), limits.get("global", "?"), last.get("client_id", "unknown"),
               last.get("user_id", "unknown"), str(last.get("reason", "limit")).replace("_", " "))) + '</p></div>')
    if notice:
        out.append('<div class="module ' + ('alert' if notice.startswith('Not changed') else 'good') + '"><p>' + html.escape(notice) + '</p></div>')
    for row in clients:
        cid = row.get("client_id")
        if not isinstance(cid, str) or not ID_RE.match(cid):
            continue
        status = row.get("status") if row.get("status") in STATUS_TONE else "pending"
        facts = [("Status", status.capitalize()), ("Address", origin_label(row.get("origin"))),
                 ("HA user", row.get("user_id") or "—"), ("First request", _ts(row.get("first_requested"))),
                 ("Last request", _ts(row.get("last_requested"))), ("Last successful report", _ts(row.get("last_report_ok")))]
        if status == "authorized":
            facts.append(("Approved", _ts(row.get("approved_at")) + " by " + str(row.get("approved_by") or "—")))
        if status == "revoked":
            facts.append(("Revoked", _ts(row.get("revoked_at"))))
        notes = []
        if row.get("stale"):
            notes.append("No activity for 14 days: likely a retired browser or cleared app data.")
        dups = [d for d in row.get("possible_duplicates") or [] if isinstance(d, str) and ID_RE.match(d)]
        if dups:
            notes.append("Same user and device type as " + ", ".join(dups) + ". One device opened from two "
                         "addresses (local and secure) gets one ID per address; approve each only after checking it.")
        actions = []
        if status != "authorized":
            actions.append(_form("/client-approve", csrf, cid, "Approve — this device",
                                 extra='<input type="hidden" name="method" value="on_device">'
                                       '<input type="hidden" name="device" value="" data-device-field>'))
            actions.append(_form("/client-approve", csrf, cid, "Approve after physical check",
                                 extra='<input type="hidden" name="method" value="attested">'
                                       '<label>I checked this device in person; type the last six characters '
                                       '<input name="confirm" required pattern="[a-z0-9-]{6}" maxlength="6" autocomplete="off"></label>'))
            actions.append(_form("/client-forget", csrf, cid, "Remove request", danger=True))
        else:
            actions.append(_form("/client-revoke", csrf, cid, "Revoke", danger=True))
        out.append('<section class="module ' + STATUS_TONE[status] + '" data-client="' + html.escape(cid, quote=True) + '">'
                   '<h2>' + html.escape(label(row)) + ' <span class="status this-device-badge" hidden>THIS DEVICE</span></h2>'
                   '<p><code>' + html.escape(cid) + '</code></p><dl>' +
                   "".join('<dt>' + html.escape(k) + '</dt><dd>' + html.escape(str(v)) + '</dd>' for k, v in facts) +
                   '</dl>' + "".join('<p>' + html.escape(n) + '</p>' for n in notes) +
                   '<div class="actions">' + "".join(actions) + '</div></section>')
    if not clients:
        out.append('<div class="module"><p>No dashboard has requested enrollment yet.</p></div>')
    if audit:
        out.append('<div class="module"><h2>Audit history</h2><ul>' + "".join(
            '<li>' + html.escape(_ts(a.get("at")) + " — " + str(a.get("action")) + " " + str(a.get("client_id")) +
                                 (" by " + str(a["actor"]) if a.get("actor") else "") +
                                 (" (" + str(a["detail"]) + ")" if a.get("detail") else "")) + '</li>'
            for a in audit[:100] if isinstance(a, dict)) + '</ul></div>')
    # The only script on any DBM page. Reads this device's own ID; never sends it anywhere itself.
    out.append('<script nonce="' + html.escape(script_nonce, quote=True) + '">(()=>{let id=null;'
               'try{id=localStorage.getItem("' + STORAGE_KEY + '");}catch(e){}'
               'if(!id||!/^[a-z0-9-]{4,64}$/.test(id))return;'
               'for(const r of document.querySelectorAll("[data-client]")){if(r.dataset.client!==id)continue;'
               'r.querySelector(".this-device-badge").hidden=false;'
               'for(const f of r.querySelectorAll("[data-device-field]"))f.value=id;}})();</script>')
    return "".join(out)


def parse(action, form):
    """Validate a POSTed decision. Returns the horus_background call to make."""
    if action not in ACTIONS:
        raise EnrollmentError("Unsupported action")
    get = lambda k: (form.get(k) or [""])[0]
    cid = get("client_id")
    if not ID_RE.match(cid):
        raise EnrollmentError("Invalid client")
    if action == "/client-revoke":
        return "authorize_client", {"client_id": cid, "allow": False}
    if action == "/client-forget":
        return "forget_client", {"client_id": cid}
    method = get("method")
    if method == "on_device":
        if get("device") != cid:
            raise EnrollmentError("This page is not open on that device. Open it on the device itself, "
                                  "through the same address its dashboard uses, or use the physical check.")
    elif method == "attested":
        if get("confirm") != cid[-6:]:
            raise EnrollmentError("Confirmation characters do not match that device.")
    else:
        raise EnrollmentError("Verification method required")
    return "authorize_client", {"client_id": cid, "allow": True, "method": method}
