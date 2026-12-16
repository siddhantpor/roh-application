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

import auth
import checkin
import communityboard
import databasepostgresql as database
import notifications
import places
import posters
import utils
from pdf_gen import _build_hours_pdf

backend_dir = Path(__file__).resolve().parent
dotenv.load_dotenv(backend_dir.parent / '.env')
dotenv.load_dotenv(backend_dir / '.env')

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
utils.init(app)


@app.route('/sw.js')
def service_worker():
    # must be served from the site root so it can control every page, not just /static/
    response = flask.send_from_directory(app.static_folder, 'sw.js')
    response.headers['Cache-Control'] = 'no-cache'
    return response


@app.route('/')
@app.route('/index')
def index():
    user = auth.get_user()
    if user is None:
        return flask.render_template('welcome.html')
    if not user['is_admin'] and not user['approved']:
        return flask.redirect('/membership')
    return flask.redirect('/admin/events' if user['is_admin'] else '/member/events')


@app.route('/admin/events')
def events():
    auth.authenticate_admin()
    tab = flask.request.args.get('tab', 'upcoming')
    if tab not in ('upcoming', 'past', 'pending'):
        tab = 'upcoming'

    now = datetime.datetime.now(utils.LOCAL_TIMEZONE)
    upcoming_events = []
    past_events = []
    for event in database.get_events():
        if not _has_ended(event, now):
            upcoming_events.append(event)
        else:
            past_events.append(event)

    if tab == 'past':
        admin_events = list(reversed(past_events))
    elif tab == 'pending':
        pending_ids = database.get_pending_hours_event_ids()
        admin_events = [event for event in reversed(past_events)
                        if event['event_id'] in pending_ids]
    else:
        admin_events = upcoming_events
    return flask.render_template('event-management/admin/events.html',
                                 admin_events=admin_events, tab=tab)


def _validate_date_filters(start_date, end_date):
    # Check the dates before they reach the database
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
    auth.authenticate_admin()
    start_date = flask.request.args.get('start_date') or None
    end_date = flask.request.args.get('end_date') or None
    search = flask.request.args.get('search', '').strip()
    errors = _validate_date_filters(start_date, end_date)
    if errors:
        html_code = flask.render_template('hours/admin_hours.html', members=[],
            start_date=start_date, end_date=end_date, search=search, errors=errors)
        return flask.make_response(html_code, 400)
    members = {}
    for record in database.get_admin_hours(start_date, end_date):
        user_id = record['user_id']
        if user_id not in members:
            members[user_id] = {
                'user_id': user_id,
                'name': (record['display_name'] or '').strip() or 'Member',
                'email': record['email'], 'events': 0,
                'approved_hours': 0, 'pending_hours': 0,
                'missing_checkouts': 0,
            }
        member = members[user_id]
        member['events'] += 1
        if record['checkout_time'] is None:
            member['missing_checkouts'] += 1
        elif record['approved']:
            member['approved_hours'] += record['hours'] or 0
        else:
            member['pending_hours'] += record['hours'] or 0

    members = sorted(members.values(), key=lambda member: member['name'].lower())
    if search:
        members = [member for member in members
                   if search.lower() in member['name'].lower()
                   or search.lower() in member['email'].lower()]
    return flask.render_template('hours/admin_hours.html', members=members,
                                 start_date=start_date, end_date=end_date, search=search,
                                 errors={})


