"""Posting to the Rays of Hope GroupMe through a bot.

How it works: someone in the group makes a bot at dev.groupme.com/bots and
gets a bot id. An admin pastes that id on the notification settings page
(or it can go in GROUPME_BOT_ID in .env). Posting is one http call, no
oauth. docs: https://dev.groupme.com/tutorials/bots

Posters: the bot api only shows pictures that went through groupme's own
image service, which needs a real user's access token (GROUPME_ACCESS_TOKEN,
also from dev.groupme.com). If that's not set we just put the poster link
in the text.
"""
import datetime

import flask
import requests

import databasepostgresql as database
import utils

POST_URL = 'https://api.groupme.com/v3/bots/post'
IMAGE_URL = 'https://image.groupme.com/pictures'
BOT_ID_SETTING = 'groupme_bot_id'


def init(app):
    app.config['GROUPME_BOT_ID'] = app.config.get('GROUPME_BOT_ID', '')
    app.config['GROUPME_ACCESS_TOKEN'] = app.config.get('GROUPME_ACCESS_TOKEN', '')
    register_routes(app)

#-----------------------------------------------------------------------

def bot_id():
    # the settings table wins over .env so an admin can switch groups
    try:
        saved = database.get_setting(BOT_ID_SETTING)
    except Exception as ex:
        flask.current_app.logger.warning('could not read groupme bot id: %s', ex)
        saved = None
    return (saved or flask.current_app.config['GROUPME_BOT_ID'] or '').strip()


def is_configured():
    return bool(bot_id())


def post(text, picture_url=None):
    # returns True if groupme accepted it
    bot = bot_id()
    if not bot:
        flask.current_app.logger.info('groupme not configured, would post: %s', text[:60])
        return False
    body = {'bot_id': bot, 'text': text}
    if picture_url:
        body['picture_url'] = picture_url
    try:
        response = requests.post(POST_URL, json=body, timeout=10)
        response.raise_for_status()
    except requests.RequestException as ex:
        flask.current_app.logger.warning('groupme post failed: %s', ex)
        return False
    flask.current_app.logger.info('posted to groupme: %s', text[:60])
    return True


def upload_image(image_url):
    # copies a poster (cloudinary url) into groupme's image service so the
    # bot can attach it. returns the groupme url, or None if we can't.
    token = flask.current_app.config['GROUPME_ACCESS_TOKEN']
    if not token or not image_url:
        return None
    try:
        image = requests.get(image_url, timeout=15)
        image.raise_for_status()
        response = requests.post(IMAGE_URL, data=image.content, timeout=30,
            headers={'X-Access-Token': token,
                     'Content-Type': image.headers.get('Content-Type', 'image/jpeg')})
        response.raise_for_status()
        return response.json()['payload']['picture_url']
    except (requests.RequestException, KeyError, ValueError) as ex:
        flask.current_app.logger.warning('groupme image upload failed: %s', ex)
        return None

#-----------------------------------------------------------------------

def _when(event):
    return utils.format_date(event['event_date']) + ' at ' + utils.format_time(event['start_time'])


def _event_text(lead, event):
    lines = [lead, event['event_title'], 'When: ' + _when(event)]
    if event.get('event_locat'):
        lines.append('Where: ' + event['event_locat'])
    lines.append('RSVP: ' + flask.url_for('member_events', _external=True))
    return '\n'.join(lines)


def _send_event_post(event_id, kind, lead, with_poster):
    event = database.get_event(event_id)
    if event is None or database.event_post_sent(event_id, kind):
        return False
    text = _event_text(lead, event)
    picture = upload_image(event.get('graphic_link')) if with_poster else None
    if with_poster and event.get('graphic_link') and not picture:
        text += '\nPoster: ' + event['graphic_link']
    if not post(text, picture):
        return False
    database.add_event_post(event_id, kind,
                            datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None))
    return True


def announce_event(event_id):
    # when an admin creates an event with the box ticked
    return _send_event_post(event_id, 'announce', 'New volunteer event!', with_poster=True)


def remind_event(event_id):
    # the day before
    return _send_event_post(event_id, 'remind', 'Reminder, this is tomorrow:', with_poster=False)


def send_due_reminders():
    # events starting in the next 24 hours that still want a reminder post.
    # called from the same hourly task as the email reminders. returns count.
    import notify
    now = datetime.datetime.now(notify.LOCAL_TIMEZONE).replace(tzinfo=None)
    until = now + datetime.timedelta(hours=notify.REMINDER_HOURS)
    count = 0
    for event_id in database.get_events_to_post('remind', now, until):
        if remind_event(event_id):
            count += 1
    return count

#-----------------------------------------------------------------------
# Admin settings page
#-----------------------------------------------------------------------

def register_routes(app):
    app.add_url_rule('/admin/notifications', view_func=settings_page)
    app.add_url_rule('/admin/notifications', view_func=handle_settings, methods=['POST'],
                     endpoint='handle_notification_settings')


def settings_page():
    import auth
    auth.authenticate_admin()
    return flask.render_template('event-management/admin/notification_settings.html',
                                 bot_id=bot_id(), has_token=bool(flask.current_app.config['GROUPME_ACCESS_TOKEN']))


def handle_settings():
    import auth
    auth.authenticate_admin()
    action = flask.request.form.get('action')
    if action == 'save':
        new_id = flask.request.form.get('bot_id', '').strip()
        if new_id and not new_id.isalnum():
            flask.flash('That bot id does not look right. It should be letters and numbers only.')
            return flask.redirect(flask.url_for('settings_page'))
        database.set_setting(BOT_ID_SETTING, new_id)
        flask.flash('GroupMe settings saved.' if new_id else 'GroupMe posting turned off.')
    elif action == 'test':
        if post('Test post from the Rays of Hope site. If you can see this, GroupMe is hooked up.'):
            flask.flash('Test post sent, check the GroupMe.')
        else:
            flask.flash('GroupMe did not accept the post. Check the bot id.')
    else:
        flask.abort(400)
    return flask.redirect(flask.url_for('settings_page'))
