#!/usr/bin/env python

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

ADMIN = {'user_id': 1, 'display_name': 'Alice', 'is_admin': True,
         'approved': True, 'auth0_sub': 'auth0|mock_admin'}
MEMBER = {'user_id': 2, 'display_name': 'Bob', 'is_admin': False,
          'approved': True, 'auth0_sub': 'auth0|mock_member'}
PENDING = {'user_id': 3, 'display_name': 'Charlie', 'is_admin': False,
           'approved': False, 'auth0_sub': 'auth0|mock_pending'}


class MockDatabase:

    def __init__(self):
        self.accounts = {u['user_id']: u for u in (ADMIN, MEMBER, PENDING)}
        self.posts = {}
        self.curr_post_id = 0
        self.reaction_counts = {}
        self.user_reactions = {}
        self.reactors = {}

    def get_account(self, user_id):
        return dict(self.accounts[user_id])

    def add_post(self, author_id, post_title, body, images=()):
        self.curr_post_id += 1
        post_id = self.curr_post_id
        self.posts[post_id] = {'post_id': post_id, 'post_title': post_title, 'body': body,
                               'author': self.accounts[author_id]['display_name'],
                               'created_at': datetime.datetime.now(datetime.timezone.utc),
                               'edited_at': None, 'images': []}
        return post_id

    def update_post(self, post_id, post_title, body, images=(), removed_image_ids=()):
        post = self.posts[post_id]
        if (post['post_title'], post['body']) != (post_title, body):
            post.update(post_title=post_title, body=body,
                        edited_at=datetime.datetime.now(datetime.timezone.utc))
        return []

    def get_post(self, post_id):
        post = self.posts.get(post_id)
        return dict(post) if post else None

    def get_posts(self):
        return [dict(p) for p in sorted(self.posts.values(),
                                        key=lambda p: (p['created_at'], p['post_id']),
                                        reverse=True)]

    def delete_post(self, post_id):
        if self.posts.pop(post_id, None) is None: return None
        return []

    def get_reaction_counts(self, post_id=None):
        return self.reaction_counts

    def get_user_reactions(self, user_id):
        return self.user_reactions.get(user_id, {})

    def get_reactors(self, post_id):
        return self.reactors.get(post_id, [])