@app.route('/admin/hours/<int:user_id>')
def admin_member_hours(user_id):
    auth.authenticate_admin()
    member = database.get_account(user_id)
    if member is None or member['is_admin']:
        flask.abort(404)
    start_date = flask.request.args.get('start_date') or None
    end_date = flask.request.args.get('end_date') or None
    search = flask.request.args.get('search', '').strip()
    errors = _validate_date_filters(start_date, end_date)
    if errors:
        flask.abort(400, ' '.join(errors.values()))
    attendance = database.get_admin_hours(start_date, end_date, user_id)
    approved_hours = sum(record['hours'] or 0 for record in attendance
                         if record['approved'])
    pending_hours = sum(record['hours'] or 0 for record in attendance
                        if not record['approved'])
    missing_checkouts = sum(record['checkout_time'] is None for record in attendance)
    return flask.render_template('hours/admin_member_hours.html',
        member=member, attendance=attendance, approved_hours=approved_hours,
        pending_hours=pending_hours, missing_checkouts=missing_checkouts,
        start_date=start_date, end_date=end_date, search=search)


@app.route('/admin/events/create')
def admin_create_event():
    auth.authenticate_admin()
    return flask.render_template('event-management/admin/create_event.html', event=None, values={},
                                 errors={})


@app.route('/admin/events/<int:event_id>/edit')
def admin_edit_event(event_id):
    auth.authenticate_admin()
    event = database.get_event(event_id)
    if event is None:
        flask.abort(404)
    if _has_ended(event, datetime.datetime.now(utils.LOCAL_TIMEZONE)):
        return _past_event_redirect(event_id)
    values = {'date': event['event_date'], 'title': event['event_title'],
              'start_time': event['start_time'], 'end_time': event['end_time'],
              'location': event['event_locat'], 'description': event['event_descrip'],
              'cert_description': event['cert_description'],
              'lat': event.get('event_lat'), 'lng': event.get('event_lng')}
    return flask.render_template('event-management/admin/create_event.html', event=event,
                                 values=values, errors={})


@app.route('/admin/places/search')
def admin_place_search():
    auth.authenticate_admin()
    return flask.jsonify(places.search(flask.request.args.get('q', '')))


@app.route('/admin/events/create', methods=['POST'])
@app.route('/admin/events/<int:event_id>/edit', methods=['POST'])
def save_event(event_id=None):
    auth.authenticate_admin()
    event = database.get_event(event_id) if event_id is not None else None
    if event_id is not None and event is None:
        flask.abort(404)
    if event is not None and _has_ended(event, datetime.datetime.now(utils.LOCAL_TIMEZONE)):
        return _past_event_redirect(event_id)
    form = {key: flask.request.form.get(key, '').strip() for key in
            ('date', 'start_time', 'end_time', 'title', 'description', 'location', 'cert_description')}
    url = event['graphic_link'] if event else None
    public_id = event['graphic_public_id'] if event else None
    uploaded_id = None
    errors = _validate_event(form)
    values = dict(form, lat=flask.request.form.get('lat', ''),
                  lng=flask.request.form.get('lng', ''))
    if errors:
        return flask.render_template('event-management/admin/create_event.html',
                                     event=event, values=values, errors=errors), 400
    lat, lng = _parse_pin(flask.request.form.get('lat'), flask.request.form.get('lng'))
    flyer = flask.request.files.get('flyer')
    remove = flask.request.form.get('remove_poster') == 'yes'
    if remove and flyer and flyer.filename:
        flask.abort(400)
    if flyer and flyer.filename:
        try:
            url, public_id = posters.upload(flyer)
        except (posters.ImageValidationError, posters.ImageUploadError) as error:
            return flask.render_template('event-management/admin/create_event.html',
                                         event=event, values=values,
                                         errors={'flyer': str(error)}), error.status_code
        uploaded_id = public_id
    elif remove:
        url, public_id = None, None

    # If the database write fails, remove any image uploaded by this request.
    try:
        if event is None:
            event_id = database.add_event(form['date'], form['start_time'], form['end_time'],
                form['title'], form['description'], form['cert_description'], form['location'], url, public_id,
                event_lat=lat, event_lng=lng)
            database.set_event_codes(event_id, *checkin.generate_code_pair())
        else:
            database.update_event(event_id, form['date'], form['start_time'], form['end_time'],
                form['title'], form['description'], form['cert_description'], form['location'], url, public_id,
                event_lat=lat, event_lng=lng)
    except Exception:
        if uploaded_id:
            posters.delete(uploaded_id)
        raise
    if event and event['graphic_public_id'] and event['graphic_public_id'] != public_id:
        posters.delete(event['graphic_public_id'])
    saved = database.get_event(event_id)
    if event is None:
        notifications.new_event(saved)
    elif _details_changed(event, saved):
        notifications.event_updated(saved)
    flask.flash('Event saved.')
    return flask.redirect(flask.url_for('admin_event_detail', event_id=event_id))


