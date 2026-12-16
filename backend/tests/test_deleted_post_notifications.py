#!/usr/bin/env python

"""A "new post" notification whose post was deleted: shown as "(deleted)" on
/notifications, not a link, and left out of the bell count and the strip."""

import contextlib
import datetime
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

MEMBER = {'user_id': 2, 'display_name': 'Bob', 'is_admin': False,
          'approved': True, 'auth0_sub': 'auth0|mock_member'}
NOW = datetime.datetime(2026, 12, 10, 15, 0, tzinfo=datetime.timezone.utc)


class FakePool:
    """Records the SQL that database functions run and answers with canned rows."""

    def __init__(self, rows=(), one=(0,)):
        self.rows = list(rows)
        self.one = one
        self.sql = []

    @contextlib.contextmanager
    def connection(self):
        yield self

    def execute(self, sql, params=None):
        self.sql.append(' '.join(sql.split()))
        return self

    def cursor(self):
        return self

    def executemany(self, sql, rows):
        self.sql.append(' '.join(sql.split()))
        self.rows = rows

    def fetchall(self):
        return self.rows

    def fetchone(self):
        return self.one


class DeletedPostNotificationTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        roh.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)

    def test_new_post_stores_the_post_id(self):
        pool = FakePool()
        with mock.patch.object(database, '_get_pool', return_value=pool), \
                mock.patch.object(database, 'get_approved_member_ids', return_value=[2, 3]):
            notifications.new_post(7, 'Coat drive photos')
        self.assertIn('post_id', pool.sql[0])
        # user_id, kind, title, body, link, event_id, post_id
        self.assertEqual(pool.rows[0][-1], 7)
        self.assertEqual(pool.rows[0][4], '/community-board#post-7')

    def test_unread_queries_skip_deleted_posts(self):
        pool = FakePool()
        with mock.patch.object(database, '_get_pool', return_value=pool):
            database.count_unread_notifications(2)
            database.get_unread_by_kind(2)
        for sql in pool.sql:
            self.assertIn("NOT (kind = 'new_post' AND post_id IS NULL)", sql)

    def test_get_notifications_marks_deleted_and_drops_the_link(self):
        rows = [
            (10, 'new_post', 'New post: Gone', '', '/community-board#post-7', NOW, None, True),
            (11, 'new_post', 'New post: Here', '', '/community-board#post-8', NOW, None, False),
        ]
        with mock.patch.object(database, '_get_pool', return_value=FakePool(rows)):
            items = database.get_notifications(2)
        self.assertTrue(items[0]['deleted'])
        self.assertEqual(items[0]['link'], '')
        self.assertFalse(items[1]['deleted'])
        self.assertEqual(items[1]['link'], '/community-board#post-8')

    def test_page_shows_deleted_row_without_a_link(self):
        items = [
            {'notification_id': 10, 'kind': 'new_post', 'title': 'New post: Gone', 'body': '',
             'link': '', 'created_at': NOW, 'unread': False, 'deleted': True},
            {'notification_id': 11, 'kind': 'new_post', 'title': 'New post: Here', 'body': '',
             'link': '/community-board#post-8', 'created_at': NOW, 'unread': True, 'deleted': False},
        ]
        with mock.patch.object(database, 'get_account', return_value=dict(MEMBER)), \
                mock.patch.object(database, 'get_notifications', return_value=items), \
                mock.patch.object(database, 'mark_notifications_read') as mark, \
                mock.patch.object(database, 'count_unread_notifications', return_value=1), \
                mock.patch.object(notifications, 'strip_rows', return_value=[]):
            client = roh.app.test_client()
            with client.session_transaction() as session:
                session['user_id'] = MEMBER['user_id']
                session['auth0_sub'] = MEMBER['auth0_sub']
            html = client.get('/notifications').get_data(as_text=True)
        self.assertIn('New post: Gone (deleted)', html)
        self.assertIn('class="notification deleted"', html)
        self.assertNotIn('href="/community-board#post-7"', html)
        self.assertIn('href="/community-board#post-8"', html)
        mark.assert_called_once()


if __name__ == '__main__':
    unittest.main()
