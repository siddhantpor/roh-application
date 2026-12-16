#!/usr/bin/env python


import os
import sys
import unittest
from unittest import mock

import psycopg

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ['APP_SECRET_KEY'] = 'mock-secret-key'
os.environ['DATABASE_URL'] = 'mock/database/url'

import app as roh
import databasepostgresql as database


class TestErrorResponses(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        roh.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)

    def setUp(self):
        self.get_account_patch = mock.patch.object(database, 'get_account')
        self.get_account = self.get_account_patch.start()
        self.client = roh.app.test_client()

    def tearDown(self):
        self.get_account_patch.stop()

    def test_unknown_page_uses_flask_not_found_response(self):
        response = self.client.get('/page-that-does-not-exist')

        self.assertEqual(response.status_code, 404)
        self.assertIn('Not Found', response.get_data(as_text=True))

    def test_database_unavailable_shows_friendly_error_page(self):
        self.get_account.side_effect = psycopg.OperationalError(
            'mock database unavailable')
        with self.client.session_transaction() as session:
            session['user_id'] = 1
            session['auth0_sub'] = 'auth0|mock_user'

        response = self.client.get('/')

        self.assertEqual(response.status_code, 503)
        html = response.get_data(as_text=True)
        self.assertIn('Something went wrong', html)
        self.assertIn('Return home', html)


if __name__ == '__main__':
    unittest.main()
