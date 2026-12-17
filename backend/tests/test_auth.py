#!/usr/bin/env python

# Tests for authentication

import os
import sys
import unittest
from unittest import mock
from urllib.parse import parse_qs, urlsplit

import flask

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ['APP_SECRET_KEY'] = 'mock-secret-key'
os.environ['DATABASE_URL'] = 'mock/database/url'

import app as roh
import auth
import databasepostgresql as database
import notifications
from authlib.integrations.flask_client import OAuthError


def account(user_id, name, email, is_admin=False, approved=True, pending=False):
    return {'user_id': user_id, 'username': f'auth0|{name.lower()}', 'email': email,
            'display_name': name, 'is_admin': is_admin, 'auth0_sub': f'auth0|{name.lower()}',
            'approved': approved, 'pending': pending, 'phone': None}

ADMIN = account(1, 'Alice', 'alice@example.com', is_admin=True)
MEMBER = account(2, 'Bob', 'bob@example.com')
PENDING = account(3, 'Charlie', 'charlie@example.com', approved=False, pending=True)
DECLINED = account(4, 'Dana', 'dana@example.com', approved=False, pending=False)

ADMIN_PAGES = ('/admin/events', '/admin/members', '/admin/hours', '/admin/events/create',
               '/admin/community-board/create')
MEMBER_PAGES = ('/community-board',)


class MockDatabase:

    def __init__(self):
        self.accounts = {u['user_id']: dict(u) for u in (ADMIN, MEMBER, PENDING, DECLINED)}
        self.curr_user_id = 100

    def get_account(self, user_id):
        user = self.accounts.get(user_id)
        return dict(user) if user else None

    def link_auth0_user(self, subject, email, bootstrap_admin=False):
        for user in self.accounts.values():
            if user['auth0_sub'] == subject:
                return dict(user)
        self.curr_user_id += 1
        self.accounts[self.curr_user_id] = {
            'user_id': self.curr_user_id, 'username': subject, 'email': email,
            'display_name': '', 'is_admin': bootstrap_admin, 'auth0_sub': subject,
            'approved': bootstrap_admin, 'pending': not bootstrap_admin, 'phone': None}
        return dict(self.accounts[self.curr_user_id])

    def set_display_name(self, user_id, display_name):
        self.accounts[user_id]['display_name'] = display_name

    def update_profile(self, user_id, display_name, phone):
        self.accounts[user_id].update(display_name=display_name, phone=phone)


