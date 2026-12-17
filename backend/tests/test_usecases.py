#!/usr/bin/env python

# Tests for complete student and admin tasks

import unittest
from unittest import mock

from base import BaseTestCase
import checkin
import utils


class TestUseCases(BaseTestCase):

    def test_student_earns_hours(self):
        """Use case: create an event, RSVP, check in and out, approve, see the hours."""
        today = utils.today().isoformat()

        # The admin creates an event, which also creates its codes
        self.login_as('admin')
        response = self.client.post('/admin/events/create', data={
            'title': 'Food Drive', 'location': 'Library', 'date': today,
            'start_time': '10:00', 'end_time': '23:59'})  # must end later than now
        self.assertEqual(response.status_code, 302)
        event_id, checkin_code, checkout_code = self.db.execute(
            'SELECT event_id, checkin_code, checkout_code FROM events').fetchone()

        # The student signs up, then checks in and out two hours apart
        self.login_as('student')
        self.client.post(f'/member/events/{event_id}/rsvp', data={'rsvp': 'yes'})
        for action, code, time in (('checkin', checkin_code, '15:00:00'),
                                   ('checkout', checkout_code, '17:00:00')):
            with mock.patch.object(checkin, '_now_utc', return_value=f'{today}T{time}'):
                self.client.post(f'/member/events/{event_id}/handle{action}',
                                 data={'code': code})
        self.assertIn('No approved hours yet.', self.my_hours())

        # The admin approves the hours
        self.login_as('admin')
        html = self.client.get(f'/admin/events/{event_id}/hours').get_data(as_text=True)
        self.assertIn('Test Student', html)
        self.client.post(f'/admin/events/{event_id}/handleapprove',
                         data={'user_id': self.users['student']['user_id']})

        # The student sees the hours and downloads the certificate
        self.login_as('student')
        html = self.my_hours()
        self.assertIn('2.0 approved hours', html)
        self.assertIn('Food Drive', html)
        response = self.client.get('/member/hours/pdf')
        self.assertEqual(response.mimetype, 'application/pdf')

    def my_hours(self):
        return self.client.get('/member/hours').get_data(as_text=True)


if __name__ == '__main__':
    unittest.main(verbosity=2, module='test_usecases')
