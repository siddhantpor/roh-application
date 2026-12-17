"""Email notifications.

Same triggers as the in-app notifications (notifications.py); this module
sends the email version. Nothing goes out unless an admin turns on the
"Send email notifications" switch on My Profile. When the switch is off,
every email is written to the log instead so it can still be checked.

Settings in .env:
  EMAIL_BACKEND=gmail        anything else (or blank) means never send
  GMAIL_USER, GMAIL_APP_PASSWORD   the gmail account to send from
  NOTIFY_ONLY=a@x.com,b@y.com      optional. for local runs against the shared
                                   database: only these addresses get real
                                   mail, everyone else is logged and skipped.
"""
import datetime
import email.message
import logging
import smtplib

import flask

import auth
import databasepostgresql as database
import utils

REMINDER_HOURS = 24          # "tomorrow" reminder looks this far ahead
DIGEST_WEEKDAY = 0           # monday
DIGEST_HOUR = 8              # 8 am local
LAZY_CHECK_SECONDS = 30 * 60 # how often a page load may run the reminder check
_last_lazy_check = 0.0

log = None  # set in init


def init(app):
    global log
    log = app.logger
    # the "would have sent" lines are INFO. flask only shows WARNING and up
    # outside debug mode, so make sure they reach the console / render log.
    if log.getEffectiveLevel() > logging.INFO:
        log.setLevel(logging.INFO)
    app.config['EMAIL_BACKEND'] = (app.config.get('EMAIL_BACKEND') or '').strip().lower()
    app.config['GMAIL_USER'] = app.config.get('GMAIL_USER', '')
    app.config['GMAIL_APP_PASSWORD'] = app.config.get('GMAIL_APP_PASSWORD', '')
    only = app.config.get('NOTIFY_ONLY') or ''
    app.config['NOTIFY_ONLY'] = {a.strip().lower() for a in only.split(',') if a.strip()}
    app.add_url_rule('/my-profile/emails', view_func=save_prefs, methods=['POST'])
    # reminders and the monday digest run off page loads, see _lazy_check.
    # only hooked up when a backend is configured, so tests and dev setups
    # without email never touch it.
    if app.config['EMAIL_BACKEND'] == 'gmail':
        app.before_request(_lazy_check)


#-----------------------------------------------------------------------
# The switch and the sender
#-----------------------------------------------------------------------

def emails_enabled():
    # admin switch on my profile. no settings row = off.
    try:
        return database.get_setting('emails_enabled') == 'true'
    except Exception as ex:
        log.warning('could not read emails_enabled: %s', ex)
        return False


def send_email(to, subject, body):
    """Send one email. Returns True only if it actually went out."""
    config = flask.current_app.config
    if not emails_enabled():
        # whole email in the log so it can be checked without sending
        log.info('emails are off, would have sent to %s\nSubject: %s\n%s', to, subject, body)
        return False
    if config['NOTIFY_ONLY'] and to.strip().lower() not in config['NOTIFY_ONLY']:
        log.info('NOTIFY_ONLY is set, skipping %s: %s', to, subject)
        return False
    if config['EMAIL_BACKEND'] != 'gmail' or not config['GMAIL_USER'] \
            or not config['GMAIL_APP_PASSWORD']:
        log.warning('email not configured, would have sent to %s: %s', to, subject)
        return False
    sent = _send_gmail(to, subject, body)
    if sent:
        log.info('sent email to %s: %s', to, subject)
    return sent


def _send_gmail(to, subject, body):
    user = flask.current_app.config['GMAIL_USER']
    password = flask.current_app.config['GMAIL_APP_PASSWORD']
    msg = email.message.EmailMessage()
    msg['From'] = 'Rays of Hope <' + user + '>'
    msg['To'] = to
    msg['Subject'] = subject
    msg.set_content(body)
    try:
        with smtplib.SMTP_SSL('smtp.gmail.com', 465, timeout=15) as smtp:
            smtp.login(user, password)
            smtp.send_message(msg)
    except (smtplib.SMTPException, OSError) as ex:
        log.warning('email to %s failed: %s', to, ex)
        return False
    return True


#-----------------------------------------------------------------------
# My Profile: per-person checkboxes and the admin switch
#-----------------------------------------------------------------------

def prefs_for_profile(user):
    """What my_profile.html needs: this person's flags, and the switch for admins.
    Never raises: the profile page must still load if the email tables are missing."""
    try:
        prefs = database.get_notify_prefs(user['user_id'])
    except Exception as ex:
        log.warning('could not read email prefs: %s', ex)
        prefs = {}
    emails_on = emails_enabled() if user.get('is_admin') else None
    return prefs, emails_on


