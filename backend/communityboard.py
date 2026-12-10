import flask

import auth
import checkin
import databasepostgresql as database
import notifications
import posters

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
    auth.authenticate_member()
    notifications.mark_seen_from_query()
    posts = database.get_posts()
    counts = database.get_reaction_counts()
    mine = database.get_user_reactions(auth.get_user()['user_id'])
    is_admin = auth.is_admin()
    for post in posts:
        post['created_at'] = post['created_at'].astimezone(checkin.LOCAL_TIMEZONE)
        if post['edited_at']:
            post['edited_at'] = post['edited_at'].astimezone(checkin.LOCAL_TIMEZONE)
        _add_reactions(post, counts.get(post['post_id'], {}), mine.get(post['post_id']))
    return flask.render_template(
        f"community-board/{'admin' if is_admin else 'member'}/board.html", posts=posts,
        reactions=REACTIONS, is_admin=is_admin)


def react_to_post(post_id):
    auth.authenticate_member()
    reaction = flask.request.form.get('reaction', '')
    if reaction not in REACTIONS:
        flask.abort(400)
    if database.get_post(post_id) is None:
        flask.abort(404)
    user_id = auth.get_user()['user_id']
    database.toggle_reaction(post_id, user_id, reaction)
    if flask.request.form.get('ajax') == '1':
        post = {'post_id': post_id}
        _add_reactions(post, database.get_reaction_counts(post_id).get(post_id, {}),
                       database.get_user_reactions(user_id).get(post_id))
        return flask.render_template('community-board/reactions.html', post=post,
                                     reactions=REACTIONS, is_admin=auth.is_admin())
    return flask.redirect(flask.url_for('community_board', _anchor=f'post-{post_id}'))


def _add_reactions(post, post_counts, my_reaction):
    post['my_reaction'] = my_reaction
    post['reactions'] = [
        {'name': name, 'emoji': emoji, 'count': post_counts[name], 'mine': name == my_reaction}
        for name, emoji in REACTIONS.items() if post_counts.get(name)]


def admin_get_post_reactions_list(post_id):
    auth.authenticate_admin()
    reactors = database.get_reactors(post_id)
    for reactor in reactors:
        reactor['emoji'] = REACTIONS.get(reactor['reaction'], '')
        reactor['reacted_at'] = reactor['reacted_at'].astimezone(checkin.LOCAL_TIMEZONE)
    return flask.render_template('community-board/admin/reactors.html', reactors=reactors)


def admin_save_post(post_id=None):
    auth.authenticate_admin()
    post = database.get_post(post_id) if post_id is not None else None
    if post_id is not None and post is None:
        flask.abort(404)
    if flask.request.method == 'POST':
        post_title = flask.request.form.get('post_title', '').strip()
        body = flask.request.form.get('body', '').strip()
        files = [file for file in flask.request.files.getlist('images') if file.filename]
        removed_ids = flask.request.form.getlist('remove_images')
        existing_images = post['images'] if post else []
        removed_images = [image for image in existing_images if str(image['image_id']) in removed_ids]
        remaining_images = [image for image in existing_images if str(image['image_id']) not in removed_ids]
        values = {'post_title': post_title, 'body': body, 'remove_images': removed_ids}
        errors = _validate_post(post_title, body, files or remaining_images)
        max_images = flask.current_app.config['POST_MAX_IMAGES']
        if files and len(files) + len(remaining_images) > max_images:
            errors['images'] = f'Keep at most {max_images} images per post, including existing images.'
        if errors:
            return flask.render_template('community-board/admin/create_post.html', post=post,
                                         values=values, errors=errors), 400
        images = []
        deleted_ids = []
        try:
            upload_mb = flask.current_app.config['POST_UPLOAD_MAX_MB']
            total_size = sum(posters.check_image_size(file) for file in files)
            # Can't happen with the current limits (5 images x 10 MB = 50 MB),
            # but keeps the total limit in place if those limits change
            if total_size > upload_mb * posters.MIB:
                raise posters.ImageValidationError(f'New images must total {upload_mb} MB or less per upload.')
            for file in files:
                url, public_id = posters.upload(file, folder='roh/posts')
                images.append({'image_url': url, 'public_id': public_id})
            if post is None:
                post_id = database.add_post(auth.get_user()['user_id'], post_title, body, images)
                notifications.new_post(post_id, post_title)
            else:
                deleted_ids = database.update_post(post_id, post_title, body, images,
                    [image['image_id'] for image in removed_images])
        except Exception as error:
            for image in images:
                posters.delete(image['public_id'])
            if isinstance(error, (posters.ImageValidationError, posters.ImageUploadError,
                                  database.PostImageLimitError)):
                status = 502 if isinstance(error, posters.ImageUploadError) else 400
                return flask.render_template('community-board/admin/create_post.html', post=post,
                                             values=values, errors={'images': str(error)}), status
            raise
        for public_id in deleted_ids:
            posters.delete(public_id)
        flask.flash('Post saved.' if post else 'Post published.')
        return flask.redirect(flask.url_for('community_board', _anchor=f'post-{post_id}'))
    values = {'post_title': post['post_title'], 'body': post['body']} if post else {}
    return flask.render_template('community-board/admin/create_post.html', post=post,
                                 values=values, errors={})


def _validate_post(post_title, body, has_images):
    errors = {}
    if not post_title:
        errors['post_title'] = 'Enter a post title.'
    if not (body or has_images):
        errors['body'] = 'Include post text, images, or both.'
    elif len(body.replace('\r\n', '\n')) > 4000:
        errors['body'] = 'Post text must be 4,000 characters or fewer.'
    return errors


def admin_delete_post(post_id):
    auth.authenticate_admin()
    public_ids = database.delete_post(post_id)
    if public_ids is None:
        flask.abort(404)
    for public_id in public_ids:
        posters.delete(public_id)
    flask.flash('Post deleted.')
    return flask.redirect(flask.url_for('community_board'))
