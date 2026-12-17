"""The shared Flask app: setup, event pages, and membership review."""
import os
import datetime
from pathlib import Path

import click
import dotenv
import flask
import psycopg
from flask_wtf.csrf import CSRFProtect
from werkzeug.exceptions import RequestEntityTooLarge

backend_dir = Path(__file__).resolve().parent
dotenv.load_dotenv(backend_dir.parent / '.env')
dotenv.load_dotenv(backend_dir / '.env')

import auth
import checkin
import communityboard
import databasepostgresql as database
import emails
import notifications
import places
import posters
import utils
from pdf_gen import _build_hours_pdf

app = flask.Flask(__name__, template_folder="../frontend/templates", static_folder="../frontend/static")
app.config.update(
    SECRET_KEY=os.getenv('APP_SECRET_KEY'),
    DATABASE_URL=os.getenv('DATABASE_URL', ''),
    AUTH0_DOMAIN=os.getenv('AUTH0_DOMAIN', ''),
    AUTH0_CLIENT_ID=os.getenv('AUTH0_CLIENT_ID', ''),
    AUTH0_CLIENT_SECRET=os.getenv('AUTH0_CLIENT_SECRET', ''),
    ADMIN_EMAILS={e.strip().lower() for e in os.getenv('ADMIN_EMAILS', '').split(',') if e.strip()},
    CLOUDINARY_CLOUD_NAME=os.getenv('CLOUDINARY_CLOUD_NAME', ''),
    CLOUDINARY_API_KEY=os.getenv('CLOUDINARY_API_KEY', ''),
    CLOUDINARY_API_SECRET=os.getenv('CLOUDINARY_API_SECRET', ''),
    EMAIL_BACKEND=os.getenv('EMAIL_BACKEND', ''),
    GMAIL_USER=os.getenv('GMAIL_USER', ''),
    GMAIL_APP_PASSWORD=os.getenv('GMAIL_APP_PASSWORD', ''),
    NOTIFY_ONLY=os.getenv('NOTIFY_ONLY', ''),
    SESSION_COOKIE_SAMESITE='Lax',
    SESSION_COOKIE_SECURE=os.getenv('SESSION_COOKIE_SECURE', 'false').lower() == 'true',
    PERMANENT_SESSION_LIFETIME=datetime.timedelta(hours=8),
    SESSION_REFRESH_EACH_REQUEST=False,
    MAX_CONTENT_LENGTH=6 * 1024 * 1024,
    IMAGE_MAX_MB=10,
    POST_MAX_IMAGES=5,
    POST_UPLOAD_MAX_MB=50,
)
if not app.secret_key:
    raise RuntimeError('Set APP_SECRET_KEY in .env (see backend/.env.example).')
if not app.config['DATABASE_URL']:
    raise RuntimeError('Set DATABASE_URL to your Neon connection URL.')

database.init_app(app)


@app.before_request
def set_upload_request_limit():
    """Allow larger requests on the image upload routes."""
    # This hook runs before CSRFProtect reads the multipart form.
    if flask.request.method != 'POST':
        return
    image_mb = app.config['IMAGE_MAX_MB']
    if flask.request.endpoint in ('admin_create_post', 'admin_edit_post'):
        flask.request.max_content_length = (app.config['POST_UPLOAD_MAX_MB'] + 1) * posters.MIB
    elif flask.request.endpoint == 'save_event':
        flask.request.max_content_length = (image_mb + 1) * posters.MIB


@app.errorhandler(RequestEntityTooLarge)
def upload_request_too_large(error):
    """Send the admin back to the upload form with a message about the size limit."""
    endpoint = flask.request.endpoint
    args = flask.request.view_args or {}
    image_mb = app.config['IMAGE_MAX_MB']
    if endpoint in ('admin_create_post', 'admin_edit_post'):
        count = app.config['POST_MAX_IMAGES']
        upload_mb = app.config['POST_UPLOAD_MAX_MB']
        flask.flash(f'The upload was too large. Choose up to {count} images, '
                    f'{image_mb} MB each and {upload_mb} MB per upload.')
    elif endpoint == 'save_event':
        flask.flash(f'The upload was too large. Choose a flyer up to {image_mb} MB.')
        endpoint = 'admin_edit_event' if 'event_id' in args else 'admin_create_event'
    else:
        return error
    return flask.redirect(flask.url_for(endpoint, **args), code=303)