def save_prefs():
    auth.authenticate()
    user = auth.get_user()
    on = lambda name: flask.request.form.get(name) == 'on'   # unchecked boxes are absent from the form
    flags = {flag: on(flag) for flag in database.MEMBER_FLAGS}
    if user['is_admin']:
        flags.update({flag: on(flag) for flag in database.ADMIN_FLAGS})
        database.set_setting('emails_enabled', 'true' if on('emails_enabled') else 'false')
    database.set_notify_prefs(user['user_id'], flags)
    flask.flash('Email settings saved.')
    return flask.redirect(flask.url_for('my_profile'))


#-----------------------------------------------------------------------
# Helpers shared by the messages below
#-----------------------------------------------------------------------

def _warn(what, ex):
    # a notification is a side effect of a save. if it fails, the save still
    # happened and the person must see the normal page, never a 500.
    log.warning('email for %s failed: %s', what, ex)


def _when(event):
    return utils.format_date(event['event_date']) + ' at ' + utils.format_time(event['start_time'])


def _event_lines(event):
    lines = [event['event_title'], 'When: ' + _when(event)]
    if event.get('event_locat'):
        lines.append('Where: ' + event['event_locat'])
    return '\n'.join(lines)


def _events_link():
    return flask.url_for('member_events', _external=True)


def _members_link():
    return flask.url_for('members', _external=True)


def _hours_link():
    return flask.url_for('admin_volunteer_hours', _external=True)


#-----------------------------------------------------------------------
# Volunteer side. Same names and arguments as notifications.py so each
# call site reads as a pair.
#-----------------------------------------------------------------------

def account_approved(user_id):
    try:
        # no checkbox for this one, it only ever happens once per account
        account = database.get_account(user_id)
        if account is None or not account['email']:
            return
        name = account['display_name'] or 'there'
        body = ('Hi ' + name + ',\n\n'
                'Your Rays of Hope volunteer account has been approved. You can now '
                'RSVP to events and check in to log your hours.\n\n' + _events_link() + '\n')
        send_email(account['email'], 'Your Rays of Hope account is approved', body)
    except Exception as ex:
        _warn('account_approved', ex)


def new_event(event):
    try:
        body = ('A new volunteer event was just posted:\n\n' + _event_lines(event) +
                '\n\nRSVP here: ' + _events_link() + '\n')
        for person in database.get_members_to_notify('notify_new_event'):
            send_email(person['email'], 'New event: ' + event['event_title'], body)
    except Exception as ex:
        _warn('new_event', ex)


def event_updated(event):
    try:
        # only people who RSVP'd yes to this event
        body = ('An event you RSVP\'d to was updated. Here are the current details:\n\n' +
                _event_lines(event) + '\n\n' + _events_link() + '\n')
        for person in database.get_rsvped_to_notify(event['event_id'], 'notify_changes'):
            send_email(person['email'], 'Updated: ' + event['event_title'], body)
    except Exception as ex:
        _warn('event_updated', ex)


def rsvp_confirmed(user_id, event):
    try:
        account = database.get_account(user_id)
        prefs = database.get_notify_prefs(user_id)
        if account is None or not account['email'] or not prefs.get('notify_rsvp'):
            return
        body = ('Thanks for signing up! You RSVP\'d yes to:\n\n' + _event_lines(event) +
                '\n\nWhen you get there, ask the coordinator for the check-in code and '
                'enter it on the events page to log your hours.\n' + _events_link() + '\n')
        send_email(account['email'], 'You\'re signed up for ' + event['event_title'], body)
    except Exception as ex:
        _warn('rsvp_confirmed', ex)


#-----------------------------------------------------------------------
# Admin side
#-----------------------------------------------------------------------

def new_pending_account(user_id):
    try:
        account = database.get_account(user_id)
        if account is None or not account['pending']:
            return
        name = account['display_name'] or 'A new volunteer'
        body = (name + ' (' + (account['email'] or 'no email') + ') just signed up and is '
                'waiting for approval.\n\nReview here: ' + _members_link() + '\n')
        for admin in database.get_admins_to_notify('notify_admin_signup'):
            send_email(admin['email'], 'New volunteer waiting for approval: ' + name, body)
    except Exception as ex:
        _warn('new_pending_account', ex)


def hours_to_review(display_name, event):
    try:
        # someone just checked out. off by default for admins, it's a lot of mail
        body = (display_name + ' checked out of ' + event['event_title'] + ' (' + _when(event) +
                ') and their hours are waiting for review.\n\n' + _hours_link() + '\n')
        for admin in database.get_admins_to_notify('notify_admin_hours'):
            send_email(admin['email'], 'Hours to review: ' + display_name, body)
    except Exception as ex:
        _warn('hours_to_review', ex)


