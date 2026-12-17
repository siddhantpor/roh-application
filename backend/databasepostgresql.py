"""PostgreSQL queries for accounts, events, RSVPs, and attendance."""

import atexit
import datetime
from flask import current_app
import psycopg
import psycopg_pool


def init_app(app):
    pool = psycopg_pool.ConnectionPool(
        app.config["DATABASE_URL"],
        open=False,
        min_size=1,  # keep one connection ready and open more when busy
        max_size=4,
        check=psycopg_pool.ConnectionPool.check_connection,  # replace dropped connections
        timeout=10,  # seconds to wait for a connection before giving up
    )
    app.extensions["database_pool"] = pool
    atexit.register(pool.close)


def _get_pool():
    pool = current_app.extensions["database_pool"]
    if pool.closed:
        pool.open()
    return pool


# -----------------------------------------------------------------------
# Events
# -----------------------------------------------------------------------


# Only each member's latest RSVP counts as attending.
_EVENT_QUERY = """
    SELECT e.event_id, e.event_date, e.event_starttime,
           e.event_endtime, e.event_title, e.event_descrip,
           e.event_locat, e.graphic_link, e.checkin_code,
           e.checkout_code, e.graphic_public_id,
           (SELECT COUNT(*) FROM
               (SELECT DISTINCT ON (user_id) user_id, accepted FROM rsvps
                WHERE event_id = e.event_id ORDER BY user_id, time DESC) latest
             JOIN accounts a ON a.user_id = latest.user_id
             WHERE latest.accepted = true AND a.approved = true
               AND a.is_admin IS NOT TRUE),
           e.event_lat, e.event_lng, e.cert_descrip
    FROM events e
"""


def get_event(event_id):
    """Return one event, or None."""
    with _get_pool().connection() as connection:
        row = connection.execute(
            _EVENT_QUERY + "WHERE e.event_id = %s", [event_id]
        ).fetchone()
    return None if row is None else _event_from_row(row)


def get_events(start_date=None, end_date=None):
    """Return events in date order. A date of None means no limit."""
    with _get_pool().connection() as connection:
        rows = connection.execute(
            _EVENT_QUERY
            + """
            WHERE (%s::date IS NULL OR e.event_date >= %s)
              AND (%s::date IS NULL OR e.event_date <= %s)
            ORDER BY e.event_date, e.event_starttime
            """,
            [start_date, start_date, end_date, end_date],
        ).fetchall()
    return [_event_from_row(row) for row in rows]


def _event_from_row(row):
    """Turn a row from _EVENT_QUERY into a dictionary."""
    return {
        "event_id": row[0],
        "event_date": _date_text(row[1]),
        "start_time": _time_text(row[2]),
        "end_time": _time_text(row[3]),
        "event_title": row[4],
        "event_descrip": row[5],
        "event_locat": row[6],
        "graphic_link": row[7],
        "checkin_code": row[8],
        "checkout_code": row[9],
        "graphic_public_id": row[10],
        "attending": row[11],
        "event_lat": row[12],
        "event_lng": row[13],
        "cert_description": row[14],
    }


def add_event(
    event_date,
    start_time,
    end_time,
    event_title,
    event_descrip,
    cert_descrip,
    event_locat,
    graphic_link=None,
    graphic_public_id=None,
    event_lat=None,
    event_lng=None,
):
    with _get_pool().connection() as connection:
        return connection.execute(
            """
            INSERT INTO events (event_date, event_starttime, event_endtime, event_title,
                                event_descrip, cert_descrip, event_locat, graphic_link, graphic_public_id,
                                event_lat, event_lng)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING event_id
        """,
            [
                event_date,
                start_time,
                end_time,
                event_title,
                event_descrip,
                cert_descrip,
                event_locat,
                graphic_link,
                graphic_public_id,
                event_lat,
                event_lng,
            ],
        ).fetchone()[0]


def update_event(
    event_id,
    event_date,
    start_time,
    end_time,
    event_title,
    event_descrip,
    cert_descrip,
    event_locat,
    graphic_link,
    graphic_public_id,
    event_lat=None,
    event_lng=None,
):
    with _get_pool().connection() as connection:
        connection.execute(
            """
            UPDATE events SET event_date = %s, event_starttime = %s, event_endtime = %s,
                event_title = %s, event_descrip = %s, cert_descrip = %s, event_locat = %s,
                graphic_link = %s, graphic_public_id = %s,
                event_lat = %s, event_lng = %s WHERE event_id = %s
        """,
            [
                event_date,
                start_time,
                end_time,
                event_title,
                event_descrip,
                cert_descrip,
                event_locat,
                graphic_link,
                graphic_public_id,
                event_lat,
                event_lng,
                event_id,
            ],
        )


def set_event_codes(event_id, checkin_code, checkout_code):
    with _get_pool().connection() as connection:
        cursor = connection.execute(
            """
            UPDATE events
            SET checkin_code = %s, checkout_code = %s
            WHERE event_id = %s
            """,
            [checkin_code, checkout_code, event_id],
        )
        return cursor.rowcount == 1


# -----------------------------------------------------------------------
# RSVPs
# -----------------------------------------------------------------------