@app.errorhandler(psycopg.OperationalError)
def database_unavailable(error):
    """Show a clear message when the database can't be reached."""
    app.logger.error('Database unavailable: %s', error)
    flask.g.current_user = None  # so the page header doesn't query the database again
    return flask.render_template('error.html',
        message="We're having trouble reaching our database. "
                'Please try again in a few minutes.'), 503


CSRFProtect(app)
auth.init(app)
checkin.init(app)
communityboard.init(app)
notifications.init(app)
emails.init(app)
utils.init(app)


@app.route('/sw.js')
def service_worker():
    """Serve the service worker script."""
    # must be served from the site root so it can control every page, not just /static/
    return flask.send_from_directory(app.static_folder, 'sw.js')


@app.route('/')
@app.route('/index')
def index():
    """Show the welcome page, or send a logged-in user to their events."""
    user = auth.get_user()
    if user is None:
        return flask.render_template('welcome.html')
    if not user['is_admin'] and not user['approved']:
        return flask.redirect('/membership')
    return flask.redirect('/admin/events' if user['is_admin'] else '/member/events')


@app.route('/admin/events')
def events():
    """List upcoming events, past events, or past events with hours to review."""
    auth.authenticate_admin()
    tab = flask.request.args.get('tab', 'upcoming')
    if tab not in ('upcoming', 'past', 'pending'):
        tab = 'upcoming'

    all_events = database.get_events()
    if tab == 'upcoming':
        admin_events = [event for event in all_events if not _has_ended(event)]
    else:
        # Most recent first
        admin_events = [event for event in reversed(all_events) if _has_ended(event)]
    if tab == 'pending':
        pending_ids = database.get_pending_hours_event_ids()
        admin_events = [event for event in admin_events if event['event_id'] in pending_ids]

    return flask.render_template('event-management/admin/events.html',
                                 admin_events=admin_events, tab=tab)


def _read_hours_filters():
    """Return the start date, end date and search text from the admin hours pages."""
    args = flask.request.args
    return (args.get('start_date') or None, args.get('end_date') or None,
            args.get('search', '').strip())


def _validate_date_filters(start_date, end_date):
    """Return an error message for each date filter that isn't valid."""
    errors = {}
    dates = {}
    for key, label, value in (('start_date', 'start', start_date),
                              ('end_date', 'end', end_date)):
        if value:
            try:
                # Only YYYY-MM-DD, the format the date picker sends
                dates[key] = datetime.datetime.strptime(value, '%Y-%m-%d').date()
            except ValueError:
                errors[key] = f'Enter a valid {label} date.'
    if len(dates) == 2 and dates['start_date'] > dates['end_date']:
        errors['end_date'] = 'End date must be on or after the start date.'
    return errors


@app.route('/admin/hours')
def admin_volunteer_hours():
    """Show every volunteer's total hours, with date and search filters."""
    auth.authenticate_admin()
    start_date, end_date, search = _read_hours_filters()
    errors = _validate_date_filters(start_date, end_date)
    if errors:
        return flask.render_template('hours/admin_hours.html', members=[],
            start_date=start_date, end_date=end_date, search=search, errors=errors), 400

    # Add up each member's hours
    totals = {}
    for record in database.get_admin_hours(start_date, end_date):
        user_id = record['user_id']
        if user_id not in totals:
            totals[user_id] = {
                'user_id': user_id,
                'name': (record['display_name'] or '').strip() or 'Member',
                'email': record['email'], 'events': 0,
                'approved_hours': 0, 'pending_hours': 0,
                'missing_checkouts': 0,
            }
        member = totals[user_id]
        member['events'] += 1
        if record['checkout_time'] is None:
            member['missing_checkouts'] += 1
        elif record['approved']:
            member['approved_hours'] += record['hours'] or 0
        else:
            member['pending_hours'] += record['hours'] or 0

    volunteers = sorted(totals.values(), key=lambda member: member['name'].lower())
    if search:
        volunteers = [member for member in volunteers
                      if search.lower() in member['name'].lower()
                      or search.lower() in member['email'].lower()]
    return flask.render_template('hours/admin_hours.html', members=volunteers,
                                 start_date=start_date, end_date=end_date, search=search,
                                 errors={})


