"""Reads the city's collection calendar and says what is canceled: one text helper for the dashboard, one alert per phone.

Only titles and dates decide. A description counts only if it names the date of its own event. Which calendar, zone, days and
phones: a settings file fetched from the private repository at install, never written here.
"""
import html
import json
import logging
import re
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

import asset_manager as assets

LOG = logging.getLogger('horus-dashboard-manager')
SETTINGS, STATE = Path('/data/horus-trash-calendar.json'), Path('/data/horus-trash-calendar-state.json')
EVERY, RETRY = 1800, 600
TRIES, AGAIN = 3, 300           # per phone and alert: possibly delivered ones, and seconds between two tries
AHEAD = 8                       # days
LONGEST_REASON = 30             # what fits on the wall tablet
MAX_TEXT = 255                  # Home Assistant's limit for a text helper
STATUS = re.compile(r'(?P<on>\bnot (?:be )?cancel\w*|\bno longer cancel\w*|\bin effect\b|\bas scheduled\b|\bon schedule\b|\bas usual\b)|\b(?:cancel\w*|suspended|postponed|rescheduled)\b', re.I)
SPLIT = re.compile(r'[,;:—–]|\s-\s')
TRASH, RECYCLING, BULK, YARD, TREE = (re.compile(p, re.I) for p in (r'trash|garbage|refuse', r'recycl', r'\bbulk', r'\byard|\blea(?:f|ves)\b', r'\btrees?\b'))
PICKUP = re.compile(r'collection|pick-?\s?up|\bservices?\b', re.I)
OTHER = re.compile(r'sweep|parking|meeting|clean-?\s?up|event|class|office', re.I)
NONE_OF = re.compile(r'\bno\s+((?:(?:trash|garbage|refuse|recycling|bulk|yard waste|curbside|and|or|&)\s+)*(?:collections?|pick-?\s?ups?))\b(?!\s+(?:\w+\s+){0,2}(?:change|delay|interrupt|disrupt|impact))', re.I)
EXCEPT = re.compile(r'\b(?:not|except|excluding)\s+(?:in\s+|for\s+)?zone\s+([a-z])\b', re.I)
MONTHS = 'jan feb mar apr may jun jul aug sep oct nov dec'.split()
DATE = re.compile(r'\b(' + '|'.join(MONTHS) + r')[a-z]*\.?\s+(\d{1,2})\b(?:st|nd|rd|th)?(?:,?\s+(\d{4}))?', re.I)


UNREAD = set()                  # logged once


def check_settings(raw):
    s = json.loads(raw)
    if not isinstance(s, dict) or set(s) != {'url', 'zone', 'timezone', 'days', 'helper', 'notify'}:
        raise ValueError('Unexpected trash calendar settings')
    u = urlsplit(s['url'])
    if (u.scheme != 'https' or not u.hostname or u.username or u.query or u.fragment or not re.fullmatch('[A-Z]', s['zone'])
            or not s['days'] or any(type(d) is not int or not 0 <= d <= 6 for d in s['days']) or not re.fullmatch('[a-z0-9_]{1,64}', s['helper'])
            or not isinstance(s['notify'], list) or any(not re.fullmatch('mobile_app_[a-z0-9_]{1,64}', n) for n in s['notify'])):
        raise ValueError('Unexpected trash calendar settings')
    ZoneInfo(s['timezone'])
    return s


def plain(title):
    """One way of writing for what means the same."""
    title = re.sub(r'\b(zones?)-([a-z])\b', r'\1 \2', title, flags=re.I)
    title = re.sub(r'\bzones?\s+([a-z])\s*(?:,|&|/|\band\b)\s*(?:zone\s+)?([a-z])\b', r'Zone \1 and Zone \2', title, flags=re.I)   # before a comma ends a phrase
    return NONE_OF.sub(r'\1 CANCELED', title)


def zones(text):
    if re.search(r'\b(?:both|all)\s+zones\b|\bcity-?\s?wide\b', text, re.I):
        return {'*'}
    return {z.upper() for z in re.findall(r'\bzones?\s+([a-z])\b', text, re.I)}


def canceled(title, zone, collection=False):
    """'x' everything, 't' trash, 'r' recycling, 'b' bulk, 'y' yard waste, or None if this title cancels nothing for this zone."""
    title = plain(title)
    if any(z.upper() == zone for z in EXCEPT.findall(title)):       # "canceled in all zones except Zone B"
        return None
    marks, end, found = list(STATUS.finditer(title)), 0, []
    for i, mark in enumerate(marks):
        subject = title[end:mark.start()]
        if i:                                       # what follows the status before this one, up to the first break, belongs to that one
            cut = SPLIT.search(subject)
            subject = subject[cut.end():] if cut else subject
        tail = title[mark.end():marks[i + 1].start() if i + 1 < len(marks) else len(title)]
        cut = SPLIT.search(tail)
        found.append([subject, zones(subject) or zones(tail[:cut.start()] if cut else tail), bool(mark['on'])])
        end = mark.end()
    for i, row in enumerate(found):                 # "Trash in effect, recycling canceled in Zone B": the zone stands once, at the end
        if not row[1]:
            row[1] = next((r[1] for r in found[i + 1:] + found[:i][::-1] if r[1]), zones(title))
    mine = [(subject, on) for subject, where, on in found if where & {zone, '*'}]
    codes = set()
    for subject, on in mine:
        if on:
            continue
        trash, recycling = TRASH.search(subject), RECYCLING.search(subject)
        if trash:
            only = not recycling and any(o and RECYCLING.search(s) for s, o in mine)
            codes.add('t' if only else 'x')
        elif recycling:
            codes.add('r')
        elif BULK.search(subject):
            codes.add('b')
        elif YARD.search(subject):
            codes.add('y')
        elif not TREE.search(subject) and (PICKUP.search(subject) or collection and not OTHER.search(subject)):
            codes.add('x')
    if 'x' in codes or {'t', 'r'} <= codes:
        return 'x'
    return next((c for c in 'trby' if c in codes), None)


