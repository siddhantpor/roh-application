"""The community board: posts, their images, and reactions."""
import flask

import auth
import databasepostgresql as database
import notifications
import posters
import utils

REACTIONS = {'thumbs_up': '👍', 'laugh': '😄', 'hooray': '🎉',
             'heart': '❤️', 'rocket': '🚀', 'eyes': '👀'}


def init(app):
    app.add_url_rule('/community-board', 'community_board', community_board)
    app.add_url_rule('/admin/community-board/create', 'admin_create_post', admin_save_post,
                     methods=['GET', 'POST'])
    app.add_url_rule('/admin/community-board/<int:post_id>/edit', 'admin_edit_post',
                     admin_save_post, methods=['GET', 'POST'])
    app.add_url_rule('/community-board/<int:post_id>/react', 'react_to_post', react_to_post,
                     methods=['POST'])
    app.add_url_rule('/admin/community-board/<int:post_id>/reactions',
                     'admin_get_post_reactions_list', admin_get_post_reactions_list)
    app.add_url_rule('/admin/community-board/<int:post_id>/delete', 'admin_delete_post',
                     admin_delete_post, methods=['POST'])


def community_board():
    """Show all posts with their images and reactions."""
    auth.authenticate_member()
    notifications.mark_seen_from_query()
    posts = database.get_posts()
    counts = database.get_reaction_counts()
    my_reactions = database.get_user_reactions(auth.get_user()['user_id'])
    for post in posts:
        post['created_at'] = post['created_at'].astimezone(utils.LOCAL_TIMEZONE)
        if post['edited_at']:
            post['edited_at'] = post['edited_at'].astimezone(utils.LOCAL_TIMEZONE)
        _add_reactions(post, counts.get(post['post_id'], {}), my_reactions.get(post['post_id']))
    return flask.render_template('community-board/board.html', posts=posts,
                                 reactions=REACTIONS, is_admin=auth.is_admin())


def react_to_post(post_id):
    """Add, change or remove the user's reaction to a post."""
    auth.authenticate_member()
    reaction = flask.request.form.get('reaction', '')
    if reaction not in REACTIONS:
        flask.abort(400)
    if database.get_post(post_id) is None:
        flask.abort(404)
    user_id = auth.get_user()['user_id']
    database.toggle_reaction(post_id, user_id, reaction)
    if flask.request.form.get('ajax') == '1':
        # The page script only replaces this post's reactions
        post = {'post_id': post_id}
        _add_reactions(post, database.get_reaction_counts(post_id).get(post_id, {}),
                       database.get_user_reactions(user_id).get(post_id))
        return flask.render_template('community-board/reactions.html', post=post,
                                     reactions=REACTIONS, is_admin=auth.is_admin())
    return flask.redirect(flask.url_for('community_board', _anchor=f'post-{post_id}'))


def _add_reactions(post, post_counts, my_reaction):
    """Add the user's reaction and the reaction counts to a post for the template."""
    post['my_reaction'] = my_reaction
    post['reactions'] = [
        {'name': name, 'emoji': emoji, 'count': post_counts[name], 'mine': name == my_reaction}
        for name, emoji in REACTIONS.items() if post_counts.get(name)]


def admin_get_post_reactions_list(post_id):
    """List who reacted to a post, for the reactions pop-up."""
    auth.authenticate_admin()
    reactors = database.get_reactors(post_id)
    for reactor in reactors:
        reactor['emoji'] = REACTIONS.get(reactor['reaction'], '')
        reactor['reacted_at'] = reactor['reacted_at'].astimezone(utils.LOCAL_TIMEZONE)
    return flask.render_template('community-board/admin/reactors.html', reactors=reactors)


