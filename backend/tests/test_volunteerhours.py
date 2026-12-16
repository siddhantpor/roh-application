#!/usr/bin/env python

# Tests for Volunteer Hours (/admin/hours and /admin/hours/<user_id>)

import datetime
import os
import random
import re
import sys
import unittest
from unittest import mock

import psycopg

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ['APP_SECRET_KEY'] = 'mock-secret-key'
os.environ['DATABASE_URL'] = 'mock/database/url'

import app as roh
import databasepostgresql as database
import notifications


def account(user_id, name, email, is_admin=False, approved=True):
    return {'user_id': user_id, 'username': email, 'email': email, 'display_name': name,
            'is_admin': is_admin, 'approved': approved, 'pending': False, 'phone': None,
            'auth0_sub': f'auth0|{user_id}'}

ADMIN = account(1, 'Alice', 'alice@example.com', is_admin=True)
BOB = account(2, 'Bob Smith', 'bob@example.com')
CHARLIE = account(3, 'charlie', 'chuck@example.org')
DANA = account(4, '', 'dana@example.com')
MEMBER_ONLY = account(5, 'Eve', 'eve@example.com')

EVENTS = {1: ('2026-11-01', 'Food Drive'), 2: ('2026-11-15', 'Park Cleanup'),
          3: ('2026-12-01', 'Toy Drive'), 4: ('2026-12-05', 'Bake Sale')}


def postgres_date(value):
    # Postgres rejects invalid dates in "%s::date" with this error
    try:
        return datetime.date.fromisoformat(value)
    except ValueError:
        raise psycopg.errors.InvalidDatetimeFormat(
            f'invalid input syntax for type date: "{value}"') from None


class MockDatabase:

    def __init__(self):
        self.accounts = {u['user_id']: dict(u) for u in (ADMIN, BOB, CHARLIE, DANA, MEMBER_ONLY)}
        self.events = {event_id: {'event_id': event_id, 'event_date': date, 'event_title': title,
                                  'start_time': '14:00', 'end_time': '16:00',
                                  'event_locat': 'Library'}
                       for event_id, (date, title) in EVENTS.items()}
        # (user_id, event_id) -> [check-in time, check-out time, approved], times in UTC
        self.attendance = {}

    def attend(self, user_id, event_id, checkin, checkout, approved):
        date = self.events[event_id]['event_date']
        self.attendance[(user_id, event_id)] = [
            f'{date}T{checkin}:00', f'{date}T{checkout}:00' if checkout else None, approved]

    def get_account(self, user_id):
        user = self.accounts.get(user_id)
        return dict(user) if user else None

    def get_event(self, event_id):
        event = self.events.get(event_id)
        return dict(event, checkin_code='A', checkout_code='B') if event else None

    def get_admin_hours(self, start_date=None, end_date=None, user_id=None):
        start = postgres_date(start_date) if start_date is not None else None
        end = postgres_date(end_date) if end_date is not None else None
        records = []
        for (uid, event_id), (checkin, checkout, approved) in self.attendance.items():
            user, event = self.accounts[uid], self.events[event_id]
            date = datetime.date.fromisoformat(event['event_date'])
            if (user['is_admin'] or (start and date < start) or (end and date > end)
                    or (user_id is not None and uid != user_id)):
                continue
            records.append({'user_id': uid, 'display_name': user['display_name'],
                            'email': user['email'], 'event_id': event_id,
                            'checkin_time': checkin, 'checkout_time': checkout,
                            'event_title': event['event_title'],
                            'event_date': event['event_date'],
                            'start_time': event['start_time'], 'end_time': event['end_time'],
                            'approved': approved and checkout is not None,
                            'hours': database.hours_between(checkin, checkout)})
        return sorted(records, key=lambda r: r['event_date'], reverse=True)

    def get_attendance(self, event_id):
        records = []
        for (uid, eid), (checkin, checkout, approved) in self.attendance.items():
            if eid == event_id:
                records.append({'user_id': uid, 'display_name': self.accounts[uid]['display_name'],
                                'checkin_time': checkin, 'checkin_approved': approved,
                                'checkout_time': checkout,
                                'checkout_approved': approved and checkout is not None,
                                'hours': database.hours_between(checkin, checkout)})
        return records

    def update_attendance(self, user_id, event_id, checkin_time, checkout_time, approved):
        if checkin_time is None:
            self.attendance.pop((user_id, event_id), None)
        else:
            self.attendance[(user_id, event_id)] = [checkin_time, checkout_time, approved]


