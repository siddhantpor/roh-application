"""Tests for groupme posting. Database and the groupme api are mocked."""
import os
import re
import unittest
from unittest.mock import DEFAULT, patch

with patch.dict(os.environ, {
    'APP_SECRET_KEY': 'test-only-key',
    'DATABASE_URL': 'postgresql://test:test@database.invalid/unused',
    'AUTH0_DOMAIN': 'test.auth0.com', 'AUTH0_CLIENT_ID': 'test-client',
    'AUTH0_CLIENT_SECRET': 'test-secret',
}):
    from app import app
import auth
import databasepostgresql as database
import groupme
import notify


class GroupmeTests(unittest.TestCase):
    def setUp(self):
        queries = ('get_account', 'get_event', 'get_events', 'add_event', 'update_event',
                   'set_event_codes', 'get_setting', 'set_setting', 'get_event_groupme_flags',
                   'set_event_groupme_flags', 'get_events_to_post', 'add_event_post',
                   'event_post_sent', 'get_members_to_notify', 'get_rsvped_to_notify',
                   'get_notify_prefs', 'get_reminders_due', 'get_task_last_run', 'set_task_last_run')
        patcher = patch.multiple(database, **dict.fromkeys(queries, DEFAULT))
        self.db = patcher.start()
        self.addCleanup(patcher.stop)
        original_config = app.config.copy()
        self.addCleanup(app.config.update, original_config)
        app.config.update({'TESTING': True, 'SESSION_COOKIE_SECURE': False, 'EMAIL_BACKEND': 'off',
                           'GROUPME_BOT_ID': '', 'GROUPME_ACCESS_TOKEN': '', 'TASKS_TOKEN': 'tok'})
        self.client = app.test_client()
        auth_client = patch.object(auth.oauth, 'auth0')
        auth_client.start()
        self.addCleanup(auth_client.stop)
        notify._last_lazy_check = float('inf')
        self.addCleanup(setattr, notify, '_last_lazy_check', 0.0)
        posted = patch.object(groupme.requests, 'post')
        self.post_mock = posted.start()
        self.addCleanup(posted.stop)

        self.db['get_account'].return_value = dict(
            user_id=1, username='auth0|a', auth0_sub='auth0|a', email='boss@example.com',
            display_name='Boss', is_admin=True, approved=True, pending=False)
        self.event = dict(event_id=7, event_date='2099-06-01', start_time='09:00', end_time='12:00',
                          event_title='Park Cleanup', event_locat='Park', event_descrip='',
                          graphic_link='https://res.cloudinary.com/x/poster.jpg', graphic_public_id='p',
                          checkin_code=None, checkout_code=None, attending=0, event_lat=None, event_lng=None)
        self.db['get_event'].return_value = self.event
        self.db['get_setting'].return_value = 'bot123'
        self.db['event_post_sent'].return_value = False
        self.db['get_members_to_notify'].return_value = []
        self.db['get_reminders_due'].return_value = []
        self.db['get_events_to_post'].return_value = []
        import datetime
        self.db['get_task_last_run'].return_value = datetime.datetime(2099, 1, 1)  # digest not due
        with self.client.session_transaction() as session:
            session.permanent = True
            session.update(user_id=1, auth0_sub='auth0|a')

    def token(self, page='/admin/notifications'):
        html = self.client.get(page).data
        return re.search(rb'name="csrf_token" value="([^"]+)"', html)[1].decode()

    def test_announce_posts_once_with_poster_link(self):
        with app.test_request_context():
            self.assertTrue(groupme.announce_event(7))
        body = self.post_mock.call_args[1]['json']
        self.assertEqual(body['bot_id'], 'bot123')
        self.assertIn('Park Cleanup', body['text'])
        self.assertIn('Poster: https://res.cloudinary.com/x/poster.jpg', body['text'])
        self.assertNotIn('picture_url', body)
        self.db['add_event_post'].assert_called_once()
        self.assertEqual(self.db['add_event_post'].call_args[0][:2], (7, 'announce'))
        # second time: already sent
        self.db['event_post_sent'].return_value = True
        with app.test_request_context():
            self.assertFalse(groupme.announce_event(7))
        self.assertEqual(self.post_mock.call_count, 1)

    def test_not_configured_means_no_post(self):
        self.db['get_setting'].return_value = None
        with app.test_request_context():
            self.assertFalse(groupme.announce_event(7))
        self.post_mock.assert_not_called()
        self.db['add_event_post'].assert_not_called()

    def test_env_bot_id_is_fallback_and_settings_win(self):
        app.config['GROUPME_BOT_ID'] = 'envbot'
        self.db['get_setting'].return_value = None
        with app.test_request_context():
            self.assertEqual(groupme.bot_id(), 'envbot')
            self.db['get_setting'].return_value = 'saved'
            self.assertEqual(groupme.bot_id(), 'saved')

    def test_create_event_posts_when_box_ticked(self):
        self.db['add_event'].return_value = 7
        self.db['get_event'].side_effect = [None, self.event, self.event, self.event]
        data = dict(csrf_token=self.token('/admin/events/create'), date='2099-06-01',
                    start_time='09:00', end_time='12:00', title='Park Cleanup', description='',
                    location='Park', cert_description='', groupme_announce='on')
        response = self.client.post('/admin/events/create', data=data)
        self.assertEqual(response.status_code, 302)
        self.db['set_event_groupme_flags'].assert_called_once_with(7, True, False)
        self.assertEqual(self.post_mock.call_count, 1)

    def test_create_event_without_box_does_not_post(self):
        self.db['add_event'].return_value = 7
        self.db['get_event'].side_effect = [None, self.event, self.event]
        data = dict(csrf_token=self.token('/admin/events/create'), date='2099-06-01',
                    start_time='09:00', end_time='12:00', title='Park Cleanup', description='',
                    location='Park', cert_description='')
        self.client.post('/admin/events/create', data=data)
        self.db['set_event_groupme_flags'].assert_called_once_with(7, False, False)
        self.post_mock.assert_not_called()

    def test_reminders_via_task_route(self):
        self.db['get_events_to_post'].return_value = [7]
        response = self.client.post('/tasks/send-reminders', headers={'X-Tasks-Token': 'tok'})
        self.assertEqual(response.get_json()['groupme'], 1)
        self.assertIn('tomorrow', self.post_mock.call_args[1]['json']['text'])
        self.assertEqual(self.db['add_event_post'].call_args[0][:2], (7, 'remind'))

    def test_settings_page_save_and_test(self):
        token = self.token()
        response = self.client.post('/admin/notifications', data={'csrf_token': token, 'action': 'save', 'bot_id': 'abc123'})
        self.assertEqual(response.status_code, 302)
        self.db['set_setting'].assert_called_once_with(groupme.BOT_ID_SETTING, 'abc123')
        self.client.post('/admin/notifications', data={'csrf_token': token, 'action': 'test'})
        self.assertIn('Test post', self.post_mock.call_args[1]['json']['text'])
        self.db['set_setting'].reset_mock()
        self.client.post('/admin/notifications', data={'csrf_token': token, 'action': 'save', 'bot_id': 'not valid!'})
        self.db['set_setting'].assert_not_called()

    def test_event_form_greys_out_groupme_when_not_set_up(self):
        self.db['get_setting'].return_value = None
        page = self.client.get('/admin/events/create').data.decode()
        self.assertIn('name="groupme_announce"  disabled', page)
        self.assertIn('Not set up yet', page)
        self.db['get_setting'].return_value = 'bot123'
        page = self.client.get('/admin/events/create').data.decode()
        self.assertIn('name="groupme_announce" checked', page)
        self.assertNotIn('name="groupme_announce" checked disabled', page)

    def test_settings_page_admin_only(self):
        self.db['get_account'].return_value['is_admin'] = False
        self.assertNotEqual(self.client.get('/admin/notifications').status_code, 200)


if __name__ == '__main__':
    unittest.main()
