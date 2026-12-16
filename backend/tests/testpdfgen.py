#!/usr/bin/env python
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
import pdf_gen

MEMBER = {'user_id': 2, 'display_name': 'Bob Smith', 'email': 'bob@example.com',
          'is_admin': False, 'approved': True, 'auth0_sub': 'auth0|mock_member'}
PENDING = {'user_id': 3, 'display_name': 'Charlie', 'email': 'charlie@example.com',
           'is_admin': False, 'approved': False, 'auth0_sub': 'auth0|mock_pending'}

ATTENDANCE = [
    {'event_date': '2026-11-01', 'event_title': 'Food Drive',
     'cert_description': 'Packed <b>boxes</b> & bags', 'hours': 2.0},
    {'event_date': '2026-11-15', 'event_title': 'Park Cleanup',
     'cert_description': 'Collected litter', 'hours': 1.5},
]


class TestPDFGen(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        roh.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)

    def setUp(self):
        self.accounts = {user['user_id']: dict(user) for user in (MEMBER, PENDING)}
        self.get_hours = mock.Mock(return_value=ATTENDANCE)
        self.patches = [
            mock.patch.object(database, '_get_pool', mock.Mock(
                side_effect=RuntimeError('Do not use the production database for tests.'))),
            mock.patch.object(database, 'count_unread_notifications', mock.Mock(return_value=0)),
            mock.patch.object(notifications, 'strip_rows', mock.Mock(return_value=[])),
            mock.patch.object(database, 'get_account', self.get_account),
            mock.patch.object(database, 'get_hours', self.get_hours),
        ]
        for patch in self.patches:
            patch.start()
        self.client = roh.app.test_client()

    def tearDown(self):
        for patch in self.patches:
            patch.stop()

    def get_account(self, user_id):
        user = self.accounts.get(user_id)
        return dict(user) if user else None

    def login(self, user):
        with self.client.session_transaction() as session:
            session['user_id'] = user['user_id']
            session['auth0_sub'] = user['auth0_sub']

    def test_logged_out_permissions(self):
        response = self.client.get('/member/hours/pdf')
        self.assertEqual(response.status_code, 302)
        self.assertIn('/login', response.headers['Location'])
        self.get_hours.assert_not_called()

    def test_pending_member_permissions(self):
        self.login(PENDING)
        response = self.client.get('/member/hours/pdf')
        self.assertEqual(response.status_code, 302)
        self.assertIn('/membership', response.headers['Location'])
        self.get_hours.assert_not_called()

    def test_pdf_response_and_hours_query(self):
        self.login(MEMBER)
        response = self.client.get('/member/hours/pdf')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, 'application/pdf')
        self.assertIn('community-service-hours.pdf', response.headers['Content-Disposition'])
        self.assertTrue(response.data.startswith(b'%PDF-'))
        self.get_hours.assert_called_once_with(MEMBER['user_id'], '1900-01-01',
                                               mock.ANY)

    def test_pdf_respects_date_filters(self):
        self.login(MEMBER)
        response = self.client.get('/member/hours/pdf', query_string={
            'start_date': '2026-11-01', 'end_date': '2026-11-30'})

        self.assertEqual(response.status_code, 200)
        self.get_hours.assert_called_once_with(MEMBER['user_id'], '2026-11-01', '2026-11-30')

    def test_invalid_date_filter_is_rejected(self):
        self.login(MEMBER)
        response = self.client.get('/member/hours/pdf', query_string={'start_date': 'not-a-date'})
        self.assertEqual(response.status_code, 400)
        self.assertIn('400 Bad Request', response.get_data(as_text=True))
        self.get_hours.assert_not_called()

    def test_format_helpers(self):
        self.assertEqual(pdf_gen._format_event_date('2026-11-07'), '11/7/26')
        self.assertEqual(pdf_gen._format_hours(2.0), '2')
        self.assertEqual(pdf_gen._format_hours(1.5), '1.5')
        self.assertEqual(pdf_gen._format_hours(None), '0')
        self.assertEqual(pdf_gen._escape_pdf_text('<Bob & Co.>'), '&lt;Bob &amp; Co.&gt;')

    def test_pdf_generation_returns_rewound_pdf_buffer(self):
        buffer = pdf_gen._build_hours_pdf('<Bob & Co.>', ATTENDANCE)
        self.assertEqual(buffer.tell(), 0)
        self.assertTrue(buffer.read().startswith(b'%PDF-'))


if __name__ == '__main__':
    unittest.main()