class TestVolunteerHours(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        roh.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)

    def setUp(self):
        self.db = MockDatabase()
        self.db.attend(BOB['user_id'], 1, '14:00', '16:00', True)        # 2.0 approved
        self.db.attend(BOB['user_id'], 2, '14:00', '15:30', False)       # 1.5 pending
        self.db.attend(BOB['user_id'], 3, '14:00', None, False)          # missing checkout
        self.db.attend(CHARLIE['user_id'], 1, '14:00', '14:15', True)    # 0.25 approved
        self.db.attend(CHARLIE['user_id'], 4, '10:00', '13:00', True)    # 3.0 approved
        self.db.attend(DANA['user_id'], 2, '15:00', '14:00', False)      # check-out before check-in
        self.db.attend(ADMIN['user_id'], 1, '14:00', '16:00', True)      # admins are not listed
        self.get_admin_hours = mock.Mock(side_effect=self.db.get_admin_hours)
        self.patches = [
            mock.patch.object(database, '_get_pool', mock.Mock(
                side_effect=RuntimeError('Do not use the production database for tests.'))),
            mock.patch.object(database, 'count_unread_notifications', mock.Mock(return_value=0)),
            mock.patch.object(notifications, 'strip_rows', mock.Mock(return_value=[])),
            mock.patch.object(notifications, 'hours_reviewed', mock.Mock()),
            mock.patch.object(database, 'get_admin_hours', self.get_admin_hours)]
        self.patches += [
            mock.patch.object(database, name, getattr(self.db, name))
            for name in ('get_account', 'get_event', 'get_attendance', 'update_attendance')]
        for patch in self.patches:
            patch.start()
        self.client = roh.app.test_client()
        self.login(ADMIN)

    def tearDown(self):
        for patch in self.patches:
            patch.stop()

    def login(self, user):
        with self.client.session_transaction() as session:
            session['user_id'] = user['user_id']
            session['auth0_sub'] = user['auth0_sub']

    def hours_page(self, **args):
        response = self.client.get('/admin/hours', query_string=args)
        self.assertEqual(response.status_code, 200)
        return response.get_data(as_text=True)

    def rows(self, html):
        # {member name: [events, approved hours, pending hours, missing checkouts]}
        rows = {}
        for row in re.findall(r'<tr>\s*<td>(.*?)</tr>', html, re.S):
            cells = re.findall(r'<td>(.*?)</td>', '<td>' + row, re.S)
            if len(cells) == 5:
                name = re.search(r'">(.*?)</a>', cells[0]).group(1)
                rows[name] = [cell.strip() for cell in cells[1:]]
        return rows

    def names(self, html):
        return list(self.rows(html))

    def detail_rows(self, html):
        # [(event, date, hours, status, button)] with the tags removed
        body = re.search(r'<tbody>(.*?)</tbody>', html, re.S).group(1)
        return [tuple(re.sub(r'<[^>]*>', '', cell).strip()
                      for cell in re.findall(r'<td>(.*?)</td>', row, re.S))
                for row in re.findall(r'<tr>(.*?)</tr>', body, re.S)]

    def detail_page(self, user_id, **args):
        response = self.client.get(f'/admin/hours/{user_id}', query_string=args)
        self.assertEqual(response.status_code, 200)
        return response.get_data(as_text=True)

    # ------------------------------------------------------------------
    # Unit tests

    def test_hours_between(self):
        hours = database.hours_between
        self.assertEqual(hours('2026-12-01T14:00:00', '2026-12-01T14:00:00'), 0.0)
        self.assertEqual(hours('2026-12-01T14:00:00', '2026-12-01T14:00:01'), 0.0)
        self.assertEqual(hours('2026-12-01T14:00:00', '2026-12-01T14:20:00'), 0.33)
        self.assertEqual(hours('2026-12-01T14:00:00', '2026-12-01T15:30:00'), 1.5)
        self.assertEqual(hours('2026-12-01T23:00:00', '2026-12-02T01:00:00'), 2.0)
        self.assertIsNone(hours('2026-12-01T14:00:01', '2026-12-01T14:00:00'))
        self.assertIsNone(hours(None, '2026-12-01T14:00:00'))
        self.assertIsNone(hours('2026-12-01T14:00:00', None))

    def test_database_conversions(self):
        self.assertEqual(database._date_text(datetime.date(2026, 12, 1)), '2026-12-01')
        self.assertEqual(database._time_text(datetime.time(9, 5, 59)), '09:05')
        self.assertEqual(database._timestamp_text(
            datetime.datetime(2026, 12, 1, 14, 0, 0, 999999)), '2026-12-01T14:00:00')
        for convert in (database._date_text, database._time_text, database._timestamp_text):
            self.assertIsNone(convert(None))

    # ------------------------------------------------------------------
    # Summary table

    def test_summary_calculations(self):
        rows = self.rows(self.hours_page())
        self.assertEqual(rows['Bob Smith'], ['3', '2.0', '1.5', '1'])
        self.assertEqual(rows['charlie'], ['2', '3.25', '0', '0'])
        # Check-out before check-in: counted as an event with 0 pending hours
        self.assertEqual(rows['dana@example.com'], ['1', '0', '0', '0'])
        self.assertNotIn('Alice', rows)
        self.assertNotIn('Eve', rows)
        self.get_admin_hours.assert_called_with(None, None)

    def test_sorted_by_name(self):
        self.assertEqual(self.names(self.hours_page()),
                         ['Bob Smith', 'charlie', 'dana@example.com'])

    def test_search(self):
        for search, expected in (('bob', ['Bob Smith']), ('BOB SMITH', ['Bob Smith']),
                                 ('  smith  ', ['Bob Smith']), ('chuck@', ['charlie']),
                                 ('example.org', ['charlie']), ('dana', ['dana@example.com']),
                                 ('example.com', ['Bob Smith', 'dana@example.com']),
                                 ('', ['Bob Smith', 'charlie', 'dana@example.com']),
                                 ('   ', ['Bob Smith', 'charlie', 'dana@example.com'])):
            self.assertEqual(self.names(self.hours_page(search=search)), expected, search)

    def test_search_no_results(self):
        for search in ('zzz', 'alice', '%', '<b>bob</b>'):
            html = self.hours_page(search=search)
            self.assertEqual(self.rows(html), {})
            self.assertIn('No attendance records match these filters.', html)
        self.assertIn('value="&lt;b&gt;bob&lt;/b&gt;"', html)

    def test_date_filters(self):
        html = self.hours_page(start_date='2026-11-10', end_date='2026-12-01')
        self.get_admin_hours.assert_called_with('2026-11-10', '2026-12-01')
        self.assertIn('value="2026-11-10"', html)
        self.assertEqual(self.rows(html)['Bob Smith'], ['2', '0', '1.5', '1'])
        self.assertNotIn('charlie', self.rows(html))

        self.assertEqual(self.names(self.hours_page(start_date='2026-12-05')), ['charlie'])
        self.assertEqual(self.names(self.hours_page(end_date='2026-11-01')),
                         ['Bob Smith', 'charlie'])

    def test_date_range_boundaries(self):
        for start, end, included in (('2026-12-01', '2026-12-01', True),
                                     ('2026-12-02', None, False), ('2026-11-30', None, True),
                                     (None, '2026-11-30', False), (None, '2026-12-01', True)):
            html = self.detail_page(BOB['user_id'], start_date=start or '', end_date=end or '')
            self.assertEqual('Toy Drive' in html, included, (start, end))

    def test_combined_filters(self):
        html = self.hours_page(search='example.com', start_date='2026-11-15',
                               end_date='2026-11-15')
        self.assertEqual(self.rows(html), {'Bob Smith': ['1', '0', '1.5', '0'],
                                           'dana@example.com': ['1', '0', '0', '0']})

    def test_clear_filters(self):
        # "Clear filters" sends empty values, must mean "no filter"
        html = self.hours_page(start_date='', end_date='', search='')
        self.get_admin_hours.assert_called_with(None, None)
        self.assertEqual(len(self.rows(html)), 3)

    def test_start_after_end(self):
        response = self.client.get('/admin/hours', query_string={
            'start_date': '2026-12-31', 'end_date': '2026-01-01'})
        self.assertEqual(response.status_code, 400)
        html = response.get_data(as_text=True)
        self.assertIn('End date must be on or after the start date.', html)
        self.assertEqual(self.rows(html), {})
        self.get_admin_hours.assert_not_called()
        self.hours_page(start_date='2026-12-01', end_date='2026-12-01')

    def test_invalid_dates_are_rejected(self):
        # Invalid dates used to reach PostgreSQL and cause a 500 error
        # Only YYYY-MM-DD is accepted
        for value in ('abc', '2026-13-01', '2026-02-30', "2026-01-01' OR 1=1",
                      '2026-W50-3', '20261209', '2026-12-09T10:00'):
            for key, message in (('start_date', 'Enter a valid start date.'),
                                 ('end_date', 'Enter a valid end date.')):
                response = self.client.get('/admin/hours', query_string={key: value})
                self.assertEqual(response.status_code, 400, value)
                self.assertIn(message, response.get_data(as_text=True))
        self.get_admin_hours.assert_not_called()

    def test_links_to_member_details_keep_filters(self):
        html = self.hours_page(start_date='2026-11-01', search='bob smith')
        self.assertIn('href="/admin/hours/2?start_date=2026-11-01&amp;end_date=&amp;'
                      'search=bob%20smith"', html)

    # ------------------------------------------------------------------
    # Member details

    def test_member_details(self):
        html = self.detail_page(BOB['user_id'])
        self.get_admin_hours.assert_called_with(None, None, BOB['user_id'])
        self.assertIn('<p class="box-subtitle">Bob Smith</p>', html)
        self.assertIn('2.0 approved hours', html)
        self.assertIn('1.5 pending hours', html)
        self.assertIn('data-time="2:00 PM - 4:00 PM"', html)
        self.assertEqual(self.detail_rows(html), [
            ('Toy Drive', 'Tue, Dec 1, 2026', '—', 'Missing check-out', 'Review'),
            ('Park Cleanup', 'Sun, Nov 15, 2026', '1.5', 'Pending', 'Review'),
            ('Food Drive', 'Sun, Nov 1, 2026', '2.0', 'Approved', 'Edit')])
        # The pop-up gets New York times (14:00 UTC is 9:00 AM)
        self.assertIn('data-checkin="2026-12-01T09:00" data-checkout=""', html)
        self.assertIn('href="/admin/events/3"', html)

    def test_member_details_special_cases(self):
        html = self.detail_page(DANA['user_id'])
        self.assertIn('<p class="box-subtitle">Member</p>', html)
        self.assertEqual(self.detail_rows(html),
                         [('Park Cleanup', 'Sun, Nov 15, 2026', '—', 'Pending', 'Review')])

        html = self.detail_page(MEMBER_ONLY['user_id'])
        self.assertIn('>0 approved hours', html)
        self.assertIn('>0 pending hours', html)
        self.assertIn('No hours yet.', html)

        html = self.detail_page(CHARLIE['user_id'], start_date='2026-12-01')
        self.assertIn('3.0 approved hours', html)
        self.assertIn('From Tue, Dec 1, 2026', html)

        html = self.detail_page(BOB['user_id'], end_date='2026-1-5')
        self.assertIn('Up to Mon, Jan 5, 2026', html)
        self.assertIn('No hours for these dates.', html)

    def test_member_details_errors(self):
        for path in ('/admin/hours/999', f"/admin/hours/{ADMIN['user_id']}", '/admin/hours/abc',
                     '/admin/hours/-1'):
            self.assertEqual(self.client.get(path).status_code, 404, path)
        for dates in ({'start_date': 'abc'}, {'end_date': '2026-02-30'},
                      {'start_date': '2026-12-31', 'end_date': '2026-01-01'}):
            response = self.client.get(f"/admin/hours/{BOB['user_id']}", query_string=dates)
            self.assertEqual(response.status_code, 400, dates)
        self.get_admin_hours.assert_not_called()

    def test_list_and_details_agree(self):
        rows = self.rows(self.hours_page())
        for user in (BOB, CHARLIE, DANA):
            events, approved, pending, missing = rows[user['display_name'] or 'Member']
            html = self.detail_page(user['user_id'])
            self.assertIn(f'>{approved} approved hours', html)
            self.assertIn(f'>{pending} pending hours', html)
            self.assertEqual(len(self.detail_rows(html)), int(events))
            self.assertEqual(html.count('Missing check-out'), int(missing))

    # ------------------------------------------------------------------
    # Updates after changes on the Review Hours pages (integration)

    def test_updates_after_approval(self):
        response = self.client.post('/admin/events/2/handleapprove', data={'user_id': '2'})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.rows(self.hours_page())['Bob Smith'], ['3', '3.5', '0', '1'])
        self.assertIn('3.5 approved hours', self.detail_page(BOB['user_id']))
        # The message shows once, then goes away
        self.client.post('/admin/events/2/handleapprove', data={'user_id': '2'})
        for shown in (1, 0):
            html = self.client.get('/admin/events/2/hours').get_data(as_text=True)
            self.assertEqual('Approved Bob Smith' in html, bool(shown))

    def test_approve_all_skips_missing_checkouts(self):
        self.db.attend(CHARLIE['user_id'], 3, '14:00', '15:00', False)
        self.client.post('/admin/events/3/handleapproveall')
        rows = self.rows(self.hours_page())
        self.assertEqual(rows['charlie'], ['3', '4.25', '0', '0'])
        self.assertEqual(rows['Bob Smith'], ['3', '2.0', '1.5', '1'])

    def test_updates_after_editing_missing_checkout(self):
        response = self.client.post('/admin/events/3/hours/2/handleedit', data={
            'action': 'save', 'checkin_time': '2026-12-01T09:00',
            'checkout_time': '2026-12-01T11:45'})
        self.assertEqual(response.status_code, 204)
        self.assertIn('Saved and approved Bob Smith', self.detail_page(BOB['user_id']))
        self.assertEqual(self.rows(self.hours_page())['Bob Smith'], ['3', '4.75', '1.5', '0'])

    def test_updates_after_rejecting_entry(self):
        response = self.client.post('/admin/events/2/hours/2/handleedit', data={'action': 'reject'})
        self.assertEqual(response.status_code, 204)
        self.assertEqual(self.rows(self.hours_page())['Bob Smith'], ['2', '2.0', '0', '1'])

    def test_invalid_edit_changes_nothing(self):
        before = {k: list(v) for k, v in self.db.attendance.items()}
        for checkin, checkout, errors in (
                ('2026-11-15T10:00', '2026-11-15T10:00',
                 {'checkout_time': 'Check-out must be after check-in.'}),
                ('', 'abc', {'checkin_time': 'Select a check-in time.',
                             'checkout_time': 'Enter a valid check-out time.'})):
            response = self.client.post('/admin/events/2/hours/2/handleedit', data={
                'action': 'save', 'checkin_time': checkin, 'checkout_time': checkout})
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.get_json(), {'errors': errors})
        self.assertEqual(self.db.attendance, before)

    def test_review_hours_table(self):
        self.db.attend(BOB['user_id'], 4, '14:00', '15:30', False)
        self.db.attend(DANA['user_id'], 4, '14:00', None, False)
        html = self.client.get('/admin/events/4/hours').get_data(as_text=True)
        # Missing check-outs first, then pending, then approved
        rows = [(row[1], row[2], row[3], row[4]) for row in self.detail_rows(html)]
        self.assertEqual(rows, [('9:00 AM', '—', '—', 'Missing check-out'),
                                ('9:00 AM', '10:30 AM', '1.5', 'Pending'),
                                ('5:00 AM', '8:00 AM', '3.0', 'Approved')])
        self.assertEqual(html.count('/handleapprove"'), 1)
        self.assertIn('Approve All 1', html)

        self.db.attendance.clear()
        html = self.client.get('/admin/events/4/hours').get_data(as_text=True)
        self.assertIn('No check-ins yet.', html)
        self.assertNotIn('Approve All', html)

    def test_old_edit_page_is_gone(self):
        self.assertEqual(self.client.get('/admin/events/2/hours/2').status_code, 404)
        for path in ('/admin/hours/2', '/admin/events/2/hours'):
            html = self.client.get(path).get_data(as_text=True)
            self.assertNotIn('href="/admin/events/2/hours/2"', html)
            self.assertIn('edit-hours-button', html)
            self.assertIn('id="edit-hours-dialog"', html)

    # ------------------------------------------------------------------
    # Access and stress testing

    def test_access_restrictions(self):
        self.login(BOB)
        self.assertEqual(self.client.get('/admin/hours').status_code, 403)
        self.assertEqual(self.client.get('/admin/hours/2').status_code, 403)
        self.client = roh.app.test_client()
        self.assertIn('/login', self.client.get('/admin/hours').headers['Location'])
        self.get_admin_hours.assert_not_called()

    def test_many_attendance_records(self):
        rng = random.Random(333)
        self.db.attendance.clear()
        for event_id in range(10, 60):
            day = datetime.date(2026, 1, 1) + datetime.timedelta(days=event_id * 6)
            self.db.events[event_id] = {'event_id': event_id, 'event_date': day.isoformat(),
                                        'start_time': '14:00', 'end_time': '16:00',
                                        'event_title': f'Event {event_id}'}
        for user_id in range(100, 400):
            self.db.accounts[user_id] = account(user_id, f'Volunteer {user_id}',
                                                f'v{user_id}@example.com')
            for event_id in rng.sample(range(10, 60), rng.randrange(0, 15)):
                minutes = rng.randrange(-30, 600)
                checkout = None if rng.random() < 0.1 else (
                    datetime.datetime(2026, 1, 1, 9) + datetime.timedelta(minutes=minutes)
                ).strftime('%H:%M')
                self.db.attend(user_id, event_id, '09:00', checkout, rng.random() < 0.5)

        rows = self.rows(self.hours_page())
        records = self.db.get_admin_hours()
        self.assertEqual(len(rows), len({r['user_id'] for r in records}))
        self.assertEqual(sum(int(r[0]) for r in rows.values()), len(records))
        self.assertEqual(sum(int(r[3]) for r in rows.values()),
                         sum(r['checkout_time'] is None for r in records))
        total = sum(float(r[1]) + float(r[2]) for r in rows.values())
        self.assertAlmostEqual(total, sum(r['hours'] or 0 for r in records), places=1)

if __name__ == '__main__':
    unittest.main(verbosity=2, module='test_volunteerhours')
