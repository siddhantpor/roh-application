#!/usr/bin/env python

# Tests for member check-in and check-out codes

import datetime
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ['APP_SECRET_KEY'] = 'mock-secret-key'
os.environ['DATABASE_URL'] = 'mock/database/url'

import app as roh
import databasepostgresql as database
import notifications
import utils
from base import BaseTestCase

ADMIN = {'user_id': 1, 'display_name': 'Alice', 'is_admin': True, 'approved': True,
         'auth0_sub': 'auth0|mock_admin', 'username': 'alice'}
MEMBER = {'user_id': 2, 'display_name': 'Bob', 'is_admin': False, 'approved': True,
          'auth0_sub': 'auth0|mock_member', 'username': 'bob'}


class TestCheckin(unittest.TestCase):

    def setUp(self):
        self.event = {'event_id': 1, 'event_title': 'Park Cleanup',
                      'event_date': '2026-11-07', 'end_time': '12:00',
                      'checkin_code': 'APPLE12', 'checkout_code': 'PEAR34'}
        accounts = {user['user_id']: user for user in (ADMIN, MEMBER)}
        self.db = {
            '_get_pool': mock.Mock(
                side_effect=RuntimeError('Do not use the production database for tests.')),
            'get_account': mock.Mock(side_effect=accounts.get),
            'get_event': mock.Mock(return_value=self.event),
            'get_rsvp': mock.Mock(return_value=True),
            'get_checkin': mock.Mock(return_value=None),
            'add_checkin': mock.Mock(return_value=True),
            'add_checkout': mock.Mock(return_value=True),
            'set_event_codes': mock.Mock(return_value=True)}
        patches = [
            mock.patch.multiple(database, **self.db),
            mock.patch.object(notifications, 'hours_to_review', mock.Mock()),
            # 10 AM in New York, during the event
            mock.patch.object(roh.checkin, '_now_utc', return_value='2026-11-07T15:00:00'),
            mock.patch.dict(roh.app.config, TESTING=True, WTF_CSRF_ENABLED=False)]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        self.client = roh.app.test_client()

    def login(self, user):
        with self.client.session_transaction() as session:
            session['user_id'] = user['user_id']
            session['auth0_sub'] = user['auth0_sub']

    def enter_code(self, action, code):
        return self.client.post(f'/member/events/1/handle{action}', data={'code': code})

    def test_checkin(self):
        self.login(MEMBER)
        response = self.enter_code('checkin', 'WRONG')
        self.assertIn('msg_event_id=1', response.location)
        self.db['add_checkin'].assert_not_called()

        # Case and spaces are ignored
        response = self.enter_code('checkin', ' apple 12 ')
        self.assertEqual(response.location, '/member/events#event-1')
        self.assertEqual(self.db['add_checkin'].call_args.args[:2], (2, 1))

    def test_checkin_requires_rsvp(self):
        self.login(MEMBER)
        self.db['get_rsvp'].return_value = False
        self.enter_code('checkin', 'APPLE12')
        self.db['add_checkin'].assert_not_called()

    def test_checkout(self):
        self.login(MEMBER)
        response = self.enter_code('checkout', 'PEAR34')
        self.assertIn('never+checked+in', response.location)
        self.db['add_checkout'].assert_not_called()

        self.db['get_checkin'].return_value = {'time': '2026-11-07T14:00:00', 'approved': False}
        with mock.patch.object(utils, 'today', return_value=datetime.date(2026, 11, 7)):
            response = self.enter_code('checkout', 'pear34')
        self.assertEqual(response.location, '/member/events#event-1')
        self.assertEqual(self.db['add_checkout'].call_args.args[:2], (2, 1))

    def test_checkout_time(self):
        self.login(MEMBER)
        self.db['get_checkin'].return_value = {'time': '2026-11-07T14:00:00', 'approved': False}
        now = '2026-11-07T17:10:00'
        # (day the code is entered, saved check-out time). 12:00 in New York is 17:00 UTC.
        message = 'Checked out of Park Cleanup. Waiting for admin approval.'
        for day, expected, flashes in ((7, now, []),
                                       (9, '2026-11-07T17:00:00', [('message', message)])):
            with mock.patch.object(utils, 'today', return_value=datetime.date(2026, 11, day)), \
                    mock.patch.object(roh.checkin, '_now_utc', return_value=now):
                self.enter_code('checkout', 'PEAR34')
            self.db['add_checkout'].assert_called_with(2, 1, expected)
            with self.client.session_transaction() as session:
                self.assertEqual(session.get('_flashes', []), flashes)

    def test_event_leaves_registered_once_approved(self):
        self.login(MEMBER)
        self.event.update(start_time='09:00', event_locat='Park', attending=1)
        # On the event day and two days later
        for day, approved in ((7, False), (9, False), (7, True), (9, True)):
            rows = [(1, True, datetime.datetime(2026, 11, 7, 14), approved),
                    (1, False, datetime.datetime(2026, 11, 7, 17), approved)]
            pool = mock.MagicMock()
            connection = pool.connection.return_value.__enter__.return_value
            connection.execute.return_value.fetchall.return_value = rows
            with self.subTest(day=day, approved=approved), \
                    mock.patch.object(database, '_get_pool', return_value=pool), \
                    mock.patch.multiple(
                        database, get_events=mock.Mock(side_effect=lambda: [dict(self.event)]),
                        get_rsvps_for_user=mock.Mock(return_value={1: True}),
                        get_unread_by_kind=mock.Mock(return_value={}),
                        count_unread_notifications=mock.Mock(return_value=0)), \
                    mock.patch.object(utils, 'today', return_value=datetime.date(2026, 11, day)):
                registered = self.client.get('/member/events').get_data(as_text=True)
                other = self.client.get('/member/events?tab=other').get_data(as_text=True)
                if approved:
                    self.assertNotIn('Park Cleanup', registered)
                else:
                    self.assertIn('Checked out: 9:00 AM - 12:00 PM · Waiting for admin approval',
                                  registered)
                    self.assertEqual('>Waiting for Approval</h2>' in registered, day != 7)
                self.assertNotIn('Park Cleanup', other)

    def test_hours_notification(self):
        with mock.patch.object(database, 'add_notifications') as add:
            notifications.hours_reviewed(2, self.event, True, 2.0)
        self.assertEqual(add.call_args.args[3], 'Your approved hours for this event: 2.0')

    def test_generated_codes_work(self):
        self.login(ADMIN)
        response = self.client.post('/admin/events/1/handlecodes')
        self.assertEqual(response.location, '/admin/events')
        event_id, checkin_code, checkout_code = self.db['set_event_codes'].call_args.args
        self.assertEqual(event_id, 1)
        self.assertNotEqual(checkin_code, checkout_code)

        self.event.update(checkin_code=checkin_code, checkout_code=checkout_code)
        self.login(MEMBER)
        self.enter_code('checkin', checkin_code.lower())
        self.db['add_checkin'].assert_called_once()

    def test_regenerate_one_code(self):
        self.login(ADMIN)
        self.client.post('/admin/events/1/handlecodes', data={'which': 'checkin'})
        _, checkin_code, checkout_code = self.db['set_event_codes'].call_args.args
        self.assertNotEqual(checkin_code, 'APPLE12')
        self.assertEqual(checkout_code, 'PEAR34')


