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

ADMIN = {'user_id': 1, 'display_name': 'Alice', 'email': 'alice@example.com',
         'phone': None, 'is_admin': True, 'approved': True, 'pending': False,
         'auth0_sub': 'auth0|mock_admin'}
MEMBER = {'user_id': 2, 'display_name': 'Bob', 'email': 'bob@example.com',
          'phone': '(234) 567-8901', 'is_admin': False, 'approved': True, 'pending': False,
          'auth0_sub': 'auth0|mock_member'}
PENDING = {'user_id': 3, 'display_name': 'Charlie', 'email': 'charlie@example.com',
           'phone': None, 'is_admin': False, 'approved': False, 'pending': True,
           'auth0_sub': 'auth0|mock_pending'}
MISSING_NAME = {'user_id': 4, 'display_name': None, 'email': 'dan@example.com',
           'phone': None, 'is_admin': False, 'approved': False, 'pending': True,
           'auth0_sub': 'auth0|mock_missing_name'}


class MockDatabase:

    def __init__(self):
        self.accounts = {u['user_id']: dict(u) for u in (ADMIN, MEMBER, PENDING, MISSING_NAME)}

    def get_account(self, user_id):
        return dict(self.accounts[user_id])

    def set_display_name(self, user_id, display_name):
        self.accounts[user_id]['display_name'] = display_name

    def update_profile(self, user_id, display_name, phone):
        self.accounts[user_id].update(display_name=display_name, phone=phone)


class TestMyProfile(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        roh.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)

    def setUp(self):
        self.db = MockDatabase()
        self.set_display_name = mock.Mock(side_effect=self.db.set_display_name)
        self.update_profile = mock.Mock(side_effect=self.db.update_profile)
        self.patches = [
            mock.patch.object(database, '_get_pool', mock.Mock(
                side_effect=RuntimeError('Do not use the production database for tests.'))),
            mock.patch.object(database, 'count_unread_notifications', mock.Mock(return_value=0)),
            mock.patch.object(notifications, 'strip_rows', mock.Mock(return_value=[])),
            mock.patch.object(database, 'get_account', self.db.get_account),
            mock.patch.object(database, 'set_display_name', self.set_display_name),
            mock.patch.object(database, 'update_profile', self.update_profile)]
        for patch in self.patches:
            patch.start()
        self.client = roh.app.test_client()

    def tearDown(self):
        for patch in self.patches:
            patch.stop()

    def login(self, user):
        with self.client.session_transaction() as session:
            session['user_id'] = user['user_id']
            session['auth0_sub'] = user['auth0_sub']

    def save(self, display_name, phone=None):
        data = {'display_name': display_name}
        if phone is not None:
            data['phone'] = phone
        return self.client.post('/my-profile', data=data)

    def test_logged_out_permissions(self):
        response = self.client.get('/my-profile')
        self.assertEqual(response.status_code, 302)
        self.assertIn('/login', response.headers['Location'])

        response = self.save('Eve')
        self.assertEqual(response.status_code, 302)
        self.assertIn('/login', response.headers['Location'])
        self.update_profile.assert_not_called()

    def test_admin_permissions(self):
        self.login(ADMIN)
        html = self.client.get('/my-profile').get_data(as_text=True)
        self.assertIn('value="Alice"', html)
        self.assertIn('Role: Admin', html)

    def test_pending_permissions(self):
        self.login(PENDING)
        html = self.client.get('/my-profile').get_data(as_text=True)
        self.assertIn('value="Charlie"', html)

    def test_member_permissions(self):
        self.login(MEMBER)
        html = self.client.get('/my-profile').get_data(as_text=True)
        self.assertIn('value="Bob"', html)
        self.assertIn('Role: Volunteer', html)

    def test_missing_name_permissions(self):
        self.login(MISSING_NAME)
        response = self.client.get('/my-profile')
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers['Location'], '/profile')

    def test_my_profile(self):
        self.login(MEMBER)
        html = self.client.get('/my-profile').get_data(as_text=True)
        self.assertIn('value="(234) 567-8901"', html)
        self.assertIn('bob@example.com', html)

        self.save('<script>alert("Your system has been hacked")</script>')
        self.set_display_name.assert_called_once()
        html = self.client.get('/my-profile').get_data(as_text=True)
        self.assertNotIn('<script>alert("Your system has been hacked")</script>', html)

    def test_save(self):
        self.login(ADMIN)
        response = self.save('Alice A.', '234-567-8901')
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers['Location'], '/my-profile')
        self.update_profile.assert_called_once_with(ADMIN['user_id'], 'Alice A.', '(234) 567-8901')

        html = self.client.get('/my-profile').get_data(as_text=True)
        self.assertIn('Profile updated.', html)
        self.assertIn('value="Alice A."', html)
        self.assertIn('value="(234) 567-8901"', html)

    def test_save_phone_formatting(self):
        self.login(ADMIN)
        for phone, expected in (('2345678901', '(234) 567-8901'),
                                ('+1 234 567 8901', '(234) 567-8901'),
                                ('+442012345678', '+44 20 1234 5678')):
            with self.subTest(phone=phone):
                self.db.accounts[ADMIN['user_id']]['phone'] = None
                self.update_profile.reset_mock()
                self.save('Alice', phone)
                self.update_profile.assert_called_once_with(ADMIN['user_id'], 'Alice', expected)

    def test_save_clears_phone(self):
        self.login(MEMBER)
        self.save('Bob', '')
        self.update_profile.assert_called_once_with(MEMBER['user_id'], 'Bob', None)

    def test_save_changes_display_name_only(self):
        self.login(MEMBER)
        self.save('Bob B.', MEMBER['phone'])
        self.set_display_name.assert_called_once_with(MEMBER['user_id'], 'Bob B.')
        self.update_profile.assert_not_called()

    def test_save_invalid_display_name(self):
        self.login(MEMBER)
        for display_name in ('', 'x' * 101):
            with self.subTest(display_name=display_name):
                self.save(display_name, '234-567-8901')
        self.set_display_name.assert_not_called()
        self.update_profile.assert_not_called()

    def test_save_invalid_phone(self):
        self.login(MEMBER)
        response = self.save('Bob B.', '123-456-7890')
        self.assertEqual(response.status_code, 400)
        html = response.get_data(as_text=True)
        self.assertIn('Enter a valid phone number or leave this field blank.', html)
        self.assertIn('value="Bob B."', html)
        self.assertIn('value="123-456-7890"', html)

        response = self.save('Bob', '<script>alert("Your system has been hacked")</script>')
        self.assertNotIn('<script>alert("Your system has been hacked")</script>',
                         response.get_data(as_text=True))
        self.update_profile.assert_not_called()

if __name__ == '__main__':
    unittest.main(verbosity=2, module='test_myprofile')
