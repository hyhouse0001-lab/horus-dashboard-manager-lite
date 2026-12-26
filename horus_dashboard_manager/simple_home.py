"""The first screen: what this is, whether it is fine, and what to press when it is not.

Plain wording for someone who has never seen it. Markup and a short-lived status cache only; every
action stays in manager.py behind the same form token, checks and backups.
"""
import datetime
import html
import threading
import time

LEAD = "Looks after the house dashboard on the wall tablet, iPads and phones."
SAFE = "No button here unlocks a door or turns off the alarm."
PATHS = {
    "good": '<circle cx="12" cy="12" r="9"/><path d="m8.5 12.3 2.4 2.4 4.8-5.1"/>',
    "update": '<path d="M12 4v11m-4.5-4.5L12 15l4.5-4.5M5 19.5h14"/>',
    "alert": '<path d="M12 4 3 19.5h18zM12 10v4.5m0 2.3v.2"/>',
    "wait": '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3.3 2"/>',
    "reload": '<path d="M19.5 12a7.5 7.5 0 1 1-2.3-5.4L19.5 9m0-5v5h-5"/>',
    "undo": '<path d="M9 5 4.5 9.5 9 14M5 9.5h9a5 5 0 0 1 0 10h-3"/>',
    "plug": '<path d="M9 3v5m6-5v5M6.5 8h11v3a5.5 5.5 0 0 1-11 0zm5.5 8.5V21"/>',
    "tools": '<path d="M4 7h9m4 0h3M4 17h3m4 0h9"/><circle cx="15" cy="7" r="2"/><circle cx="9" cy="17" r="2"/>',
}

CSS = """
    .lead{margin:0 0 18px}
    .icon{width:24px;height:24px;flex:0 0 24px;fill:none;stroke:var(--lantern);stroke-width:1.6;stroke-linecap:round;stroke-linejoin:round}
    .state h2{display:flex;align-items:center;gap:10px;margin:0;font:600 18px/1.3 var(--sans)}
    .state p{margin:8px 0 0}.state form,.state > .control{margin-top:16px}
    .state.good .icon{stroke:var(--boxwood)}.state.alert .icon{stroke:var(--signal)}
    .control.gold{background:var(--lantern);border-color:var(--lantern);color:#241703}
    .control.gold:before,.control.plain:before,.row:before{display:none}
    @media(hover:hover){.control.gold:hover{background:#ffc878!important}}
    .ask{margin:26px 0 12px;font:600 18px/1.3 var(--sans)}
    .rows{display:grid;gap:10px}
    .control.row{justify-content:flex-start;text-align:left;gap:14px;min-height:72px;padding:12px 16px;font-weight:400;
    background:linear-gradient(130deg,#151515,#070707);border-color:rgba(238,233,225,.19)}
    .row b{display:block;font-weight:600}.row small{display:block;font-size:14px;color:var(--limestone)}
    .safe{font-size:14px;margin:16px 0}
    .quiet{margin-top:20px;padding-top:14px;border-top:1px solid var(--hair);display:grid;gap:8px}
    .quiet .control{min-height:52px;font-weight:400;color:var(--limestone);background:none;border-color:transparent;box-shadow:none}
    .quiet .gallery-upload{--home-control-height:52px}
    .switch{display:flex;align-items:center;justify-content:space-between;gap:14px;padding:14px 0;border-top:1px solid var(--hair)}
    .switch:first-child{border-top:0}.switch p{margin:0}.switch .muted{font-size:14px}
    .switch .side{flex:0 0 118px;display:grid;gap:8px}.switch .control{min-height:48px;padding:8px}
    .group > div{padding:4px 18px 16px}.group{margin:12px 0}
"""


def icon(name):
    return '<svg class="icon" viewBox="0 0 24 24" aria-hidden="true">' + PATHS[name] + '</svg>'


def _row(name, problem, fix):
    return icon(name) + '<span><b>' + html.escape(problem) + '</b><small data-busy-label>' + html.escape(fix) + '</small></span>'


def link_row(path, name, problem, fix):
    return '<a class="control row" href="' + html.escape(path, quote=True) + '">' + _row(name, problem, fix) + '</a>'


