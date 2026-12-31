"""The city calendar reader: titles, dates, what the dashboard gets and when a phone is told. A made-up city; no network."""
import io
import json
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'horus_dashboard_manager'))
import trash_calendar as t

TZ = ZoneInfo('America/New_York')
SETTINGS = {'url': 'https://city.example/wp-json/tribe/events/v1/events', 'zone': 'B', 'timezone': 'America/New_York', 'days': [1, 4], 'helper': 'trash', 'notify': ['mobile_app_one', 'mobile_app_two']}
NEW_YEAR = ('<p>Trash and recycling pickup is <strong>CANCELED</strong> for Zone B on Friday, January 1, 2027.</p><p>Collection will resume in Zone B on Tuesday, January 5, 2027. '
            'On Tuesday, January 5 only, <b>ALL</b> recyclable materials (cardboard, paper, bottles &amp; cans) are collected.</p>')


def event(title, day, description='', last=None, **more):
    return {'title': title, 'start_date': day + ' 00:00:00', 'end_date': (last or day) + ' 23:59:59', 'status': 'publish', 'description': description, 'categories': [{'name': 'Change in Collection Schedule'}], **more}


class Titles(unittest.TestCase):
    def test_what_is_canceled(self):
        for title, code, why in (
                ('New Year’s Day — Trash and Recycling CANCELED in Zone B', 'x', 'for New Year’s Day'), ('New Years Day - Collections CANCELED in Zone A', None, None),
                ('Collections CANCELED in Zone B due to snowstorm', 'x', 'due to snowstorm'), ('Collections CANCELED in Zone B due to snow storm cleanup', 'x', 'due to snow storm cleanup'),
                ('Juneteenth: Collections CANCELED in Zone B', 'x', 'for Juneteenth'), ('Black Friday — Trash IN EFFECT, Recycling CANCELED in Zone B', 'r', 'for Black Friday'),
                ('Black Friday - Garbage AS SCHEDULED, Recycling CANCELED in Zone B', 'r', 'for Black Friday'), ('Bulk Pickup CANCELED in Zone B due to snowstorm', 'b', 'due to snowstorm'),
                ('Yard Waste CANCELED in Zone B', 'y', ''), ('Christmas Tree Pickup in ZONE B, Jan. 28', None, None), ('Christmas Tree Pickup CANCELED in Zone B', None, None),
                ('Pickup IN EFFECT for Zone B on Election Day', None, None), ('Thanksgiving Day — Pickup CANCELED in Zone A', None, None), ('Holiday - Garbage and Recycling AS SCHEDULED in Zone A', None, None),
                ('Collections CANCELED in Zone A, IN EFFECT in Zone B', None, None), ('Zone A CANCELED, Zone B IN EFFECT', None, None), ('Zone A IN EFFECT, Zone B CANCELED', 'x', ''),
                ('Collections CANCELED in Zones A and B due to blizzard', 'x', 'due to blizzard'), ('Collections CANCELED in Zones A, B', 'x', ''), ('Collections CANCELED in both zones', 'x', ''),
                ('Trash CANCELED, Recycling IN EFFECT in Zone B', 't', ''), ('Trash, Recycling CANCELED in Zone B', 'x', ''), ('Trash pickup CANCELED in Zone B', 'x', ''),
                ('Pickup NOT canceled in Zone B', None, None), ('Collections POSTPONED in Zone B on Veterans Day', 'x', 'for Veterans Day'), ('Collections CANCELED', None, None),
                ('NO Trash Pickup in Zone B', 'x', ''), ('Christmas Day: No Collections in Zone B', 'x', 'for Christmas Day'), ('No Recycling Pickup in Zone B', 'r', ''), ('No changes to pickup in Zone B', None, None), ('Pickup RESCHEDULED in Zone B', 'x', ''),
                ('Collections CANCELED in Zone-B', 'x', ''), ('Pickup NO LONGER CANCELED in Zone B', None, None), ('Collections CANCELED in Zone A but not Zone B', None, None), ('Collections CANCELED in all zones except Zone B', None, None),
                ('Street Sweeping CANCELED in Zone B', None, None), ('City Offices Closed — Collections CANCELED in Zone B', 'x', ''), ('Snow Event: Collections CANCELED in Zone B', 'x', 'for Snow Event'), ('Weather Event - Pickup CANCELED in Zone B', 'x', 'for Weather Event'),
                ('No Collection Changes in Zone B', None, None), ('No collection schedule changes in Zone B', None, None), ('No Trash Pickup Changes in Zone B on Election Day', None, None), ('No pickup delays in Zone B', None, None), ('Thanksgiving Day — CANCELED in Zone B', 'x', 'for Thanksgiving Day'), ('Collections CANCELED in Zone B due to a very long explanation of the weather', 'x', '')):
            with self.subTest(title):
                self.assertEqual(t.canceled(title, 'B', True), code)
                if code: self.assertEqual(t.reason(title), why)
        self.assertIsNone(t.canceled('Neighborhood Cleanup CANCELED in Zone B', 'B'))

    def test_a_reason_is_plain_text_only(self):
        self.assertEqual(t.reason('<b>x</b> — Collections CANCELED in Zone B'), '')