def get_rsvp(user_id, event_id):
    """Return the member's latest answer (True or False), or None if they haven't answered."""
    with _get_pool().connection() as connection:
        row = connection.execute(
            """
            SELECT accepted FROM rsvps
            WHERE user_id = %s AND event_id = %s
            ORDER BY time DESC LIMIT 1
            """,
            [user_id, event_id],
        ).fetchone()
    if row is None:
        return None
    return row[0] is True


def get_rsvps_for_user(user_id):
    """Return {event_id: True or False}, using the member's latest answer for each event."""
    with _get_pool().connection() as connection:
        rows = connection.execute(
            """
            SELECT DISTINCT ON (event_id) event_id, accepted FROM rsvps
            WHERE user_id = %s ORDER BY event_id, time DESC
            """,
            [user_id],
        ).fetchall()
    return {row[0]: row[1] is True for row in rows}


def add_rsvp(user_id, event_id, accepted, time):
    with _get_pool().connection() as connection:
        connection.execute(
            """
            INSERT INTO rsvps (user_id, event_id, time, accepted)
            VALUES (%s, %s, %s, %s)
            """,
            [user_id, event_id, time, accepted],
        )


def clear_rsvp(user_id, event_id):
    """Delete all of the member's answers for an event, so they are pending again."""
    with _get_pool().connection() as connection:
        connection.execute(
            "DELETE FROM rsvps WHERE user_id = %s AND event_id = %s",
            [user_id, event_id],
        )


def get_event_rsvps(event_id):
    """Return every volunteer with their latest answer, or No Response if they haven't answered."""
    with _get_pool().connection() as connection:
        rows = connection.execute(
            """
            SELECT a.user_id, a.display_name, latest.accepted
            FROM accounts a
            LEFT JOIN (SELECT DISTINCT ON (user_id) user_id, accepted FROM rsvps
                       WHERE event_id = %s ORDER BY user_id, time DESC) latest
                ON latest.user_id = a.user_id
            WHERE a.approved = true AND a.is_admin IS NOT TRUE
            ORDER BY a.display_name
            """,
            [event_id],
        ).fetchall()
    statuses = {True: "Attending", False: "Not Attending", None: "No Response"}
    return [
        {"user_id": row[0], "name": row[1], "status": statuses[row[2]]} for row in rows
    ]


# -----------------------------------------------------------------------
# Check-ins and check-outs: rows in `attendance`, is_checkin true/false
# -----------------------------------------------------------------------


def get_checkin(user_id, event_id):
    """Return the member's check-in for one event, or None."""
    with _get_pool().connection() as connection:
        row = connection.execute(
            """
            SELECT time, approved FROM attendance
            WHERE user_id = %s AND event_id = %s AND is_checkin = true
            """,
            [user_id, event_id],
        ).fetchone()
    if row is None:
        return None
    return {"time": _timestamp_text(row[0]), "approved": row[1] is True}


def get_attendance_for_user(user_id):
    """Return {event_id: {"checkin_time", "checkout_time", "approved"}} for one member.

    A time that hasn't been recorded is left out.
    """
    with _get_pool().connection() as connection:
        rows = connection.execute(
            "SELECT event_id, is_checkin, time, approved FROM attendance WHERE user_id = %s",
            [user_id],
        ).fetchall()
    attendance = {}
    for event_id, is_checkin, time, approved in rows:
        record = attendance.setdefault(event_id, {"approved": True})
        record["checkin_time" if is_checkin else "checkout_time"] = _timestamp_text(time)
        # Approved only if every row is
        record["approved"] = record["approved"] and approved
    return attendance


def add_checkin(user_id, event_id, time):
    return _add_record(True, user_id, event_id, time)


def add_checkout(user_id, event_id, time):
    return _add_record(False, user_id, event_id, time)


def _add_record(is_checkin, user_id, event_id, time):
    """Save a check-in or check-out. Returns False if there already is one."""
    try:
        with _get_pool().connection() as connection:
            connection.execute(
                """
                INSERT INTO attendance
                    (user_id, event_id, time, approved, is_checkin)
                VALUES (%s, %s, %s, false, %s)
                """,
                [user_id, event_id, time, is_checkin],
            )
    except psycopg.errors.UniqueViolation:
        return False
    return True


# -----------------------------------------------------------------------
# Admin review
# -----------------------------------------------------------------------


def get_attendance(event_id):
    """Return everyone who checked in to an event, with their check-out if any."""
    with _get_pool().connection() as connection:
        # Check-in rows LEFT JOINed to their check-out row, so a
        # member who never checked out still appears.
        rows = connection.execute(
            """
            SELECT a.user_id, a.display_name,
                   c.time, c.approved, o.time, o.approved
            FROM attendance c
            JOIN accounts a ON a.user_id = c.user_id
            LEFT JOIN attendance o
                ON o.user_id = c.user_id AND o.event_id = c.event_id
               AND o.is_checkin = false
            WHERE c.event_id = %s AND c.is_checkin = true
            ORDER BY a.display_name
            """,
            [event_id],
        ).fetchall()
    return [
        {
            "user_id": row[0],
            "display_name": row[1],
            "checkin_time": _timestamp_text(row[2]),
            "checkin_approved": row[3] is True,
            "checkout_time": _timestamp_text(row[4]),
            "checkout_approved": row[5] is True,
            "hours": hours_between(_timestamp_text(row[2]), _timestamp_text(row[4])),
        }
        for row in rows
    ]


