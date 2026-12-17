"""Shared setup for tests that use the local test database.

Start the database first: docker start roh-test-db
"""
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

import psycopg

BACKEND_DIR = Path(__file__).resolve().parents[1]

TEST_DATABASE_URL = 'postgresql://postgres:test@localhost:5433/roh_test'

FAKE_SETTINGS = {
    'APP_SECRET_KEY': 'test-secret-key',
    'DATABASE_URL': TEST_DATABASE_URL,
    'AUTH0_DOMAIN': 'auth0.invalid',
    'AUTH0_CLIENT_ID': 'test',
    'AUTH0_CLIENT_SECRET': 'test',
    'CLOUDINARY_CLOUD_NAME': 'test',
    'CLOUDINARY_API_KEY': 'test',
    'CLOUDINARY_API_SECRET': 'test',
}
os.environ.update(FAKE_SETTINGS)
sys.path.insert(0, str(BACKEND_DIR))

import app as roh
import databasepostgresql as database


class BaseTestCase(unittest.TestCase):
    """Gives each test an empty database, one student, one admin, and a browser client."""

    @classmethod
    def setUpClass(cls):
        """Create the tables and connect the app to the test database."""
        try:
            cls.db = psycopg.connect(TEST_DATABASE_URL, autocommit=True, connect_timeout=5)
        except psycopg.OperationalError as error:
            raise unittest.SkipTest(
                'Start the test database: docker start roh-test-db') from error
        cls.addClassCleanup(cls.db.close)
        cls.db.execute('SET client_min_messages = warning')
        cls.db.execute((BACKEND_DIR / 'database.sql').read_text())

        # Another test file may have imported the app first with different settings
        settings = {**FAKE_SETTINGS, 'TESTING': True, 'WTF_CSRF_ENABLED': False}
        cls.enterClassContext(mock.patch.dict(roh.app.config, settings))
        cls.enterClassContext(mock.patch.dict(roh.app.extensions))
        database.init_app(roh.app)
        cls.addClassCleanup(roh.app.extensions['database_pool'].close)

    def setUp(self):
        """Empty the tables, then add the two test users."""
        self.db.execute('TRUNCATE accounts, events RESTART IDENTITY CASCADE')
        self.users = {
            'student': self.add_user('Test Student'),
            'admin': self.add_user('Test Admin', is_admin=True),
        }
        self.client = roh.app.test_client()

    def add_user(self, name, is_admin=False, approved=True):
        """Add an account and return its user_id and auth0_sub."""
        auth0_sub = 'test|' + name
        user_id = self.db.execute(
            """
            INSERT INTO accounts (username, email, auth0_sub, display_name, is_admin,
                                  approved, pending)
            VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING user_id
            """,
            [auth0_sub, name.replace(' ', '.').lower() + '@example.com', auth0_sub, name,
             is_admin, approved, not approved]).fetchone()[0]
        return {'user_id': user_id, 'auth0_sub': auth0_sub}

    def add_event(self, title='Park Cleanup', date='2099-06-01'):
        """Add an event from 10 AM to noon and return its ID."""
        return self.db.execute(
            """
            INSERT INTO events (event_title, event_date, event_starttime, event_endtime,
                                event_locat, checkin_code, checkout_code)
            VALUES (%s, %s, '10:00', '12:00', 'Library', 'APPLE12', 'PEAR34')
            RETURNING event_id
            """,
            [title, date]).fetchone()[0]

    def add_rsvp(self, event_id):
        """Mark the student as attending an event."""
        self.db.execute('INSERT INTO rsvps (user_id, event_id, time, accepted) '
                        'VALUES (%s, %s, now(), true)',
                        [self.users['student']['user_id'], event_id])

    def add_attendance(self, event_id, checkin, checkout=None, approved=False):
        """Add the student's check-in, and check-out if given. Times are UTC."""
        for is_checkin, time in ((True, checkin), (False, checkout)):
            if time:
                self.db.execute(
                    """
                    INSERT INTO attendance (user_id, event_id, time, approved, is_checkin)
                    VALUES (%s, %s, %s, %s, %s)
                    """,
                    [self.users['student']['user_id'], event_id, time, approved, is_checkin])

    def login_as(self, role):
        """Log in as the test student or admin without Auth0."""
        user = self.users[role]
        with self.client.session_transaction() as session:
            session['user_id'] = user['user_id']
            session['auth0_sub'] = user['auth0_sub']
