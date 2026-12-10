#!/usr/bin/env python

#-----------------------------------------------------------------------
# checkin.py
# Routes for check-in / check-out / review hours. Registered with
# init(app) so they can go on any Flask app. GET handlers render a
# page; POST handlers validate, write, and redirect back.
#
# Screens: S10 member check-in (3 states), S6 admin codes,
# S11a admin review list, S11b admin edit one entry.
#
# TODO: check-in window (~15 min before event start); currently any time.
#-----------------------------------------------------------------------

import datetime
import zoneinfo
import secrets
from pathlib import Path
import flask
import auth
import databasepostgresql as database
import notifications

#-----------------------------------------------------------------------
# Design choices (see README.md, "Design choices")
#-----------------------------------------------------------------------

# Times are stored in UTC and shown in this zone.
LOCAL_TIMEZONE = zoneinfo.ZoneInfo('America/New_York')

# Codes: 6 chars, no 0/O or 1/I (easy to misread when read aloud).
CODE_ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'
CODE_LENGTH = 6

# trying with human readable words
CODE_NUMBERS = '0123456789'
NUMS_LENGTH = 2
with open(Path(__file__).with_name('eff_large_wordlist.txt')) as f:
    WORDS = [row.split()[1] for row in f]

#-----------------------------------------------------------------------
# Route registration
#-----------------------------------------------------------------------

def init(app):

    # Member side (S10)
    app.add_url_rule('/member/events/<int:event_id>/checkin',
        'member_checkin', member_checkin, methods=['GET'])
    app.add_url_rule('/member/events/<int:event_id>/handlecheckin',
        'handle_member_checkin', handle_member_checkin, methods=['POST'])
    app.add_url_rule('/member/events/<int:event_id>/handlecheckout',
        'handle_member_checkout', handle_member_checkout,
        methods=['POST'])

    # Admin side (S6, S11a, S11b)
    app.add_url_rule('/admin/events/<int:event_id>/codes',
        'admin_codes', admin_codes, methods=['GET'])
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
# Member: one page, three states (S10)
#-----------------------------------------------------------------------

def member_checkin(event_id):

    auth.authenticate_member()
    username = auth.get_username()
    user_id = auth.get_user()['user_id']

    event = database.get_event(event_id)
    if event is None:
        flask.abort(404)

    checkin = database.get_checkin(user_id, event_id)
    checkout = database.get_checkout(user_id, event_id)

    # Only attendees can see the check-in form (existing records stay visible).
    if checkin is None and database.get_rsvp(user_id, event_id) is not True:
        return flask.redirect(flask.url_for('member_event_detail',
            event_id=event_id))

    if checkin is None:
        state = 'not_checked_in'
    elif checkout is None:
        state = 'checked_in'
    else:
        state = 'checked_out'

    checkin_display = None
    checkout_display = None
    duration_display = None
    if checkin is not None:
        checkin_display = _format_time(checkin['time'])
        if checkout is None:
            duration_display = _format_duration(
                _hours_between(checkin['time'], _now_utc()))
        else:
            checkout_display = _format_time(checkout['time'])
            duration_display = _format_duration(
                _hours_between(checkin['time'], checkout['time']))

    msg = flask.request.args.get('msg')
    if msg is None:
        msg = ''

    html_code = flask.render_template('check-in/member/checkin.html',
        username=username, event=event, state=state,
        checkin_display=checkin_display,
        checkout_display=checkout_display,
        duration_display=duration_display,
        event_when=_format_event_when(event), msg=msg)
    response = flask.make_response(html_code)
    return response

#-----------------------------------------------------------------------

def handle_member_checkin(event_id):

    auth.authenticate_member()
    user_id = auth.get_user()['user_id']

    event = database.get_event(event_id)
    if event is None:
        flask.abort(404)

    code = flask.request.form.get('code')
    if database.get_rsvp(user_id, event_id) is not True:
        msg = ('You can only check in to events you\'re attending. '
            'RSVP "going" first.')
    elif (code is None) or (code.strip() == ''):
        msg = 'Enter the check-in code.'
    elif event['checkin_code'] is None:
        msg = ('This event has no check-in code yet. '
            'Ask a director.')
    elif _clean_code(code) != _clean_code(event['checkin_code']):
        msg = (f'That code doesn\'t match {event["event_title"]}. '
            'Check the spelling, or ask a director.')
    else:
        successful = database.add_checkin(user_id, event_id, _now_utc())
        if not successful:
            msg = 'You already checked in to this event.'
        else:
            msg = ''

    # Redirect so a refresh doesn't resubmit the form.
    return _redirect_after_member_post(event_id, msg)