def get_pending_hours_event_ids():
    """Return the IDs of events with a missing check-out or unapproved hours."""
    with _get_pool().connection() as connection:
        rows = connection.execute("""
            SELECT DISTINCT c.event_id
            FROM attendance c
            LEFT JOIN attendance o
                ON o.user_id = c.user_id AND o.event_id = c.event_id
               AND o.is_checkin = false
            WHERE c.is_checkin = true
              AND (c.approved IS NOT TRUE OR o.approved IS NOT TRUE)
            """).fetchall()
    return {row[0] for row in rows}


def get_admin_hours(start_date=None, end_date=None, user_id=None):
    """Return volunteers' attendance, newest event first. None means no filter."""
    with _get_pool().connection() as connection:
        rows = connection.execute(
            """
            SELECT a.user_id, a.display_name, a.email, c.event_id,
                   c.time, c.approved, o.time, o.approved,
                   e.event_title, e.event_date, e.event_starttime, e.event_endtime
            FROM attendance c
            JOIN accounts a ON a.user_id = c.user_id
            JOIN events e ON e.event_id = c.event_id
            LEFT JOIN attendance o
                ON o.user_id = c.user_id AND o.event_id = c.event_id
               AND o.is_checkin = false
            WHERE c.is_checkin = true AND a.is_admin IS NOT TRUE
              AND (%s::date IS NULL OR e.event_date >= %s)
              AND (%s::date IS NULL OR e.event_date <= %s)
              AND (%s::integer IS NULL OR a.user_id = %s)
            ORDER BY e.event_date DESC, e.event_starttime DESC
            """,
            [start_date, start_date, end_date, end_date, user_id, user_id],
        ).fetchall()
    return [
        {
            "user_id": row[0],
            "display_name": row[1],
            "email": row[2],
            "event_id": row[3],
            "checkin_time": _timestamp_text(row[4]),
            "checkout_time": _timestamp_text(row[6]),
            "event_title": row[8],
            "event_date": _date_text(row[9]),
            "start_time": _time_text(row[10]),
            "end_time": _time_text(row[11]),
            "approved": row[5] is True and row[7] is True,
            "hours": hours_between(_timestamp_text(row[4]), _timestamp_text(row[6])),
        }
        for row in rows
    ]


def update_attendance(user_id, event_id, checkin_time, checkout_time, approved):
    """Replace both rows in one transaction. A time of None means no row."""
    with _get_pool().connection() as connection:
        connection.execute(
            """
            DELETE FROM attendance
            WHERE user_id = %s AND event_id = %s
            """,
            [user_id, event_id],
        )
        for is_checkin, time in [(True, checkin_time), (False, checkout_time)]:
            if time is not None:
                connection.execute(
                    """
                    INSERT INTO attendance
                        (user_id, event_id, time, approved, is_checkin)
                    VALUES (%s, %s, %s, %s, %s)
                    """,
                    [user_id, event_id, time, approved, is_checkin],
                )


# -----------------------------------------------------------------------
# Hours (approved check-in + check-out pairs only)
# -----------------------------------------------------------------------


def get_hours(user_id, start_date, end_date):
    """Return a member's approved hours for events in a date range."""
    with _get_pool().connection() as connection:
        rows = connection.execute(
            """
            SELECT e.event_id, e.event_title, e.event_date, e.cert_descrip, c.time, o.time
            FROM attendance c
            JOIN attendance o
                ON o.user_id = c.user_id AND o.event_id = c.event_id
               AND o.is_checkin = false
            JOIN events e ON e.event_id = c.event_id
            WHERE c.user_id = %s AND c.is_checkin = true
              AND c.approved = true AND o.approved = true
              AND e.event_date BETWEEN %s AND %s
            ORDER BY e.event_date
            """,
            [user_id, start_date, end_date],
        ).fetchall()
    return [
        {
            "event_id": row[0],
            "event_title": row[1],
            "event_date": _date_text(row[2]),
            "hours": hours_between(_timestamp_text(row[4]), _timestamp_text(row[5])),
            "cert_description": row[3],
        }
        for row in rows
    ]


# -----------------------------------------------------------------------
# Conversions: PostgreSQL gives date/time/datetime objects.
# Routes and templates use ISO strings.
# -----------------------------------------------------------------------


def _date_text(d):
    return None if d is None else d.isoformat()


def _time_text(t):
    return None if t is None else t.strftime("%H:%M")


def _timestamp_text(ts):
    return None if ts is None else ts.replace(microsecond=0).isoformat()


def hours_between(checkin_time, checkout_time):
    """Return the hours between two ISO times, or None if either is missing or out of order."""
    if checkin_time is None or checkout_time is None:
        return None
    seconds = (
        datetime.datetime.fromisoformat(checkout_time)
        - datetime.datetime.fromisoformat(checkin_time)
    ).total_seconds()
    if seconds < 0:
        return None
    return round(seconds / 3600, 2)


# -----------------------------------------------------------------------
# Accounts
# -----------------------------------------------------------------------


def get_account(user_id):
    with _get_pool().connection() as connection:
        row = connection.execute(
            """
            SELECT user_id, username, email, display_name, is_admin, auth0_sub, approved, pending,
                   phone
            FROM accounts WHERE user_id = %s
        """,
            [user_id],
        ).fetchone()
    if row is None:
        return None
    return {
        "user_id": row[0],
        "username": row[1],
        "email": row[2],
        "display_name": row[3],
        "is_admin": bool(row[4]),
        "auth0_sub": row[5],
        "approved": bool(row[6]),
        "pending": bool(row[7]),
        "phone": row[8],
    }