class Notices(unittest.TestCase):
    def found(self, events, today): return t.notices(events, SETTINGS, date.fromisoformat(today))

    def test_new_year_with_its_catch_up_day(self):
        e = [event('New Year&#8217;s Day \u2014 Trash and Recycling CANCELED in Zone B', '2027-01-01', NEW_YEAR)]
        both = {'2027-01-01': ['x', 'for New Year’s Day'], '2027-01-05': ['c', '']}
        self.assertEqual(self.found(e, '2026-12-31'), both); self.assertEqual(self.found(e, '2027-01-01'), both)
        self.assertEqual(self.found(e, '2027-01-04'), {'2027-01-05': ['c', '']}); self.assertEqual(self.found(e, '2027-01-06'), {}); self.assertEqual(self.found([], '2026-12-31'), {})
        self.assertEqual(self.found(e, '2026-12-20'), {})

    def test_a_description_about_another_day_is_not_believed(self):
        self.assertEqual(self.found([event('Christmas Day — Trash and Recycling CANCELED in Zone B', '2026-12-25', NEW_YEAR)], '2026-12-24'), {'2026-12-25': ['x', 'for Christmas Day']})
        for text in ('CANCELED on January 1, 2027. Resumes Tuesday, January 5, 2027.', 'January 1, 2027. ALL recyclables are taken.', 'January 1, 2027. Resumes Wednesday, January 6, 2027 with ALL recyclables.', 'January 1, 2027. Resumes February 30 with ALL recyclables.', 'January 1, 2027. Resumes January 26, 2027 with ALL recyclables.'):
            self.assertNotIn('c', [v[0] for v in self.found([event('Collections CANCELED in Zone B', '2027-01-01', text)], '2026-12-31').values()], text)
        self.assertEqual(self.found([event('Collections CANCELED in Zone B', '2027-01-01', 'Fri., Jan. 1: canceled. Resuming Jan 5 with all of your recycling.')], '2026-12-31')['2027-01-05'], ['c', ''])

    def test_a_canceled_catch_up_day_stays_canceled(self):
        e = [event('Trash and Recycling CANCELED in Zone B', '2027-01-01', NEW_YEAR), event('Collections CANCELED in Zone B due to snowstorm', '2027-01-05')]
        self.assertEqual(self.found(e, '2026-12-31')['2027-01-05'], ['x', 'due to snowstorm'])

    def test_several_notices_and_days(self):
        e = [event('Recycling CANCELED in Zone B', '2027-01-12'), event('Trash CANCELED, Recycling IN EFFECT in Zone B', '2027-01-12'), event('Collections CANCELED in Zone B due to blizzard', '2027-01-14', last='2027-01-15'),
             event('Collections CANCELED in Zone B', '2027-01-13', status='draft')]
        self.assertEqual({k: v[0] for k, v in self.found(e, '2027-01-11').items()}, {'2027-01-12': 'x', '2027-01-14': 'x', '2027-01-15': 'x'})
        self.assertEqual(self.found([event('Collections CANCELED in Zone B', '2027-01-01', last='2027-06-01')], '2027-01-01'), {})

    def test_a_changed_calendar_is_an_error_not_an_empty_one(self):
        for bad in ({}, {'title': 'x'}, {**event('x', '2027-01-01'), 'start_date': 'soon'}, {**event('x', '2027-01-01'), 'title': None}):
            with self.assertRaises((KeyError, ValueError, TypeError)): self.found([bad], '2027-01-01')

    def test_the_helper_holds_what_fits(self):
        found = {(date(2027, 1, 1) + timedelta(days=n)).isoformat(): ['x', 'for Martin Luther King Jr. Day'] for n in range(8)}
        text = t.helper_text(found, 1798700000.9); value = json.loads(text)
        self.assertLessEqual(len(text), 255); self.assertEqual((value['v'], value['t'], list(value['n'])), (1, 1798700000, sorted(found)[:len(value['n'])])); self.assertGreaterEqual(len(value['n']), 4)