@app.route('/admin/hours/<int:user_id>')
def admin_member_hours(user_id):
    """Show one volunteer's hours for each event."""
    auth.authenticate_admin()
    member = database.get_account(user_id)
    if member is None or member['is_admin']:
        flask.abort(404)
    start_date, end_date, _ = _read_hours_filters()
    errors = _validate_date_filters(start_date, end_date)
    if errors:
        flask.abort(400, ' '.join(errors.values()))
    # Turn a date typed in the URL like 2026-1-5 into 2026-01-05 for the template
    start_date, end_date = [
        datetime.datetime.strptime(date, '%Y-%m-%d').date().isoformat() if date else None
        for date in (start_date, end_date)]

    attendance = database.get_admin_hours(start_date, end_date, user_id)
    for record in attendance:
        record['checkin_input'] = checkin.to_local(record['checkin_time'])
        record['checkout_input'] = checkin.to_local(record['checkout_time'])
    approved_hours = sum(record['hours'] or 0 for record in attendance
                         if record['approved'])
    pending_hours = sum(record['hours'] or 0 for record in attendance
                        if not record['approved'])
    return flask.render_template('hours/admin_member_hours.html',
        member=member, attendance=attendance, approved_hours=approved_hours,
        pending_hours=pending_hours, start_date=start_date, end_date=end_date)


def _render_event_form(event, values, errors):
    """Render the create/edit form. event is None when creating one."""
    return flask.render_template('event-management/admin/create_event.html',
                                 event=event, values=values, errors=errors)


@app.route('/admin/events/create')
def admin_create_event():
    """Show a blank event form."""
    auth.authenticate_admin()
    return _render_event_form(event=None, values={}, errors={})


@app.route('/admin/events/<int:event_id>/edit')
def admin_edit_event(event_id):
    """Show the form filled in with an event's current details."""
    auth.authenticate_admin()
    event = database.get_event(event_id)
    if event is None:
        flask.abort(404)
    if _has_ended(event):
        return _past_event_redirect(event_id)
    values = {'date': event['event_date'], 'title': event['event_title'],
              'start_time': event['start_time'], 'end_time': event['end_time'],
              'location': event['event_locat'], 'description': event['event_descrip'],
              'cert_description': event['cert_description'],
              'lat': event['event_lat'], 'lng': event['event_lng']}
    return _render_event_form(event, values, errors={})


@app.route('/admin/places/search')
def admin_place_search():
    """Return places matching the text typed in the location box."""
    auth.authenticate_admin()
    return flask.jsonify(places.search(flask.request.args.get('q', '')))


@app.route('/admin/events/create', methods=['POST'])
@app.route('/admin/events/<int:event_id>/edit', methods=['POST'])
def save_event(event_id=None):
    """Create an event, or update the one with this id."""
    auth.authenticate_admin()
    event = None
    if event_id is not None:
        event = database.get_event(event_id)
        if event is None:
            flask.abort(404)
        if _has_ended(event):
            return _past_event_redirect(event_id)

    # Check the form
    form = {key: flask.request.form.get(key, '').strip() for key in
            ('date', 'start_time', 'end_time', 'title', 'description', 'location',
             'cert_description', 'lat', 'lng')}
    errors = _validate_event(form)
    if errors:
        return _render_event_form(event, form, errors), 400
    lat, lng = _parse_pin(form['lat'], form['lng'])
    flyer = flask.request.files.get('flyer')
    has_new_flyer = bool(flyer and flyer.filename)
    remove_flyer = flask.request.form.get('remove_poster') == 'yes'

    # Keep the current flyer unless it is being replaced or removed
    old_public_id = event['graphic_public_id'] if event else None
    if has_new_flyer:
        try:
            url, public_id = posters.upload(flyer)
        except (posters.ImageValidationError, posters.ImageUploadError) as error:
            return _render_event_form(event, form, {'flyer': str(error)}), error.status_code
    elif event and not remove_flyer:
        url, public_id = event['graphic_link'], old_public_id
    else:
        url, public_id = None, None

    details = (form['date'], form['start_time'], form['end_time'], form['title'],
               form['description'], form['cert_description'], form['location'],
               url, public_id)
    try:
        if event is None:
            event_id = database.add_event(*details, event_lat=lat, event_lng=lng)
        else:
            database.update_event(event_id, *details, event_lat=lat, event_lng=lng)
    except Exception:
        # The save failed, so don't leave the new flyer in Cloudinary
        if has_new_flyer:
            posters.delete(public_id)
        raise
    if old_public_id and old_public_id != public_id:
        posters.delete(old_public_id)

    if event is None:
        database.set_event_codes(event_id, *checkin.generate_code_pair())
    saved = database.get_event(event_id)
    if event is None:
        notifications.new_event(saved)
        emails.new_event(saved)
    elif _details_changed(event, saved):
        notifications.event_updated(saved)
        emails.event_updated(saved)
    flask.flash('Event saved.')
    return flask.redirect(flask.url_for('admin_event_detail', event_id=event_id))