class TestCheckinDatabase(BaseTestCase):

    def setUp(self):
        super().setUp()
        self.event_id = self.add_event()
        self.add_rsvp(self.event_id)

    def enter_code(self, action, code):
        return self.client.post(f'/member/events/{self.event_id}/handle{action}',
                                data={'code': code})

    def attendance(self):
        """Return the saved (is_checkin, time, approved) rows, check-in first."""
        return self.db.execute('SELECT is_checkin, time, approved FROM attendance '
                               'ORDER BY is_checkin DESC').fetchall()

    def test_checkin_twice(self):
        """Path: a second check-in shows an error and keeps the first time."""
        self.login_as('student')
        self.enter_code('checkin', 'APPLE12')
        before = self.attendance()
        self.assertEqual(len(before), 1)
        response = self.enter_code('checkin', 'APPLE12')
        self.assertIn('already+checked+in', response.location)
        self.assertEqual(self.attendance(), before)

    def test_checkout_twice(self):
        """Path: a second check-out shows an error and keeps the first time."""
        self.login_as('student')
        self.enter_code('checkin', 'APPLE12')
        self.enter_code('checkout', 'PEAR34')
        before = self.attendance()
        self.assertEqual(len(before), 2)
        response = self.enter_code('checkout', 'PEAR34')
        self.assertIn('already+checked+out', response.location)
        self.assertEqual(self.attendance(), before)

    def test_checkin_when_event_ends(self):
        """Boundary: check-in works one minute before the event ends, but not at the end."""
        self.login_as('student')
        # The event ends at 12:00 in New York, which is 16:00 UTC in June
        for now, rows in (('2099-06-01T16:00:00', 0), ('2099-06-01T15:59:00', 1)):
            with self.subTest(now=now), \
                    mock.patch.object(roh.checkin, '_now_utc', return_value=now):
                self.enter_code('checkin', 'APPLE12')
                self.assertEqual(len(self.attendance()), rows)

    def test_checkout_after_event_ended(self):
        """Path: a student who checked in can still check out late."""
        event_id = self.add_event(date='2026-01-05')
        self.add_attendance(event_id, '2026-01-05T15:00')
        self.login_as('student')
        self.client.post(f'/member/events/{event_id}/handlecheckout', data={'code': 'PEAR34'})
        self.assertEqual(len(self.attendance()), 2)

    def test_codes_after_event_ended(self):
        """Path: an ended event keeps its codes, and the admin sees why."""
        event_id = self.add_event(date='2026-01-05')
        self.login_as('admin')
        response = self.client.post(f'/admin/events/{event_id}/handlecodes',
                                    follow_redirects=True)
        self.assertIn('This event has ended', response.get_data(as_text=True))
        codes = self.db.execute('SELECT checkin_code, checkout_code FROM events '
                                'WHERE event_id = %s', [event_id]).fetchone()
        self.assertEqual(codes, ('APPLE12', 'PEAR34'))

    def test_edited_checkout_in_year_9999(self):
        """Regression: the last time the date picker allows crashed the page."""
        self.add_attendance(self.event_id, '2099-06-01T14:00')
        self.login_as('admin')
        response = self.client.post(
            f"/admin/events/{self.event_id}/hours/{self.users['student']['user_id']}/handleedit",
            data={'action': 'save', 'checkin_time': '2099-06-01T10:00',
                  'checkout_time': '9999-12-31T23:59'})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json['errors'],
                         {'checkout_time': 'Enter a valid check-out time.'})

    def test_edited_checkout_must_be_after_checkin(self):
        """Boundary: check-out one minute before, equal to, and after check-in."""
        self.add_attendance(self.event_id, '2099-06-01T14:00')
        self.login_as('admin')
        url = (f"/admin/events/{self.event_id}/hours/"
               f"{self.users['student']['user_id']}/handleedit")
        for checkout, status, rows in (('09:59', 400, 1), ('10:00', 400, 1), ('10:01', 204, 2)):
            with self.subTest(checkout=checkout):
                response = self.client.post(url, data={
                    'action': 'save', 'checkin_time': '2099-06-01T10:00',
                    'checkout_time': f'2099-06-01T{checkout}'})
                self.assertEqual(response.status_code, status)
                self.assertEqual(len(self.attendance()), rows)


if __name__ == '__main__':
    unittest.main()
