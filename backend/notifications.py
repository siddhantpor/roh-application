"""In-app notifications.

Three parts:
  1. init(app): the /notifications page, and the two values every template can
     read: unread_notifications (badge on the bell) and strip_rows (the lines at
     the top of the events page).
  2. strip_rows(user): turns unread rows (members) or live counts (admins) into
     those lines.
  3. the writers at the bottom (new_event, hours_reviewed, ...): other modules
     call one of these after they change something. Each picks who should hear
     about it and writes one row per person. They never raise, so a notification
     problem can't break the page that caused it.
"""
import datetime
import logging

import flask

import auth
import checkin
import databasepostgresql as database

log = logging.getLogger(__name__)


# ---- 1. routes and template values ------------------------------------

def init(app):
    app.add_url_rule('/notifications', 'notifications', notifications_page)

    @app.context_processor
    def template_values():
        user = auth.get_user()
        if user is None:
            return {}
        try:
            return {
                'unread_notifications': database.count_unread_notifications(user['user_id']),
                'strip_rows': strip_rows(user),
            }
        except Exception as ex:
            log.warning('could not load notifications for the page: %s', ex)
            return {}


def notifications_page():
    auth.authenticate()
    user = auth.get_user()
    items = database.get_notifications(user['user_id'])
    for item in items:
        item['when'] = when_text(item['created_at'])
    if any(item['unread'] for item in items):
        database.mark_notifications_read(user['user_id'])
    return flask.render_template('notifications/page.html', items=items)


def mark_seen_from_query():
    """The strip's links carry ?seen=<kind>. Called by the events routes so following
    a line marks that kind read."""
    kind = flask.request.args.get('seen')
    user = auth.get_user()
    if kind and user is not None:
        database.mark_notifications_read(user['user_id'], [kind])


# ---- 2. the strip -----------------------------------------------------

def strip_rows(user):
    """List of {'text', 'link'}; empty list means the strip isn't shown."""
    if user['is_admin']:
        return _admin_rows()
    return _member_rows(database.get_unread_by_kind(user['user_id']))


def _admin_rows():
    # live state, not the table: "4 waiting" is true for as long as 4 are waiting
    rows = []
    pending = database.get_pending_account_names()
    if len(pending) == 1:
        rows.append({'text': pending[0] + ' is waiting for approval', 'link': '/admin/members'})
    elif pending:
        rows.append({'text': str(len(pending)) + ' waiting for approval', 'link': '/admin/members'})
    checkouts = database.get_checkouts_to_review()
    if len(checkouts) == 1:
        rows.append({'text': checkouts[0]['name'] + ' checked out of ' + checkouts[0]['event_title'],
                     'link': '/admin/events?tab=pending'})
    elif checkouts:
        rows.append({'text': str(len(checkouts)) + ' checked out, hours to review',
                     'link': '/admin/events?tab=pending'})
    return rows


# per member kind: where several of them live, and the wording for several.
# a single one links to its own row's link (the event page, my hours).
# hours_reviewed is written too but only shows on the bell page: nothing to go do.
_MEMBER_KINDS = [
    ('new_event',     '/member/events?tab=other', '{n} new events'),
    ('event_updated', '/member/events',           '{n} events updated'),
    ('new_post',      '/community-board',         '{n} new posts'),
]


def _member_rows(unread_by_kind):
    rows = []
    for kind, many_link, plural in _MEMBER_KINDS:
        items = unread_by_kind.get(kind, [])
        if not items:
            continue
        if len(items) == 1:
            text, link = items[0]['title'], items[0]['link'] or many_link
        else:
            text, link = plural.format(n=len(items)), many_link
        rows.append({'text': text, 'link': _with_seen(link, kind)})
    return rows


def _with_seen(link, kind):
    # add ?seen=<kind> to the link, keeping any #anchor at the end where browsers want it
    path, hash_, anchor = link.partition('#')
    joiner = '&' if '?' in path else '?'
    return path + joiner + 'seen=' + kind + hash_ + anchor


def when_text(created_at):
    """'Today, 3:05 PM' / 'Yesterday, 9:40 AM' / 'Dec 1, 3:12 PM', in New York time.
    No %-d because windows strftime doesn't have it."""
    local = created_at.astimezone(checkin.LOCAL_TIMEZONE)
    today = datetime.datetime.now(checkin.LOCAL_TIMEZONE).date()
    clock = local.strftime('%I:%M %p').lstrip('0')
    if local.date() == today:
        return 'Today, ' + clock
    if local.date() == today - datetime.timedelta(days=1):
        return 'Yesterday, ' + clock
    return local.strftime('%b ') + str(local.day) + ', ' + clock


# ---- 3. writers: one per thing that can happen ------------------------

def _write(what, user_ids, kind, title, body='', link='', event_id=None, post_id=None):
    try:
        database.add_notifications(user_ids, kind, title, body, link, event_id, post_id)
    except Exception as ex:
        log.warning('notification for %s failed: %s', what, ex)


def _when_where(event):
    text = _pretty_date(event['event_date']) + ', ' + _pretty_time(event['start_time']) \
        + ' to ' + _pretty_time(event['end_time'])
    if event.get('event_locat'):
        text += ' at ' + event['event_locat']
    return text


def _pretty_date(iso):           # '2026-12-11' -> 'Thu Dec 11'
    d = datetime.date.fromisoformat(iso)
    return d.strftime('%a %b ') + str(d.day)


def _pretty_time(hhmm):          # '14:00' -> '2:00 PM'
    return datetime.datetime.strptime(hhmm, '%H:%M').strftime('%I:%M %p').lstrip('0')


# members

def account_approved(user_id):
    _write('account approved', [user_id], 'approved', 'Your account was approved',
           'You can now RSVP to events and log hours.', '/member/events')


def new_event(event):
    _write('new event', database.get_approved_member_ids(), 'new_event',
           'New event: ' + event['event_title'], _when_where(event),
           '/member/events/' + str(event['event_id']), event['event_id'])


def event_updated(event):
    # everyone, not just people who rsvped: someone still deciding wants to know it moved
    _write('event updated', database.get_approved_member_ids(), 'event_updated',
           'Event updated: ' + event['event_title'], 'Now ' + _when_where(event),
           '/member/events/' + str(event['event_id']), event['event_id'])


def hours_reviewed(user_id, event, approved, hours=None):
    if approved:
        title = 'Hours approved: ' + event['event_title']
        body = '' if hours is None else str(hours) + ' hours added to your total.'
    else:
        title = 'Hours not approved: ' + event['event_title']
        body = 'Contact an admin if you think this is a mistake.'
    _write('hours reviewed', [user_id], 'hours_reviewed', title, body, '/member/hours',
           event['event_id'])


def new_post(post_id, post_title):
    _write('new post', database.get_approved_member_ids(), 'new_post',
           'New post: ' + post_title, '', '/community-board#post-' + str(post_id),
           post_id=post_id)


# admins

def new_pending_account(display_name):
    _write('pending account', database.get_admin_ids(), 'pending_account',
           display_name + ' is waiting for approval', '', '/admin/members')


def hours_to_review(display_name, event):
    _write('hours to review', database.get_admin_ids(), 'hours_to_review',
           display_name + ' checked out of ' + event['event_title'],
           'Hours are ready to review.', '/admin/events/' + str(event['event_id']) + '/hours',
           event['event_id'])
