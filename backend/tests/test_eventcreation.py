import copy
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

ADMIN = {'user_id': 1, 'display_name': 'Alice', 'email': 'alice@example.com',
         'phone': None, 'is_admin': True, 'approved': True, 'pending': False,
         'auth0_sub': 'auth0|mock_admin'}
MEMBER = {'user_id': 2, 'display_name': 'Bob', 'email': 'bob@example.com',
          'phone': None, 'is_admin': False, 'approved': True, 'pending': False,
          'auth0_sub': 'auth0|mock_member'}
PENDING = {'user_id': 3, 'display_name': 'Charlie', 'email': 'charlie@example.com',
           'phone': None, 'is_admin': False, 'approved': False, 'pending': True,
           'auth0_sub': 'auth0|mock_pending'}

# Far-future and far-past dates to keep tests independent of today's date
FUTURE = '2099-06-01'
PAST = '2000-06-01'

EVENT_TEMPLATE = {'date': FUTURE, 'start_time': '10:00', 'end_time': '12:00',
                  'title': 'Thanksgiving Event',
                  'location': 'Martin Luther King Drive, Lakewood Township, New Jersey',
                  'description': 'Join us as we spread kindness by providing hot meals.',
                  'cert_description': 'Provided hot meals to those in need.',
                  'lat': '', 'lng': ''}


class MockDatabase:

    def __init__(self):
        self.accounts = {u['user_id']: dict(u) for u in (ADMIN, MEMBER, PENDING)}
        self.events = {}

    def get_account(self, user_id):
        user = self.accounts.get(user_id)
        return dict(user) if user else None

    def get_event(self, event_id):
        event = self.events.get(event_id)
        return dict(event) if event else None

    def add_event(self, *details, event_lat=None, event_lng=None):
        event_id = len(self.events) + 1
        self.events[event_id] = {'event_id': event_id, 'checkin_code': None,
                                 'checkout_code': None, 'attending': 0}
        self.update_event(event_id, *details, event_lat=event_lat, event_lng=event_lng)
        return event_id

    def update_event(self, event_id, date, start_time, end_time, title, description,
                     cert_description, location, url, public_id, event_lat=None, event_lng=None):
        self.events[event_id].update(
            event_date=datetime.date.fromisoformat(date).isoformat(),
            start_time=datetime.time.fromisoformat(start_time).strftime('%H:%M'),
            end_time=datetime.time.fromisoformat(end_time).strftime('%H:%M'),
            event_title=title, event_descrip=description, cert_description=cert_description,
            event_locat=location, graphic_link=url, graphic_public_id=public_id,
            event_lat=event_lat, event_lng=event_lng)

    def set_event_codes(self, event_id, checkin_code, checkout_code):
        self.events[event_id].update(checkin_code=checkin_code, checkout_code=checkout_code)