class TestAuth(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        roh.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False,
                              AUTH0_DOMAIN='mock.auth0.com', AUTH0_CLIENT_ID='mock-client-id')

    def setUp(self):
        self.db = MockDatabase()
        self.authorize_redirect = mock.Mock(
            side_effect=lambda url, **params: flask.redirect('https://mock.auth0.com/authorize'))
        self.authorize_access_token = mock.Mock()
        self.patches = [
            mock.patch.object(database, '_get_pool', mock.Mock(
                side_effect=RuntimeError('Do not use the production database for tests.'))),
            mock.patch.object(auth.oauth.auth0, 'authorize_redirect', self.authorize_redirect),
            mock.patch.object(auth.oauth.auth0, 'authorize_access_token',
                              self.authorize_access_token),
            mock.patch.object(database, 'count_unread_notifications', mock.Mock(return_value=0)),
            mock.patch.object(notifications, 'strip_rows', mock.Mock(return_value=[])),
            mock.patch.object(notifications, 'new_pending_account', mock.Mock()),
            mock.patch.object(database, 'get_events', mock.Mock(return_value=[])),
            mock.patch.object(database, 'get_members', mock.Mock(return_value=[])),
            mock.patch.object(database, 'get_admin_hours', mock.Mock(return_value=[])),
            mock.patch.object(database, 'get_posts', mock.Mock(return_value=[])),
            mock.patch.object(database, 'get_reaction_counts', mock.Mock(return_value={})),
            mock.patch.object(database, 'get_user_reactions', mock.Mock(return_value={})),
            mock.patch.object(database, 'set_membership', mock.Mock(return_value=True)),
            mock.patch.object(database, 'promote_member', mock.Mock(return_value=True))]
        self.patches += [
            mock.patch.object(database, name, getattr(self.db, name))
            for name in ('get_account', 'link_auth0_user', 'set_display_name',
                         'update_profile')]
        for patch in self.patches:
            patch.start()
        self.client = roh.app.test_client()

    def tearDown(self):
        for patch in self.patches:
            patch.stop()

    def login(self, user, auth0_sub=None):
        with self.client.session_transaction() as session:
            session['user_id'] = user['user_id']
            session['auth0_sub'] = auth0_sub or user['auth0_sub']

    def session(self):
        with self.client.session_transaction() as session:
            return dict(session)

    def callback(self, **userinfo):
        info = {'sub': 'auth0|bob', 'email': 'bob@example.com', 'email_verified': True}
        info.update(userinfo)
        self.authorize_access_token.return_value = {'userinfo': info}
        return self.client.get('/callback?code=mock&state=mock')

    # ------------------------------------------------------------------
    # Unit tests

    def test_safe_next(self):
        for value in ('/', '/admin/members', '/admin/events?tab=past', '/community-board#post-1'):
            self.assertEqual(auth._safe_next(value), value)
        for value in (None, '', 'admin', 'https://evil.com', '//evil.com', '/\\evil.com',
                      '/admin\n/x', '/\tevil', 'javascript:alert(1)', '///evil.com'):
            self.assertEqual(auth._safe_next(value), '/', value)

    # ------------------------------------------------------------------
    # Login, signup, callback, logout

    def test_login_saves_safe_next(self):
        response = self.client.get('/login?next=/admin/members', base_url='http://localhost')
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers['Location'], 'https://mock.auth0.com/authorize')
        self.assertEqual(self.session()['next'], '/admin/members')
        self.assertEqual(self.authorize_redirect.call_args.args[0], 'http://localhost/callback')
        self.assertEqual(self.authorize_redirect.call_args.kwargs, {})

        self.client.get('/login?next=https://evil.com', base_url='http://localhost')
        self.assertEqual(self.session()['next'], '/')

    def test_signup(self):
        self.client.get('/signup', base_url='http://localhost')
        self.assertEqual(self.authorize_redirect.call_args.kwargs, {'screen_hint': 'signup'})

    def test_login_from_127_0_0_1_switches_to_localhost(self):
        response = self.client.get('/login?next=/x', base_url='http://127.0.0.1:5001')
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers['Location'], 'http://localhost:5001/login?next=/x')
        self.authorize_redirect.assert_not_called()

    def test_callback_approved_member(self):
        with self.client.session_transaction() as session:
            session['next'] = '/community-board'
        response = self.callback()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers['Location'], '/community-board')
        session = self.session()
        self.assertEqual(session['user_id'], MEMBER['user_id'])
        self.assertEqual(session['auth0_sub'], 'auth0|bob')
        self.assertNotIn('next', session)
        self.assertEqual(self.client.get('/community-board').status_code, 200)

    def test_callback_replaces_previous_session(self):
        self.login(ADMIN)
        with self.client.session_transaction() as session:
            session['next'] = '/admin/members'
            session['other'] = 'stale value'
        self.callback()
        session = self.session()
        self.assertEqual(session['user_id'], MEMBER['user_id'])
        self.assertNotIn('other', session)
        self.assertEqual(self.client.get('/admin/members').status_code, 403)

    def test_new_account_workflow(self):
        # New user: callback -> choose a display name -> wait for approval.
        response = self.callback(sub='auth0|new', email='  New.User@Example.COM ')
        self.assertEqual(response.headers['Location'], '/profile')
        user_id = self.session()['user_id']
        user = self.db.accounts[user_id]
        self.assertEqual(user['email'], 'new.user@example.com')
        self.assertTrue(user['pending'])
        self.assertFalse(user['approved'])

        response = self.client.get('/community-board')
        self.assertEqual(response.headers['Location'], '/profile')

        response = self.client.post('/profile', data={'display_name': '  Newbie  '})
        self.assertEqual(response.headers['Location'], '/')
        self.assertEqual(self.db.accounts[user_id]['display_name'], 'Newbie')
        notifications.new_pending_account.assert_called_once_with('Newbie')

        self.assertEqual(self.client.get('/').headers['Location'], '/membership')
        self.assertIn('Waiting for membership approval',
                      self.client.get('/membership').get_data(as_text=True))
        self.client.post('/profile', data={'display_name': 'Renamed'})
        notifications.new_pending_account.assert_called_once()

    def test_profile_display_name_boundaries(self):
        user_id = self.db.link_auth0_user('auth0|new', 'new@example.com')['user_id']
        self.login(self.db.accounts[user_id])
        for name, error in (('', 'Enter your name.'), ('   ', 'Enter your name.'),
                            ('x' * 101, 'Name must be 100 characters or fewer.')):
            response = self.client.post('/profile', data={'display_name': name})
            self.assertEqual(response.status_code, 400)
            self.assertIn(error, response.get_data(as_text=True))
            self.assertEqual(self.db.accounts[user_id]['display_name'], '')
        self.client.post('/profile', data={'display_name': 'x' * 100})
        self.assertEqual(self.db.accounts[user_id]['display_name'], 'x' * 100)

    def test_profile_page_prefills_name(self):
        self.login(MEMBER)
        html = self.client.get('/profile').get_data(as_text=True)
        self.assertIn('value="Bob"', html)

    def test_my_profile(self):
        self.login(MEMBER)
        user = self.db.accounts[MEMBER['user_id']]
        self.assertEqual(self.client.get('/my-profile').status_code, 200)

        response = self.client.post('/my-profile', data={'display_name': ' Robert '})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(user['display_name'], 'Robert')
        self.assertIn('Profile updated.', self.client.get('/my-profile').get_data(as_text=True))

        for phone, stored in (('609-258-3000', '(609) 258-3000'),
                              ('+44 20 7946 0958', '+44 20 7946 0958'), ('', None)):
            self.client.post('/my-profile', data={'display_name': 'Robert', 'phone': phone})
            self.assertEqual(user['phone'], stored, phone)

    def test_my_profile_invalid_input(self):
        self.login(MEMBER)
        user = self.db.accounts[MEMBER['user_id']]
        for phone in ('123', 'not a phone', '6' * 51, '+1 609 258 300'):
            response = self.client.post('/my-profile', data={'display_name': 'Robert',
                                                             'phone': phone})
            self.assertEqual(response.status_code, 400, phone)
        for name, error in (('', 'Enter your name.'), ('  ', 'Enter your name.'),
                            ('x' * 101, 'Name must be 100 characters or fewer.')):
            response = self.client.post('/my-profile', data={'display_name': name,
                                                             'phone': '609-258-3000'})
            self.assertEqual(response.status_code, 400)
            html = response.get_data(as_text=True)
            self.assertIn(error, html)
            self.assertIn('value="609-258-3000"', html)  # what they typed is kept
        self.assertEqual((user['display_name'], user['phone']), ('Bob', None))
        self.assertIn('/login', roh.app.test_client().get('/my-profile').headers['Location'])

    def test_callback_pending_and_admin_accounts(self):
        response = self.callback(sub='auth0|charlie', email='charlie@example.com')
        self.assertEqual(response.headers['Location'], '/membership')

        with mock.patch.dict(roh.app.config, {'ADMIN_EMAILS': {'boss@example.com'}}):
            self.callback(sub='auth0|boss', email='Boss@Example.com')
        user = self.db.accounts[self.session()['user_id']]
        self.assertTrue(user['is_admin'])
        self.assertTrue(user['approved'])

    def test_callback_failures(self):
        self.authorize_access_token.side_effect = OAuthError('mismatching_state')
        response = self.client.get('/callback?code=old&state=old')
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers['Location'], '/')
        self.assertNotIn('user_id', self.session())
        self.assertIn('That login link already got used.',
                      self.client.get('/').get_data(as_text=True))
        self.authorize_access_token.side_effect = None

        self.assertEqual(self.callback(sub='').status_code, 403)
        self.assertEqual(self.callback(email='').status_code, 403)
        self.authorize_access_token.return_value = {}
        self.assertEqual(self.client.get('/callback').status_code, 403)
        self.assertNotIn('user_id', self.session())

    def test_callback_unverified_email(self):
        for verified in (False, None, 'true'):
            response = self.callback(email_verified=verified)
            self.assertEqual(response.status_code, 403)
            self.assertIn('bob@example.com', response.get_data(as_text=True))
            self.assertNotIn('user_id', self.session())

    def test_logout(self):
        self.login(MEMBER)
        self.assertEqual(self.client.get('/logout').status_code, 405)
        self.assertIn('user_id', self.session())

        response = self.client.post('/logout')
        self.assertEqual(response.status_code, 302)
        location = urlsplit(response.headers['Location'])
        self.assertEqual(location.netloc, 'mock.auth0.com')
        self.assertEqual(location.path, '/v2/logout')
        query = parse_qs(location.query)
        self.assertEqual(query['returnTo'], ['http://localhost/loggedout'])
        self.assertEqual(query['client_id'], ['mock-client-id'])
        self.assertEqual(self.session(), {})

        self.assertEqual(self.client.get('/loggedout').status_code, 200)
        # Regression: an unknown redirect_to value crashed the page
        for value in ('index', 'anything', 'https://example.com'):
            response = self.client.get('/loggedout', query_string={'redirect_to': value})
            self.assertEqual(response.headers['Location'], '/index', value)
        response = self.client.get('/community-board')
        self.assertIn('/login', response.headers['Location'])

    # ------------------------------------------------------------------
    # Sessions

    def test_session_with_wrong_auth0_sub_is_rejected(self):
        # A forged or outdated session (account relinked to another Auth0 user).
        self.login(MEMBER, auth0_sub='auth0|someone_else')
        response = self.client.get('/community-board')
        self.assertIn('/login', response.headers['Location'])
        self.assertEqual(self.session(), {})

        self.login(ADMIN, auth0_sub='auth0|bob')
        self.assertIn('/login', self.client.get('/admin/members').headers['Location'])

    def test_session_for_deleted_or_unlinked_account(self):
        self.login({'user_id': 999, 'auth0_sub': 'auth0|ghost'})
        self.assertIn('/login', self.client.get('/community-board').headers['Location'])
        self.assertEqual(self.session(), {})

        self.db.accounts[MEMBER['user_id']]['auth0_sub'] = None
        with self.client.session_transaction() as session:
            session['user_id'] = MEMBER['user_id']
            session['auth0_sub'] = None
        self.assertIn('/login', self.client.get('/community-board').headers['Location'])

    def test_session_settings(self):
        self.assertEqual(roh.app.config['PERMANENT_SESSION_LIFETIME'].total_seconds(), 8 * 3600)
        self.assertEqual(roh.app.config['SESSION_COOKIE_SAMESITE'], 'Lax')
        self.callback()
        cookie = self.client.get_cookie('session')
        self.assertIsNotNone(cookie.expires)
        self.assertTrue(cookie.http_only)

    def test_login_redirect_keeps_requested_page(self):
        response = self.client.get('/admin/hours?search=bob')
        location = urlsplit(response.headers['Location'])
        self.assertEqual(location.path, '/login')
        self.assertEqual(parse_qs(location.query)['next'], ['/admin/hours?search=bob'])

        response = self.client.post('/admin/members/2/membership', data={'action': 'approve'})
        self.assertEqual(parse_qs(urlsplit(response.headers['Location']).query)['next'], ['/'])
        database.set_membership.assert_not_called()

    # ------------------------------------------------------------------
    # Access to protected pages and actions

    def test_index(self):
        self.assertIn('Rays of Hope', self.client.get('/').get_data(as_text=True))
        for user, location in ((ADMIN, '/admin/events'), (MEMBER, '/member/events'),
                               (PENDING, '/membership'), (DECLINED, '/membership')):
            self.login(user)
            self.assertEqual(self.client.get('/').headers['Location'], location)

    def test_membership_page(self):
        self.assertIn('/login', self.client.get('/membership').headers['Location'])
        self.login(PENDING)
        self.assertIn('Waiting for membership approval',
                      self.client.get('/membership').get_data(as_text=True))
        self.login(DECLINED)
        self.assertIn('Your membership is not active',
                      self.client.get('/membership').get_data(as_text=True))
        for user in (MEMBER, ADMIN):
            self.login(user)
            self.assertEqual(self.client.get('/membership').headers['Location'], '/index')

    def test_admin_pages_access(self):
        for path in ADMIN_PAGES:
            self.client = roh.app.test_client()
            self.assertIn('/login', self.client.get(path).headers['Location'], path)
            for user in (MEMBER, PENDING, DECLINED):
                self.login(user)
                self.assertEqual(self.client.get(path).status_code, 403, path)
            self.login(ADMIN)
            self.assertEqual(self.client.get(path).status_code, 200, path)

    def test_member_pages_access(self):
        for path in MEMBER_PAGES:
            self.assertIn('/login', self.client.get(path).headers['Location'])
            for user in (PENDING, DECLINED):
                self.login(user)
                self.assertEqual(self.client.get(path).headers['Location'], '/membership')
            for user in (MEMBER, ADMIN):
                self.login(user)
                self.assertEqual(self.client.get(path).status_code, 200)

    def test_admin_actions_access(self):
        actions = (('/admin/members/2/membership', {'action': 'approve'}),
                   ('/admin/members/2/promote', {}),
                   ('/admin/community-board/create', {'post_title': 'T', 'body': 'B'}))
        for user in (MEMBER, PENDING, DECLINED):
            self.login(user)
            for path, data in actions:
                self.assertEqual(self.client.post(path, data=data).status_code, 403, path)
        database.set_membership.assert_not_called()
        database.promote_member.assert_not_called()

    def test_pending_member_post_is_forbidden(self):
        self.login(PENDING)
        response = self.client.post('/community-board/1/react', data={'reaction': 'heart'})
        self.assertEqual(response.status_code, 403)

    def test_navigation_matches_role(self):
        self.login(MEMBER)
        html = self.client.get('/community-board').get_data(as_text=True)
        self.assertIn('href="/community-board"', html)
        self.login(PENDING)
        html = self.client.get('/membership').get_data(as_text=True)
        self.assertNotIn('href="/community-board"', html)
        self.assertIn('href="/my-profile"', html)

    def test_csrf_protection(self):
        self.login(ADMIN)
        roh.app.config['WTF_CSRF_ENABLED'] = True
        try:
            response = self.client.post('/admin/members/2/membership', data={'action': 'approve'})
            self.assertEqual(response.status_code, 400)
            response = self.client.post('/logout')
            self.assertEqual(response.status_code, 400)
        finally:
            roh.app.config['WTF_CSRF_ENABLED'] = False
        database.set_membership.assert_not_called()
        self.assertIn('user_id', self.session())

if __name__ == '__main__':
    unittest.main(verbosity=2, module='test_auth')
