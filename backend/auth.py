"""Auth0 proves identity; database flags control membership and admin access."""
from urllib.parse import urlencode, urlsplit

import flask
import phonenumbers
import requests
from authlib.integrations.flask_client import OAuth, OAuthError

import databasepostgresql as database
import emails
import notifications

MAX_NAME_LENGTH = 100

oauth = OAuth()


def init(app):
    oauth.init_app(app)
    oauth.register(
        'auth0', client_id=app.config['AUTH0_CLIENT_ID'],
        client_secret=app.config['AUTH0_CLIENT_SECRET'],
        client_kwargs={'scope': 'openid profile email'},
        server_metadata_url=f"https://{app.config['AUTH0_DOMAIN']}/.well-known/openid-configuration",
    )
    app.add_url_rule('/login', view_func=login)
    app.add_url_rule('/signup', view_func=signup)
    app.add_url_rule('/callback', view_func=callback)
    app.add_url_rule('/logout', view_func=logout, methods=['POST'])
    app.add_url_rule('/start-over', view_func=start_over)
    app.add_url_rule('/membership', view_func=membership)
    app.add_url_rule('/loggedout', view_func=loggedout)
    app.add_url_rule('/my-profile', view_func=my_profile, methods=['GET', 'POST'])
    app.add_url_rule('/profile', view_func=profile, methods=['GET', 'POST'])

    @app.context_processor
    def auth_context():
        return {'current_user': get_user()}


def _safe_next(value):
    """Return value if it is a path on this site, otherwise '/'."""
    if not value or not value.startswith('/') or value.startswith('//'):
        return '/'
    # Browsers can treat backslashes and control characters as external redirects.
    if '\\' in value or any(ord(char) < 32 for char in value):
        return '/'
    return value


def _start_login(**params):
    """Remember where the user was going, then send them to Auth0."""
    # Flask prints 127.0.0.1 when starting locally, but Auth0 allows localhost.
    # Switch hosts before saving OAuth state so the callback receives its cookie.
    url = urlsplit(flask.request.url)
    if url.hostname == '127.0.0.1':
        host = 'localhost' + (f':{url.port}' if url.port else '')
        return flask.redirect(url._replace(netloc=host).geturl())
    flask.session['next'] = _safe_next(flask.request.args.get('next'))
    try:
        return oauth.auth0.authorize_redirect(flask.url_for('callback', _external=True), **params)
    except requests.RequestException:
        return _login_unavailable()


def _login_unavailable():
    """Log the error and show a clear message when Auth0 can't be reached."""
    flask.current_app.logger.exception('Auth0 request failed')
    return flask.render_template('error.html',
        message='Login is temporarily unavailable. Please try again.'), 503


def login():
    """Send the user to the Auth0 login page."""
    return _start_login()


def signup():
    """Send the user to the Auth0 signup page."""
    return _start_login(screen_hint='signup')


def callback():
    """Log in the user Auth0 sent back, creating their account if needed."""
    # Authlib validates OAuth state, OIDC nonce, issuer, signature and expiry.
    try:
        token = oauth.auth0.authorize_access_token()
    except OAuthError:
        # happens when the browser replays an old callback url (back button
        # after logging in, or a stale tab). nothing to do but start over.
        flask.flash('That login link already got used. Please log in again.')
        return flask.redirect('/')
    except requests.RequestException:
        return _login_unavailable()
    next_url = _safe_next(flask.session.get('next'))
    flask.session.clear()
    userinfo = token.get('userinfo', {})
    if not userinfo.get('sub') or not userinfo.get('email'):
        flask.abort(403)
    if userinfo.get('email_verified') is not True:
        # auth0 already sent them the verification email, just say so nicely
        # instead of a bare 403
        return flask.render_template('verify_email.html', email=userinfo['email']), 403
    email = userinfo['email'].strip().lower()
    user = database.link_auth0_user(
        userinfo['sub'], email, email in flask.current_app.config['ADMIN_EMAILS'])
    flask.session.permanent = True
    flask.session.update(user_id=user['user_id'], auth0_sub=userinfo['sub'])
    if not _has_name(user):
        return flask.redirect('/profile')
    if not user['is_admin'] and not user['approved']:
        return flask.redirect(flask.url_for('membership'))
    return flask.redirect(next_url)


def logout():
    """Log out of this site and of Auth0."""
    flask.session.clear()
    return flask.redirect(f"https://{flask.current_app.config['AUTH0_DOMAIN']}/v2/logout?" + urlencode({
        'returnTo': flask.url_for('loggedout', _external=True),
        'client_id': flask.current_app.config['AUTH0_CLIENT_ID'],
    }))


def start_over():
    """Clear session, logout of Auth0, and go home."""
    flask.session.clear()
    return flask.redirect(f"https://{flask.current_app.config['AUTH0_DOMAIN']}/v2/logout?" + urlencode({
        'returnTo': flask.url_for('loggedout', _external=True, redirect_to='index'),
        'client_id': flask.current_app.config['AUTH0_CLIENT_ID'],
    }))