def _details_changed(before, after):
    """Return whether the date, time or location changed."""
    # fixing a typo in the description shouldn't ping everyone who rsvped
    keys = ('event_date', 'start_time', 'end_time', 'event_locat')
    return any(before[key] != after[key] for key in keys)


def _has_ended(event, now=None):
    """Return whether the event is over. Tests can pass in their own current time."""
    now = now or datetime.datetime.now(utils.LOCAL_TIMEZONE)
    event_end = datetime.datetime.fromisoformat(event['event_date'] + 'T' + event['end_time'])
    return event_end.replace(tzinfo=utils.LOCAL_TIMEZONE) <= now


def _past_event_redirect(event_id):
    """Send the admin back to an event that can no longer be edited."""
    flask.flash('This event has already ended, so it can no longer be edited.')
    return flask.redirect(flask.url_for('admin_event_detail', event_id=event_id))


def _parse_pin(lat, lng):
    """Return the map pin as two numbers, or (None, None) if no pin was placed."""
    if not lat and not lng:
        return None, None
    try:
        lat, lng = float(lat), float(lng)
    except ValueError:
        flask.abort(400)
    if not (-90 <= lat <= 90 and -180 <= lng <= 180):
        flask.abort(400)
    return round(lat, 6), round(lng, 6)


def _validate_event(form):
    """Return an error message for each form field that needs fixing."""
    errors = {}
    if not form['title']:
        errors['title'] = 'Enter an event title.'
    if not form['location']:
        errors['location'] = 'Enter an event location.'

    limits = {'title': ('Event title', 200), 'location': ('Location', 300),
              'description': ('Description', 10000),
              'cert_description': ('Certificate description', 10000)}
    for key, (label, limit) in limits.items():
        if len(form[key]) > limit:
            errors[key] = f'{label} must be {limit:,} characters or fewer.'

    date = None
    if not form['date']:
        errors['date'] = 'Select an event date.'
    else:
        try:
            date = datetime.date.fromisoformat(form['date'])
            if date < utils.today():
                errors['date'] = 'Select a date on or after today.'
        except ValueError:
            errors['date'] = 'Enter a valid date.'

    start_time = _parse_time(form['start_time'])
    end_time = _parse_time(form['end_time'])
    if not form['start_time']:
        errors['start_time'] = 'Select a start time.'
    elif start_time is None:
        errors['start_time'] = 'Enter a valid start time.'
    if not form['end_time']:
        errors['end_time'] = 'Select an end time.'
    elif end_time is None:
        errors['end_time'] = 'Enter a valid end time.'
    elif start_time is not None and end_time <= start_time:
        errors['end_time'] = 'End time must be after the start time.'
    elif date is not None and 'date' not in errors and _has_ended(
        {'event_date': date.isoformat(), 'end_time': end_time.isoformat()}):
        errors['end_time'] = 'End time must be in the future.'
    return errors


def _parse_time(text):
    """Return the text as a time, or None if it isn't a valid one."""
    try:
        time = datetime.time.fromisoformat(text)
    except ValueError:
        return None
    # Event times are always New York time, so a time zone isn't allowed
    return None if time.tzinfo else time


@app.route('/admin/events/<int:event_id>')
def admin_event_detail(event_id):
    """Show one event to an admin."""
    auth.authenticate_admin()
    event = database.get_event(event_id)
    if event is None:
        flask.abort(404)
    return flask.render_template('event-management/admin/event_details.html', event=event,
                                 ended=_has_ended(event))


@app.route('/admin/events/<int:event_id>/attendees')
def admin_attendees(event_id):
    """List volunteers and whether they are attending an event."""
    auth.authenticate_admin()
    event = database.get_event(event_id)
    if event is None:
        flask.abort(404)
    rsvps = database.get_event_rsvps(event_id)
    statuses = [rsvp['status'] for rsvp in rsvps]
    order = ['Attending', 'Not Attending', 'No Response']
    rsvps.sort(key=lambda rsvp: order.index(rsvp['status']))
    return flask.render_template('event-management/admin/attendees.html',
                                 event=event, members=rsvps,
                                 attending=statuses.count('Attending'),
                                 not_attending=statuses.count('Not Attending'),
                                 no_response=statuses.count('No Response'))


