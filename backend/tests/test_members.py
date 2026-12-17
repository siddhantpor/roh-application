"""Tests for the grouped manage members page."""
import os
import sys
import unittest
from unittest.mock import DEFAULT, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

with patch.dict(os.environ, {
    'APP_SECRET_KEY': 'test-only-key',
    'DATABASE_URL': 'postgresql://test:test@database.invalid/unused',
    'AUTH0_DOMAIN': 'test.auth0.com', 'AUTH0_CLIENT_ID': 'test-client',
    'AUTH0_CLIENT_SECRET': 'test-secret',
}):
    from app import app, _group_members
import auth
import databasepostgresql as database


def setUpModule():
    global _no_database
    _no_database = patch.object(database, '_get_pool',
                                side_effect=RuntimeError('Do not use the production database for tests.'))
    _no_database.start()


def tearDownModule():
    _no_database.stop()


def member(user_id, name, is_admin=False, approved=False, pending=False, logged_in=True):
    return dict(user_id=user_id, name=name, email=name.lower() + '@example.com',
                is_admin=is_admin, approved=approved, pending=pending,
                auth0_sub='auth0|' + str(user_id) if logged_in else None)


class MembersTests(unittest.TestCase):
    def setUp(self):
        patcher = patch.multiple(database, get_account=DEFAULT, get_members=DEFAULT,
                                 count_unread_notifications=DEFAULT, get_pending_account_names=DEFAULT,
                                 get_checkouts_to_review=DEFAULT)
        self.db = patcher.start()
        self.addCleanup(patcher.stop)
        self.db['count_unread_notifications'].return_value = 0
        self.db['get_pending_account_names'].return_value = []
        self.db['get_checkouts_to_review'].return_value = []
        original_config = app.config.copy()
        self.addCleanup(app.config.update, original_config)
        app.config.update({'TESTING': True, 'SESSION_COOKIE_SECURE': False})
        self.client = app.test_client()
        auth_client = patch.object(auth.oauth, 'auth0')
        auth_client.start()
        self.addCleanup(auth_client.stop)
        self.db['get_account'].return_value = dict(
            user_id=1, username='auth0|1', auth0_sub='auth0|1', email='boss@example.com',
            display_name='Boss', is_admin=True, approved=True, pending=False)
        with self.client.session_transaction() as session:
            session.permanent = True
            session.update(user_id=1, auth0_sub='auth0|1')

    def test_grouping(self):
        groups = _group_members([
            member(1, 'Boss', is_admin=True),
            member(2, 'Zed', approved=True),
            member(3, 'Amy', approved=True),
            member(4, 'Newbie', pending=True),
            member(5, 'Nope'),
            member(7, 'Aaron', pending=True),
        ])
        by_key = {g['key']: [m['name'] for m in g['members']] for g in groups}
        self.assertEqual([g['key'] for g in groups], ['pending', 'approved', 'admins', 'declined'])
        self.assertEqual(by_key['pending'], ['Aaron', 'Newbie'])   # newest request first
        self.assertEqual(by_key['approved'], ['Amy', 'Zed'])   # sorted by name
        self.assertEqual(by_key['admins'], ['Boss'])
        self.assertEqual(by_key['declined'], ['Nope'])

    def test_page_shows_counts_and_skips_empty_groups(self):
        self.db['get_members'].return_value = [
            member(1, 'Boss', is_admin=True),
            member(2, 'Amy', approved=True),
            member(3, 'Newbie', pending=True),
        ]
        page = self.client.get('/admin/members').data.decode()
        self.assertIn('Waiting for approval (1)', page)
        self.assertIn('Volunteers (1)', page)
        self.assertIn('Admins (1)', page)
        self.assertNotIn('Never logged in', page)
        self.assertNotIn('Not approved (', page)
        self.assertLess(page.index('Newbie'), page.index('Amy'))
        self.assertIn('id="member-search"', page)

    def test_members_only(self):
        self.db['get_account'].return_value = dict(
            user_id=1, username='auth0|1', auth0_sub='auth0|1', email='vol@example.com',
            display_name='Vol', is_admin=False, approved=True, pending=False)
        self.assertNotEqual(self.client.get('/admin/members').status_code, 200)


if __name__ == '__main__':
    unittest.main()