class Answer(io.BytesIO):
    def __init__(self, body, url): super().__init__(body if isinstance(body, bytes) else json.dumps(body).encode()); self.url = url
    def geturl(self): return self.url


class Reading(unittest.TestCase):
    def read(self, *pages, url=None):
        self.asked = []
        def opener(request, timeout):
            self.asked.append(request.full_url); return Answer(pages[len(self.asked) - 1], url or request.full_url)
        return t.read_calendar(SETTINGS, date(2026, 12, 31), opener)

    def test_every_page_and_the_right_days(self):
        self.assertEqual(self.read({'events': [1], 'total_pages': 2}, {'events': [2], 'total_pages': 2}), [1, 2])
        query = parse_qs(urlsplit(self.asked[1]).query)
        self.assertEqual((query['start_date'], query['end_date'], query['page']), (['2026-12-22'], ['2027-01-09 23:59:59'], ['2'])); self.assertEqual(self.read({'events': [], 'total_pages': 0}), [])

    def test_anything_else_is_an_error(self):
        for page in (b'<html>', b'', [], {'events': []}, {'events': None, 'total_pages': 1}, b' ' * 1_000_001):
            with self.assertRaises(ValueError): self.read(page)
        for url in ('https://other.example/', 'http://city.example/'):
            with self.assertRaises(ValueError): self.read({'events': [], 'total_pages': 0}, url=url)
        with self.assertRaises(ValueError): self.read(*[{'events': [], 'total_pages': 99}] * 9)

    def test_settings(self):
        self.assertEqual(t.check_settings(json.dumps(SETTINGS)), SETTINGS)
        for change in ({'url': 'http://city.example/'}, {'url': 'https://u:p@city.example/'}, {'zone': 'BB'}, {'days': []}, {'days': [7]}, {'days': [True]}, {'helper': 'a.b'}, {'notify': ['persistent_notification']}, {'notify': 'x'}, {'timezone': 'Mars/Base'}, {'extra': 1}):
            with self.assertRaises(Exception): t.check_settings(json.dumps({**SETTINGS, **change}))


