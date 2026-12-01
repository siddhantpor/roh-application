"""The shared Flask app: setup, event pages, and membership review."""
import os
import datetime
from pathlib import Path

import click
import dotenv
import flask
from flask_wtf.csrf import CSRFProtect

import auth
import checkin
import communityboard
import databasepostgresql as database
import groupme
import notify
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
    EMAIL_BACKEND=os.getenv('EMAIL_BACKEND', 'off'),
    SMTP2GO_API_KEY=os.getenv('SMTP2GO_API_KEY', ''),
    NOTIFY_FROM=os.getenv('NOTIFY_FROM', ''),
    GMAIL_USER=os.getenv('GMAIL_USER', ''),
    GMAIL_APP_PASSWORD=os.getenv('GMAIL_APP_PASSWORD', ''),
    TASKS_TOKEN=os.getenv('TASKS_TOKEN', ''),
    NOTIFY_ONLY=os.getenv('NOTIFY_ONLY', ''),
    GROUPME_BOT_ID=os.getenv('GROUPME_BOT_ID', ''),
    GROUPME_ACCESS_TOKEN=os.getenv('GROUPME_ACCESS_TOKEN', ''),
    SESSION_COOKIE_SAMESITE='Lax',
    SESSION_COOKIE_SECURE=os.getenv('SESSION_COOKIE_SECURE', 'false').lower() == 'true',
    PERMANENT_SESSION_LIFETIME=datetime.timedelta(hours=8),
    SESSION_REFRESH_EACH_REQUEST=False,
    MAX_CONTENT_LENGTH=6 * 1024 * 1024,
    POSTER_MAX_BYTES=5 * 1024 * 1024,
)
if not app.secret_key:
    raise RuntimeError('Set APP_SECRET_KEY in .env (see backend/.env.example).')
if not app.config['DATABASE_URL']:
    raise RuntimeError('Set DATABASE_URL to your Neon connection URL.')

database.init_app(app)
CSRFProtect(app)
auth.init(app)
checkin.init(app)
communityboard.init(app)
notify.init(app)
groupme.init(app)
utils.init(app)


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

    now = datetime.datetime.now(checkin.LOCAL_TIMEZONE)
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


@app.route('/admin/hours')
def admin_volunteer_hours():
    auth.authenticate_admin()
    start_date = flask.request.args.get('start_date') or None
    end_date = flask.request.args.get('end_date') or None
    search = flask.request.args.get('search', '').strip()
    members = {}
    for record in database.get_admin_hours(start_date, end_date):
        user_id = record['user_id']
        if user_id not in members:
            members[user_id] = {
                'user_id': user_id,
                'name': record['display_name'] or record['email'],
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
                                 start_date=start_date, end_date=end_date, search=search)


@app.route('/admin/hours/<int:user_id>')
def admin_member_hours(user_id):
    auth.authenticate_admin()
    member = database.get_account(user_id)
    if member is None or member['is_admin']:
        flask.abort(404)
    start_date = flask.request.args.get('start_date') or None
    end_date = flask.request.args.get('end_date') or None
    search = flask.request.args.get('search', '').strip()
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
    ready = groupme.is_configured()
    values = {'groupme_announce': ready, 'groupme_remind': ready}
    return flask.render_template('event-management/admin/create_event.html', event=None,
                                 values=values, errors={}, groupme_ready=ready)


@app.route('/admin/events/<int:event_id>/edit')
def admin_edit_event(event_id):
    auth.authenticate_admin()
    event = database.get_event(event_id)
    if event is None:
        flask.abort(404)
    if _has_ended(event, datetime.datetime.now(checkin.LOCAL_TIMEZONE)):
        return _past_event_redirect(event_id)
    values = {'date': event['event_date'], 'title': event['event_title'],
              'start_time': event['start_time'], 'end_time': event['end_time'],
              'location': event['event_locat'], 'description': event['event_descrip'],
              'lat': event.get('event_lat'), 'lng': event.get('event_lng')}
    values.update(database.get_event_groupme_flags(event_id) or {})
    return flask.render_template('event-management/admin/create_event.html', event=event,
                                 values=values, errors={}, groupme_ready=groupme.is_configured())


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
    if event is not None and _has_ended(event, datetime.datetime.now(checkin.LOCAL_TIMEZONE)):
        return _past_event_redirect(event_id)
    form = {key: flask.request.form.get(key, '').strip() for key in
            ('date', 'start_time', 'end_time', 'title', 'description', 'location', 'cert_description')}
    url = event['graphic_link'] if event else None
    public_id = event['graphic_public_id'] if event else None
    uploaded_id = None
    groupme_flags = {key: flask.request.form.get(key) == 'on'
                     for key in ('groupme_announce', 'groupme_remind')}
    errors = _validate_event(form)
    if errors:
        values = dict(form, lat=flask.request.form.get('lat', ''),
                      lng=flask.request.form.get('lng', ''), **groupme_flags)
        return flask.render_template('event-management/admin/create_event.html',
                                     event=event, values=values, errors=errors,
                                     groupme_ready=groupme.is_configured()), 400
    lat, lng = _parse_pin(flask.request.form.get('lat'), flask.request.form.get('lng'))
    flyer = flask.request.files.get('flyer')
    remove = flask.request.form.get('remove_poster') == 'yes'
    if remove and flyer and flyer.filename:
        flask.abort(400)
    if flyer and flyer.filename:
        url, public_id = posters.upload(flyer)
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
    database.set_event_groupme_flags(event_id, groupme_flags['groupme_announce'],
                                     groupme_flags['groupme_remind'])
    if event is None:
        notify.new_event(event_id)
        if groupme_flags['groupme_announce']:
            groupme.announce_event(event_id)
    elif _event_details_changed(event, form):
        notify.event_changed(event_id)
    flask.flash('Event saved.')
    return flask.redirect(flask.url_for('admin_event_detail', event_id=event_id))


