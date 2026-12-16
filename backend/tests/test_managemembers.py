#!/usr/bin/env python

# Tests for Manage Members (/admin/members)

import os
import random
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ['APP_SECRET_KEY'] = 'mock-secret-key'
os.environ['DATABASE_URL'] = 'mock/database/url'

import app as roh
import databasepostgresql as database
import notifications


def account(user_id, name, is_admin=False, approved=True, pending=False, linked=True):
    return {'user_id': user_id, 'username': name.lower(), 'email': f'{name.lower()}@example.com',
            'display_name': name, 'is_admin': is_admin, 'approved': approved,
            'pending': pending, 'phone': None,
            'auth0_sub': f'auth0|{name.lower()}' if linked else None}

ADMIN = account(1, 'Alice', is_admin=True)
MEMBER = account(2, 'Bob')
PENDING = account(3, 'Charlie', approved=False, pending=True)
DECLINED = account(4, 'Dana', approved=False)
UNLINKED = account(5, 'Eve', approved=False, linked=False)
NEW_PENDING = account(6, 'Frank', approved=False, pending=True)


class MockDatabase:

    def __init__(self, accounts=(ADMIN, MEMBER, PENDING, DECLINED, UNLINKED, NEW_PENDING)):
        self.accounts = {u['user_id']: dict(u) for u in accounts}

    def get_account(self, user_id):
        user = self.accounts.get(user_id)
        return dict(user) if user else None

    def get_members(self):
        return [{'user_id': u['user_id'], 'name': u['display_name'], 'email': u['email'],
                 'is_admin': u['is_admin'], 'approved': u['approved'], 'pending': u['pending'],
                 'auth0_sub': u['auth0_sub']} for u in self.accounts.values()]

    def set_membership(self, user_id, approved):
        # WHERE user_id = ? AND is_admin = FALSE AND auth0_sub IS NOT NULL
        user = self.accounts.get(user_id)
        if user is None or user['is_admin'] or user['auth0_sub'] is None:
            return False
        user.update(approved=approved, pending=False)
        return True

    def promote_member(self, user_id):
        # WHERE user_id = ? AND is_admin IS NOT TRUE AND approved IS TRUE
        #   AND auth0_sub IS NOT NULL
        user = self.accounts.get(user_id)
        if (user is None or user['is_admin'] or not user['approved']
                or user['auth0_sub'] is None):
            return False
        user['is_admin'] = True
        return True

    def state(self, user_id):
        user = self.accounts[user_id]
        return user['is_admin'], user['approved'], user['pending']


