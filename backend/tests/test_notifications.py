"""Tests for in-app notifications (notifications.py and its hooks)."""
import datetime
import os
import sys
import unittest
import zoneinfo
from unittest.mock import DEFAULT, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

with patch.dict(os.environ, {
    'APP_SECRET_KEY': 'test-only-key',
    'DATABASE_URL': 'postgresql://test:test@database.invalid/unused',
    'AUTH0_DOMAIN': 'test.auth0.com', 'AUTH0_CLIENT_ID': 'test-client',
    'AUTH0_CLIENT_SECRET': 'test-secret',
}):
    from app import app, _details_changed
import databasepostgresql as database


def setUpModule():
    global _no_database
    _no_database = patch.object(database, '_get_pool',
                                side_effect=RuntimeError('Do not use the production database for tests.'))
    _no_database.start()


def tearDownModule():
    _no_database.stop()
import notifications

NY = zoneinfo.ZoneInfo('America/New_York')


def event(**changes):
    base = dict(event_id=7, event_title='Beach cleanup', event_date='2099-06-01',
                start_time='09:00', end_time='12:00', event_locat='Sandy Hook')
    base.update(changes)
    return base


class StripWordingTests(unittest.TestCase):
    def test_member_singular_uses_title_plural_uses_count(self):
        rows = notifications._member_rows({
            'new_event': [{'title': 'New event: A', 'link': '/member/events/1'},
                          {'title': 'New event: B', 'link': '/member/events/2'},
                          {'title': 'New event: C', 'link': '/member/events/3'}],
            'event_updated': [{'title': 'Event updated: Pantry Shift', 'link': '/member/events/2'}],
        })
        self.assertEqual([r['text'] for r in rows], ['3 new events', 'Event updated: Pantry Shift'])
        self.assertEqual(rows[0]['link'], '/member/events?tab=other&seen=new_event')   # several: the list
        self.assertEqual(rows[1]['link'], '/member/events/2?seen=event_updated')        # one: the event itself

    def test_member_nothing_unread_means_no_strip(self):
        self.assertEqual(notifications._member_rows({}), [])

    def test_admin_rows_from_live_counts(self):
        with patch.object(database, 'get_pending_account_names', return_value=['Sam Okafor']), \
             patch.object(database, 'get_checkouts_to_review', return_value=[
                 {'name': 'Maya', 'event_title': 'X'}, {'name': 'Jordan', 'event_title': 'X'}]):
            rows = notifications._admin_rows()
        self.assertEqual([r['text'] for r in rows],
                         ['Sam Okafor is waiting for approval', '2 checked out, hours to review'])
        self.assertEqual(rows[0]['link'], '/admin/members')
        self.assertEqual(rows[1]['link'], '/admin/events?tab=pending')

    def test_when_text(self):
        now = datetime.datetime.now(NY)
        self.assertTrue(notifications.when_text(now).startswith('Today, '))
        self.assertTrue(notifications.when_text(now - datetime.timedelta(days=1)).startswith('Yesterday, '))
        self.assertEqual(notifications.when_text(datetime.datetime(2026, 12, 1, 20, 12, tzinfo=NY)),
                         'Dec 1, 8:12 PM')

    def test_details_changed_ignores_description(self):
        self.assertFalse(_details_changed(event(), event(event_descrip='typo fixed')))
        self.assertTrue(_details_changed(event(), event(start_time='10:00')))
        self.assertTrue(_details_changed(event(), event(event_locat='Elsewhere')))