def set_display_name(user_id, display_name):
    with _get_pool().connection() as connection:
        connection.execute(
            "UPDATE accounts SET display_name = %s WHERE user_id = %s",
            [display_name, user_id],
        )


def update_profile(user_id, display_name, phone):
    with _get_pool().connection() as connection:
        connection.execute(
            "UPDATE accounts SET display_name = %s, phone = %s WHERE user_id = %s",
            [display_name, phone, user_id],
        )


def link_auth0_user(subject, email, bootstrap_admin=False):
    """Return the account for an Auth0 login, linking or creating it the first time."""
    with _get_pool().connection() as connection:
        row = connection.execute(
            "SELECT user_id FROM accounts WHERE auth0_sub = %s", [subject]
        ).fetchone()
        if row:
            user_id = row[0]
        else:
            matches = connection.execute(
                "SELECT user_id, auth0_sub FROM accounts WHERE lower(email) = %s",
                [email],
            ).fetchall()
            if len(matches) > 1 or (matches and matches[0][1] is not None):
                raise ValueError("Email is ambiguous or already linked")
            if matches:
                user_id = matches[0][0]
                connection.execute(
                    """
                    UPDATE accounts SET auth0_sub = %s,
                        is_admin = CASE WHEN %s THEN %s ELSE is_admin END
                    WHERE user_id = %s AND auth0_sub IS NULL
                """,
                    [subject, bootstrap_admin, True, user_id],
                )
            else:
                user_id = connection.execute(
                    """
                    INSERT INTO accounts (username, password, email, display_name, is_admin,
                                          approved, pending, auth0_sub)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING user_id
                """,
                    [
                        subject,
                        "",
                        email,
                        "",
                        bootstrap_admin,
                        bootstrap_admin,
                        not bootstrap_admin,
                        subject,
                    ],
                ).fetchone()[0]
    return get_account(user_id)


def set_admin(email, enabled):
    """Grant or revoke admin access. Returns False unless exactly one linked account matches."""
    with _get_pool().connection() as connection:
        matches = connection.execute(
            "SELECT user_id FROM accounts WHERE lower(email) = %s AND auth0_sub IS NOT NULL",
            [email],
        ).fetchall()
        if len(matches) != 1:
            return False
        if enabled:
            # an admin is approved and not waiting, so clear those too. before this,
            # set-admin left pending = true behind and the account counted as waiting.
            connection.execute(
                "UPDATE accounts SET is_admin = true, approved = true, pending = false WHERE user_id = %s",
                [matches[0][0]],
            )
        else:
            connection.execute(
                "UPDATE accounts SET is_admin = false WHERE user_id = %s",
                [matches[0][0]],
            )
    return True


def get_members():
    with _get_pool().connection() as connection:
        rows = connection.execute("""
            SELECT user_id, display_name, email, is_admin, approved, pending, auth0_sub, phone
            FROM accounts ORDER BY pending DESC, display_name
        """).fetchall()
    return [
        {
            "user_id": row[0],
            "name": row[1],
            "email": row[2],
            "is_admin": bool(row[3]),
            "approved": bool(row[4]),
            "pending": bool(row[5]),
            "auth0_sub": row[6],
            "phone": row[7],
        }
        for row in rows
    ]


def set_membership(user_id, approved):
    """Approve or remove a volunteer, keeping their history. Returns False for admins."""
    with _get_pool().connection() as connection:
        cursor = connection.execute(
            """
            UPDATE accounts SET approved = %s, pending = %s
            WHERE user_id = %s AND COALESCE(is_admin, FALSE) = FALSE
              AND auth0_sub IS NOT NULL
        """,
            [approved, False, user_id],
        )
        return cursor.rowcount == 1


def promote_member(user_id):
    """Make an approved volunteer an admin. Returns False if they aren't eligible."""
    with _get_pool().connection() as connection:
        cursor = connection.execute(
            """
            UPDATE accounts SET is_admin = TRUE
            WHERE user_id = %s AND is_admin IS NOT TRUE
              AND approved IS TRUE AND auth0_sub IS NOT NULL
        """,
            [user_id],
        )
        return cursor.rowcount == 1


# -----------------------------------------------------------------------
# Community board
# -----------------------------------------------------------------------


def get_posts():
    with _get_pool().connection() as connection:
        rows = connection.execute("""
            SELECT p.post_id, p.post_title, p.body, p.created_at, p.edited_at, a.display_name
            FROM posts p JOIN accounts a ON a.user_id = p.author_id
            ORDER BY p.created_at DESC
        """).fetchall()
        images = _get_post_images(connection)
    return [
        {
            "post_id": row[0],
            "post_title": row[1],
            "body": row[2],
            "created_at": row[3],
            "edited_at": row[4],
            "author": row[5],
            "images": images.get(row[0], []),
        }
        for row in rows
    ]


def get_post(post_id):
    with _get_pool().connection() as connection:
        row = connection.execute(
            "SELECT post_id, post_title, body FROM posts WHERE post_id = %s", [post_id]
        ).fetchone()
        if row is None:
            return None
        images = _get_post_images(connection, post_id)
    return {
        "post_id": row[0],
        "post_title": row[1],
        "body": row[2],
        "images": images.get(post_id, []),
    }


