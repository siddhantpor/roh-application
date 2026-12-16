"""Routes for check-in, check-out, event codes, and hours review.

TODO: check-in window (~15 min before event start); currently any time.
"""
import datetime
import zoneinfo
import secrets
from pathlib import Path
import flask
import auth
import databasepostgresql as database
import notifications

# Times are stored in UTC and shown in this zone.
LOCAL_TIMEZONE = zoneinfo.ZoneInfo('America/New_York')

# Event codes are a word from the list followed by two digits, e.g. APPLE42.
CODE_NUMBERS = '0123456789'
NUMS_LENGTH = 2
with open(Path(__file__).with_name('eff_large_wordlist.txt')) as f:
    WORDS = [row.split()[1] for row in f]

#-----------------------------------------------------------------------
# Route registration
#-----------------------------------------------------------------------

def init(app):
    # Member side
    app.add_url_rule('/member/events/<int:event_id>/handlecheckin',
        'handle_member_checkin', handle_member_checkin, methods=['POST'])
    app.add_url_rule('/member/events/<int:event_id>/handlecheckout',
        'handle_member_checkout', handle_member_checkout,
        methods=['POST'])

    # Admin side
    app.add_url_rule('/admin/events/<int:event_id>/handlecodes',
        'handle_admin_codes', handle_admin_codes, methods=['POST'])
    app.add_url_rule('/admin/events/<int:event_id>/hours',
        'admin_hours', admin_hours, methods=['GET'])
    app.add_url_rule('/admin/events/<int:event_id>/handleapprove',
        'handle_admin_approve', handle_admin_approve, methods=['POST'])
    app.add_url_rule('/admin/events/<int:event_id>/handleapproveall',
        'handle_admin_approve_all', handle_admin_approve_all,
        methods=['POST'])
    app.add_url_rule('/admin/events/<int:event_id>/hours/<int:user_id>',
        'admin_edit_hours', admin_edit_hours, methods=['GET'])
    app.add_url_rule(
        '/admin/events/<int:event_id>/hours/<int:user_id>/handleedit',
        'handle_admin_edit_hours', handle_admin_edit_hours,
        methods=['POST'])

#-----------------------------------------------------------------------
# Member: check in and check out
#-----------------------------------------------------------------------

def handle_member_checkin(event_id):
    """Check the member in if they RSVP'd and entered the right code."""
    auth.authenticate_member()
    user_id = auth.get_user()['user_id']

    event = database.get_event(event_id)
    if event is None:
        flask.abort(404)

    if database.get_rsvp(user_id, event_id) is not True:
        return _redirect_to_event_card(event_id,
            'You can only check in to events you\'re attending. '
            'RSVP "going" first.')

    error = _code_error(flask.request.form.get('code', ''),
        event['checkin_code'], 'check-in', event['event_title'])
    if error:
        return _redirect_to_event_card(event_id, error)

    if not database.add_checkin(user_id, event_id, _now_utc()):
        return _redirect_to_event_card(event_id,
            'You already checked in to this event.')
    return _redirect_to_event_card(event_id)


def handle_member_checkout(event_id):
    """Check the member out and tell the admins there are hours to review."""
    auth.authenticate_member()
    user = auth.get_user()
    user_id = user['user_id']

    event = database.get_event(event_id)
    if event is None:
        flask.abort(404)

    error = _code_error(flask.request.form.get('code', ''),
        event['checkout_code'], 'check-out', event['event_title'])
    if error:
        return _redirect_to_event_card(event_id, error)

    if database.get_checkin(user_id, event_id) is None:
        return _redirect_to_event_card(event_id,
            'You never checked in to this event.')
    if not database.add_checkout(user_id, event_id, _now_utc()):
        return _redirect_to_event_card(event_id,
            'You already checked out of this event.')

    notifications.hours_to_review(user['display_name'] or user['email'], event)
    return _redirect_to_event_card(event_id)