class WriterTests(unittest.TestCase):
    def setUp(self):
        patcher = patch.multiple(database, add_notifications=DEFAULT, get_admin_ids=DEFAULT,
                                 get_approved_member_ids=DEFAULT, get_rsvped_user_ids=DEFAULT)
        self.db = patcher.start()
        self.addCleanup(patcher.stop)
        self.db['get_admin_ids'].return_value = [1, 2]
        self.db['get_approved_member_ids'].return_value = [5, 6, 7]
        self.db['get_rsvped_user_ids'].return_value = [6]

    def written(self):
        return self.db['add_notifications'].call_args[0]

    def test_new_event_goes_to_every_approved_member(self):
        notifications.new_event(event())
        user_ids, kind, title, body, link, event_id, post_id = self.written()
        self.assertEqual((user_ids, kind, link, event_id), ([5, 6, 7], 'new_event', '/member/events/7', 7))
        self.assertEqual(title, 'New event: Beach cleanup')
        self.assertEqual(body, 'Mon Jun 1, 9:00 AM to 12:00 PM at Sandy Hook')

    def test_event_updated_goes_to_every_approved_member(self):
        notifications.event_updated(event())
        user_ids, kind, title, body, link, event_id, post_id = self.written()
        self.assertEqual((user_ids, kind), ([5, 6, 7], 'event_updated'))
        self.assertTrue(body.startswith('Now '))

    def test_hours_reviewed_wording(self):
        notifications.hours_reviewed(5, event(), True, 3.5)
        self.assertEqual(self.written()[2], 'Hours approved: Beach cleanup')
        self.assertIn('3.5', self.written()[3])
        notifications.hours_reviewed(5, event(), False)
        self.assertEqual(self.written()[2], 'Hours not approved: Beach cleanup')

    def test_new_post_goes_to_every_approved_member(self):
        notifications.new_post(12, 'December roll call')
        user_ids, kind, title, body, link, event_id, post_id = self.written()
        self.assertEqual((user_ids, kind, title), ([5, 6, 7], 'new_post', 'New post: December roll call'))
        self.assertEqual(link, '/community-board#post-12')
        self.assertEqual(post_id, 12)

    def test_hours_reviewed_is_not_a_strip_line(self):
        rows = notifications._member_rows({
            'hours_reviewed': [{'title': 'Hours approved: X', 'link': '/member/hours'}],
            'new_post': [{'title': 'New post: Roll call', 'link': '/community-board#post-3'}],
        })
        self.assertEqual([r['text'] for r in rows], ['New post: Roll call'])
        self.assertEqual(rows[0]['link'], '/community-board?seen=new_post#post-3')

    def test_admin_writers_go_to_admins(self):
        notifications.new_pending_account('Newbie')
        self.assertEqual(self.written()[:2], ([1, 2], 'pending_account'))
        notifications.hours_to_review('Amy', event())
        self.assertEqual(self.written()[:2], ([1, 2], 'hours_to_review'))
        self.assertEqual(self.written()[4], '/admin/events/7/hours')

    def test_database_error_does_not_raise(self):
        self.db['add_notifications'].side_effect = RuntimeError('db down')
        notifications.new_event(event())
        notifications.account_approved(5)


class PageTests(unittest.TestCase):
    def setUp(self):
        patcher = patch.multiple(database, get_account=DEFAULT, get_notifications=DEFAULT,
                                 count_unread_notifications=DEFAULT, get_unread_by_kind=DEFAULT,
                                 mark_notifications_read=DEFAULT)
        self.db = patcher.start()
        self.addCleanup(patcher.stop)
        original_config = app.config.copy()
        self.addCleanup(app.config.update, original_config)
        app.config.update({'TESTING': True, 'SESSION_COOKIE_SECURE': False, 'WTF_CSRF_ENABLED': False})
        self.client = app.test_client()
        self.db['get_account'].return_value = dict(
            user_id=5, username='vol', auth0_sub='auth0|5', email='vol@example.com',
            display_name='Vol', is_admin=False, approved=True, pending=False)
        with self.client.session_transaction() as session:
            session.update(user_id=5, auth0_sub='auth0|5')
        when = datetime.datetime(2026, 12, 1, 20, 12, tzinfo=NY)
        self.db['get_notifications'].return_value = [
            dict(notification_id=1, kind='new_event', title='New event: Beach cleanup',
                 body='Mon Jun 1, 9:00 AM to 12:00 PM', link='/member/events/7', created_at=when, unread=True),
        ]
        self.db['count_unread_notifications'].return_value = 1
        self.db['get_unread_by_kind'].return_value = {'new_event': [{'title': 'New event: Beach cleanup', 'link': '/member/events/7'}]}

    def test_page_lists_and_marks_all_read(self):
        response = self.client.get('/notifications')
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'New event: Beach cleanup', response.data)
        self.assertIn(b'href="/member/events/7"', response.data)
        self.assertIn(b'Dec 1, 8:12 PM', response.data)
        self.db['mark_notifications_read'].assert_called_once_with(5)

    def test_header_badge(self):
        response = self.client.get('/notifications')
        self.assertIn(b'class="bell-badge">1<', response.data)

    def test_strip_on_events_page(self):
        with patch.object(database, 'get_events', return_value=[]), \
             patch.object(database, 'get_rsvps_for_user', return_value={}), \
             patch.object(database, 'get_attendance_for_user', return_value={}):
            response = self.client.get('/member/events')
        self.assertIn(b'New event: Beach cleanup', response.data)   # one unread -> its title
        self.assertIn(b'href="/member/events/7?seen=new_event"', response.data)

    def test_following_a_strip_line_marks_that_kind_read(self):
        with patch.object(database, 'get_events', return_value=[]), \
             patch.object(database, 'get_rsvps_for_user', return_value={}), \
             patch.object(database, 'get_attendance_for_user', return_value={}):
            response = self.client.get('/member/events?tab=other&seen=new_event')
        self.assertEqual(response.status_code, 200)
        self.db['mark_notifications_read'].assert_any_call(5, ['new_event'])

    def test_logged_out_is_redirected(self):
        with self.client.session_transaction() as session:
            session.clear()
        response = self.client.get('/notifications')
        self.assertIn(response.status_code, (302, 401, 403))


if __name__ == '__main__':
    unittest.main()