#-----------------------------------------------------------------------
# Reminders and the monday digest. Render's free tier has no cron, so
# these run off page loads: at most once every LAZY_CHECK_SECONDS, the
# first request after that gap does the check.
#-----------------------------------------------------------------------

def _lazy_check():
    global _last_lazy_check
    if flask.request.path.startswith('/static'):
        return
    now = datetime.datetime.now().timestamp()
    if now - _last_lazy_check < LAZY_CHECK_SECONDS:
        return
    _last_lazy_check = now
    try:
        send_due_reminders()
        send_admin_digest_if_due()
    except Exception as ex:
        _warn('reminder check', ex)


def send_due_reminders():
    """Email everyone RSVP'd to an event starting in the next REMINDER_HOURS
    who hasn't been reminded yet. Returns how many were handled."""
    now = datetime.datetime.now(utils.LOCAL_TIMEZONE).replace(tzinfo=None)
    until = now + datetime.timedelta(hours=REMINDER_HOURS)
    count = 0
    for person in database.get_reminders_due(now, until):
        event = person['event']
        body = ('Reminder: you RSVP\'d to an event that starts soon.\n\n' +
                _event_lines(event) + '\n\nSee you there!\n' + _events_link() + '\n')
        sent = send_email(person['email'], 'Tomorrow: ' + event['event_title'], body)
        # mark it done if it went out, or if the switch is off (we chose not to
        # send). if sending failed with the switch on, leave it so it retries.
        if sent or not emails_enabled():
            database.add_reminder_sent(person['user_id'], event['event_id'],
                                       datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None))
            count += 1
    return count


def _last_digest_due(now):
    # most recent monday 8am that is not in the future
    due = now.replace(hour=DIGEST_HOUR, minute=0, second=0, microsecond=0)
    while due.weekday() != DIGEST_WEEKDAY or due > now:
        due -= datetime.timedelta(days=1)
    return due


def send_admin_digest_if_due():
    """Send the weekly summary if this week's hasn't gone yet. task_runs
    remembers the last time, so a missed monday catches up on tuesday."""
    now = datetime.datetime.now(utils.LOCAL_TIMEZONE).replace(tzinfo=None)
    due = _last_digest_due(now)
    last = database.get_task_last_run('admin_digest')
    if last is not None and last >= due:
        return False
    send_admin_digest(due - datetime.timedelta(days=7), due)
    database.set_task_last_run('admin_digest', now)
    return True


def send_admin_digest(since, until):
    # since/until are local naive datetimes, a week apart
    to_utc = lambda t: t.replace(tzinfo=utils.LOCAL_TIMEZONE).astimezone(
        datetime.timezone.utc).replace(tzinfo=None)
    data = database.get_admin_digest(to_utc(since), to_utc(until), since.date(), until.date())
    lines = ['Rays of Hope, week of ' + utils.format_date(since.date().isoformat()) + '\n']

    lines.append('NEEDS YOUR ATTENTION')
    if data['pending_accounts']:
        lines.append(str(len(data['pending_accounts'])) + ' volunteer(s) waiting for approval:')
        for a in data['pending_accounts']:
            lines.append('  - ' + a['name'] + ' (' + (a['email'] or '') + ')')
        lines.append('  ' + _members_link())
    else:
        lines.append('No volunteers waiting for approval.')
    if data['pending_hours']:
        lines.append('Hours waiting for review:')
        for h in data['pending_hours']:
            lines.append('  - ' + h['event_title'] + ' (' + utils.format_date(h['event_date']) +
                         '): ' + str(h['people']) + ' volunteer(s)')
        lines.append('  ' + _hours_link())
    else:
        lines.append('No hours waiting for review.')

    lines.append('\nLAST WEEK')
    if data['events_held']:
        for e in data['events_held']:
            lines.append('  - ' + e['event_title'] + ' (' + utils.format_date(e['event_date']) +
                         '): ' + str(e['checkins']) + ' checked in')
    else:
        lines.append('  No events.')
    lines.append('  ' + str(data['new_rsvps']) + ' new RSVP(s)')
    if data['new_posts']:
        lines.append('  Community board:')
        for p in data['new_posts']:
            lines.append('    - "' + p['post_title'] + '" by ' + p['author'] + ', ' +
                         str(p['reactions']) + ' reaction(s)')

    lines.append('\nCOMING UP (next 7 days)')
    if data['upcoming']:
        for e in data['upcoming']:
            lines.append('  - ' + e['event_title'] + ', ' + _when(e) + ': ' +
                         str(e['attending']) + ' attending')
    else:
        lines.append('  Nothing scheduled.')

    body = '\n'.join(lines) + '\n'
    for admin in database.get_admins_to_notify():
        send_email(admin['email'], 'Rays of Hope weekly summary', body)