def _get_post_images(connection, post_id=None):
    """Return {post_id: [images in order]}, for one post or all of them."""
    query = "SELECT image_id, post_id, image_url, public_id, position FROM post_images"
    parameters = []
    if post_id is not None:
        query += " WHERE post_id = %s"
        parameters.append(post_id)
    rows = connection.execute(
        query + " ORDER BY post_id, position", parameters
    ).fetchall()
    images = {}
    for image_id, image_post_id, image_url, public_id, position in rows:
        images.setdefault(image_post_id, []).append(
            {
                "image_id": image_id,
                "image_url": image_url,
                "public_id": public_id,
                "position": position,
            }
        )
    return images


class PostImageLimitError(ValueError):
    """Raised when a post would have too many images."""


def update_post(post_id, post_title, body, images=(), removed_image_ids=()):
    """Save a post and its image changes. Returns the Cloudinary IDs of removed images."""
    with _get_pool().connection() as connection:
        connection.execute(
            """
            UPDATE posts SET post_title = %s, body = %s, edited_at = now()
            WHERE post_id = %s AND ((post_title, body) IS DISTINCT FROM (%s, %s) OR %s)
        """,
            [post_title, body, post_id, post_title, body, bool(images or removed_image_ids)],
        )
        removed = []
        if removed_image_ids:
            removed = connection.execute(
                """
                DELETE FROM post_images WHERE post_id = %s AND image_id = ANY(%s)
                RETURNING public_id
                """,
                [post_id, list(removed_image_ids)],
            ).fetchall()
        if images:
            image_count, position = connection.execute(
                "SELECT COUNT(*), COALESCE(MAX(position), -1) + 1 FROM post_images WHERE post_id = %s",
                [post_id],
            ).fetchone()
            max_images = current_app.config["POST_MAX_IMAGES"]
            if image_count + len(images) > max_images:
                raise PostImageLimitError(f"This post now has too many images. Reopen it and keep at most {max_images}.")
            _add_post_images(connection, post_id, images, position)
    return [row[0] for row in removed]


def add_post(author_id, post_title, body, images=()):
    """Save a post and its images in one transaction. Returns the new post's ID."""
    with _get_pool().connection() as connection:
        post_id = connection.execute(
            "INSERT INTO posts (author_id, post_title, body) VALUES (%s, %s, %s) RETURNING post_id",
            [author_id, post_title, body],
        ).fetchone()[0]
        _add_post_images(connection, post_id, images)
    return post_id


def _add_post_images(connection, post_id, images, first_position=0):
    """Save images in order, starting at first_position."""
    for position, image in enumerate(images, first_position):
        connection.execute(
            """
            INSERT INTO post_images (post_id, image_url, public_id, position)
            VALUES (%s, %s, %s, %s)
            """,
            [post_id, image["image_url"], image["public_id"], position],
        )


def delete_post(post_id):
    """Delete a post. Returns its images' Cloudinary IDs, or None if it doesn't exist."""
    with _get_pool().connection() as connection:
        connection.execute("DELETE FROM post_reactions WHERE post_id = %s", [post_id])
        images = connection.execute(
            "DELETE FROM post_images WHERE post_id = %s RETURNING public_id", [post_id]
        ).fetchall()
        deleted = connection.execute("DELETE FROM posts WHERE post_id = %s", [post_id]).rowcount
    if not deleted:
        return None
    return [row[0] for row in images]


def get_reaction_counts(post_id=None):
    """Return {post_id: {reaction: count}}, for one post or all of them."""
    with _get_pool().connection() as connection:
        if post_id is None:
            rows = connection.execute("""
                SELECT post_id, reaction, COUNT(*) FROM post_reactions
                GROUP BY post_id, reaction
            """).fetchall()
        else:
            rows = connection.execute(
                """
                SELECT post_id, reaction, COUNT(*) FROM post_reactions
                WHERE post_id = %s GROUP BY post_id, reaction
            """,
                [post_id],
            ).fetchall()
    counts = {}
    for post_id, reaction, count in rows:
        counts.setdefault(post_id, {})[reaction] = count
    return counts


def get_user_reactions(user_id):
    """Return {post_id: reaction} for one member."""
    with _get_pool().connection() as connection:
        rows = connection.execute(
            "SELECT post_id, reaction FROM post_reactions WHERE user_id = %s", [user_id]
        ).fetchall()
    return dict(rows)


def get_reactors(post_id):
    with _get_pool().connection() as connection:
        rows = connection.execute(
            """
            SELECT COALESCE(a.display_name, a.email), r.reaction, r.reacted_at
            FROM post_reactions r JOIN accounts a ON a.user_id = r.user_id
            WHERE r.post_id = %s ORDER BY r.reacted_at
        """,
            [post_id],
        ).fetchall()
    return [{"name": row[0], "reaction": row[1], "reacted_at": row[2]} for row in rows]