def _details_changed(before, after):
    # fixing a typo in the description shouldn't ping everyone who rsvped
    keys = ('event_date', 'start_time', 'end_time', 'event_locat')
    return any(before[key] != after[key] for key in keys)


def _has_ended(event, now):
    event_end = datetime.datetime.fromisoformat(event['event_date'] + 'T' + event['end_time'])
    return event_end.replace(tzinfo=utils.LOCAL_TIMEZONE) <= now


def _past_event_redirect(event_id):
    flask.flash('This event has already ended, so it can no longer be edited.')
    return flask.redirect(flask.url_for('admin_event_detail', event_id=event_id))


def _parse_pin(lat, lng):
    lat, lng = (lat or '').strip(), (lng or '').strip()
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

    if not form['date']:
        errors['date'] = 'Select an event date.'
    else:
        try:
            date = datetime.date.fromisoformat(form['date'])
        except ValueError:
            errors['date'] = 'Enter a valid date.'
        else:
            if date < utils.today():
                errors['date'] = 'Select a date on or after today.'

    times = {}
    for key, missing_msg, invalid_msg in (
            ('start_time', 'Select a start time.', 'Enter a valid start time.'),
            ('end_time', 'Select an end time.', 'Enter a valid end time.')):
        if not form[key]:
            errors[key] = missing_msg
            continue
        try:
            parsed = datetime.time.fromisoformat(form[key])
        except ValueError:
            parsed = None
        if parsed is None or parsed.tzinfo:
            errors[key] = invalid_msg
        else:
            times[key] = parsed
    if len(times) == 2 and times['end_time'] <= times['start_time']:
        errors['end_time'] = 'End time must be after the start time.'
    return errors


@app.route('/admin/events/<int:event_id>')
def admin_event_detail(event_id):
    auth.authenticate_admin()
    event = database.get_event(event_id)
    if event is None:
        flask.abort(404)
    return flask.render_template('event-management/admin/event_details.html', event=event)


@app.route('/admin/events/<int:event_id>/attendees')
def admin_attendees(event_id):
    auth.authenticate_admin()
    if database.get_event(event_id) is None:
        flask.abort(404)
    members = database.get_event_rsvps(event_id)
    attending = len([m for m in members if m['status'] == 'Attending'])
    pending = len([m for m in members if m['status'] == 'Pending'])
    not_attending = len([m for m in members if m['status'] == 'Not Attending'])
    return flask.render_template('event-management/admin/attendees.html',
                                 event_id=event_id, members=members, attending=attending,
                                 pending=pending, not_attending=not_attending)


@app.route('/admin/members')
def members():
    auth.authenticate_admin()
    return flask.render_template('event-management/admin/members.html',
                                 groups=_group_members(database.get_members()))


def _group_members(members):
    # one flat list gets unreadable once there are a few years of volunteers.
    # pending ones go first since that's what the admin came here to do.
    groups = [
        {'key': 'pending', 'title': 'Waiting for approval', 'members': [], 'open': True},
        {'key': 'approved', 'title': 'Volunteers', 'members': [], 'open': True},
        {'key': 'admins', 'title': 'Admins', 'members': [], 'open': True},
        {'key': 'declined', 'title': 'Not approved', 'members': [], 'open': False},
    ]
    by_key = {g['key']: g for g in groups}
    for member in members:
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
    flask.flash('Membership approved.' if action == 'approve' else
                ('Membership declined.' if action == 'decline' else 'Membership access revoked.'))
    return flask.redirect('/admin/members')