class Watching(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup); self.addCleanup(patch.stopall)
        patch.object(t, 'STATE', Path(tmp.name) / 'state.json').start(); self.logs = patch.object(t.LOG, 'warning').start()
        self.events, self.calls, self.down, self.reads, self.offline = [], [], set(), 0, False
        self.watch = t.Watch(self.api, self.opener)

    def api(self, path, method, document):
        if path in self.down: raise OSError('down')
        self.calls.append((path, document))
    def opener(self, request, timeout):
        self.reads += 1
        if self.offline: raise OSError('offline')
        return Answer({'events': self.events, 'total_pages': 1}, request.full_url)
    def at(self, text):
        self.calls.clear(); self.watch.step(SETTINGS, lambda: datetime.fromisoformat(text).replace(tzinfo=TZ).timestamp()); return [(p.rsplit('/', 1)[1], d.get('title'), d.get('message')) for p, d in self.calls if '/notify/' in p]

    def test_one_alert_per_phone_the_day_before(self):
        self.events = [event('New Year’s Day — Trash and Recycling CANCELED in Zone B', '2027-01-01', NEW_YEAR)]
        self.assertEqual(self.at('2026-12-31T11:59'), []); told = self.at('2026-12-31T12:00')
        self.assertEqual(told, [(n, 'Trash pickup is canceled tomorrow', 'Don’t put trash out tonight. Friday pickup is canceled for New Year’s Day. Next pickup is Tuesday.') for n in SETTINGS['notify']])
        self.assertEqual(self.at('2026-12-31T12:01') + self.at('2027-01-01T08:00'), [])
        self.watch = t.Watch(self.api, self.opener); self.assertEqual(self.at('2026-12-31T13:00'), [])      # the add-on restarted

    def test_a_late_notice(self):
        self.assertEqual(self.at('2027-02-22T14:00'), []); self.events = [event('Collections CANCELED in Zone B due to snowstorm', '2027-02-23')]
        self.assertEqual(self.at('2027-02-22T14:29'), []); told = self.at('2027-02-22T18:30')
        self.assertEqual({x[2] for x in told}, {'Don’t put trash out tonight. Tuesday pickup is canceled due to snowstorm. If yours is out, bring it back in. Next pickup is Friday.'})

    def test_news_on_the_day_itself_but_not_at_night(self):
        self.at('2027-02-22T21:59'); self.events = [event('Collections CANCELED in Zone B due to snowstorm', '2027-02-23')]
        self.assertEqual(self.at('2027-02-22T22:30') + self.at('2027-02-23T05:59'), []); told = self.at('2027-02-23T06:00')
        self.assertEqual(told[0][1:], ('Trash pickup is canceled today', 'Tuesday pickup is canceled due to snowstorm. If yours is out, bring it back in. Next pickup is Friday.')); self.assertEqual(len(told), 2)

    def test_only_recycling_then_everything(self):
        self.events = [event('Black Friday — Trash IN EFFECT, Recycling CANCELED in Zone B', '2027-11-26')]
        self.assertEqual(self.at('2027-11-25T12:00')[0][1:], ('No recycling pickup tomorrow', 'Trash is picked up as usual. Keep recycling in: it is canceled for Black Friday.'))
        self.events = [event('Collections CANCELED in Zone B', '2027-11-26')]; self.assertEqual(len(self.at('2027-11-25T13:00')), 2)

    def test_a_phone_that_was_not_reached_is_tried_again_alone(self):
        self.events = [event('Collections CANCELED in Zone B', '2027-02-23')]; self.down = {'services/notify/mobile_app_one'}
        self.assertEqual([x[0] for x in self.at('2027-02-22T12:00')], ['mobile_app_two']); self.down = set()
        self.assertEqual([x[0] for x in self.at('2027-02-22T12:05')], ['mobile_app_one']); self.assertEqual(self.at('2027-02-22T12:12'), [])

    def test_it_never_repeats_every_minute(self):
        self.events = [event('Collections CANCELED in Zone B', '2027-02-23')]
        with patch.object(self.watch, 'save', side_effect=OSError('disk full')):
            count = 0
            for m in range(30):
                try: self.at('2027-02-22T12:%02d' % m)
                except OSError: pass
                count += sum('/notify/' in p for p, _ in self.calls)
        self.assertEqual(count, 2)
        self.watch, sent = t.Watch(self.api, self.opener), []
        def slow(path, method, document):                               # delivered, but the answer came too late
            if '/notify/' in path: sent.append(path); raise TimeoutError
        self.watch.api = slow
        for m in range(60): self.at('2027-02-22T13:%02d' % m)
        self.assertEqual(len(sent), 2 * t.TRIES)

    def test_home_assistant_being_away_never_loses_the_alert(self):
        self.events = [event('Collections CANCELED in Zone B', '2027-02-23')]
        for minutes in (1, 3, 10, 59):
            t.STATE.unlink(missing_ok=True); self.watch = t.Watch(self.api, self.opener); told = []
            for m in range(60):
                self.down = {'services/notify/mobile_app_one', 'services/notify/mobile_app_two'} if m < minutes else set(); told += self.at('2027-02-22T12:%02d' % m)
            for m in range(10): told += self.at('2027-02-22T13:%02d' % m)
            self.assertEqual(sorted(x[0] for x in told), SETTINGS['notify'], minutes)

    def test_back_and_forth_is_told_each_time(self):
        everything, some = [event('Collections CANCELED in Zone B', '2027-02-23')], [event('Trash IN EFFECT, Recycling CANCELED in Zone B', '2027-02-23')]
        for hour, self.events in (('12', everything), ('13', some), ('14', everything)): self.assertEqual(len(self.at('2027-02-22T%s:00' % hour)), 2)

    def test_going_back_during_a_read_leaves_nothing_behind(self):
        self.events = [event('Collections CANCELED in Zone B', '2027-02-23')]; stamp = datetime(2027, 2, 22, 13, tzinfo=TZ).timestamp()
        self.watch.step(SETTINGS, lambda: stamp, active=lambda: False); self.assertEqual((self.calls, t.STATE.exists()), ([], False))

    def test_a_notice_nobody_understands_is_logged_once(self):
        t.UNREAD.clear(); self.events = [event('Pickup MOVED in Zone B', '2027-02-23'), event('Pickup MOVED in Zone A', '2027-02-23')]
        self.at('2027-02-22T08:00'); self.at('2027-02-22T09:00'); self.assertEqual(sum('not understood' in c.args[0] for c in self.logs.call_args_list), 1)

    def test_nothing_is_sent_for_other_days(self):
        self.events = [event('Collections CANCELED in Zone B', '2027-02-24'), event('Bulk Pickup CANCELED in Zone B', '2027-02-23')]
        self.assertEqual(self.at('2027-02-22T12:00') + self.at('2027-02-23T12:00'), [])

    def test_the_helper_gets_each_answer_and_an_outage_changes_nothing(self):
        self.events = [event('Collections CANCELED in Zone B', '2027-02-23')]; self.at('2027-02-22T08:00')
        path, document = self.calls[0]; self.assertEqual((path, document['entity_id'], json.loads(document['value'])['n']), ('services/input_text/set_value', 'input_text.trash', {'2027-02-23': ['x', '']}))
        self.at('2027-02-22T08:29'); self.assertEqual((self.reads, self.calls), (1, [])); self.offline = True
        self.at('2027-02-22T08:30'); self.assertEqual((self.reads, self.calls), (2, [])); self.at('2027-02-22T08:35'); self.assertEqual(self.reads, 2)
        self.at('2027-02-22T08:40'); self.assertEqual(self.reads, 3); self.assertEqual(len(self.at('2027-02-22T12:00')), 2)      # what is known is still told
        self.offline = False; self.at('2027-02-22T12:10'); self.assertEqual(len(self.calls), 1)

    def test_a_notice_taken_back_is_gone(self):
        self.events = [event('Collections CANCELED in Zone B', '2027-02-23')]; self.at('2027-02-22T08:00'); self.events = []
        self.assertEqual(self.at('2027-02-22T12:00'), []); self.assertEqual(json.loads(self.calls[0][1]['value'])['n'], {})

    def test_an_unreadable_state_file_starts_over(self):
        for text in ('', '[]', '{"found":1,"told":{}}'): t.STATE.write_text(text); self.assertEqual(self.watch.load(), {'found': {}, 'told': {}})

    def test_the_worker_only_works_while_installed_and_survives_errors(self):
        settings = Path(t.STATE.parent) / 'settings.json'; patch.object(t, 'SETTINGS', settings).start(); steps = []
        class Stop(BaseException): pass
        states = iter([False, OSError(), True, True])
        def active():
            s = next(states)
            if isinstance(s, Exception): raise s
            return s
        def wait(_):
            steps.append(_)
            if len(steps) == 3: settings.write_text(json.dumps(SETTINGS))
            if len(steps) == 4: raise Stop
        with patch.object(t.Watch, 'step') as step, self.assertRaises(Stop): t.worker(self.api, active, wait)
        step.assert_called_once_with(SETTINGS, active=active)


if __name__ == '__main__':
    unittest.main()
