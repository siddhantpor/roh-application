#!/usr/bin/env python

# Tests for a student's events and RSVPs (/member/events)

import datetime
import re
import unittest

from base import BaseTestCase
import utils


class TestMemberEvents(BaseTestCase):

    def setUp(self):
        super().setUp()
        self.event_id = self.add_event()

    def rsvp(self, answer, event_id=None):
        """Send an RSVP form."""
        return self.client.post(f'/member/events/{event_id or self.event_id}/rsvp',
                                data={'rsvp': answer})

    def saved_answer(self):
        """Return the student's latest saved answer, or None."""
        row = self.db.execute(
            'SELECT accepted FROM rsvps WHERE user_id = %s AND event_id = %s '
            'ORDER BY time DESC LIMIT 1',
            [self.users['student']['user_id'], self.event_id]).fetchone()
        return row[0] if row else None

    def attending_count(self):
        """Return the attending count the app shows for the event."""
        html = self.client.get(f'/member/events/{self.event_id}').get_data(as_text=True)
        return int(re.search(r'<dt>Attending</dt><dd>(\d+)</dd>', html).group(1))

    def day(self, offset):
        """Return a date relative to today, like -1 for yesterday."""
        return (utils.today() + datetime.timedelta(days=offset)).isoformat()

    def events_page(self, tab='registered'):
        """Return the HTML of one tab."""
        response = self.client.get(f'/member/events?tab={tab}')
        self.assertEqual(response.status_code, 200)
        return response.get_data(as_text=True)

    def box(self, html, heading):
        """Return one box on the Registered Events tab, or '' if it isn't shown."""
        match = re.search(f'>{heading}</h2>(.*?)</section>', html, re.S)
        return match.group(1) if match else ''

    # ------------------------------------------------------------------
    # Saving an answer

    def test_yes_is_saved(self):
        """Path: a yes answer is saved and returns to the event."""
        self.login_as('student')
        response = self.rsvp('yes')
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.location, f'/member/events/{self.event_id}')
        self.assertIs(self.saved_answer(), True)

    def test_no_is_saved(self):
        """Path: a no answer is saved."""
        self.login_as('student')
        self.assertEqual(self.rsvp('no').status_code, 302)
        self.assertIs(self.saved_answer(), False)

    def test_latest_answer_counts(self):
        """Path: changing yes to no moves the event out of the attending count."""
        self.login_as('student')
        self.rsvp('yes')
        self.assertEqual(self.attending_count(), 1)
        self.rsvp('no')
        self.assertEqual(self.attending_count(), 0)

    def test_clear_removes_answer(self):
        """Path: clearing a response deletes it."""
        self.login_as('student')
        self.rsvp('yes')
        self.assertEqual(self.rsvp('clear').status_code, 302)
        self.assertIsNone(self.saved_answer())

    # ------------------------------------------------------------------
    # Errors and access

    def test_invalid_answer_is_rejected(self):
        """Path: an answer that isn't yes, no, or clear is not saved."""
        self.login_as('student')
        for answer in ('', 'maybe', 'YES'):
            with self.subTest(answer=answer):
                self.assertEqual(self.rsvp(answer).status_code, 400)
        self.assertIsNone(self.saved_answer())

    def test_ended_event(self):
        """Regression: an RSVP can't change after the event ends, and the buttons are hidden."""
        self.login_as('student')
        self.assertIn('Attend Event', self.client.get(
            f'/member/events/{self.event_id}').get_data(as_text=True))

        event_id = self.add_event(date=self.day(-1))
        self.add_rsvp(event_id)
        for answer in ('no', 'clear'):
            with self.subTest(answer=answer):
                self.assertEqual(self.rsvp(answer, event_id).status_code, 302)
                html = self.client.get(f'/member/events/{event_id}').get_data(as_text=True)
                self.assertIn('This event has ended', html)
                self.assertNotIn('Attend Event', html)
                self.assertEqual(self.db.execute('SELECT accepted FROM rsvps').fetchall(),
                                 [(True,)])

    def test_missing_event(self):
        """Path: an RSVP to an event that doesn't exist returns 404."""
        self.login_as('student')
        self.assertEqual(self.rsvp('yes', event_id=999).status_code, 404)

    def test_logged_out_user_is_sent_to_login(self):
        """Path: an RSVP without logging in is not saved."""
        response = self.rsvp('yes')
        self.assertEqual(response.status_code, 302)
        self.assertIn('/login', response.location)
        self.assertIsNone(self.saved_answer())

    def test_pending_student_is_rejected(self):
        """Path: a student who isn't approved yet can't RSVP."""
        self.users['pending'] = self.add_user('Pending Student', approved=False)
        self.login_as('pending')
        self.assertEqual(self.rsvp('yes').status_code, 403)

    # ------------------------------------------------------------------
    # Registered Events and Other Events

    def test_registered_events_by_date(self):
        """Boundary: events yesterday, today, and tomorrow go in the right box."""
        self.login_as('student')
        for title, offset in (('Yesterday Event', -1), ('Today Event', 0), ('Tomorrow Event', 1)):
            self.add_rsvp(self.add_event(title, self.day(offset)))
        html = self.events_page()
        self.assertNotIn('Yesterday Event', html)  # never checked in, so nothing left to do
        self.assertIn('Today Event', self.box(html, 'Today'))
        self.assertIn('Tomorrow Event', self.box(html, 'Later Events'))

    def test_past_events_with_attendance(self):
        """Path: past events stay until checked out and approved."""
        self.login_as('student')
        day = self.day(-1)
        for title, checkout, approved in (('No Checkout', None, False),
                                          ('Not Approved', f'{day}T17:00', False),
                                          ('All Done', f'{day}T17:00', True)):
            self.add_attendance(self.add_event(title, day), f'{day}T15:00', checkout, approved)
        html = self.events_page()
        self.assertIn('No Checkout', self.box(html, 'Missing Check-out'))
        self.assertIn('Not Approved', self.box(html, 'Waiting for Approval'))
        self.assertNotIn('All Done', html)

    def test_event_moves_between_tabs(self):
        """Path: an event moves from Other Events to Registered Events after an RSVP."""
        self.login_as('student')
        self.assertIn('Park Cleanup', self.events_page('other'))
        self.assertNotIn('Park Cleanup', self.events_page())
        self.rsvp('yes')
        self.assertNotIn('Park Cleanup', self.events_page('other'))
        self.assertIn('Park Cleanup', self.events_page())

    def test_codes_are_never_shown(self):
        """Path: no student page shows the check-in or check-out code."""
        self.login_as('student')
        today_id = self.add_event('Today Event', self.day(0))
        self.add_rsvp(today_id)
        pages = [self.events_page(), self.events_page('other')]
        for event_id in (today_id, self.event_id):
            pages.append(self.client.get(f'/member/events/{event_id}').get_data(as_text=True))
        for html in pages:
            self.assertNotIn('APPLE12', html)
            self.assertNotIn('PEAR34', html)


if __name__ == '__main__':
    unittest.main(verbosity=2, module='test_memberevents')