#-----------------------------------------------------------------------

def handle_member_checkout(event_id):

    auth.authenticate_member()
    user_id = auth.get_user()['user_id']

    event = database.get_event(event_id)
    if event is None:
        flask.abort(404)

    code = flask.request.form.get('code')
    if (code is None) or (code.strip() == ''):
        msg = 'Enter the check-out code.'
    elif event['checkout_code'] is None:
        msg = ('This event has no check-out code yet. '
            'Ask a director.')
    elif _clean_code(code) != _clean_code(event['checkout_code']):
        msg = (f'That code doesn\'t match {event["event_title"]}. '
            'Check the spelling, or ask a director.')
    elif database.get_checkin(user_id, event_id) is None:
        msg = 'You never checked in to this event.'
    else:
        successful = database.add_checkout(user_id, event_id, _now_utc())
        if not successful:
            msg = 'You already checked out of this event.'
        else:
            msg = ''
            user = auth.get_user()
            notifications.hours_to_review(user['display_name'] or user['email'], event)

    return _redirect_after_member_post(event_id, msg)

#-----------------------------------------------------------------------
# Admin: codes (S6)
#-----------------------------------------------------------------------

def admin_codes(event_id):

    auth.authenticate_admin()
    username = auth.get_username()

    event = database.get_event(event_id)
    if event is None:
        flask.abort(404)

    html_code = flask.render_template('check-in/admin/codes.html',
        username=username, event=event,
        event_when=_format_event_when(event))
    response = flask.make_response(html_code)
    return response

#-----------------------------------------------------------------------

def handle_admin_codes(event_id):

    auth.authenticate_admin()

    event = database.get_event(event_id)
    if event is None:
        flask.abort(404)

    # 'which' picks one code to replace; default (the codes page) is both.
    # Existing check-in records are unaffected.
    which = flask.request.form.get('which', 'both')
    checkin_code, checkout_code = generate_code_pair()
    if which == 'checkin' and event['checkout_code']:
        checkout_code = event['checkout_code']
        while checkin_code == checkout_code:
            checkin_code, _ = generate_code_pair()
    elif which == 'checkout' and event['checkin_code']:
        checkin_code = event['checkin_code']
        while checkout_code == checkin_code:
            _, checkout_code = generate_code_pair()
    else:
        which = 'both'
    database.set_event_codes(event_id, checkin_code, checkout_code)

    # The events list passes return_to=events; anything else (or nothing)
    # goes back to the codes page. Whitelisted so it can't redirect away.
    if flask.request.form.get('return_to') == 'events':
        label = {'checkin': 'check-in code', 'checkout': 'check-out code',
            'both': 'check-in and check-out codes'}[which]
        flask.flash('New ' + label + ' generated for '
            + event['event_title'] + '.')
        return flask.redirect(flask.url_for('events'))
    return flask.redirect(flask.url_for('admin_codes', event_id=event_id))

#-----------------------------------------------------------------------
# Admin: review hours list (S11a)
#-----------------------------------------------------------------------

def admin_hours(event_id):

    auth.authenticate_admin()
    username = auth.get_username()

    event = database.get_event(event_id)
    if event is None:
        flask.abort(404)

    # S11a sections: "ready" = has a check-out, "still in" = no check-out.
    ready = []
    still_in = []
    for record in database.get_attendance(event_id):
        _add_display_fields(record)
        if record['checkout_time'] is None:
            still_in.append(record)
        else:
            ready.append(record)
    unapproved = [r for r in ready if not r['approved']]

    msg = flask.request.args.get('msg')
    if msg is None:
        msg = ''

    html_code = flask.render_template('check-in/admin/hours.html',
        username=username, event=event,
        event_when=_format_event_when(event),
        ready=ready, still_in=still_in,
        unapproved_count=len(unapproved), msg=msg)
    response = flask.make_response(html_code)
    return response