def admin_save_post(post_id=None):
    """Show the post form, and create or update a post when it is submitted."""
    auth.authenticate_admin()
    post = None
    if post_id is not None:
        post = database.get_post(post_id)
        if post is None:
            flask.abort(404)
    if flask.request.method != 'POST':
        values = {'post_title': post['post_title'], 'body': post['body']} if post else {}
        return _render_post_form(post, values, errors={})

    # Check the form
    post_title = flask.request.form.get('post_title', '').strip()
    body = flask.request.form.get('body', '').strip()
    files = [file for file in flask.request.files.getlist('images') if file.filename]
    remove_images = flask.request.form.getlist('remove_images')
    current_ids = [image['image_id'] for image in post['images']] if post else []
    removed_ids = [image_id for image_id in current_ids if str(image_id) in remove_images]
    kept_count = len(current_ids) - len(removed_ids)
    values = {'post_title': post_title, 'body': body, 'remove_images': remove_images}
    errors = _validate_post(post_title, body, len(files), kept_count)
    if errors:
        return _render_post_form(post, values, errors), 400

    # Upload the new images and save the post. If anything fails, delete the uploads.
    images = []
    old_public_ids = []
    try:
        _check_total_size(files)
        for file in files:
            url, public_id = posters.upload(file, folder='roh/posts')
            images.append({'image_url': url, 'public_id': public_id})
        if post is None:
            post_id = database.add_post(auth.get_user()['user_id'], post_title, body, images)
        else:
            old_public_ids = database.update_post(post_id, post_title, body, images, removed_ids)
    except (posters.ImageValidationError, posters.ImageUploadError,
            database.PostImageLimitError) as error:
        _delete_images(image['public_id'] for image in images)
        status = 502 if isinstance(error, posters.ImageUploadError) else 400
        return _render_post_form(post, values, {'images': str(error)}), status
    except Exception:
        _delete_images(image['public_id'] for image in images)
        raise

    _delete_images(old_public_ids)
    if post is None:
        notifications.new_post(post_id, post_title)
    flask.flash('Post saved.' if post else 'Post published.')
    return flask.redirect(flask.url_for('community_board', _anchor=f'post-{post_id}'))


def _render_post_form(post, values, errors):
    """Render the create/edit form. post is None when creating one."""
    return flask.render_template('community-board/admin/create_post.html', post=post,
                                 values=values, errors=errors)


def _validate_post(post_title, body, new_count, kept_count):
    """Return an error message for each form field that needs fixing.

    new_count and kept_count are the numbers of new images and existing images kept.
    """
    errors = {}
    if not post_title:
        errors['post_title'] = 'Enter a post title.'
    elif len(post_title) > 200:
        errors['post_title'] = 'Post title must be 200 characters or fewer.'
    if not body and new_count + kept_count == 0:
        errors['body'] = 'Include post text, images, or both.'
    elif len(body.replace('\r\n', '\n')) > 4000:
        errors['body'] = 'Post text must be 4,000 characters or fewer.'
    max_images = flask.current_app.config['POST_MAX_IMAGES']
    if new_count and new_count + kept_count > max_images:
        errors['images'] = f'Keep at most {max_images} images per post, including existing images.'
    return errors


def _check_total_size(files):
    """Raise ImageValidationError if the new images are too large."""
    # The total can't be too large with the current limits (5 images x 10 MB = 50 MB),
    # but this keeps the limit in place if those change.
    max_mb = flask.current_app.config['POST_UPLOAD_MAX_MB']
    total_size = sum(posters.check_image_size(file) for file in files)
    if total_size > max_mb * posters.MIB:
        raise posters.ImageValidationError(f'New images must total {max_mb} MB or less per upload.')


def _delete_images(public_ids):
    """Delete images from Cloudinary."""
    for public_id in public_ids:
        posters.delete(public_id)


def admin_delete_post(post_id):
    """Delete a post and its images."""
    auth.authenticate_admin()
    public_ids = database.delete_post(post_id)
    if public_ids is None:
        flask.abort(404)
    _delete_images(public_ids)
    flask.flash('Post deleted.')
    return flask.redirect(flask.url_for('community_board'))