def toggle_reaction(post_id, user_id, reaction):
    """Add or change a member's reaction, or remove it if they picked the same one."""
    with _get_pool().connection() as connection:
        removed = connection.execute(
            """
            DELETE FROM post_reactions
            WHERE post_id = %s AND user_id = %s AND reaction = %s
        """,
            [post_id, user_id, reaction],
        ).rowcount
        if not removed:
            connection.execute(
                """
                INSERT INTO post_reactions (post_id, user_id, reaction) VALUES (%s, %s, %s)
                ON CONFLICT (post_id, user_id)
                DO UPDATE SET reaction = EXCLUDED.reaction, reacted_at = now()
            """,
                [post_id, user_id, reaction],
            )


# -----------------------------------------------------------------------
# Notifications
# -----------------------------------------------------------------------


# --- A. the notifications table ---

def add_notifications(user_ids, kind, title, body='', link='', event_id=None, post_id=None):
    """Write the same notification for every user in user_ids. Returns rows written."""
    user_ids = list(dict.fromkeys(user_ids))   # drop duplicates, keep order
    if not user_ids:
        return 0
    with _get_pool().connection() as connection:
        connection.cursor().executemany(
            """
            INSERT INTO notifications (user_id, kind, title, body, link, event_id, post_id)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            """,
            [[user_id, kind, title, body, link, event_id, post_id] for user_id in user_ids],
        )
    return len(user_ids)


def get_notifications(user_id, limit=50):
    """Newest first, for the /notifications page."""
    with _get_pool().connection() as connection:
        rows = connection.execute(
            """
            SELECT notification_id, kind, title, body, link, created_at, read_at,
                   (kind = 'new_post' AND post_id IS NULL) AS deleted
            FROM notifications WHERE user_id = %s
            ORDER BY created_at DESC, notification_id DESC LIMIT %s
            """,
            [user_id, limit],
        ).fetchall()
    return [
        {
            "notification_id": row[0],
            "kind": row[1],
            "title": row[2],
            "body": row[3],
            "link": "" if row[7] else row[4],   # a deleted post has nowhere to go
            "created_at": row[5],
            "unread": row[6] is None,
            "deleted": row[7],
        }
        for row in rows
    ]


def count_unread_notifications(user_id):
    """For the badge on the bell. Runs on every page, hence the partial index."""
    with _get_pool().connection() as connection:
        row = connection.execute(
            """
            SELECT COUNT(*) FROM notifications
            WHERE user_id = %s AND read_at IS NULL AND NOT (kind = 'new_post' AND post_id IS NULL)
            """,
            [user_id],
        ).fetchone()
    return row[0]


def get_unread_by_kind(user_id):
    """For the strip on the events page: {kind: [{'title', 'link'}, ...]}, oldest first."""
    with _get_pool().connection() as connection:
        rows = connection.execute(
            """
            SELECT kind, title, link FROM notifications
            WHERE user_id = %s AND read_at IS NULL AND NOT (kind = 'new_post' AND post_id IS NULL)
            ORDER BY created_at, notification_id
            """,
            [user_id],
        ).fetchall()
    by_kind = {}
    for kind, title, link in rows:
        by_kind.setdefault(kind, []).append({"title": title, "link": link})
    return by_kind


def mark_notifications_read(user_id, kinds=None):
    """kinds=None marks everything; kinds=['new_event'] marks just that kind."""
    with _get_pool().connection() as connection:
        if kinds is None:
            connection.execute(
                "UPDATE notifications SET read_at = now() WHERE user_id = %s AND read_at IS NULL",
                [user_id],
            )
        else:
            connection.execute(
                """
                UPDATE notifications SET read_at = now()
                WHERE user_id = %s AND read_at IS NULL AND kind = ANY(%s)
                """,
                [user_id, list(kinds)],
            )


# --- B. live counts for the admin strip (no table, just the current state) ---


def get_pending_account_names():
    with _get_pool().connection() as connection:
        rows = connection.execute(
            """
            SELECT COALESCE(display_name, email) FROM accounts
            WHERE pending = true AND is_admin IS NOT TRUE AND approved IS NOT TRUE
              AND auth0_sub IS NOT NULL
            ORDER BY user_id DESC
            """
        ).fetchall()
    return [row[0] for row in rows]


def get_checkouts_to_review():
    """Members who have checked out but whose hours aren't fully approved yet.
    Same join as get_pending_hours_event_ids, but per person."""
    with _get_pool().connection() as connection:
        rows = connection.execute(
            """
            SELECT COALESCE(a.display_name, a.email), e.event_title
            FROM attendance c
            JOIN attendance o ON o.user_id = c.user_id AND o.event_id = c.event_id
                              AND o.is_checkin = false
            JOIN accounts a ON a.user_id = c.user_id
            JOIN events e ON e.event_id = c.event_id
            WHERE c.is_checkin = true
              AND (c.approved IS NOT TRUE OR o.approved IS NOT TRUE)
            ORDER BY o.time DESC
            """
        ).fetchall()
    return [{"name": row[0], "event_title": row[1]} for row in rows]


# --- C. who gets a notification ---


def get_admin_ids():
    with _get_pool().connection() as connection:
        rows = connection.execute(
            "SELECT user_id FROM accounts WHERE is_admin = true AND auth0_sub IS NOT NULL"
        ).fetchall()
    return [row[0] for row in rows]


def get_approved_member_ids():
    with _get_pool().connection() as connection:
        rows = connection.execute(
            """
            SELECT user_id FROM accounts
            WHERE approved = true AND is_admin IS NOT TRUE AND auth0_sub IS NOT NULL
            """
        ).fetchall()
    return [row[0] for row in rows]