def membership():
    """Show users without access whether they are waiting or not approved."""
    authenticate()
    user = get_user()
    if user['is_admin'] or user['approved']:
        return flask.redirect(flask.url_for('index'))
    return flask.render_template('membership.html')


def loggedout():
    """Show the page Auth0 returns to after logging out."""
    if flask.request.args.get('redirect_to'):
        return flask.redirect(flask.url_for('index'))
    return flask.render_template('loggedout.html')


def my_profile():
    """Show or update the user's name and phone number."""
    authenticate()
    if flask.request.method != 'POST':
        prefs, emails_on = emails.prefs_for_profile(get_user())
        return flask.render_template('my_profile.html', prefs=prefs, emails_on=emails_on)

    user = get_user()
    display_name = flask.request.form.get('display_name', '').strip()
    phone = flask.request.form.get('phone')
    name_error = _name_error(display_name)
    if name_error:
        return flask.render_template('my_profile.html', display_name=display_name,
                                     phone=phone or '', name_error=name_error), 400

    if phone is None or phone == user.get('phone'):
        database.set_display_name(user['user_id'], display_name)
    else:
        phone = phone.strip()
        formatted = _format_phone(phone) if phone else None
        if phone and formatted is None:
            return flask.render_template('my_profile.html', display_name=display_name,
                                         phone=phone, phone_error=True), 400
        database.update_profile(user['user_id'], display_name, formatted)
    flask.flash('Profile updated.')
    return flask.redirect(flask.url_for('my_profile'))


def _name_error(display_name):
    """Return an error message for a missing or long name, or ''."""
    if not display_name:
        return 'Enter your name.'
    if len(display_name) > MAX_NAME_LENGTH:
        return f'Name must be {MAX_NAME_LENGTH} characters or fewer.'
    return ''


def _format_phone(phone):
    """Return the number in a standard format, or None if it isn't valid."""
    if len(phone) > 50:
        return None
    try:
        number = phonenumbers.parse(phone, 'US')
    except phonenumbers.NumberParseException:
        return None
    if not phonenumbers.is_valid_number(number):
        return None
    if phonenumbers.region_code_for_number(number) == 'US':
        return phonenumbers.format_number(number, phonenumbers.PhoneNumberFormat.NATIONAL)
    return phonenumbers.format_number(number, phonenumbers.PhoneNumberFormat.INTERNATIONAL)


def profile():
    """Ask for the user's name, which is required before using the site."""
    authenticate()
    user = get_user()
    if flask.request.method == 'POST':
        display_name = flask.request.form.get('display_name', '').strip()
        name_error = _name_error(display_name)
        if name_error:
            return flask.render_template('profile.html', display_name=display_name,
                                         name_error=name_error), 400
        first_time = not _has_name(user)
        database.set_display_name(user['user_id'], display_name)
        if first_time and user['pending']:
            notifications.new_pending_account(display_name)
            emails.new_pending_account(user['user_id'])
        return flask.redirect('/')
    return flask.render_template('profile.html', display_name=user['display_name'] or '')


def get_user():
    """Return the logged-in user's account, or None."""
    # flask.g lasts for one request, so templates and routes share this lookup.
    if 'current_user' in flask.g:
        return flask.g.current_user

    flask.g.current_user = None
    user_id = flask.session.get('user_id')
    if user_id is None:
        return None

    user = database.get_account(user_id)
    if user and user['auth0_sub'] and user['auth0_sub'] == flask.session.get('auth0_sub'):
        flask.g.current_user = user
    else:
        flask.session.clear()
    return flask.g.current_user


def _has_name(user):
    """Return whether the user has entered their name."""
    return bool((user['display_name'] or '').strip())


def is_admin():
    """Return whether the logged-in user is an admin."""
    user = get_user()
    return bool(user and user['is_admin'])


def authenticate():
    """Require a logged-in user who has entered their name."""
    user = get_user()
    if user is None:
        next_url = flask.request.full_path.rstrip('?') if flask.request.method == 'GET' else '/'
        flask.abort(flask.redirect(flask.url_for('login', next=next_url)))
    if not _has_name(user) and flask.request.endpoint != 'profile':
        flask.abort(flask.redirect('/profile'))


def authenticate_admin():
    """Require an admin."""
    authenticate()
    if not is_admin():
        flask.abort(403, 'Administrator access is required.')


def authenticate_member():
    """Require an approved member or an admin."""
    authenticate()
    user = get_user()
    if not user['is_admin'] and not user['approved']:
        if flask.request.method in ('GET', 'HEAD'):
            flask.abort(flask.redirect('/membership'))
        flask.abort(403, 'Organization membership approval is required.')