def form_row(action, csrf, name, problem, fix):
    return ('<form action="' + html.escape(action, quote=True) + '" method="post"><input type="hidden" name="csrf" value="' +
            html.escape(csrf, quote=True) + '"><button class="control row" type="submit">' + _row(name, problem, fix) + '</button></form>')


def link(path, label, gold=False):
    return '<a class="control ' + ("gold" if gold else "secondary plain") + '" href="' + html.escape(path, quote=True) + '">' + html.escape(label) + '</a>'


def state(kind, title, text, button=""):
    """kind: good, update, alert or wait. Text is escaped; button is markup built by the manager."""
    return ('<section class="module state ' + kind + '" role="status"><h2>' + icon(kind) + '<span>' + html.escape(title) +
            '</span></h2><p>' + html.escape(text) + '</p>' + button + '</section>')


def ago(stamp, now=None):
    """'3 hours ago'. Relative, so it is right in every time zone."""
    try:
        then = datetime.datetime.fromisoformat(stamp)
        seconds = ((now or datetime.datetime.now(datetime.timezone.utc)) - then).total_seconds()
    except (TypeError, ValueError):
        return ""
    if seconds < 0:
        return ""
    for size, name in ((604800, "week"), (86400, "day"), (3600, "hour"), (60, "minute")):
        count = int(seconds // size)
        if count and not (name == "week" and count < 2):
            return str(count) + " " + name + ("" if count == 1 else "s") + " ago"
    return "just now"


def home(status, csrf, artwork):
    if status is None:
        status = state("wait", "Checking…", "This takes a few seconds.")
    waiting = 'class="module state wait"' in status
    return (('<meta http-equiv="refresh" content="4">' if waiting else '') + '<p class="lead">' + LEAD + '</p>' + status +
            '<p class="ask"><strong>Something wrong?</strong></p><div class="rows">' +
            form_row("kiosk-reload", csrf, "reload", "The wall tablet is frozen", "Reload it") +
            link_row("undo", "undo", "The dashboard looks wrong", "Go back to the last version") +
            link_row("test", "plug", "Nothing is responding", "Check the connection") + '</div>'
            '<p class="safe">' + SAFE + '</p><div class="quiet">' + artwork + link("operational", "Technical tools") + '</div>')


def switch(title, what, value, on, off):
    """value: True, False or None when it cannot be read; then both buttons show."""
    side = {True: off, False: on, None: on + off}[value]
    word = {True: "On", False: "Off", None: "Status unknown"}[value]
    return ('<div class="switch"><div><p><strong>' + html.escape(title) + '</strong> · ' + word + '</p><p class="muted">' +
            html.escape(what) + '</p></div><div class="side">' + side + '</div></div>')


def group(title, body):
    return '<details class="group"><summary>' + html.escape(title) + '</summary><div>' + body + '</div></details>'


class Status:
    """One background check at a time, kept a few seconds. The first screen never waits longer than `wait`."""
    def __init__(self, compute, wait=3, keep=10):
        self.compute, self.wait, self.keep = compute, wait, keep
        self.changes, self.value, self.at, self.running = 0, None, 0, False
        self.ready = threading.Condition()

    def fresh(self):
        return self.value is not None and time.monotonic() - self.at < self.keep

    def get(self):
        with self.ready:
            if not self.fresh():
                self.value = None
                if not self.running:
                    self.running = True
                    threading.Thread(target=self.run, name="horus-home-status", daemon=True).start()
                self.ready.wait_for(self.fresh, timeout=self.wait)
            return self.value

    def run(self):
        while True:
            with self.ready:
                started = self.changes
            try:
                value = self.compute()
            except Exception:
                value = state("alert", "Horus could not check itself", "Wait a minute, then open this page again.")
            with self.ready:
                if started == self.changes:         # nothing was pressed meanwhile; otherwise look again
                    self.value, self.at, self.running = value, time.monotonic(), False
                    self.ready.notify_all()
                    return

    def changed(self):
        with self.ready:
            self.changes += 1
            self.value = None