def get_rsvped_user_ids(event_id):
    """Approved members whose latest RSVP click for this event was yes.
    Same DISTINCT ON trick as the attending count in get_event."""
    with _get_pool().connection() as connection:
        rows = connection.execute(
            """
            SELECT latest.user_id FROM
                (SELECT DISTINCT ON (user_id) user_id, accepted FROM rsvps
                 WHERE event_id = %s ORDER BY user_id, time DESC) latest
            JOIN accounts a ON a.user_id = latest.user_id
            WHERE latest.accepted = true AND a.approved = true
            """,
            [event_id],
        ).fetchall()
    return [row[0] for row in rows]


# -----------------------------------------------------------------------
# Email notifications (emails.py). Checkbox columns live on accounts; the
# admin on/off switch is one row in `settings`; reminders_sent and
# task_runs remember what has already gone out.
# -----------------------------------------------------------------------

MEMBER_FLAGS = ("notify_new_event", "notify_rsvp", "notify_changes", "notify_reminder")
# admin-only. the weekly digest is always on for admins, no flag.
ADMIN_FLAGS = ("notify_admin_signup", "notify_admin_hours")


def get_setting(key, default=None):
    with _get_pool().connection() as connection:
        row = connection.execute(
            "SELECT value FROM settings WHERE key = %s", [key]
        ).fetchone()
    return default if row is None else row[0]


def set_setting(key, value):
    with _get_pool().connection() as connection:
        connection.execute(
            """
            INSERT INTO settings (key, value) VALUES (%s, %s)
            ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
            """,
            [key, value],
        )


def get_notify_prefs(user_id):
    """{flag: bool} for every member and admin flag. {} if no such account."""
    with _get_pool().connection() as connection:
        row = connection.execute(
            """
            SELECT notify_new_event, notify_rsvp, notify_changes, notify_reminder,
                   notify_admin_signup, notify_admin_hours
            FROM accounts WHERE user_id = %s
            """,
            [user_id],
        ).fetchone()
    if row is None:
        return {}
    return {flag: bool(row[i]) for i, flag in enumerate(MEMBER_FLAGS + ADMIN_FLAGS)}


def set_notify_prefs(user_id, flags):
    """flags is {flag: bool}. Member flags are always written (missing = off).
    Admin flags are written only if any are present, and only on an admin row."""
    with _get_pool().connection() as connection:
        connection.execute(
            """
            UPDATE accounts SET notify_new_event = %s, notify_rsvp = %s,
                   notify_changes = %s, notify_reminder = %s
            WHERE user_id = %s
            """,
            [bool(flags.get(f)) for f in MEMBER_FLAGS] + [user_id],
        )
        if any(f in flags for f in ADMIN_FLAGS):
            connection.execute(
                """
                UPDATE accounts SET notify_admin_signup = %s, notify_admin_hours = %s
                WHERE user_id = %s AND is_admin = TRUE
                """,
                [bool(flags.get(f)) for f in ADMIN_FLAGS] + [user_id],
            )


def _recipients(rows):
    return [{"user_id": row[0], "name": row[1] or row[2], "email": row[2]} for row in rows]


def get_members_to_notify(flag):
    """Approved volunteers (not admins) with this flag on and an email."""
    if flag not in MEMBER_FLAGS:
        raise ValueError(flag)
    with _get_pool().connection() as connection:
        rows = connection.execute(
            f"""
            SELECT user_id, display_name, email FROM accounts
            WHERE approved = TRUE AND COALESCE(is_admin, FALSE) = FALSE
              AND {flag} = TRUE AND email IS NOT NULL
            """
        ).fetchall()
    return _recipients(rows)


def get_rsvped_to_notify(event_id, flag):
    """People whose latest RSVP to this event is yes, with this flag on."""
    if flag not in MEMBER_FLAGS:
        raise ValueError(flag)
    with _get_pool().connection() as connection:
        rows = connection.execute(
            f"""
            SELECT a.user_id, a.display_name, a.email
            FROM (SELECT DISTINCT ON (user_id) user_id, accepted FROM rsvps
                  WHERE event_id = %s ORDER BY user_id, time DESC) latest
            JOIN accounts a ON a.user_id = latest.user_id
            WHERE latest.accepted = TRUE AND a.approved = TRUE
              AND COALESCE(a.is_admin, FALSE) = FALSE AND a.{flag} = TRUE
              AND a.email IS NOT NULL
            """,
            [event_id],
        ).fetchall()
    return _recipients(rows)


def get_admins_to_notify(flag=None):
    """Admins with an email. flag None means all of them (used for the digest)."""
    if flag is not None and flag not in ADMIN_FLAGS:
        raise ValueError(flag)
    extra = f"AND {flag} = TRUE" if flag else ""
    with _get_pool().connection() as connection:
        rows = connection.execute(
            f"""
            SELECT user_id, display_name, email FROM accounts
            WHERE is_admin = TRUE AND email IS NOT NULL {extra}
            """
        ).fetchall()
    return _recipients(rows)