def _has_ended(event, now):
    event_end = datetime.datetime.fromisoformat(event['event_date'] + 'T' + event['end_time'])
    return event_end.replace(tzinfo=checkin.LOCAL_TIMEZONE) <= now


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


def _event_details_changed(event, form):
    # don't spam people when the admin only swapped the poster
    before = (event['event_date'], event['start_time'], event['end_time'],
              event['event_title'], event['event_descrip'] or '', event['event_locat'] or '')
    after = (form['date'], datetime.time.fromisoformat(form['start_time']).strftime('%H:%M'),
             datetime.time.fromisoformat(form['end_time']).strftime('%H:%M'),
             form['title'], form['description'], form['location'])
    return before != after


def _validate_event(form):
    errors = {}
    if not form['title']:
        errors['title'] = 'Enter an event title.'
    if not form['location']:
        errors['location'] = 'Enter an event location.'

    limits = {'title': ('Event title', 200), 'location': ('Location', 300),
              'description': ('Description', 10000)}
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
            if date < datetime.datetime.now(checkin.LOCAL_TIMEZONE).date():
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
    return flask.render_template('event-management/admin/members.html', members=database.get_members())


@app.route('/admin/members/<int:user_id>/membership', methods=['POST'])
def update_membership(user_id):
    auth.authenticate_admin()
    action = flask.request.form.get('action')
    if action not in ('approve', 'decline', 'revoke'):
        flask.abort(400, 'Choose a valid membership action.')
    if not database.set_membership(user_id, action == 'approve'):
        flask.abort(404, 'No eligible volunteer account was found.')
    if action == 'approve':
        notify.account_approved(user_id)
    flask.flash('Membership approved.' if action == 'approve' else
                ('Membership declined.' if action == 'decline' else 'Membership access revoked.'))
    return flask.redirect('/admin/members')


@app.route('/member/events')
def member_events():
    auth.authenticate_member()
    user_id = auth.get_user()['user_id']
    rsvps = database.get_rsvps_for_user(user_id)

    registered_events, other_events = [], []
    for event in database.get_events(start_date=datetime.date.today()):
        event['rsvp'] = rsvps.get(event['event_id'])
        event['checkin'] = checkin.card_state(user_id, event['event_id'])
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
    event = database.get_event(event_id)
    if event is None:
        flask.abort(404)
    rsvp = database.get_rsvp(auth.get_user()['user_id'], event_id)
    return flask.render_template('event-management/member/event_details.html', event=event, rsvp=rsvp)


@app.route('/member/events/<int:event_id>/rsvp', methods=['POST'])
def member_rsvp(event_id):
    auth.authenticate_member()
    event = database.get_event(event_id)
    if event is None:
        flask.abort(404)
    if _has_ended(event, datetime.datetime.now(checkin.LOCAL_TIMEZONE)):
        flask.flash('That event already happened, you can\'t RSVP to it anymore.')
        return flask.redirect(flask.url_for('member_event_detail', event_id=event_id))
    accepted = flask.request.form.get('rsvp') == 'yes'
    time = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    database.add_rsvp(auth.get_user()['user_id'], event_id, accepted, time)
    if accepted:
        notify.rsvp_confirmed(auth.get_user()['user_id'], event_id)
    return flask.redirect(flask.url_for('member_event_detail', event_id=event_id))

@app.route('/member/hours')
def member_hours():
    auth.authenticate_member()
    user = auth.get_user()
    user_id = user['user_id']
    start_date = flask.request.args.get('start_date') or '1900-01-01'
    end_date = flask.request.args.get('end_date') or datetime.date.today()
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
    end_date = flask.request.args.get('end_date') or datetime.date.today()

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