#-----------------------------------------------------------------------

def handle_admin_approve(event_id):

    # Approve one row as-is.

    auth.authenticate_admin()

    event = database.get_event(event_id)
    if event is None:
        flask.abort(404)

    user_id = flask.request.form.get('user_id')
    record = None
    if (user_id is not None) and user_id.isdigit():
        record = _get_attendance_record(event_id, int(user_id))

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

#-----------------------------------------------------------------------

def handle_admin_approve_all(event_id):

    # Approve every ready, not-yet-approved row.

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
# Admin: edit one member's hours (S11b)
#-----------------------------------------------------------------------

def admin_edit_hours(event_id, user_id):

    auth.authenticate_admin()
    username = auth.get_username()

    event = database.get_event(event_id)
    if event is None:
        flask.abort(404)

    record = _get_attendance_record(event_id, user_id)
    if record is None:
        flask.abort(404)
    _add_display_fields(record)

    msg = flask.request.args.get('msg')
    if msg is None:
        msg = ''

    values = {'checkin_time': record['checkin_input'],
        'checkout_time': record['checkout_input']}
    html_code = flask.render_template('check-in/admin/edit_hours.html',
        username=username, event=event,
        event_when=_format_event_when(event), record=record, msg=msg,
        values=values, errors={})
    response = flask.make_response(html_code)
    return response

#-----------------------------------------------------------------------

def handle_admin_edit_hours(event_id, user_id):

    # Both S11b buttons post here: action=save or action=reject.

    auth.authenticate_admin()

    event = database.get_event(event_id)
    if event is None:
        flask.abort(404)

    record = _get_attendance_record(event_id, user_id)
    if record is None:
        flask.abort(404)

    action = flask.request.form.get('action')

    if action == 'reject':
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
        html_code = flask.render_template('check-in/admin/edit_hours.html',
            username=auth.get_username(), event=event,
            event_when=_format_event_when(event), record=record, msg='',
            values=values, errors=errors)
        return flask.make_response(html_code, 400)

    checkin_time = _to_utc(values['checkin_time'])
    checkout_time = _to_utc(values['checkout_time'])
    database.update_attendance(user_id, event_id,
        checkin_time, checkout_time, True)
    notifications.hours_reviewed(user_id, event, True,
        _hours_between(checkin_time, checkout_time))
    msg = f'Saved and approved {record["display_name"]}'
    return flask.redirect(
        flask.url_for('admin_hours', event_id=event_id, msg=msg))

#-----------------------------------------------------------------------

def _validate_edit_hours(values):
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

    # Check-in status for one event card on /member/events.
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

#-----------------------------------------------------------------------

def _redirect_after_member_post(event_id, msg):

    # Forms on the events list send back=events; go back to that list.
    # (Only a fixed flag is accepted, never a URL: no open redirect.)
    if flask.request.form.get('back') == 'events':
        args = {'_anchor': f'event-{event_id}'}
        if msg != '':
            args['msg'] = msg
            args['msg_event_id'] = event_id
        return flask.redirect(flask.url_for('member_events', **args))
    return flask.redirect(_member_url(event_id, msg))

#-----------------------------------------------------------------------

def _member_url(event_id, msg):

    if msg == '':
        return flask.url_for('member_checkin', event_id=event_id)
    return flask.url_for('member_checkin', event_id=event_id, msg=msg)

#-----------------------------------------------------------------------

def _get_attendance_record(event_id, user_id):

    for record in database.get_attendance(event_id):
        if record['user_id'] == user_id:
            return record
    return None

#-----------------------------------------------------------------------

def _add_display_fields(record):

    # Local-time strings for the admin pages.
    record['checkin_display'] = _format_time(record['checkin_time'])
    record['checkout_display'] = _format_time(record['checkout_time'])
    record['checkin_input'] = _to_local(record['checkin_time'])
    record['checkout_input'] = _to_local(record['checkout_time'])
    record['duration_display'] = _format_duration(record['hours'])
    record['approved'] = (record['checkin_approved']
        and record['checkout_approved'])
    return record

