#!/usr/bin/env python

"""Email notifications (emails.py): the admin switch, NOTIFY_ONLY, the
triggers, the My Profile form and the reminder bookkeeping. The database
is never touched: every query function is replaced with a mock, and
_get_pool raises so an unstubbed query fails loudly."""

import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ['APP_SECRET_KEY'] = 'mock-secret-key'
os.environ['DATABASE_URL'] = 'mock/database/url'

import app as roh
import databasepostgresql as database
import emails
import notifications

ADMIN = {'user_id': 1, 'display_name': 'Alice', 'email': 'alice@example.com', 'phone': None,
         'is_admin': True, 'approved': True, 'pending': False, 'auth0_sub': 'auth0|mock_admin'}
MEMBER = {'user_id': 2, 'display_name': 'Bob', 'email': 'bob@example.com', 'phone': None,
          'is_admin': False, 'approved': True, 'pending': False, 'auth0_sub': 'auth0|mock_member'}
EVENT = {'event_id': 7, 'event_title': 'Coat Drive', 'event_date': '2026-12-20',
         'start_time': '10:00', 'end_time': '12:00', 'event_locat': 'Mercer County Park'}
ALL_ON = {flag: True for flag in database.MEMBER_FLAGS + database.ADMIN_FLAGS}


class EmailTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        roh.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False, SERVER_NAME='localhost')

    def setUp(self):
        self.settings = {}          # stands in for the settings table
        self.sent = []              # (to, subject, body) handed to _send_gmail
        self.accounts = {1: dict(ADMIN), 2: dict(MEMBER)}
        roh.app.config.update(EMAIL_BACKEND='gmail', GMAIL_USER='roh@example.com',
                              GMAIL_APP_PASSWORD='secret', NOTIFY_ONLY=set())
        self.patches = [
            mock.patch.object(database, '_get_pool', mock.Mock(
                side_effect=RuntimeError('Do not use the production database for tests.'))),
            mock.patch.object(database, 'get_setting', side_effect=lambda k, d=None: self.settings.get(k, d)),
            mock.patch.object(database, 'set_setting', side_effect=self.settings.__setitem__),
            mock.patch.object(database, 'get_account', side_effect=lambda uid: self.accounts.get(uid)),
            mock.patch.object(database, 'get_notify_prefs', return_value=dict(ALL_ON)),
            mock.patch.object(database, 'set_notify_prefs'),
            mock.patch.object(database, 'get_members_to_notify',
                              return_value=[{'user_id': 2, 'name': 'Bob', 'email': 'bob@example.com'}]),
            mock.patch.object(database, 'get_admins_to_notify',
                              return_value=[{'user_id': 1, 'name': 'Alice', 'email': 'alice@example.com'}]),
            mock.patch.object(database, 'add_reminder_sent'),
            mock.patch.object(database, 'count_unread_notifications', return_value=0),
            mock.patch.object(notifications, 'strip_rows', return_value=[]),
            mock.patch.object(emails, '_send_gmail',
                              side_effect=lambda to, s, b: self.sent.append((to, s, b)) or True),
        ]
        for p in self.patches:
            p.start()
        self.client = roh.app.test_client()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def sign_in(self, user):
        with self.client.session_transaction() as session:
            session['user_id'] = user['user_id']
            session['auth0_sub'] = user['auth0_sub']

    # --- the switch and send_email -------------------------------------

    def test_switch_is_off_until_an_admin_turns_it_on(self):
        with roh.app.app_context():
            self.assertFalse(emails.emails_enabled())
            self.settings['emails_enabled'] = 'true'
            self.assertTrue(emails.emails_enabled())

    def test_off_logs_the_whole_email_and_sends_nothing(self):
        with roh.app.app_context(), self.assertLogs(roh.app.logger, level='INFO') as logs:
            sent = emails.send_email('bob@example.com', 'Hello', 'the body')
        self.assertFalse(sent)
        self.assertEqual(self.sent, [])
        joined = '\n'.join(logs.output)
        self.assertIn('emails are off, would have sent to bob@example.com', joined)
        self.assertIn('Subject: Hello', joined)
        self.assertIn('the body', joined)

    def test_on_sends_through_gmail(self):
        self.settings['emails_enabled'] = 'true'
        with roh.app.app_context():
            sent = emails.send_email('bob@example.com', 'Hello', 'the body')
        self.assertTrue(sent)
        self.assertEqual(self.sent, [('bob@example.com', 'Hello', 'the body')])

    def test_notify_only_skips_everyone_else(self):
        self.settings['emails_enabled'] = 'true'
        roh.app.config['NOTIFY_ONLY'] = {'me@example.com'}
        with roh.app.app_context():
            self.assertFalse(emails.send_email('bob@example.com', 'Hello', 'x'))
            self.assertTrue(emails.send_email('Me@Example.com', 'Hello', 'x'))
        self.assertEqual([to for to, _, _ in self.sent], ['Me@Example.com'])

    def test_not_configured_sends_nothing_even_when_on(self):
        self.settings['emails_enabled'] = 'true'
        roh.app.config['GMAIL_APP_PASSWORD'] = ''
        with roh.app.app_context():
            self.assertFalse(emails.send_email('bob@example.com', 'Hello', 'x'))
        self.assertEqual(self.sent, [])

    # --- triggers --------------------------------------------------------

    def test_new_event_goes_to_members_with_the_flag(self):
        self.settings['emails_enabled'] = 'true'
        with roh.app.app_context():
            emails.new_event(EVENT)
        database.get_members_to_notify.assert_called_once_with('notify_new_event')
        to, subject, body = self.sent[0]
        self.assertEqual(to, 'bob@example.com')
        self.assertEqual(subject, 'New event: Coat Drive')
        self.assertIn('Mercer County Park', body)
        self.assertIn('/member/events', body)

    def test_rsvp_respects_the_persons_checkbox(self):
        self.settings['emails_enabled'] = 'true'
        with roh.app.app_context():
            emails.rsvp_confirmed(2, EVENT)
            database.get_notify_prefs.return_value = dict(ALL_ON, notify_rsvp=False)
            emails.rsvp_confirmed(2, EVENT)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.sent[0][1], "You're signed up for Coat Drive")

    def test_pending_account_goes_to_admins(self):
        self.settings['emails_enabled'] = 'true'
        self.accounts[3] = dict(MEMBER, user_id=3, display_name='Cara', email='cara@example.com',
                                approved=False, pending=True)
        with roh.app.app_context():
            emails.new_pending_account(3)
        database.get_admins_to_notify.assert_called_once_with('notify_admin_signup')
        self.assertEqual(self.sent[0][0], 'alice@example.com')
        self.assertEqual(self.sent[0][1], 'New volunteer waiting for approval: Cara')

    def test_a_database_error_never_raises_out_of_a_trigger(self):
        database.get_members_to_notify.side_effect = RuntimeError('db down')
        with roh.app.app_context(), self.assertLogs(roh.app.logger, level='WARNING'):
            emails.new_event(EVENT)   # must not raise

    # --- reminders -------------------------------------------------------

    def _one_due_reminder(self):
        return [{'user_id': 2, 'name': 'Bob', 'email': 'bob@example.com', 'event': dict(EVENT)}]

    def test_reminder_marked_sent_when_it_went_out(self):
        self.settings['emails_enabled'] = 'true'
        with mock.patch.object(database, 'get_reminders_due', return_value=self._one_due_reminder()), \
                roh.app.app_context():
            self.assertEqual(emails.send_due_reminders(), 1)
        self.assertEqual(self.sent[0][1], 'Tomorrow: Coat Drive')
        database.add_reminder_sent.assert_called_once()

    def test_reminder_marked_sent_when_switch_is_off(self):
        # we chose not to send, so don't keep logging it every half hour
        with mock.patch.object(database, 'get_reminders_due', return_value=self._one_due_reminder()), \
                roh.app.app_context():
            self.assertEqual(emails.send_due_reminders(), 1)
        self.assertEqual(self.sent, [])
        database.add_reminder_sent.assert_called_once()

    def test_reminder_not_marked_when_sending_failed(self):
        self.settings['emails_enabled'] = 'true'
        emails._send_gmail.side_effect = lambda to, s, b: False
        with mock.patch.object(database, 'get_reminders_due', return_value=self._one_due_reminder()), \
                roh.app.app_context():
            self.assertEqual(emails.send_due_reminders(), 0)
        database.add_reminder_sent.assert_not_called()

    def test_page_load_check_is_not_installed_without_a_backend(self):
        # unrelated tests and dev setups without email must never trigger it
        # the app under test was created with EMAIL_BACKEND unset
        hooks = roh.app.before_request_funcs.get(None, [])
        self.assertNotIn(emails._lazy_check, hooks)

    # --- My Profile ------------------------------------------------------

    def test_switch_shown_to_admins_only(self):
        self.sign_in(ADMIN)
        html = self.client.get('/my-profile').get_data(as_text=True)
        self.assertIn('name="emails_enabled"', html)
        self.assertIn('name="notify_admin_hours"', html)
        self.sign_in(MEMBER)
        html = self.client.get('/my-profile').get_data(as_text=True)
        self.assertNotIn('name="emails_enabled"', html)
        self.assertNotIn('name="notify_admin_hours"', html)
        self.assertIn('name="notify_new_event"', html)

    def test_admin_can_turn_emails_on_and_off(self):
        self.sign_in(ADMIN)
        self.client.post('/my-profile/emails', data={'emails_enabled': 'on', 'notify_new_event': 'on'})
        self.assertEqual(self.settings['emails_enabled'], 'true')
        self.client.post('/my-profile/emails', data={'notify_new_event': 'on'})
        self.assertEqual(self.settings['emails_enabled'], 'false')
        flags = database.set_notify_prefs.call_args[0][1]
        self.assertIn('notify_admin_signup', flags)

    def test_member_save_never_touches_the_switch(self):
        self.sign_in(MEMBER)
        self.client.post('/my-profile/emails', data={'emails_enabled': 'on', 'notify_rsvp': 'on'})
        self.assertNotIn('emails_enabled', self.settings)
        database.set_setting.assert_not_called()
        flags = database.set_notify_prefs.call_args[0][1]
        self.assertEqual(flags, {'notify_new_event': False, 'notify_rsvp': True,
                                 'notify_changes': False, 'notify_reminder': False})


if __name__ == '__main__':
    unittest.main()