def get_reminders_due(start, end):
    """RSVP'd-yes events starting between start and end (local naive datetimes)
    for people who haven't been reminded about that event yet."""
    with _get_pool().connection() as connection:
        rows = connection.execute(
            """
            SELECT a.user_id, a.display_name, a.email,
                   e.event_id, e.event_title, e.event_date, e.event_starttime, e.event_locat
            FROM events e
            JOIN (SELECT DISTINCT ON (user_id, event_id) user_id, event_id, accepted
                  FROM rsvps ORDER BY user_id, event_id, time DESC) latest
              ON latest.event_id = e.event_id
            JOIN accounts a ON a.user_id = latest.user_id
            WHERE latest.accepted = TRUE AND a.approved = TRUE
              AND COALESCE(a.is_admin, FALSE) = FALSE AND a.notify_reminder = TRUE
              AND a.email IS NOT NULL
              AND (e.event_date + e.event_starttime) BETWEEN %s AND %s
              AND NOT EXISTS (SELECT 1 FROM reminders_sent r
                              WHERE r.user_id = a.user_id AND r.event_id = e.event_id)
            ORDER BY e.event_date, e.event_starttime
            """,
            [start, end],
        ).fetchall()
    due = []
    for row in rows:
        person = _recipients([row[:3]])[0]
        person["event"] = {
            "event_id": row[3],
            "event_title": row[4],
            "event_date": _date_text(row[5]),
            "start_time": _time_text(row[6]),
            "event_locat": row[7],
        }
        due.append(person)
    return due


def add_reminder_sent(user_id, event_id, time):
    with _get_pool().connection() as connection:
        connection.execute(
            """
            INSERT INTO reminders_sent (user_id, event_id, sent_at) VALUES (%s, %s, %s)
            ON CONFLICT DO NOTHING
            """,
            [user_id, event_id, time],
        )


def get_task_last_run(name):
    with _get_pool().connection() as connection:
        row = connection.execute(
            "SELECT last_run FROM task_runs WHERE name = %s", [name]
        ).fetchone()
    return None if row is None else row[0]


def set_task_last_run(name, time):
    with _get_pool().connection() as connection:
        connection.execute(
            """
            INSERT INTO task_runs (name, last_run) VALUES (%s, %s)
            ON CONFLICT (name) DO UPDATE SET last_run = EXCLUDED.last_run
            """,
            [name, time],
        )


def get_admin_digest(since_utc, until_utc, since_date, until_date):
    """Everything the Monday admin email needs, in one trip. Timestamps are
    UTC (attendance, rsvps, posts); dates are local (events)."""
    with _get_pool().connection() as connection:
        pending_accounts = connection.execute("""
            SELECT display_name, email FROM accounts
            WHERE pending = TRUE ORDER BY display_name
        """).fetchall()
        pending_hours = connection.execute("""
            SELECT e.event_title, e.event_date, COUNT(DISTINCT c.user_id)
            FROM attendance c
            JOIN events e ON e.event_id = c.event_id
            LEFT JOIN attendance o
                ON o.user_id = c.user_id AND o.event_id = c.event_id AND o.is_checkin = FALSE
            WHERE c.is_checkin = TRUE
              AND (c.approved IS NOT TRUE OR o.approved IS NOT TRUE)
            GROUP BY e.event_id, e.event_title, e.event_date
            ORDER BY e.event_date
        """).fetchall()
        events_held = connection.execute("""
            SELECT e.event_title, e.event_date,
                   (SELECT COUNT(*) FROM attendance c
                    WHERE c.event_id = e.event_id AND c.is_checkin = TRUE)
            FROM events e
            WHERE e.event_date >= %s AND e.event_date < %s
            ORDER BY e.event_date
        """, [since_date, until_date]).fetchall()
        new_rsvps = connection.execute("""
            SELECT COUNT(*) FROM rsvps
            WHERE accepted = TRUE AND time >= %s AND time < %s
        """, [since_utc, until_utc]).fetchone()[0]
        new_posts = connection.execute("""
            SELECT p.post_title, a.display_name,
                   (SELECT COUNT(*) FROM post_reactions r WHERE r.post_id = p.post_id)
            FROM posts p JOIN accounts a ON a.user_id = p.author_id
            WHERE p.created_at >= %s AND p.created_at < %s
            ORDER BY p.created_at
        """, [since_utc, until_utc]).fetchall()
        upcoming = connection.execute("""
            SELECT e.event_title, e.event_date, e.event_starttime,
                   (SELECT COUNT(*) FROM
                       (SELECT DISTINCT ON (user_id) user_id, accepted FROM rsvps
                        WHERE event_id = e.event_id ORDER BY user_id, time DESC) latest
                    WHERE latest.accepted = TRUE)
            FROM events e
            WHERE e.event_date >= %s AND e.event_date < %s + 7
            ORDER BY e.event_date, e.event_starttime
        """, [until_date, until_date]).fetchall()
    return {
        "pending_accounts": [{"name": r[0], "email": r[1]} for r in pending_accounts],
        "pending_hours": [{"event_title": r[0], "event_date": _date_text(r[1]), "people": r[2]}
                          for r in pending_hours],
        "events_held": [{"event_title": r[0], "event_date": _date_text(r[1]), "checkins": r[2]}
                        for r in events_held],
        "new_rsvps": new_rsvps,
        "new_posts": [{"post_title": r[0], "author": r[1], "reactions": r[2]} for r in new_posts],
        "upcoming": [{"event_title": r[0], "event_date": _date_text(r[1]),
                      "start_time": _time_text(r[2]), "attending": r[3]} for r in upcoming],
    }