def _code_error(entered, expected, kind, event_title):
    """Return an error message for a wrong or missing code, or ''."""
    if not entered.strip():
        return f'Enter the {kind} code.'
    if expected is None:
        return f'This event has no {kind} code yet. Ask a director.'
    if _clean_code(entered) != _clean_code(expected):
        return (f"That code doesn't match {event_title}. "
            'Check the spelling, or ask a director.')
    return ''


def _redirect_to_event_card(event_id, msg=''):
    """Go back to the event's card on the events list, with any error.

    Redirecting means a refresh doesn't resubmit the form.
    """
    args = {'_anchor': f'event-{event_id}'}
    if msg:
        args['msg'] = msg
        args['msg_event_id'] = event_id
    return flask.redirect(flask.url_for('member_events', **args))

#-----------------------------------------------------------------------
# Admin: codes
#-----------------------------------------------------------------------

def handle_admin_codes(event_id):
    """Replace the check-in code, the check-out code, or both.

    Members who already checked in are not affected.
    """
    auth.authenticate_admin()

    event = database.get_event(event_id)
    if event is None:
        flask.abort(404)

    which = flask.request.form.get('which', 'both')
    if which == 'checkin' and event['checkout_code']:
        checkout_code = event['checkout_code']
        checkin_code = _generate_code(different_from=checkout_code)
    elif which == 'checkout' and event['checkin_code']:
        checkin_code = event['checkin_code']
        checkout_code = _generate_code(different_from=checkin_code)
    else:
        which = 'both'
        checkin_code, checkout_code = generate_code_pair()
    database.set_event_codes(event_id, checkin_code, checkout_code)

    label = {'checkin': 'check-in code', 'checkout': 'check-out code',
        'both': 'check-in and check-out codes'}[which]
    flask.flash('New ' + label + ' generated for '
        + event['event_title'] + '.')
    return flask.redirect(flask.url_for('events'))

#-----------------------------------------------------------------------
# Admin: review hours list
#-----------------------------------------------------------------------

def admin_hours(event_id):
    """Show an event's attendance so an admin can approve or edit hours."""
    auth.authenticate_admin()

    event = database.get_event(event_id)
    if event is None:
        flask.abort(404)

    # "ready" = has a check-out, "still in" = no check-out.
    ready = []
    still_in = []
    for record in database.get_attendance(event_id):
        _add_display_fields(record)
        if record['checkout_time'] is None:
            still_in.append(record)
        else:
            ready.append(record)
    unapproved = [r for r in ready if not r['approved']]

    return flask.render_template('check-in/admin/hours.html',
        event=event, event_when=_format_event_when(event),
        ready=ready, still_in=still_in, unapproved_count=len(unapproved),
        msg=flask.request.args.get('msg', ''))


def handle_admin_approve(event_id):
    """Approve one member's recorded times as they are."""
    auth.authenticate_admin()

    event = database.get_event(event_id)
    if event is None:
        flask.abort(404)

    user_id = flask.request.form.get('user_id', type=int)
    record = _get_attendance_record(event_id, user_id)
    if record is None:
        msg = 'The approval was unsuccessful: no such entry'
    elif record['checkout_time'] is None:
        msg = ('The approval was unsuccessful: still checked in '
            '(no check-out time)')
    else:
        database.update_attendance(record['user_id'], event_id,
            record['checkin_time'], record['checkout_time'], True)
        notifications.hours_reviewed(record['user_id'], event, True, record['hours'])
        msg = f'Approved {record["display_name"]}'

    return flask.redirect(
        flask.url_for('admin_hours', event_id=event_id, msg=msg))