class TestCommunityBoard(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        roh.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)

    @classmethod
    def tearDownClass(cls):
        pass

    def setUp(self):
        self.db = MockDatabase()
        self.toggle_reaction = mock.Mock()
        self.patches = [
            mock.patch.object(database, '_get_pool', mock.Mock(
                side_effect=RuntimeError('Do not use the production database for tests.'))),
            mock.patch.object(database, 'count_unread_notifications', mock.Mock(return_value=0)),
            mock.patch.object(notifications, 'strip_rows', mock.Mock(return_value=[])),
            mock.patch.object(notifications, 'new_post', mock.Mock()),
            mock.patch.object(database, 'toggle_reaction', self.toggle_reaction)]
        self.patches += [
            mock.patch.object(database, name, getattr(self.db, name))
            for name in ('get_account', 'add_post', 'update_post', 'get_post',
                         'get_posts', 'delete_post', 'get_reaction_counts',
                         'get_user_reactions', 'get_reactors')]
        for patch in self.patches:
            patch.start()
        self.client = roh.app.test_client()
        self.post_id = self.db.add_post(ADMIN['user_id'], 'Welcome to Rays of Hope!',
                                        'Raising Youth To Raise Communities')

    def tearDown(self):
        for patch in self.patches:
            patch.stop()

    def login(self, user):
        with self.client.session_transaction() as session:
            session['user_id'] = user['user_id']
            session['auth0_sub'] = user['auth0_sub']

    def create(self, title, body):
        return self.client.post('/admin/community-board/create',
                                data={'post_title': title, 'body': body})

    def edit(self, title, body):
        return self.client.post(f'/admin/community-board/{self.post_id}/edit',
                                data={'post_title': title, 'body': body})

    def react(self, reaction, post_id=None, **data):
        return self.client.post(f'/community-board/{post_id or self.post_id}/react',
                                data=dict(reaction=reaction, **data))

    def test_logged_out_permissions(self):
        response = self.client.get('/community-board')
        self.assertEqual(response.status_code, 302)
        self.assertIn('/login', response.headers['Location'])

    def test_admin_permissions(self):
        self.login(ADMIN)
        html = self.client.get('/community-board').get_data(as_text=True)
        self.assertIn('Welcome to Rays of Hope!', html)
        self.assertIn('Edit post', html)
        self.assertIn('Delete post', html)

    def test_pending_permissions(self):
        self.login(PENDING)
        response = self.client.get('/community-board')
        self.assertEqual(response.status_code, 302)
        self.assertIn('/membership', response.headers['Location'])

    def test_member_permissions(self):
        self.login(MEMBER)
        html = self.client.get('/community-board').get_data(as_text=True)
        self.assertIn('Welcome to Rays of Hope!', html)
        self.assertNotIn('Edit post', html)
        self.assertNotIn('Delete post', html)

        self.assertEqual(self.client.get('/admin/community-board/create').status_code, 403)
        self.assertEqual(self.create('Title', 'Body').status_code, 403)
        self.assertEqual(self.edit('Title', 'Body').status_code, 403)
        self.assertEqual(self.client.post(
            f'/admin/community-board/{self.post_id}/delete').status_code, 403)

        self.assertEqual(self.db.posts[self.post_id]['post_title'], 'Welcome to Rays of Hope!')
        self.assertEqual(len(self.db.posts), 1)

    def test_community_board(self):
        self.login(MEMBER)
        self.db.add_post(ADMIN['user_id'], 'Our Mission',
                         'To engage youth in community service projects.')
        self.db.add_post(ADMIN['user_id'],
                         '<script>alert("Your system has been hacked")</script>', 'XSS Attack.')
        html = self.client.get('/community-board').get_data(as_text=True)
        self.assertLess(html.index('Our Mission'), html.index('Welcome to Rays of Hope!'))
        self.assertNotIn('<script>alert("Your system has been hacked")</script>', html)

        self.db.posts.clear()
        html = self.client.get('/community-board').get_data(as_text=True)
        self.assertIn('No posts yet.', html)

    def test_create(self):
        self.login(ADMIN)
        response = self.create('Our Vision',
                               'To create service and leadership development opportunities '
                               'for youth.')
        self.assertEqual(response.status_code, 302)
        self.assertIn('/community-board', response.headers['Location'])
        self.assertEqual(len(self.db.posts), 2)

        self.create('  Trimmed Title  ', '\n Body \n')
        post = self.db.posts[self.db.curr_post_id]
        self.assertEqual(post['post_title'], 'Trimmed Title')
        self.assertEqual(post['body'], 'Body')

    def test_create_missing_title(self):
        self.login(ADMIN)
        for title in ('', '   ', '\n\t'):
            response = self.create(title, 'Body')
            self.assertEqual(response.status_code, 400)
            self.assertIn('Enter a post title.', response.get_data(as_text=True))
        response = self.client.post('/admin/community-board/create', data={'body': 'Body'})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(len(self.db.posts), 1)

    def test_title_length(self):
        """Boundary: post titles can be 199 or 200 characters, but not 201."""
        self.login(ADMIN)
        for save in (self.create, self.edit):
            for length, status in ((199, 302), (200, 302), (201, 400)):
                with self.subTest(save=save.__name__, length=length):
                    self.assertEqual(save('x' * length, 'Body').status_code, status)
        self.assertIn('Post title must be 200 characters or fewer.',
                      self.create('x' * 201, 'Body').get_data(as_text=True))

    def test_create_missing_body(self):
        self.login(ADMIN)
        for body in ('', '   ', '\r\n'):
            response = self.create('Title', body)
            self.assertEqual(response.status_code, 400)
            self.assertIn('Include post text, images, or both.',
                          response.get_data(as_text=True))
        response = self.create('', '')
        html = response.get_data(as_text=True)
        self.assertIn('Enter a post title.', html)
        self.assertIn('Include post text, images, or both.', html)
        self.assertEqual(len(self.db.posts), 1)

    def test_create_body_length(self):
        self.login(ADMIN)
        self.assertEqual(self.create('Title', 'x').status_code, 302)
        self.assertEqual(self.create('Title', 'x' * 3999).status_code, 302)
        self.assertEqual(self.create('Title', 'x' * 4000).status_code, 302)

        response = self.create('Title', 'x' * 4001)
        self.assertEqual(response.status_code, 400)
        self.assertIn('Post text must be 4,000 characters or fewer.',
                      response.get_data(as_text=True))

        self.assertEqual(self.create('Title', 'x\r\n' * 1999 + 'xx').status_code, 302)
        self.assertEqual(self.create('Title', 'x\r\n' * 2000 + 'x').status_code, 400)

    def test_create_keeps_values_on_error(self):
        self.login(ADMIN)
        html = self.create('', 'Kept Text').get_data(as_text=True)
        self.assertIn('Kept Text', html)
        html = self.create('Kept Title', '').get_data(as_text=True)
        self.assertIn('Kept Title', html)

    def test_edit(self):
        self.login(ADMIN)
        html = self.client.get(f'/admin/community-board/{self.post_id}/edit').get_data(
            as_text=True)
        self.assertIn('Welcome to Rays of Hope!', html)
        self.assertIn('Raising Youth To Raise Communities', html)

        self.edit('Welcome to Rays of Hope!', 'Raising Youth To Raise Communities')
        self.assertIsNone(self.db.posts[self.post_id]['edited_at'])

        response = self.edit('Welcome to RoH!', 'Updated Body')
        self.assertEqual(response.status_code, 302)
        post = self.db.posts[self.post_id]
        self.assertEqual(post['post_title'], 'Welcome to RoH!')
        self.assertEqual(post['body'], 'Updated Body')
        self.assertIsNotNone(post['edited_at'])
        self.assertIn('Edited', self.client.get('/community-board').get_data(as_text=True))

    def test_edit_error_handling(self):
        self.login(ADMIN)
        self.assertEqual(self.edit('', 'Body').status_code, 400)
        self.assertEqual(self.edit('Title', '').status_code, 400)
        self.assertEqual(self.edit('Title', 'x' * 4001).status_code, 400)
        self.assertEqual(self.db.posts[self.post_id]['post_title'], 'Welcome to Rays of Hope!')
        self.assertEqual(self.db.posts[self.post_id]['body'], 'Raising Youth To Raise Communities')
        self.assertEqual(self.client.get('/admin/community-board/999999999/edit').status_code, 404)
        response = self.client.post('/admin/community-board/999999999/edit',
                                    data={'post_title': 'Title', 'body': 'Body'})
        self.assertEqual(response.status_code, 404)
        self.assertEqual(self.client.get('/admin/community-board/abc/edit').status_code, 404)

    def test_delete(self):
        self.login(ADMIN)
        new_post_id = self.db.add_post(ADMIN['user_id'], 'Title 2', 'Body 2')
        self.assertEqual(self.client.get(
            f'/admin/community-board/{self.post_id}/delete').status_code, 405)
        self.assertIn(self.post_id, self.db.posts)

        response = self.client.post(f'/admin/community-board/{self.post_id}/delete')
        self.assertEqual(response.status_code, 302)
        self.assertNotIn(self.post_id, self.db.posts)
        self.assertIn(new_post_id, self.db.posts)

        self.assertEqual(self.client.post(
            f'/admin/community-board/{self.post_id}/delete').status_code, 404)
        self.assertEqual(self.client.post(
            '/admin/community-board/999999999/delete').status_code, 404)

    def test_react(self):
        self.login(MEMBER)
        response = self.react('thumbs_up')
        self.assertEqual(response.status_code, 302)
        self.assertIn(f'/community-board#post-{self.post_id}', response.headers['Location'])
        self.toggle_reaction.assert_called_once_with(self.post_id, MEMBER['user_id'],
                                                     'thumbs_up')

    def test_reactions_display(self):
        self.db.reaction_counts = {self.post_id: {'heart': 1, 'rocket': 2, 'laugh': 0}}
        self.db.user_reactions = {MEMBER['user_id']: {self.post_id: 'rocket'}}
        self.login(MEMBER)
        html = self.client.get('/community-board').get_data(as_text=True)
        self.assertIn('class="reaction-pill ">❤️ 1</button>', html)
        self.assertIn('class="reaction-pill mine">🚀 2</button>', html)
        self.assertNotIn('😄 0', html)
        self.assertLess(html.index('❤️ 1'), html.index('🚀 2'))

    def test_react_error_handling(self):
        self.login(MEMBER)
        for reaction in ('', 'thumbsup', 'THUMBS_UP', 'sad', '👍'):
            self.assertEqual(self.react(reaction).status_code, 400)
        self.assertEqual(self.client.post(
            f'/community-board/{self.post_id}/react').status_code, 400)
        self.assertEqual(self.react('heart', post_id=999999999).status_code, 404)
        self.assertEqual(self.client.get(
            f'/community-board/{self.post_id}/react').status_code, 405)
        self.toggle_reaction.assert_not_called()

    def test_react_permissions(self):
        response = self.react('heart')
        self.assertEqual(response.status_code, 302)
        self.assertIn('/login', response.headers['Location'])

        self.login(PENDING)
        self.assertEqual(self.react('heart').status_code, 403)
        self.toggle_reaction.assert_not_called()

    def test_view_reactions(self):
        reactions_url = f'/admin/community-board/{self.post_id}/reactions'
        reacted_at = datetime.datetime(2026, 12, 1, 0, 0, tzinfo=datetime.timezone.utc)
        self.db.reaction_counts = {self.post_id: {'heart': 1, 'rocket': 1}}
        self.db.reactors = {self.post_id: [
            {'name': 'Alice', 'reaction': 'heart', 'reacted_at': reacted_at},
            {'name': 'Bob', 'reaction': 'rocket', 'reacted_at': reacted_at}]}
        empty_id = self.db.add_post(ADMIN['user_id'], 'Post w/ No Reactions', 'Body')

        self.login(MEMBER)
        html = self.client.get('/community-board').get_data(as_text=True)
        self.assertNotIn('View Reactions', html)
        self.assertEqual(self.client.get(reactions_url).status_code, 403)

        self.login(ADMIN)
        html = self.client.get('/community-board').get_data(as_text=True)
        self.assertEqual(html.count('View Reactions'), 2)

        response = self.client.get(reactions_url)
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn('Alice', html)
        self.assertIn('Bob', html)
        self.assertIn('❤️', html)
        self.assertIn('🚀', html)

        html = self.client.get(f'/admin/community-board/{empty_id}/reactions').get_data(as_text=True)
        self.assertIn('No reactions yet.', html)

if __name__ == '__main__':
    unittest.main(verbosity=2, module='test_communityboard')