def reason(title):
    found = re.search(r'\bdue to ([^,;:—–()]+)', title, re.I)
    if found:
        text = 'due to ' + found[1]
    else:
        first = SPLIT.split(title)[0]
        found = re.search(r'\bon ([A-Z][^,;:—–()]+)$', title)
        holiday = not (re.search(r'\bclosed|\bopen', first, re.I) or STATUS.search(first) or zones(first) or any(p.search(first) for p in (TRASH, RECYCLING, BULK, YARD, TREE, PICKUP)))
        text = 'for ' + first if holiday and first != title else 'for ' + found[1] if found else ''
    text = re.sub(r'\s+', ' ', text.replace("'", '’')).strip(' .')
    return text if len(text) <= LONGEST_REASON and re.fullmatch(r"[A-Za-z’ .&-]*", text) else ''


def dates_in(text, near):
    """The dates a text names. Without a year, the one closest to `near`."""
    for m in DATE.finditer(text):
        month, day = MONTHS.index(m[1].lower()[:3]) + 1, int(m[2])
        options = []
        for year in ([int(m[3])] if m[3] else [near.year - 1, near.year, near.year + 1]):
            try:
                options.append(date(year, month, day))
            except ValueError:
                pass
        if options:
            yield min(options, key=lambda d: abs(d - near))


def catch_up(description, off, days):
    """The day everything is taken after a cancellation, if the city says so for exactly this date."""
    text = re.sub(r'\s+', ' ', html.unescape(re.sub(r'<[^>]*>', ' ', description)))
    if off not in dates_in(text, off) or not re.search(r'\ball\s+(?:of\s+|your\s+|the\s+)*recycl', text, re.I):
        return None
    back = re.search(r'\bresum\w*', text, re.I)
    if not back:
        return None
    day = next(dates_in(text[back.end():], off), None)
    return day if day and off < day <= off + timedelta(days=AHEAD) and day.weekday() in days else None


def notices(events, settings, today):
    """{date: [code, reason]} from today on. Raises if the calendar is not what it was."""
    off, everything = {}, set()
    for event in events:
        title = re.sub(r'\s+', ' ', html.unescape(event['title'])).strip()
        first, last = (date.fromisoformat(event[k][:10]) for k in ('start_date', 'end_date'))
        kind = canceled(title, settings['zone'], any('collection' in str(c.get('name', '')).lower() for c in event.get('categories') or []))
        if not kind and first >= today and settings['zone'] in zones(plain(title)) and not STATUS.search(title) and not TREE.search(title) and title not in UNREAD:
            UNREAD.add(title)
            LOG.warning('City calendar: a notice for our zone was not understood: %s', title[:120].encode('ascii', 'replace').decode())
        if event.get('status', 'publish') != 'publish' or not kind or not first <= last <= first + timedelta(days=AHEAD):
            continue
        for n in range((last - first).days + 1):
            day = first + timedelta(days=n)
            have = off.get(day)
            both = have and {have[0], kind} == {'t', 'r'}
            if not have or both or 'xtrby'.index(kind) < 'xtrby'.index(have[0]):
                off[day] = ['x' if both else kind, reason(title)]
        if kind == 'x':
            everything.add(catch_up(str(event.get('description') or ''), last, settings['days']))
    for day in everything - {None}:
        off.setdefault(day, ['c', ''])
    return {d.isoformat(): off[d] for d in sorted(off) if today <= d <= today + timedelta(days=AHEAD)}


def read_calendar(settings, today, opener=urlopen):
    host, events, page = urlsplit(settings['url']).hostname, [], 1
    while True:
        query = urlencode({'start_date': (today - timedelta(days=AHEAD + 1)).isoformat(), 'end_date': (today + timedelta(days=AHEAD + 1)).isoformat() + ' 23:59:59', 'per_page': 50, 'page': page})
        request = Request(settings['url'] + '?' + query, headers={'User-Agent': 'Mozilla/5.0 (compatible; HorusDBM)', 'Accept': 'application/json'})
        with opener(request, timeout=20) as answer:
            final = urlsplit(answer.geturl())
            raw = answer.read(1_000_001)
        if final.scheme != 'https' or final.hostname != host or len(raw) > 1_000_000:
            raise ValueError('Unexpected calendar answer')
        data = json.loads(raw)
        if not isinstance(data, dict) or not isinstance(data.get('events'), list) or type(data.get('total_pages')) is not int:
            raise ValueError('Unexpected calendar answer')
        events += data['events']
        if page >= data['total_pages']:
            return events
        page += 1
        if page > 5:
            raise ValueError('Unexpected calendar length')


