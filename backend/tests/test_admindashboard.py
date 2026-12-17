#!/usr/bin/env python

# Tests for the admin dashboard (/admin/events)

import datetime
import os
import random
import re
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ['APP_SECRET_KEY'] = 'mock-secret-key'
os.environ['DATABASE_URL'] = 'mock/database/url'

import app as roh
import databasepostgresql as database
import notifications

NEW_YORK = roh.utils.LOCAL_TIMEZONE
TODAY = datetime.datetime.now(NEW_YORK).date()

ADMIN = {'user_id': 1, 'display_name': 'Alice', 'is_admin': True, 'approved': True,
         'pending': False, 'auth0_sub': 'auth0|mock_admin', 'username': 'alice'}
MEMBER = {'user_id': 2, 'display_name': 'Bob', 'is_admin': False, 'approved': True,
          'pending': False, 'auth0_sub': 'auth0|mock_member', 'username': 'bob'}
PENDING = {'user_id': 3, 'display_name': 'Charlie', 'is_admin': False, 'approved': False,
           'pending': True, 'auth0_sub': 'auth0|mock_pending', 'username': 'charlie'}


def day(offset):
    # A date relative to today, e.g. day(-1) is yesterday and day(1) is tomorrow
    return (TODAY + datetime.timedelta(days=offset)).isoformat()


def make_event(event_id, date, start_time, end_time, title=None, attending=0):
    return {'event_id': event_id, 'event_date': date, 'start_time': start_time,
            'end_time': end_time, 'event_title': title or f'Event {event_id}',
            'event_descrip': '', 'event_locat': 'Princeton Public Library',
            'cert_description': '', 'graphic_link': None, 'graphic_public_id': None,
            'checkin_code': f'APPLE{event_id:02d}', 'checkout_code': f'PEAR{event_id:02d}',
            'attending': attending, 'event_lat': None, 'event_lng': None}


class MockDatabase:

    def __init__(self):
        self.accounts = {u['user_id']: u for u in (ADMIN, MEMBER, PENDING)}
        self.events = {}
        self.pending_ids = set()
        self.rsvps = {}

    def add(self, *args, **kwargs):
        event = make_event(*args, **kwargs)
        self.events[event['event_id']] = event
        return event['event_id']

    def get_account(self, user_id):
        return dict(self.accounts[user_id])

    def get_events(self, start_date=None, end_date=None):
        # ORDER BY e.event_date, e.event_starttime
        return [dict(e) for e in sorted(self.events.values(),
                                        key=lambda e: (e['event_date'], e['start_time']))]

    def get_event(self, event_id):
        event = self.events.get(event_id)
        return dict(event) if event else None

    def get_pending_hours_event_ids(self):
        return set(self.pending_ids)

    def get_event_rsvps(self, event_id):
        return self.rsvps.get(event_id, [])

    def update_event(self, event_id, date, start_time, end_time, title, description,
                     cert_description, location, url, public_id, event_lat=None,
                     event_lng=None):
        self.events[event_id].update(event_date=date, start_time=start_time,
                                     end_time=end_time, event_title=title,
                                     event_locat=location)