class TestManageMembers(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        roh.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)

    def setUp(self):
        self.db = MockDatabase()
        self.patches = [
            mock.patch.object(database, '_get_pool', mock.Mock(
                side_effect=RuntimeError('Do not use the production database for tests.'))),
            mock.patch.object(database, 'count_unread_notifications', mock.Mock(return_value=0)),
            mock.patch.object(notifications, 'strip_rows', mock.Mock(return_value=[])),
            mock.patch.object(notifications, 'account_approved', mock.Mock()),
            mock.patch.object(database, 'get_posts', mock.Mock(return_value=[])),
            mock.patch.object(database, 'get_reaction_counts', mock.Mock(return_value={})),
            mock.patch.object(database, 'get_user_reactions', mock.Mock(return_value={})),
            mock.patch.object(database, 'get_post', mock.Mock(return_value={'post_id': 1})),
            mock.patch.object(database, 'toggle_reaction', mock.Mock())]
        self.patches += [
            mock.patch.object(database, name, getattr(self.db, name))
            for name in ('get_account', 'get_members', 'set_membership', 'promote_member')]
        for patch in self.patches:
            patch.start()
        self.admin = self.browser(ADMIN)

    def tearDown(self):
        for patch in self.patches:
            patch.stop()

    def browser(self, user):
        client = roh.app.test_client()
        with client.session_transaction() as session:
            session['user_id'] = user['user_id']
            session['auth0_sub'] = user['auth0_sub']
        return client

    def act(self, user_id, action, client=None):
        return (client or self.admin).post(f'/admin/members/{user_id}/membership',
                                           data={'action': action})

    def promote(self, user_id, client=None):
        return (client or self.admin).post(f'/admin/members/{user_id}/promote')

    def members_page(self):
        return self.admin.get('/admin/members').get_data(as_text=True)

    def row(self, html, name):
        name_start = html.index(f'<strong>{name}</strong>')
        start = html.rfind('<tr class="member-row">', 0, name_start)
        return html[start:html.index('</tr>', name_start) + len('</tr>')]

    # ------------------------------------------------------------------
    # Classification and display

    def test_group_members(self):
        groups = {g['key']: g for g in roh._group_members(self.db.get_members())}
        self.assertEqual([m['name'] for m in groups['pending']['members']], ['Frank', 'Charlie'])
        self.assertEqual([m['name'] for m in groups['approved']['members']], ['Bob'])
        self.assertEqual([m['name'] for m in groups['admins']['members']], ['Alice'])
        self.assertEqual([m['name'] for m in groups['declined']['members']], ['Dana', 'Eve'])
        self.assertFalse(groups['declined']['open'])

    def test_group_members_sorting_and_missing_names(self):
        members = [{'user_id': 1, 'name': 'zed', 'email': 'z@x.com'},
                   {'user_id': 2, 'name': None, 'email': 'b@x.com'},
                   {'user_id': 3, 'name': 'Adam', 'email': 'a@x.com'},
                   {'user_id': 4, 'name': '', 'email': None}]
        for member in members:
            member.update(is_admin=False, approved=True, pending=False)
        names = [m['user_id'] for m in roh._group_members(members)[1]['members']]
        self.assertEqual(names, [4, 3, 2, 1])

        # An admin flag wins over every other flag
        conflicting = [{'user_id': 1, 'name': 'A', 'email': 'a@x.com', 'is_admin': True,
                        'approved': False, 'pending': True}]
        self.assertEqual(len(roh._group_members(conflicting)[2]['members']), 1)

    def test_members_page(self):
        html = self.members_page()
        self.assertIn('Waiting for approval (2)', html)
        self.assertIn('Volunteers (1)', html)
        self.assertIn('Admins (1)', html)
        self.assertIn('Not approved (2)', html)
        self.assertLess(html.index('Waiting for approval'), html.index('Volunteers'))

        pending = self.row(html, 'Charlie')
        self.assertIn('Pending review', pending)
        self.assertIn('value="approve"', pending)
        self.assertIn('value="decline"', pending)
        self.assertNotIn('Promote to admin', pending)

        approved = self.row(html, 'Bob')
        self.assertIn('Approved', approved)
        self.assertIn('value="revoke"', approved)
        self.assertIn('data-action="/admin/members/2/promote"', approved)

        declined = self.row(html, 'Dana')
        self.assertIn('Not approved', declined)
        self.assertIn('value="approve"', declined)
        self.assertNotIn('value="decline"', declined)

        self.assertNotIn('<form', self.row(html, 'Alice'))
        unlinked = self.row(html, 'Eve')
        self.assertIn("Hasn't logged in yet", unlinked)
        self.assertNotIn('<form', unlinked)

    def test_empty_groups_are_hidden(self):
        self.db.accounts = {1: dict(ADMIN)}
        html = self.members_page()
        self.assertIn('Admins (1)', html)
        self.assertNotIn('Waiting for approval', html)
        self.assertNotIn('Volunteers (', html)

    def test_member_names_are_escaped(self):
        self.db.accounts[7] = account(7, '<script>alert(1)</script>', approved=False,
                                      pending=True)
        html = self.members_page()
        self.assertNotIn('<script>alert(1)</script>', html)
        self.assertIn('&lt;script&gt;alert(1)&lt;/script&gt;', html)

    # ------------------------------------------------------------------
    # Membership actions

    def test_approve_pending_member(self):
        response = self.act(PENDING['user_id'], 'approve')
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers['Location'], '/admin/members')
        self.assertEqual(self.db.state(PENDING['user_id']), (False, True, False))
        notifications.account_approved.assert_called_once_with(PENDING['user_id'])
        html = self.members_page()
        self.assertIn('Membership approved.', html)
        self.assertIn('Volunteers (2)', html)
        self.assertIn('Waiting for approval (1)', html)

    def test_decline_pending_member(self):
        self.act(PENDING['user_id'], 'decline')
        self.assertEqual(self.db.state(PENDING['user_id']), (False, False, False))
        notifications.account_approved.assert_not_called()
        html = self.members_page()
        self.assertIn('Membership declined.', html)
        self.assertIn('Not approved (3)', html)

    def test_revoke_and_restore_member(self):
        self.act(MEMBER['user_id'], 'revoke')
        self.assertEqual(self.db.state(MEMBER['user_id']), (False, False, False))
        self.assertIn('Membership access revoked.', self.members_page())

        self.act(MEMBER['user_id'], 'approve')
        self.assertEqual(self.db.state(MEMBER['user_id']), (False, True, False))

    def test_invalid_actions(self):
        before = dict(self.db.accounts)
        for action in ('', 'APPROVE', 'promote', 'delete', 'approve '):
            self.assertEqual(self.act(PENDING['user_id'], action).status_code, 400)
        self.assertEqual(self.admin.post('/admin/members/3/membership').status_code, 400)
        self.assertEqual(self.admin.get('/admin/members/3/membership').status_code, 405)
        self.assertEqual(self.admin.get('/admin/members/2/promote').status_code, 405)
        self.assertEqual(self.db.accounts, before)
        notifications.account_approved.assert_not_called()

    def test_actions_on_ineligible_accounts(self):
        for user_id in (ADMIN['user_id'], UNLINKED['user_id'], 999):
            for action in ('approve', 'decline', 'revoke'):
                response = self.act(user_id, action)
                self.assertEqual(response.status_code, 404)
                self.assertIn('No eligible volunteer account was found.',
                              response.get_data(as_text=True))
        self.assertEqual(self.db.state(ADMIN['user_id']), (True, True, False))
        self.assertEqual(self.db.state(UNLINKED['user_id']), (False, False, False))
        self.assertEqual(self.admin.post('/admin/members/abc/membership',
                                         data={'action': 'approve'}).status_code, 404)
        notifications.account_approved.assert_not_called()

    def test_admin_cannot_revoke_self(self):
        self.assertEqual(self.act(ADMIN['user_id'], 'revoke').status_code, 404)
        self.assertEqual(self.admin.get('/admin/members').status_code, 200)

    def test_actions_that_do_not_match_the_state(self):
        # Each action only applies to the accounts that show its button:
        # approve -> not approved, decline -> pending, revoke -> approved
        for user, action, message in (
                (MEMBER, 'approve', 'This volunteer is already approved.'),
                (MEMBER, 'decline', 'Only pending requests can be rejected.'),
                (DECLINED, 'decline', 'Only pending requests can be rejected.'),
                (PENDING, 'revoke', 'This volunteer does not have access to revoke.'),
                (DECLINED, 'revoke', 'This volunteer does not have access to revoke.')):
            before = self.db.state(user['user_id'])
            response = self.act(user['user_id'], action)
            self.assertEqual(response.status_code, 302, (user['username'], action))
            self.assertEqual(response.headers['Location'], '/admin/members')
            self.assertIn(message, self.members_page())
            self.assertEqual(self.db.state(user['user_id']), before)
        notifications.account_approved.assert_not_called()

    def test_double_approval_notifies_once(self):
        # e.g. a double-click or two admins approving at the same time
        self.act(NEW_PENDING['user_id'], 'approve')
        self.act(NEW_PENDING['user_id'], 'approve')
        notifications.account_approved.assert_called_once_with(NEW_PENDING['user_id'])
        self.assertEqual(self.db.state(NEW_PENDING['user_id']), (False, True, False))

    def test_promote(self):
        response = self.promote(MEMBER['user_id'])
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.db.state(MEMBER['user_id']), (True, True, False))
        html = self.members_page()
        self.assertIn('Volunteer promoted to admin.', html)
        self.assertIn('Admins (2)', html)

    def test_promote_ineligible_accounts(self):
        for user_id in (PENDING['user_id'], DECLINED['user_id'], UNLINKED['user_id'],
                        ADMIN['user_id'], 999):
            self.assertEqual(self.promote(user_id).status_code, 404)
        self.assertEqual(self.db.state(PENDING['user_id']), (False, False, True))
        self.assertEqual(self.db.state(DECLINED['user_id']), (False, False, False))

    def test_non_admins_cannot_manage_members(self):
        before = {k: dict(v) for k, v in self.db.accounts.items()}
        for user in (MEMBER, PENDING, DECLINED):
            client = self.browser(user)
            self.assertEqual(client.get('/admin/members').status_code, 403)
            for user_id in (PENDING['user_id'], DECLINED['user_id'], user['user_id']):
                self.assertEqual(self.act(user_id, 'approve', client).status_code, 403)
            self.assertEqual(self.promote(user['user_id'], client).status_code, 403)
            self.assertEqual(self.act(MEMBER['user_id'], 'revoke', client).status_code, 403)

        logged_out = roh.app.test_client()
        self.assertIn('/login', self.act(PENDING['user_id'], 'approve',
                                         logged_out).headers['Location'])
        self.assertIn('/login', self.promote(MEMBER['user_id'], logged_out).headers['Location'])
        self.assertEqual(self.db.accounts, before)
        notifications.account_approved.assert_not_called()

    # ------------------------------------------------------------------
    # Integration with authentication

    def test_approving_logged_in_pending_member(self):
        volunteer = self.browser(PENDING)
        self.assertEqual(volunteer.get('/community-board').headers['Location'], '/membership')
        self.assertEqual(volunteer.post('/community-board/1/react',
                                        data={'reaction': 'heart'}).status_code, 403)

        self.act(PENDING['user_id'], 'approve')

        # The same session gets access on its very next request.
        self.assertEqual(volunteer.get('/community-board').status_code, 200)
        self.assertEqual(volunteer.get('/').headers['Location'], '/member/events')
        self.assertEqual(volunteer.post('/community-board/1/react',
                                        data={'reaction': 'heart'}).status_code, 302)
        self.assertEqual(volunteer.get('/admin/members').status_code, 403)

    def test_declining_logged_in_pending_member(self):
        volunteer = self.browser(PENDING)
        self.assertIn('Waiting for membership approval',
                      volunteer.get('/membership').get_data(as_text=True))
        self.act(PENDING['user_id'], 'decline')
        self.assertIn('Your membership is not active',
                      volunteer.get('/membership').get_data(as_text=True))
        self.assertEqual(volunteer.get('/community-board').headers['Location'], '/membership')

    def test_revoking_logged_in_member(self):
        volunteer = self.browser(MEMBER)
        self.assertEqual(volunteer.get('/community-board').status_code, 200)

        self.act(MEMBER['user_id'], 'revoke')

        # The old session cookie still exists but no longer grants access.
        self.assertEqual(volunteer.get('/community-board').headers['Location'], '/membership')
        self.assertEqual(volunteer.post('/community-board/1/react',
                                        data={'reaction': 'heart'}).status_code, 403)
        self.assertIn('Your membership is not active',
                      volunteer.get('/membership').get_data(as_text=True))
        database.toggle_reaction.assert_not_called()

    def test_promoting_logged_in_volunteer(self):
        volunteer = self.browser(MEMBER)
        self.assertEqual(volunteer.get('/admin/members').status_code, 403)

        self.promote(MEMBER['user_id'])

        self.assertEqual(volunteer.get('/admin/members').status_code, 200)
        self.assertEqual(volunteer.get('/').headers['Location'], '/admin/events')
        self.assertEqual(self.act(NEW_PENDING['user_id'], 'approve', volunteer).status_code, 302)
        self.assertEqual(self.db.state(NEW_PENDING['user_id']), (False, True, False))

    def test_removing_admin_from_logged_in_admin(self):
        # Admin access cannot be removed
        second_admin = self.browser(MEMBER)
        self.promote(MEMBER['user_id'])
        self.assertEqual(second_admin.get('/admin/members').status_code, 200)

        self.db.accounts[MEMBER['user_id']]['is_admin'] = False

        self.assertEqual(second_admin.get('/admin/members').status_code, 403)
        self.assertEqual(self.act(PENDING['user_id'], 'approve', second_admin).status_code, 403)
        self.assertEqual(second_admin.get('/community-board').status_code, 200)

    def test_revoked_member_cannot_use_forged_session(self):
        self.act(MEMBER['user_id'], 'revoke')
        forged = roh.app.test_client()
        with forged.session_transaction() as session:
            session['user_id'] = ADMIN['user_id']
            session['auth0_sub'] = MEMBER['auth0_sub']
        self.assertIn('/login', forged.get('/admin/members').headers['Location'])

    def test_set_admin_command(self):
        runner = roh.app.test_cli_runner()
        with mock.patch.object(database, 'set_admin', mock.Mock(return_value=True)) as set_admin:
            result = runner.invoke(args=['set-admin', ' Bob@Example.com '])
            self.assertEqual(result.exit_code, 0)
            self.assertIn('Updated admin access.', result.output)
            set_admin.assert_called_once_with('bob@example.com', True)

            runner.invoke(args=['set-admin', 'bob@example.com', '--revoke'])
            set_admin.assert_called_with('bob@example.com', False)

            set_admin.return_value = False
            result = runner.invoke(args=['set-admin', 'nobody@example.com'])
            self.assertEqual(result.exit_code, 1)
            self.assertIn('Expected one linked account with that email.', result.output)

    # ------------------------------------------------------------------
    # Stress testing

    def test_many_members(self):
        rng = random.Random(333)
        accounts = [dict(ADMIN)]
        counts = {'pending': 0, 'approved': 0, 'admins': 1, 'declined': 0}
        for user_id in range(2, 1002):
            kind = rng.choice(list(counts))
            counts[kind] += 1
            accounts.append(account(user_id, f'Member{user_id:04d}',
                                    is_admin=kind == 'admins',
                                    approved=kind in ('approved', 'admins'),
                                    pending=kind == 'pending'))
        self.db = MockDatabase(accounts)
        with mock.patch.object(database, 'get_members', self.db.get_members):
            html = self.members_page()
        self.assertIn(f"Waiting for approval ({counts['pending']})", html)
        self.assertIn(f"Volunteers ({counts['approved']})", html)
        self.assertIn(f"Admins ({counts['admins']})", html)
        self.assertIn(f"Not approved ({counts['declined']})", html)
        self.assertEqual(html.count('class="member-row"'), 1001)

if __name__ == '__main__':
    unittest.main(verbosity=2, module='test_managemembers')