def helper_text(found, now):
    """The nearest days that fit; what does not fit comes back as its day gets closer."""
    rows = sorted(found.items())
    while True:
        text = json.dumps({'v': 1, 't': int(now), 'n': dict(rows)}, ensure_ascii=False, separators=(',', ':'))
        if len(text) <= MAX_TEXT:
            return text
        rows.pop()


def next_pickup(found, day, days):
    for n in range(1, AHEAD + 1):
        d = day + timedelta(days=n)
        if d.weekday() in days and found.get(d.isoformat(), [''])[0] not in ('x', 't'):
            return ' Next pickup is ' + d.strftime('%A') + '.'
    return ''


def alert(found, now, settings):
    """(date, code, title, message) to send now, or None. Noon to 10 PM for tomorrow, 6 AM to 3 PM for news about today."""
    today = now.date()
    for day, hours, word in ((today + timedelta(days=1), range(12, 22), 'tomorrow'), (today, range(6, 15), 'today')):
        code, why = found.get(day.isoformat(), ['', ''])
        if now.hour not in hours or day.weekday() not in settings['days'] or code not in ('x', 'r', 't'):
            continue
        why = ' is canceled' + (' ' + why if why else '') + '.'
        out = ' If yours is out, bring it back in.' if word == 'today' or now.hour >= 17 else ''
        if code == 'x':
            return day, code, 'Trash pickup is canceled ' + word, ('Don’t put trash out tonight. ' if word == 'tomorrow' else '') + day.strftime('%A') + ' pickup' + why + out + next_pickup(found, day, settings['days'])
        if code == 'r':
            return day, code, 'No recycling pickup ' + word, 'Trash is picked up as usual. Keep recycling in: it' + why
        return day, code, 'No trash pickup ' + word, 'Recycling is picked up as usual. Keep trash in: it' + why + next_pickup(found, day, settings['days'])
    return None


class Watch:
    """One step a minute. Keeps the last good answer and who was told, also over a restart."""

    def __init__(self, api, opener=urlopen):
        self.api, self.opener, self.due, self.tried = api, opener, 0, {}

    def load(self):
        try:
            state = json.loads(STATE.read_text())
            if isinstance(state, dict) and isinstance(state.get('found'), dict) and isinstance(state.get('told'), dict):
                return state
        except (OSError, ValueError):
            pass
        return {'found': {}, 'told': {}}

    def save(self, state):
        assets.atomic(STATE, json.dumps(state).encode(), 0o600)

    def step(self, settings, clock=time.time, active=lambda: True):
        stamp = clock()
        now = datetime.fromtimestamp(stamp, ZoneInfo(settings['timezone']))
        state, today = self.load(), now.date()
        if stamp >= self.due or self.due > stamp + EVERY:           # the second: the clock was set back
            self.due = stamp + RETRY
            try:
                found = notices(read_calendar(settings, today, self.opener), settings, today)
                if not active():            # gone back to the old line while the calendar was being read
                    return
                state['found'] = found
                self.save(state)
                self.api('services/input_text/set_value', 'POST', {'entity_id': 'input_text.' + settings['helper'], 'value': helper_text(state['found'], stamp)})
                self.due = stamp + EVERY
            except Exception as exc:        # the dashboard says so itself once the last answer is a day old
                LOG.warning('City calendar: not read: %s', type(exc).__name__)
        message = alert(state['found'], now, settings)
        if not message:
            return
        day, code, title, text = message
        if not active():
            return
        for service in settings['notify']:
            key = day.isoformat() + ' ' + service
            have, tries, again = self.tried.get(key, ('', 0, 0))
            if have != code:
                tries = again = 0
            if state['told'].get(key) == code or tries >= TRIES or stamp < again:
                continue
            try:
                self.api('services/notify/' + service, 'POST', {'title': title, 'message': text, 'data': {'tag': 'horus-trash'}})
            except Exception as exc:
                # Only a slow answer may mean the phone got it. Home Assistant being away does not use up a try.
                self.tried[key] = (code, tries + isinstance(exc, TimeoutError), stamp + AGAIN)
                LOG.warning('City calendar: a phone was not reached: %s', type(exc).__name__)
                continue
            self.tried[key] = (code, TRIES, 0)      # also in memory, in case the disk cannot note it
            state['told'] = {**{k: v for k, v in state['told'].items() if k[:10] >= today.isoformat()}, key: code}
            self.save(state)


def worker(api, active, wait=time.sleep):
    watch = Watch(api)
    while True:
        try:
            if active():
                watch.step(check_settings(SETTINGS.read_text()), active=active)
            else:
                watch.due = 0
        except Exception as exc:
            LOG.warning('City calendar: %s', type(exc).__name__)
        wait(60)
