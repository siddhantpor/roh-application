"""Tests for the two error cases a brand new signup can hit on /callback."""
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

with patch.dict(os.environ, {
    'APP_SECRET_KEY': 'test-only-key',
    'DATABASE_URL': 'postgresql://test:test@database.invalid/unused',
    'AUTH0_DOMAIN': 'test.auth0.com', 'AUTH0_CLIENT_ID': 'test-client',
    'AUTH0_CLIENT_SECRET': 'test-secret',
}):
    from app import app
from authlib.integrations.flask_client import OAuthError
import auth
import databasepostgresql as database


def setUpModule():
    global _no_database
    _no_database = patch.object(database, '_get_pool',
                                side_effect=RuntimeError('Do not use the production database for tests.'))
    _no_database.start()


def tearDownModule():
    _no_database.stop()


class CallbackTests(unittest.TestCase):
    def setUp(self):
        original_config = app.config.copy()
        self.addCleanup(app.config.update, original_config)
        app.config.update({'TESTING': True, 'SESSION_COOKIE_SECURE': False})
        self.client = app.test_client()
        patcher = patch.object(database, 'count_unread_notifications', return_value=0)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_unverified_email_gets_friendly_page(self):
        token = {'userinfo': {'sub': 'auth0|1', 'email': 'new@example.com',
                              'email_verified': False}}
        with patch.object(auth.oauth.auth0, 'authorize_access_token', return_value=token):
            response = self.client.get('/callback?code=x&state=y')
        self.assertEqual(response.status_code, 403)
        self.assertIn(b'Check your email', response.data)
        self.assertIn(b'new@example.com', response.data)

    def test_replayed_callback_goes_home(self):
        with patch.object(auth.oauth.auth0, 'authorize_access_token',
                          side_effect=OAuthError('mismatching_state')):
            response = self.client.get('/callback?code=x&state=old')
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers['Location'], '/')


if __name__ == '__main__':
    unittest.main()
