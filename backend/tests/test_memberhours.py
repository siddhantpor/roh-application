#!/usr/bin/env python

# Tests for My Hours (/member/hours)

import unittest

from base import BaseTestCase


class TestMemberHours(BaseTestCase):

    def setUp(self):
        super().setUp()
        for title, date, checkout, approved in (
                ('Food Drive', '2026-11-01', '16:00', True),       # 2.0 approved
                ('Park Cleanup', '2026-11-15', '15:30', True),     # 1.5 approved
                ('Toy Drive', '2026-11-20', '15:00', False),       # 1.0 pending
                ('Bake Sale', '2026-11-21', None, False)):         # missing check-out
            self.add_attendance(self.add_event(title, date), f'{date}T14:00',
                                checkout and f'{date}T{checkout}', approved)

    def hours_page(self, **dates):
        response = self.client.get('/member/hours', query_string=dates)
        self.assertEqual(response.status_code, 200)
        return response.get_data(as_text=True)

    def test_only_approved_hours(self):
        """Path: pending hours and missing check-outs are not listed or counted."""
        self.login_as('student')
        html = self.hours_page()
        self.assertIn('3.5 approved hours', html)
        self.assertIn('Food Drive', html)
        self.assertIn('Park Cleanup', html)
        self.assertNotIn('Toy Drive', html)
        self.assertNotIn('Bake Sale', html)

    def test_other_members_hours_are_not_shown(self):
        """Path: a student with no hours doesn't see another student's."""
        self.users['new'] = self.add_user('New Student')
        self.login_as('new')
        html = self.hours_page()
        self.assertIn('No approved hours yet.', html)
        self.assertNotIn('Food Drive', html)

    def test_date_boundaries(self):
        """Boundary: the start and end dates are included."""
        self.login_as('student')
        for start, end, total in (('2026-11-01', '2026-11-15', '3.5'),
                                  ('2026-11-02', '2026-11-15', '1.5'),
                                  ('2026-11-01', '2026-11-14', '2.0'),
                                  ('2026-11-02', '2026-11-14', '0'),
                                  ('', '2026-11-01', '2.0'),
                                  ('2026-11-15', '', '1.5')):
            with self.subTest(start=start, end=end):
                html = self.hours_page(start_date=start, end_date=end)
                self.assertIn(f'>{total} approved hours', html)

    def test_invalid_dates_are_rejected(self):
        """Path: bad dates return 400 instead of crashing."""
        self.login_as('student')
        for dates in ({'start_date': 'abc'}, {'end_date': '2026-02-30'},
                      {'start_date': '2026-11-15', 'end_date': '2026-11-14'}):
            with self.subTest(dates=dates):
                response = self.client.get('/member/hours', query_string=dates)
                self.assertEqual(response.status_code, 400)

    def test_access(self):
        """Path: logged-out users go to login, and pending students to membership."""
        self.assertIn('/login', self.client.get('/member/hours').location)
        self.users['pending'] = self.add_user('Pending Student', approved=False)
        self.login_as('pending')
        self.assertEqual(self.client.get('/member/hours').location, '/membership')


if __name__ == '__main__':
    unittest.main(verbosity=2, module='test_memberhours')