@app.route('/admin/members')
def members():
    """List all accounts, grouped by membership status."""
    auth.authenticate_admin()
    return flask.render_template('event-management/admin/members.html',
                                 groups=_group_members(database.get_members()))


def _group_members(accounts):
    """Split the accounts into the sections shown on the members page."""
    # one flat list gets unreadable once there are a few years of volunteers.
    # pending ones go first since that's what the admin came here to do.
    groups = [
        {'key': 'pending', 'title': 'Waiting for approval', 'members': [], 'open': True},
        {'key': 'approved', 'title': 'Volunteers', 'members': [], 'open': True},
        {'key': 'admins', 'title': 'Admins', 'members': [], 'open': True},
        {'key': 'declined', 'title': 'Not approved', 'members': [], 'open': False},
    ]
    by_key = {g['key']: g for g in groups}
    for member in accounts:
        if member['is_admin']:
            key = 'admins'
        elif member['approved']:
            key = 'approved'
        elif member['pending']:
            key = 'pending'
        else:
            key = 'declined'
        by_key[key]['members'].append(member)
    for group in groups:
        if group['key'] == 'pending':
            # newest request first. user_id is a serial so higher = created later.
            group['members'].sort(key=lambda m: m['user_id'], reverse=True)
        else:
            group['members'].sort(key=lambda m: (m['name'] or m['email'] or '').lower())
    return groups


@app.route('/admin/members/<int:user_id>/membership', methods=['POST'])
def update_membership(user_id):
    """Approve or decline a volunteer's request, or revoke their access."""
    auth.authenticate_admin()
    action = flask.request.form.get('action')
    if action not in ('approve', 'decline', 'revoke'):
        flask.abort(400, 'Choose a valid membership action.')
    account = database.get_account(user_id)
    if account is None or account['is_admin'] or not account['auth0_sub']:
        flask.abort(404, 'No eligible volunteer account was found.')
    # Only allow the actions whose buttons are shown for this account
    if action == 'approve' and account['approved']:
        flask.flash('This volunteer is already approved.')
        return flask.redirect('/admin/members')
    if action == 'decline' and not account['pending']:
        flask.flash('Only pending requests can be rejected.')
        return flask.redirect('/admin/members')
    if action == 'revoke' and not account['approved']:
        flask.flash('This volunteer does not have access to revoke.')
        return flask.redirect('/admin/members')
    if not database.set_membership(user_id, action == 'approve'):
        flask.abort(404, 'No eligible volunteer account was found.')
    if action == 'approve':
        notifications.account_approved(user_id)
        emails.account_approved(user_id)
    messages = {'approve': 'Membership approved.', 'decline': 'Membership declined.',
                'revoke': 'Membership access revoked.'}
    flask.flash(messages[action])
    return flask.redirect('/admin/members')


@app.route('/admin/members/<int:user_id>/promote', methods=['POST'])
def promote_member(user_id):
    """Make a volunteer an admin."""
    auth.authenticate_admin()
    if not database.promote_member(user_id):
        flask.abort(404, 'No eligible volunteer account was found.')
    flask.flash('Volunteer promoted to admin.')
    return flask.redirect(flask.url_for('members'))


@app.route('/member/events')
def member_events():
    """List the member's registered events, or all the others from today on.

    Past events stay registered while a check-out is missing or hours await approval.
    Once the hours are approved, the event only shows in My Hours.
    """
    auth.authenticate_member()
    notifications.mark_seen_from_query()
    user_id = auth.get_user()['user_id']
    rsvps = database.get_rsvps_for_user(user_id)
    attendance = database.get_attendance_for_user(user_id)

    today = utils.today()
    missing_checkouts, waiting_approval = [], []
    todays_events, later_events, other_events = [], [], []
    for event in database.get_events():
        event['rsvp'] = rsvps.get(event['event_id'])
        event['checkin'] = checkin.card_state(attendance.get(event['event_id'], {}))
        if event['checkin'].get('approved'):
            continue
        # After checking in, an event stays registered even if the RSVP changes,
        # so the member can still find the check-out form.
        checked_in = event['checkin']['state'] != 'not_checked_in'
        if event['event_date'] < today.isoformat():
            if event['checkin']['state'] == 'checked_in':
                event['ended'] = True
                missing_checkouts.append(event)
            elif event['checkin']['state'] == 'checked_out':
                waiting_approval.append(event)
        elif not event['rsvp'] and not checked_in:
            other_events.append(event)
        elif event['event_date'] == today.isoformat():
            event['ended'] = _has_ended(event)
            todays_events.append(event)
        else:
            later_events.append(event)

    tab = flask.request.args.get('tab', 'registered')
    if tab not in ('registered', 'other'):
        tab = 'registered'

    msg = flask.request.args.get('msg', '')
    msg_event_id = flask.request.args.get('msg_event_id', type=int)
    return flask.render_template('event-management/member/events.html',
                                 missing_checkouts=missing_checkouts,
                                 waiting_approval=waiting_approval,
                                 todays_events=todays_events, later_events=later_events,
                                 other_events=other_events, tab=tab,
                                 msg=msg, msg_event_id=msg_event_id)