class TestEventCreation(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        roh.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)

    def setUp(self):
        self.db = MockDatabase()
        self.event_id = self.seed_event()
        self.edit_path = f'/admin/events/{self.event_id}/edit'
        self.patches = [
            mock.patch.object(database, '_get_pool', mock.Mock(
                side_effect=RuntimeError('Do not use the production database for tests.'))),
            mock.patch.object(database, 'count_unread_notifications', mock.Mock(return_value=0)),
            mock.patch.object(notifications, 'strip_rows', mock.Mock(return_value=[])),
            mock.patch.object(notifications, 'new_event', mock.Mock()),
            mock.patch.object(notifications, 'event_updated', mock.Mock())]
        self.patches += [
            mock.patch.object(database, name, getattr(self.db, name))
            for name in ('get_account', 'get_event', 'add_event', 'update_event',
                         'set_event_codes')]
        for patch in self.patches:
            patch.start()
            self.addCleanup(patch.stop)
        self.client = roh.app.test_client()
        self.login(ADMIN)

    def seed_event(self, date=FUTURE):
        event_id = self.db.add_event(
            date, EVENT_TEMPLATE['start_time'], EVENT_TEMPLATE['end_time'],
            EVENT_TEMPLATE['title'], EVENT_TEMPLATE['description'],
            EVENT_TEMPLATE['cert_description'], EVENT_TEMPLATE['location'], None, None)
        self.db.set_event_codes(event_id, 'in-code', 'out-code')
        return event_id

    def login(self, user):
        with self.client.session_transaction() as session:
            session['user_id'] = user['user_id']
            session['auth0_sub'] = user['auth0_sub']

    def logout(self):
        with self.client.session_transaction() as session:
            session.clear()

    def create(self, **fields):
        return self.client.post('/admin/events/create', data={**EVENT_TEMPLATE, **fields})

    def edit(self, **fields):
        return self.client.post(self.edit_path, data={**EVENT_TEMPLATE, **fields})

    def event(self, event_id=None):
        return self.db.events[event_id or self.event_id]

    def assert_rejected(self, fields, msg=None):
        before = copy.deepcopy(self.db.events)
        for save in (self.create, self.edit):
            with self.subTest(action=save.__name__, fields=str(fields)[:100]):
                response = save(**fields)
                self.assertEqual(response.status_code, 400)
                if msg:
                    self.assertIn(msg, response.get_data(as_text=True))
                self.assertEqual(self.db.events, before)

    def test_logged_out_permissions(self):
        self.logout()
        before = copy.deepcopy(self.db.events)
        for path in ('/admin/events/create', self.edit_path):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 302)
                self.assertEqual(response.headers['Location'], f'/login?next={path}')

                response = self.client.post(path, data=EVENT_TEMPLATE)
                self.assertEqual(response.status_code, 302)
                self.assertEqual(response.headers['Location'], '/login?next=/')
        self.assertEqual(self.db.events, before)

    def test_member_and_pending_permissions(self):
        before = copy.deepcopy(self.db.events)
        for user in (MEMBER, PENDING):
            self.login(user)
            for path in ('/admin/events/create', self.edit_path, '/admin/events/999999999/edit'):
                with self.subTest(user=user['display_name'], path=path):
                    self.assertEqual(self.client.get(path).status_code, 403)
                    response = self.client.post(path, data={**EVENT_TEMPLATE, 'title': 'Title'})
                    self.assertEqual(response.status_code, 403)
        self.assertEqual(self.db.events, before)

    def test_admin_permissions(self):
        for path, heading in (('/admin/events/create', 'Create Event'),
                              (self.edit_path, 'Edit Event')):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertIn(heading, response.get_data(as_text=True))

    def test_create(self):
        response = self.create(title='Leadership Development', location='Princeton Public Library', 
                               lat='40.351399', lng='-74.660211')
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers['Location'], '/admin/events/2')

        event = self.event(2)
        expected = {'event_date': FUTURE, 'start_time': '10:00', 'end_time': '12:00',
                    'event_title': 'Leadership Development', 'event_locat': 'Princeton Public Library',
                    'event_descrip': EVENT_TEMPLATE['description'],
                    'cert_description': EVENT_TEMPLATE['cert_description'],
                    'event_lat': 40.351399, 'event_lng': -74.660211}
        self.assertEqual({key: event[key] for key in expected}, expected)
        self.assertTrue(event['checkin_code'])
        self.assertTrue(event['checkout_code'])
        self.assertNotEqual(event['checkin_code'], event['checkout_code'])

        html = self.client.get('/admin/events/2').get_data(as_text=True)
        self.assertIn('Event saved.', html)
        self.assertIn('Leadership Development', html)
        self.assertIn('Mon, Jun 1', html)
        self.assertIn('10:00 AM - 12:00 PM', html)

    def test_create_leave_optional_fields_blank(self):
        response = self.create(description='', cert_description='', lat='', lng='')
        self.assertEqual(response.status_code, 302)
        event = self.event(2)
        self.assertEqual(event['event_descrip'], '')
        self.assertEqual(event['cert_description'], '')
        self.assertIsNone(event['event_lat'])
        self.assertIsNone(event['event_lng'])

    def test_create_strips_whitespace(self):
        response = self.create(title='  Leadership Development ', location=' Princeton Public Library  ')
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.event(2)['event_title'], 'Leadership Development')
        self.assertEqual(self.event(2)['event_locat'], 'Princeton Public Library')

    def test_edit_loads_current_details(self):
        self.event().update(event_lat=40.351399, event_lng=-74.660211)
        html = self.client.get(self.edit_path).get_data(as_text=True)
        for value in (EVENT_TEMPLATE['title'], FUTURE, '10:00', '12:00',
                      EVENT_TEMPLATE['location'], '40.351399', '-74.660211'):
            self.assertIn(f'value="{value}"', html)
        self.assertIn(f'>{EVENT_TEMPLATE["description"]}</textarea>', html)
        self.assertIn(f'>{EVENT_TEMPLATE["cert_description"]}</textarea>', html)

    def test_edit(self):
        other_id = self.seed_event()
        other = dict(self.event(other_id))
        response = self.edit(date='2099-07-04', start_time='13:30', end_time='15:00',
                             title='Leadership Development', location='Princeton Public Library',
                             description='Build positive habits. Wear your polo shirts.',
                             cert_description='Built leadership skills.', lat='40.351399', lng='-74.660211')
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers['Location'], f'/admin/events/{self.event_id}')

        self.assertEqual(self.event(), {
            'event_id': self.event_id, 'event_date': '2099-07-04', 'start_time': '13:30',
            'end_time': '15:00', 'event_title': 'Leadership Development', 'event_locat': 'Princeton Public Library',
            'event_descrip': 'Build positive habits. Wear your polo shirts.', 'cert_description': 'Built leadership skills.',
            'event_lat': 40.351399, 'event_lng': -74.660211, 'graphic_link': None,
            'graphic_public_id': None, 'checkin_code': 'in-code', 'checkout_code': 'out-code',
            'attending': 0})
        self.assertEqual(self.event(other_id), other)
        self.assertEqual(len(self.db.events), 2)

    def test_edit_nonexistent_event(self):
        before = copy.deepcopy(self.db.events)
        self.assertEqual(self.client.get('/admin/events/999999999/edit').status_code, 404)
        response = self.client.post('/admin/events/999999999/edit', data=EVENT_TEMPLATE)
        self.assertEqual(response.status_code, 404)
        self.assertEqual(self.db.events, before)

    def test_edit_past_event(self):
        past_id = self.seed_event(PAST)
        before = copy.deepcopy(self.db.events)
        path = f'/admin/events/{past_id}/edit'
        for method in ('GET', 'POST'):
            response = self.client.open(path, method=method, data=EVENT_TEMPLATE)
            self.assertEqual(response.status_code, 302)
            self.assertEqual(response.headers['Location'], f'/admin/events/{past_id}')
            html = self.client.get(f'/admin/events/{past_id}').get_data(as_text=True)
            self.assertIn('This event has already ended, so it can no longer be edited.', html)
        self.assertEqual(self.db.events, before)

    def test_has_ended_boundary(self):
        event = {'event_date': FUTURE, 'end_time': '12:00'}
        for time, ended in (((11, 59), False), ((12, 0), True), ((12, 1), True)):
            with self.subTest(time=time):
                now = datetime.datetime(2099, 6, 1, *time, tzinfo=utils.LOCAL_TIMEZONE)
                self.assertEqual(roh._has_ended(event, now), ended)

    def test_required_fields(self):
        for field, msg in (('title', 'Enter an event title.'),
                           ('location', 'Enter an event location.'),
                           ('date', 'Select an event date.'),
                           ('start_time', 'Select a start time.'),
                           ('end_time', 'Select an end time.')):
            for value in ('', '   '):
                self.assert_rejected({field: value}, msg)

    def test_empty_request(self):
        before = copy.deepcopy(self.db.events)
        for path in ('/admin/events/create', self.edit_path):
            response = self.client.post(path)
            self.assertEqual(response.status_code, 400)
            html = response.get_data(as_text=True)
            for msg in ('Enter an event title.', 'Enter an event location.',
                        'Select an event date.', 'Select a start time.',
                        'Select an end time.'):
                self.assertIn(msg, html)
        self.assertEqual(self.db.events, before)

    def test_invalid_dates(self):
        for date in ('tomorrow', '06/01/2099', '2099-02-30', '2099-13-01'):
            self.assert_rejected({'date': date}, 'Enter a valid date.')
        self.assert_rejected({'date': PAST}, 'Select a date on or after today.')

    def test_date_boundary(self):
        with mock.patch.object(utils, 'today', return_value=datetime.date(2099, 6, 1)):
            self.assert_rejected({'date': '2099-05-31'}, 'Select a date on or after today.')
            self.assertEqual(self.create(date='2099-06-01').status_code, 302)
            self.assertEqual(self.edit(date='2099-06-01').status_code, 302)

    def test_invalid_times(self):
        for time in ('noon', '25:00', '10:60', '10:00 AM'):
            self.assert_rejected({'start_time': time}, 'Enter a valid start time.')
            self.assert_rejected({'end_time': time}, 'Enter a valid end time.')

    def test_end_time_after_start_time(self):
        for end_time in ('10:00', '09:59', '00:00'):
            self.assert_rejected({'end_time': end_time}, 'End time must be after the start time.')
        self.assertEqual(self.create(end_time='10:01').status_code, 302)
        self.assertEqual(self.edit(end_time='10:01').status_code, 302)

    def test_end_time_in_future(self):
        with mock.patch.object(roh, 'datetime', wraps=datetime) as mock_datetime:
            mock_datetime.datetime.now.return_value = datetime.datetime(2099, 6, 1, 11, 0, tzinfo=utils.LOCAL_TIMEZONE)
            for end_time in ('10:59', '11:00'):
                self.assert_rejected({'end_time': end_time}, 'End time must be in the future.')
            self.assertEqual(self.create(end_time='11:01').status_code, 302)
            self.assertEqual(self.edit(end_time='11:01').status_code, 302)

    def test_text_length_limits(self):
        for field, column, limit, msg in (
                ('title', 'event_title', 200, 'Event title must be 200 characters or fewer.'),
                ('location', 'event_locat', 300, 'Location must be 300 characters or fewer.'),
                ('description', 'event_descrip', 10000,
                 'Description must be 10,000 characters or fewer.'),
                ('cert_description', 'cert_description', 10000,
                 'Certificate description must be 10,000 characters or fewer.')):
            with self.subTest(field=field):
                self.assert_rejected({field: 'x' * (limit + 1)}, msg)
                self.assertEqual(self.create(**{field: 'x' * limit}).status_code, 302)
                self.assertEqual(self.edit(**{field: 'x' * limit}).status_code, 302)
                self.assertEqual(self.event()[column], 'x' * limit)

    def test_xss_attack(self):
        xss_attack = '<script>alert("Your system has been hacked")</script>'
        response = self.edit(title=xss_attack, location=xss_attack, description=xss_attack,
                             cert_description=xss_attack)
        self.assertEqual(response.status_code, 302)
        for path in (self.edit_path, f'/admin/events/{self.event_id}'):
            html = self.client.get(path).get_data(as_text=True)
            self.assertNotIn(xss_attack, html)


if __name__ == '__main__':
    unittest.main(verbosity=2, module='test_eventcreation')