@app.route('/admin/members/<int:user_id>/promote', methods=['POST'])
def promote_member(user_id):
    auth.authenticate_admin()
    if not database.promote_member(user_id):
        flask.abort(404, 'No eligible volunteer account was found.')
    flask.flash('Volunteer promoted to admin.')
    return flask.redirect(flask.url_for('members'))


@app.route('/member/events')
def member_events():
    auth.authenticate_member()
    notifications.mark_seen_from_query()
    user_id = auth.get_user()['user_id']
    rsvps = database.get_rsvps_for_user(user_id)
    attendance = database.get_attendance_for_user(user_id)

    registered_events, other_events = [], []
    for event in database.get_events(start_date=utils.today()):
        event['rsvp'] = rsvps.get(event['event_id'])
        event['checkin'] = checkin.card_state(attendance.get(event['event_id'], {}))
        (registered_events if event['rsvp'] is True else other_events).append(event)

    tab = flask.request.args.get('tab', 'registered')
    if tab not in ('registered', 'other'):
        tab = 'registered'

    events = registered_events if tab == 'registered' else other_events
    
    msg = flask.request.args.get('msg', '')
    msg_event_id = flask.request.args.get('msg_event_id', type=int)
    return flask.render_template('event-management/member/events.html',
                                 events=events, tab=tab,
                                 msg=msg, msg_event_id=msg_event_id)


@app.route('/member/events/<int:event_id>')
def member_event_detail(event_id):
    auth.authenticate_member()
    notifications.mark_seen_from_query()
    event = database.get_event(event_id)
    if event is None:
        flask.abort(404)
    rsvp = database.get_rsvp(auth.get_user()['user_id'], event_id)
    return flask.render_template('event-management/member/event_details.html', event=event, rsvp=rsvp)


@app.route('/member/events/<int:event_id>/rsvp', methods=['POST'])
def member_rsvp(event_id):
    auth.authenticate_member()
    if database.get_event(event_id) is None:
        flask.abort(404)
    accepted = flask.request.form.get('rsvp') == 'yes'
    time = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    database.add_rsvp(auth.get_user()['user_id'], event_id, accepted, time)
    return flask.redirect(flask.url_for('member_event_detail', event_id=event_id))

@app.route('/member/hours')
def member_hours():
    auth.authenticate_member()
    notifications.mark_seen_from_query()
    user = auth.get_user()
    user_id = user['user_id']
    start_date = flask.request.args.get('start_date') or '1900-01-01'
    end_date = flask.request.args.get('end_date') or utils.today()
    attendance = database.get_hours(user_id, start_date, end_date)
    total_hours = sum(event['hours'] or 0 for event in attendance)
    total_events = len(attendance)
    if flask.request.args.get('ajax') == '1':
        return flask.jsonify(
            hours=total_hours,
            events=total_events,
            attendance=attendance,
    )
    return flask.render_template('hours/members_hours.html',
                                 hours=total_hours,
                                 events=total_events,
                                 member_attendance=attendance)

@app.route('/member/hours/pdf')
def member_hours_pdf():
    auth.authenticate_member()

    user = auth.get_user()
    start_date = flask.request.args.get('start_date') or '1900-01-01'
    end_date = flask.request.args.get('end_date') or utils.today()

    attendance = database.get_hours(
        user['user_id'], start_date, end_date
    )

    pdf_buffer = _build_hours_pdf(
        member_name=user['display_name'],
        attendance=attendance
    )

    return flask.send_file(
        pdf_buffer,
        mimetype='application/pdf',
        as_attachment=False,
        download_name='community-service-hours.pdf',
    )

@app.after_request
def prevent_page_caching(response):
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