@app.route('/member/events/<int:event_id>')
def member_event_detail(event_id):
    """Show one event to a member, with their RSVP."""
    auth.authenticate_member()
    notifications.mark_seen_from_query()
    event = database.get_event(event_id)
    if event is None:
        flask.abort(404)
    rsvp = database.get_rsvp(auth.get_user()['user_id'], event_id)
    return flask.render_template('event-management/member/event_details.html', event=event,
                                 rsvp=rsvp, ended=_has_ended(event))


@app.route('/member/events/<int:event_id>/rsvp', methods=['POST'])
def member_rsvp(event_id):
    """Save a member's yes or no RSVP, or clear it so they are pending again."""
    auth.authenticate_member()
    answer = flask.request.form.get('rsvp')
    if answer not in ('yes', 'no', 'clear'):
        flask.abort(400, 'Choose a valid RSVP answer.')
    event = database.get_event(event_id)
    if event is None:
        flask.abort(404)
    if _has_ended(event):
        flask.flash('This event has ended, so you can no longer change your response.')
        return flask.redirect(flask.url_for('member_event_detail', event_id=event_id))

    user_id = auth.get_user()['user_id']
    if answer == 'clear':
        database.clear_rsvp(user_id, event_id)
    else:
        time = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
        database.add_rsvp(user_id, event_id, answer == 'yes', time)
        if answer == 'yes':
            emails.rsvp_confirmed(user_id, event)
    return flask.redirect(flask.url_for('member_event_detail', event_id=event_id))


def _read_member_dates():
    """Return the start and end dates to show, covering all past hours by default."""
    start_date = flask.request.args.get('start_date')
    end_date = flask.request.args.get('end_date')
    errors = _validate_date_filters(start_date, end_date)
    if errors:
        flask.abort(400, ' '.join(errors.values()))
    return start_date or '1900-01-01', end_date or utils.today()


@app.route('/member/hours')
def member_hours():
    """Show a member's approved hours for the chosen dates."""
    auth.authenticate_member()
    notifications.mark_seen_from_query()
    start_date, end_date = _read_member_dates()
    attendance = database.get_hours(auth.get_user()['user_id'], start_date, end_date)
    total_hours = sum(event['hours'] or 0 for event in attendance)
    return flask.render_template('hours/members_hours.html', hours=total_hours,
                                 attendance=attendance,
                                 start_date=flask.request.args.get('start_date', ''),
                                 end_date=flask.request.args.get('end_date', ''))


@app.route('/member/hours/pdf')
def member_hours_pdf():
    """Return a PDF certificate of the member's hours."""
    auth.authenticate_member()
    start_date, end_date = _read_member_dates()
    user = auth.get_user()
    attendance = database.get_hours(user['user_id'], start_date, end_date)
    pdf_buffer = _build_hours_pdf(member_name=user['display_name'], attendance=attendance)
    return flask.send_file(pdf_buffer, mimetype='application/pdf',
                           download_name='community-service-hours.pdf')


@app.after_request
def prevent_page_caching(response):
    """Stop browsers from keeping copies of pages e.g. after logging out."""
    if flask.request.endpoint != 'static':
        response.headers['Cache-Control'] = 'no-store'
    return response


@app.cli.command('set-admin')
@click.argument('email')
@click.option('--revoke', is_flag=True, help='Remove admin access.')
def set_admin(email, revoke):
    """Grant/revoke an existing, linked account's admin access."""
    if not database.set_admin(email.strip().lower(), not revoke):
        raise click.ClickException('Expected one linked account with that email. Log in first.')
    click.echo('Updated admin access.')


if __name__ == '__main__':
    app.run(port=5001, debug=os.getenv('FLASK_DEBUG') == '1')