def handle_admin_approve_all(event_id):
    """Approve every entry that has a check-out and isn't approved yet."""
    auth.authenticate_admin()

    event = database.get_event(event_id)
    if event is None:
        flask.abort(404)

    count = 0
    for record in database.get_attendance(event_id):
        if record['checkout_time'] is None:
            continue
        if record['checkin_approved'] and record['checkout_approved']:
            continue
        database.update_attendance(record['user_id'], event_id,
            record['checkin_time'], record['checkout_time'], True)
        notifications.hours_reviewed(record['user_id'], event, True, record['hours'])
        count += 1

    msg = f'Approved {count} entries'
    return flask.redirect(
        flask.url_for('admin_hours', event_id=event_id, msg=msg))

#-----------------------------------------------------------------------
# Admin: edit one member's hours
#-----------------------------------------------------------------------

def admin_edit_hours(event_id, user_id):
    """Show the form for correcting one member's times."""
    auth.authenticate_admin()

    event = database.get_event(event_id)
    if event is None:
        flask.abort(404)

    record = _get_attendance_record(event_id, user_id)
    if record is None:
        flask.abort(404)
    _add_display_fields(record)

    values = {'checkin_time': record['checkin_input'],
        'checkout_time': record['checkout_input']}
    return flask.render_template('check-in/admin/edit_hours.html',
        event=event, event_when=_format_event_when(event), record=record,
        values=values, errors={})


def handle_admin_edit_hours(event_id, user_id):
    """Save and approve corrected times, or reject (delete) the entry."""
    auth.authenticate_admin()

    event = database.get_event(event_id)
    if event is None:
        flask.abort(404)

    record = _get_attendance_record(event_id, user_id)
    if record is None:
        flask.abort(404)

    if flask.request.form.get('action') == 'reject':
        # Delete both records; the member can check in again.
        database.update_attendance(user_id, event_id, None, None, False)
        notifications.hours_reviewed(user_id, event, False)
        msg = f'Rejected {record["display_name"]}\'s entry'
        return flask.redirect(
            flask.url_for('admin_hours', event_id=event_id, msg=msg))

    values = {key: flask.request.form.get(key, '').strip()
        for key in ('checkin_time', 'checkout_time')}
    errors = _validate_edit_hours(values)
    if errors:
        _add_display_fields(record)
        return flask.render_template('check-in/admin/edit_hours.html',
            event=event, event_when=_format_event_when(event), record=record,
            values=values, errors=errors), 400

    checkin_time = _to_utc(values['checkin_time'])
    checkout_time = _to_utc(values['checkout_time'])
    database.update_attendance(user_id, event_id,
        checkin_time, checkout_time, True)
    notifications.hours_reviewed(user_id, event, True,
        _hours_between(checkin_time, checkout_time))
    msg = f'Saved and approved {record["display_name"]}'
    return flask.redirect(
        flask.url_for('admin_hours', event_id=event_id, msg=msg))


def _validate_edit_hours(values):
    """Return {field name: error message}; empty if the times are valid."""
    errors = {}
    times = {}
    for key, missing_msg, invalid_msg in (
            ('checkin_time', 'Select a check-in time.',
                'Enter a valid check-in time.'),
            ('checkout_time', 'Select a check-out time.',
                'Enter a valid check-out time.')):
        if values[key] == '':
            errors[key] = missing_msg
            continue
        utc_text = _to_utc(values[key])
        if utc_text is None:
            errors[key] = invalid_msg
        else:
            times[key] = utc_text
    if (len(times) == 2) and (times['checkout_time'] <= times['checkin_time']):
        errors['checkout_time'] = 'Check-out must be after check-in.'
    return errors

#-----------------------------------------------------------------------
# Helpers
#-----------------------------------------------------------------------

def card_state(user_id, event_id):
    """Return the check-in status for one event card on /member/events."""
    checkin = database.get_checkin(user_id, event_id)
    checkout = database.get_checkout(user_id, event_id)
    if checkin is None:
        return {'state': 'not_checked_in'}
    if checkout is None:
        return {'state': 'checked_in',
            'checkin_display': _format_time(checkin['time'])}
    return {'state': 'checked_out',
        'checkin_display': _format_time(checkin['time']),
        'checkout_display': _format_time(checkout['time'])}