class TestAdminDashboard(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        roh.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)

    @classmethod
    def tearDownClass(cls):
        pass

    def setUp(self):
        self.db = MockDatabase()
        self.patches = [
            mock.patch.object(database, '_get_pool', mock.Mock(
                side_effect=RuntimeError('Do not use the production database for tests.'))),
            mock.patch.object(database, 'count_unread_notifications', mock.Mock(return_value=0)),
            mock.patch.object(notifications, 'strip_rows', mock.Mock(return_value=[])),
            mock.patch.object(notifications, 'event_updated', mock.Mock()),
            mock.patch.object(database, 'get_attendance', mock.Mock(return_value=[]))]
        self.patches += [
            mock.patch.object(database, name, getattr(self.db, name))
            for name in ('get_account', 'get_events', 'get_event',
                         'get_pending_hours_event_ids', 'get_event_rsvps', 'update_event')]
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

    def tab(self, tab=None):
        url = '/admin/events' if tab is None else f'/admin/events?tab={tab}'
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        return response.get_data(as_text=True)

    def titles(self, tab=None):
        return re.findall(r'<h2 class="box-title">([^<]*)</h2>', self.tab(tab))

    # ------------------------------------------------------------------
    # Unit tests

    def test_has_ended_boundaries(self):
        # _has_ended takes the current time as an argument, so we can pass
        # a fixed time (noon on Dec 9) and test the exact minute boundaries.
        now = datetime.datetime(2026, 12, 9, 12, 0, tzinfo=NEW_YORK)
        for end_time, ended in (('11:59', True), ('12:00', True), ('12:01', False)):
            event = make_event(1, '2026-12-09', '09:00', end_time)
            self.assertEqual(roh._has_ended(event, now), ended, end_time)
        self.assertTrue(roh._has_ended(make_event(1, '2026-12-08', '22:00', '23:59'), now))
        self.assertFalse(roh._has_ended(make_event(1, '2026-12-10', '00:00', '00:01'), now))
        # The event time is local (New York) time
        self.assertFalse(roh._has_ended(make_event(1, '2026-12-09', '09:00', '12:01'),
                                        now.astimezone(datetime.timezone.utc)))

    def test_format_filters(self):
        format_date, format_time = roh.utils.format_date, roh.utils.format_time
        self.assertEqual(format_date('2026-12-09'), '12-09-2026')
        self.assertEqual(format_date('2026-12-09T23:59:00'), '12-09-2026')
        for value in (None, ''):
            self.assertEqual(format_date(value), value)
            self.assertEqual(format_time(value), value)
        self.assertEqual(format_date('not a date'), 'not a date')
        self.assertEqual(format_time('00:00'), '12:00 AM')
        self.assertEqual(format_time('12:00'), '12:00 PM')
        self.assertEqual(format_time('23:59'), '11:59 PM')
        self.assertEqual(format_time('25:00'), '25:00')

    # ------------------------------------------------------------------
    # Classification

    def test_classification_and_ordering(self):
        self.db.add(1, day(30), '10:00', '11:00', 'Next Month')
        self.db.add(2, day(1), '18:00', '19:00', 'Tomorrow Evening')
        self.db.add(3, day(1), '08:00', '09:00', 'Tomorrow Morning')
        self.db.add(4, day(-30), '10:00', '11:00', 'Last Month')
        self.db.add(5, day(-1), '10:00', '11:00', 'Yesterday')
        self.db.add(6, day(-365), '10:00', '11:00', 'Last Year')
        # Upcoming: soonest first.  Past: most recent first.
        self.assertEqual(self.titles(), ['Tomorrow Morning', 'Tomorrow Evening', 'Next Month'])
        self.assertEqual(self.titles('upcoming'), self.titles())
        self.assertEqual(self.titles('past'), ['Yesterday', 'Last Month', 'Last Year'])

    def test_pending_tab(self):
        self.db.add(1, day(-8), '10:00', '11:00', 'Past With Pending Hours')
        self.db.add(2, day(-7), '10:00', '11:00', 'Past All Approved')
        self.db.add(3, day(1), '10:00', '11:00', 'Upcoming With Check-ins')
        self.db.add(4, day(-38), '10:00', '11:00', 'Older With Pending Hours')
        # 999 is a pending id with no matching event; it should be ignored.
        self.db.pending_ids = {1, 3, 4, 999}
        self.assertEqual(self.titles('pending'),
                         ['Past With Pending Hours', 'Older With Pending Hours'])
        html = self.tab('pending')
        self.assertIn('href="/admin/events/1/hours"', html)
        self.assertIn('Review Hours', html)
        self.assertNotIn('/admin/events/1/edit', html)

    def test_pending_tab_updates_after_approval(self):
        self.db.add(1, day(-8), '10:00', '11:00', 'Food Drive')
        self.db.pending_ids = {1}
        self.assertEqual(self.titles('pending'), ['Food Drive'])
        self.db.pending_ids = set()
        self.assertEqual(self.titles('pending'), [])
        self.assertEqual(self.titles('past'), ['Food Drive'])

    def test_classification_changes_after_edit(self):
        self.db.add(1, day(1), '10:00', '15:00', 'Bake Sale')
        self.assertEqual(self.titles('upcoming'), ['Bake Sale'])
        with mock.patch.object(roh, 'datetime', wraps=datetime) as mock_datetime:
            # At noon, move the event to 12:00-1:00 PM today
            noon = datetime.datetime.combine(TODAY, datetime.time(12), tzinfo=NEW_YORK)
            mock_datetime.datetime.now.return_value = noon
            response = self.client.post('/admin/events/1/edit', data={
                'date': day(0), 'start_time': '12:00', 'end_time': '13:00',
                'title': 'Bake Sale', 'location': 'Nassau Hall'})
            self.assertEqual(response.status_code, 302)
            self.assertEqual(self.titles('upcoming'), ['Bake Sale'])

            # At 1:00 PM it has ended
            mock_datetime.datetime.now.return_value = noon + datetime.timedelta(hours=1)
            self.assertEqual(self.titles('upcoming'), [])
            self.assertEqual(self.titles('past'), ['Bake Sale'])

            # A past event can't be edited
            response = self.client.get('/admin/events/1/edit')
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.headers['Location'].endswith('/admin/events/1'))

    def test_invalid_tab_shows_upcoming(self):
        self.db.add(1, day(10), '10:00', '11:00', 'Upcoming Event')
        self.db.add(2, day(-10), '10:00', '11:00', 'Past Event')
        for tab in ('', 'bogus', 'PAST', '<script>alert(1)</script>'):
            self.assertEqual(self.titles(tab), ['Upcoming Event'], tab)
            self.assertNotIn('alert(1)', self.tab(tab))

    def test_empty_categories(self):
        self.assertIn('No current or upcoming events.', self.tab())
        self.assertIn('No past events.', self.tab('past'))
        self.assertIn('No events awaiting hours approval.', self.tab('pending'))

        self.db.add(1, day(-8), '10:00', '11:00', 'Past Event')
        self.assertIn('No current or upcoming events.', self.tab())
        self.assertNotIn('No past events.', self.tab('past'))
        self.assertIn('No events awaiting hours approval.', self.tab('pending'))

    # ------------------------------------------------------------------
    # Dashboard contents, navigation

    def test_event_card(self):
        self.db.add(1, day(10), '09:00', '13:30', 'Food Drive', attending=1)
        self.db.add(2, day(11), '14:00', '15:00', 'Toy Drive', attending=2)
        html = self.tab()
        self.assertIn(roh.utils.format_short_date(day(10)), html)
        self.assertIn('9:00 AM - 1:30 PM', html)
        self.assertIn('<dd>Princeton Public Library</dd>', html)
        self.assertEqual(re.findall(r'<dt>Attending</dt><dd>(\d+)</dd>', html), ['1', '2'])
        self.assertIn('APPLE01', html)
        self.assertIn('PEAR01', html)
        self.assertIn('href="/admin/events/1/edit"', html)
        self.assertIn('href="/admin/events/1" class="button"', html)

    def test_titles_are_escaped(self):
        self.db.add(1, day(10), '09:00', '10:00', '<script>alert("x")</script>')
        html = self.tab()
        self.assertNotIn('<script>alert("x")</script>', html)
        self.assertIn('&lt;script&gt;', html)

    def test_navigation_to_nested_pages(self):
        html = self.tab()
        for link in ('/admin/events/create', '/admin/members', '/admin/hours'):
            self.assertIn(f'href="{link}"', html)

        self.db.add(1, day(10), '10:00', '11:00', 'Food Drive')
        for path in ('/admin/events/1', '/admin/events/1/attendees', '/admin/events/1/hours',
                     '/admin/events/1/edit', '/admin/events/create'):
            self.assertEqual(self.client.get(path).status_code, 200, path)
        self.assertIn('href="/admin/events/1/attendees"',
                      self.client.get('/admin/events/1').get_data(as_text=True))

        for path in ('/admin/events/99', '/admin/events/99/attendees',
                     '/admin/events/99/hours',
                     '/admin/events/99/edit', '/admin/events/abc'):
            self.assertEqual(self.client.get(path).status_code, 404, path)

    def test_attendees_counts(self):
        self.db.add(1, day(10), '10:00', '11:00', 'Food Drive')
        self.db.rsvps[1] = [{'user_id': 2, 'name': 'Bob', 'status': 'No Response'},
                            {'user_id': 4, 'name': 'Dana', 'status': 'Attending'},
                            {'user_id': 5, 'name': 'Eve', 'status': 'Not Attending'},
                            {'user_id': 6, 'name': 'Frank', 'status': 'Attending'}]
        html = self.client.get('/admin/events/1/attendees').get_data(as_text=True)
        for count in ('2 attending', '1 not attending', '1 no response'):
            self.assertIn(f'>{count}<', html)
        self.assertIn('Food Drive', html)
        # Attending members first, members who haven't replied last
        self.assertEqual(re.findall(r'<td>(\w+)</td>', html), ['Dana', 'Frank', 'Eve', 'Bob'])

    def test_access_restrictions(self):
        self.db.add(1, day(10), '10:00', '11:00', 'Food Drive')
        paths = ('/admin/events', '/admin/events?tab=pending', '/admin/events/1',
                 '/admin/events/1/attendees', '/admin/events/1/hours')
        for user in (MEMBER, PENDING):
            self.login(user)
            for path in paths:
                self.assertEqual(self.client.get(path).status_code, 403, path)
        self.client = roh.app.test_client()
        for path in paths:
            self.assertIn('/login', self.client.get(path).headers['Location'])

    # ------------------------------------------------------------------
    # Stress testing

    def test_many_events(self):
        # 1000 events on random days within about a year of today (never
        # today itself, so each one is clearly upcoming or clearly past)
        rng = random.Random(333)
        offsets = {}
        for event_id in range(1, 1001):
            offsets[event_id] = rng.choice([-1, 1]) * rng.randrange(1, 400)
            self.db.add(event_id, day(offsets[event_id]), '10:00', '11:00',
                        f'Event #{event_id:04d}')
        self.db.pending_ids = set(rng.sample(range(1, 1001), 300))

        expected_upcoming = {f'Event #{i:04d}' for i in offsets if offsets[i] > 0}
        expected_past = {f'Event #{i:04d}' for i in offsets if offsets[i] < 0}
        expected_pending = {f'Event #{i:04d}' for i in self.db.pending_ids if offsets[i] < 0}

        self.assertEqual(set(self.titles()), expected_upcoming)
        self.assertEqual(set(self.titles('past')), expected_past)
        self.assertEqual(set(self.titles('pending')), expected_pending)


if __name__ == '__main__':
    unittest.main(verbosity=2, module='testadmindashboard')