#-----------------------------------------------------------------------

def generate_code_pair():

    # Two distinct codes: (check-in, check-out).
    checkin_code = _generate_code()
    checkout_code = _generate_code()
    while checkout_code == checkin_code:
        checkout_code = _generate_code()
    return checkin_code, checkout_code

#-----------------------------------------------------------------------

def _generate_code():

    # secrets, not random: codes must not be guessable.
    # return ''.join(secrets.choice(CODE_ALPHABET)
    #     for _ in range(CODE_LENGTH))

    # The EFF wordlist is intentionally public on our GitHub!
    # Our code is secure because it uses cryptographically secure 
    # random selection and entropy, not the random library.
    # we use secrets.choice()! 
    
    number = ''
    for _ in range(NUMS_LENGTH):
        number += secrets.choice(CODE_NUMBERS)

    word = secrets.choice(WORDS)
    return f'{word}{number}'.upper()

#-----------------------------------------------------------------------

def _clean_code(code):

    # Ignore case and spaces (typed on phones).
    return code.strip().upper().replace(' ', '')

#-----------------------------------------------------------------------

def _now_utc():

    # ISO 8601 UTC, seconds precision, e.g. '2026-11-07T14:02:00'.
    now = datetime.datetime.now(datetime.timezone.utc)
    return now.replace(microsecond=0, tzinfo=None).isoformat()

#-----------------------------------------------------------------------

def _hours_between(utc_a, utc_b):

    # Same rule as database._hours_between; used for "time so far".
    if utc_a is None or utc_b is None:
        return None
    seconds = (datetime.datetime.fromisoformat(utc_b)
        - datetime.datetime.fromisoformat(utc_a)).total_seconds()
    if seconds < 0:
        return None
    return round(seconds / 3600, 2)

#-----------------------------------------------------------------------

def _to_local_datetime(utc_text):

    utc = datetime.datetime.fromisoformat(utc_text).replace(
        tzinfo=datetime.timezone.utc)
    return utc.astimezone(LOCAL_TIMEZONE)

#-----------------------------------------------------------------------

def _to_local(utc_text):

    # UTC text -> 'YYYY-MM-DDTHH:MM' local, for <input type="datetime-local">.
    if utc_text is None:
        return ''
    return _to_local_datetime(utc_text).strftime('%Y-%m-%dT%H:%M')

#-----------------------------------------------------------------------

def _to_utc(local_text):

    # Inverse of _to_local. Blank or unparseable -> None.
    if (local_text is None) or (local_text.strip() == ''):
        return None
    try:
        local = datetime.datetime.fromisoformat(local_text.strip())
    except ValueError:
        return None
    local = local.replace(tzinfo=LOCAL_TIMEZONE)
    utc = local.astimezone(datetime.timezone.utc)
    return utc.replace(microsecond=0, tzinfo=None).isoformat()

#-----------------------------------------------------------------------

def _format_time(utc_text):

    # '2026-11-07T14:02:00' -> '9:02 AM' (local).
    if utc_text is None:
        return None
    local = _to_local_datetime(utc_text)
    return local.strftime('%I:%M %p').lstrip('0')

#-----------------------------------------------------------------------

def _format_duration(hours):

    # 1.2 -> '1h 12m'. None -> None.
    if hours is None:
        return None
    minutes = int(round(hours * 60))
    return f'{minutes // 60}h {minutes % 60:02d}m'

#-----------------------------------------------------------------------

def _format_event_when(event):

    # '2026-11-07' + '09:00' -> 'Sat, Nov 7, 9:00 AM'.
    try:
        day = datetime.date.fromisoformat(event['event_date'])
    except (TypeError, ValueError):
        return event['event_date']
    text = day.strftime('%a, %b ') + str(day.day)
    if event['start_time']:
        try:
            start = datetime.time.fromisoformat(event['start_time'])
            text += ', ' + start.strftime('%I:%M %p').lstrip('0')
        except ValueError:
            pass
    return text

#-----------------------------------------------------------------------
def today():
    return datetime.datetime.now(LOCAL_TIMEZONE).date()