def _get_attendance_record(event_id, user_id):
    """Return one member's attendance for an event, or None."""
    for record in database.get_attendance(event_id):
        if record['user_id'] == user_id:
            return record
    return None


def _add_display_fields(record):
    """Add the local-time strings the admin pages show."""
    record['checkin_display'] = _format_time(record['checkin_time'])
    record['checkout_display'] = _format_time(record['checkout_time'])
    record['checkin_input'] = _to_local(record['checkin_time'])
    record['checkout_input'] = _to_local(record['checkout_time'])
    record['duration_display'] = _format_duration(record['hours'])
    record['approved'] = (record['checkin_approved']
        and record['checkout_approved'])


def generate_code_pair():
    """Return two different codes: (check-in, check-out)."""
    checkin_code = _generate_code()
    return checkin_code, _generate_code(different_from=checkin_code)


def _generate_code(different_from=None):
    """Return a random code that isn't the same as different_from."""
    # The word list is public, so use secrets: random's output is predictable.
    while True:
        number = ''.join(secrets.choice(CODE_NUMBERS) for _ in range(NUMS_LENGTH))
        code = f'{secrets.choice(WORDS)}{number}'.upper()
        if code != different_from:
            return code


def _clean_code(code):
    """Ignore case and spaces, since codes are typed on phones."""
    return code.strip().upper().replace(' ', '')


def _now_utc():
    """Return the current UTC time as text, e.g. '2026-11-07T14:02:00'."""
    now = datetime.datetime.now(datetime.timezone.utc)
    return now.replace(microsecond=0, tzinfo=None).isoformat()


def _hours_between(utc_a, utc_b):
    """Same rule as database._hours_between."""
    if utc_a is None or utc_b is None:
        return None
    seconds = (datetime.datetime.fromisoformat(utc_b)
        - datetime.datetime.fromisoformat(utc_a)).total_seconds()
    if seconds < 0:
        return None
    return round(seconds / 3600, 2)


def _to_local_datetime(utc_text):
    """Convert UTC text to a New York datetime."""
    utc = datetime.datetime.fromisoformat(utc_text).replace(
        tzinfo=datetime.timezone.utc)
    return utc.astimezone(LOCAL_TIMEZONE)


def _to_local(utc_text):
    """Convert UTC text to the format <input type="datetime-local"> needs."""
    if utc_text is None:
        return ''
    return _to_local_datetime(utc_text).strftime('%Y-%m-%dT%H:%M')


def _to_utc(local_text):
    """Convert datetime-local input to UTC text, or None if it is invalid."""
    try:
        local = datetime.datetime.fromisoformat(local_text)
    except ValueError:
        return None
    local = local.replace(tzinfo=LOCAL_TIMEZONE)
    utc = local.astimezone(datetime.timezone.utc)
    return utc.replace(microsecond=0, tzinfo=None).isoformat()


def _format_time(utc_text):
    """Convert '2026-11-07T14:02:00' (UTC) to '9:02 AM' (local)."""
    if utc_text is None:
        return None
    local = _to_local_datetime(utc_text)
    return local.strftime('%I:%M %p').lstrip('0')


def _format_duration(hours):
    """Convert 1.2 to '1h 12m'."""
    if hours is None:
        return None
    minutes = int(round(hours * 60))
    return f'{minutes // 60}h {minutes % 60:02d}m'


def _format_event_when(event):
    """Return the event's date and start time, e.g. 'Sat, Nov 7, 9:00 AM'."""
    day = datetime.date.fromisoformat(event['event_date'])
    start = datetime.time.fromisoformat(event['start_time'])
    return (day.strftime('%a, %b ') + str(day.day) + ', '
        + start.strftime('%I:%M %p').lstrip('0'))


def today():
    """Return today's date in New York."""
    return datetime.datetime.now(LOCAL_TIMEZONE).date()
