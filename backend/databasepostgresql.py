"""PostgreSQL queries for accounts, events, RSVPs, and attendance."""

import atexit
import datetime
from flask import current_app
import psycopg
import psycopg_pool


def init_app(app):
    pool = psycopg_pool.ConnectionPool(app.config["DATABASE_URL"], open=False)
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


def get_event(event_id):

    with _get_pool().connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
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
                       e.event_lat, e.event_lng
                FROM events e WHERE e.event_id = %s
                """,
                [event_id],
            )
            table = cursor.fetchall()
            if len(table) != 1:
                return None
            row = table[0]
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
            }


# -----------------------------------------------------------------------


def set_event_codes(event_id, checkin_code, checkout_code):

    with _get_pool().connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                UPDATE events
                SET checkin_code = %s, checkout_code = %s
                WHERE event_id = %s
                """,
                [checkin_code, checkout_code, event_id],
            )
            connection.commit()
            return cursor.rowcount == 1


# -----------------------------------------------------------------------


def get_events(start_date=None, end_date=None):
    events = []
    with _get_pool().connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT 
                    e.event_id, e.event_date, e.event_starttime,
                    e.event_endtime, e.event_title, e.event_descrip,
                    e.event_locat, e.graphic_link, e.checkin_code,
                    e.checkout_code, e.graphic_public_id,
                    (SELECT COUNT(*) FROM
                           (SELECT DISTINCT ON (user_id) user_id, accepted FROM rsvps
                            WHERE event_id = e.event_id ORDER BY user_id, time DESC) latest
                         JOIN accounts a ON a.user_id = latest.user_id
                         WHERE latest.accepted = true AND a.approved = true
                           AND a.is_admin IS NOT TRUE)
                FROM events e
                WHERE (%s::date IS NULL OR e.event_date >= %s)
                  AND (%s::date IS NULL OR e.event_date <= %s)
                ORDER BY e.event_date, e.event_starttime
                """,
                [start_date, start_date, end_date, end_date],
            )
            for row in cursor.fetchall():
                events.append(
                    {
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
                    }
                )
    return events


# -----------------------------------------------------------------------
# RSVPs
# -----------------------------------------------------------------------


def get_rsvp(user_id, event_id):
    with _get_pool().connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT accepted FROM rsvps
                WHERE user_id = %s AND event_id = %s
                ORDER BY time DESC LIMIT 1
                """,
                [user_id, event_id],
            )
            table = cursor.fetchall()
            if len(table) != 1:
                return None
            return table[0][0] is True


# -----------------------------------------------------------------------


def get_rsvps_for_user(user_id):
    with _get_pool().connection() as connection:
        rows = connection.execute(
            """
            SELECT DISTINCT ON (event_id) event_id, accepted FROM rsvps
            WHERE user_id = %s ORDER BY event_id, time DESC
            """,
            [user_id],
        ).fetchall()
    return {row[0]: row[1] is True for row in rows}


# -----------------------------------------------------------------------


def add_rsvp(user_id, event_id, accepted, time):
    with _get_pool().connection() as connection:
        connection.execute(
            """
            INSERT INTO rsvps (user_id, event_id, time, accepted)
            VALUES (%s, %s, %s, %s)
            """,
            [user_id, event_id, time, accepted],
        )


# -----------------------------------------------------------------------


def get_event_rsvps(event_id):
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
    statuses = {True: "Attending", False: "Not Attending", None: "Pending"}
    return [
        {"user_id": row[0], "name": row[1], "status": statuses[row[2]]} for row in rows
    ]


# -----------------------------------------------------------------------
# Check-ins and check-outs: rows in `attendance`, is_checkin true/false
# -----------------------------------------------------------------------


def get_checkin(user_id, event_id):
    return _get_record(True, user_id, event_id)


def get_checkout(user_id, event_id):
    return _get_record(False, user_id, event_id)


def add_checkin(user_id, event_id, time):
    return _add_record(True, user_id, event_id, time)


def add_checkout(user_id, event_id, time):
    return _add_record(False, user_id, event_id, time)


# -----------------------------------------------------------------------


def _get_record(is_checkin, user_id, event_id):

    with _get_pool().connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT time, approved FROM attendance
                WHERE user_id = %s AND event_id = %s AND is_checkin = %s
                """,
                [user_id, event_id, is_checkin],
            )
            table = cursor.fetchall()
            if len(table) != 1:
                return None
            return {
                "time": _timestamp_text(table[0][0]),
                "approved": table[0][1] is True,
            }


# -----------------------------------------------------------------------


def _add_record(is_checkin, user_id, event_id, time):

    with _get_pool().connection() as connection:
        with connection.cursor() as cursor:
            try:
                cursor.execute(
                    """
                    INSERT INTO attendance
                        (user_id, event_id, time, approved, is_checkin)
                    VALUES (%s, %s, %s, false, %s)
                    """,
                    [user_id, event_id, time, is_checkin],
                )
            except psycopg.errors.UniqueViolation:
                connection.rollback()
                return False  # already recorded (needs the UNIQUE
                # constraint from migrate_checkin.sql)
            connection.commit()
            return True


# -----------------------------------------------------------------------
# Admin review
# -----------------------------------------------------------------------


def get_attendance(event_id):

    attendance = []
    with _get_pool().connection() as connection:
        with connection.cursor() as cursor:
            # Check-in rows LEFT JOINed to their check-out row, so a
            # member who never checked out still appears.
            cursor.execute(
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
            )
            for row in cursor.fetchall():
                checkin_time = _timestamp_text(row[2])
                checkout_time = _timestamp_text(row[4])
                attendance.append(
                    {
                        "user_id": row[0],
                        "display_name": row[1],
                        "checkin_time": checkin_time,
                        "checkin_approved": row[3] is True,
                        "checkout_time": checkout_time,
                        "checkout_approved": row[5] is True,
                        "hours": _hours_between(checkin_time, checkout_time),
                    }
                )
    return attendance


# -----------------------------------------------------------------------


def get_pending_hours_event_ids():

    with _get_pool().connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT DISTINCT c.event_id
                FROM attendance c
                LEFT JOIN attendance o
                    ON o.user_id = c.user_id AND o.event_id = c.event_id
                   AND o.is_checkin = false
                WHERE c.is_checkin = true
                  AND (c.approved IS NOT TRUE OR o.approved IS NOT TRUE)
                """)
            return {row[0] for row in cursor.fetchall()}


# -----------------------------------------------------------------------


def get_admin_hours(start_date=None, end_date=None, user_id=None):

    attendance = []
    with _get_pool().connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT a.user_id, a.display_name, a.email, c.event_id,
                       c.time, c.approved, o.time, o.approved,
                       e.event_title, e.event_date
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
            )
            for row in cursor.fetchall():
                checkin_time = _timestamp_text(row[4])
                checkout_time = _timestamp_text(row[6])
                attendance.append(
                    {
                        "user_id": row[0],
                        "display_name": row[1],
                        "email": row[2],
                        "event_id": row[3],
                        "checkout_time": checkout_time,
                        "event_title": row[8],
                        "event_date": _date_text(row[9]),
                        "approved": row[5] is True and row[7] is True,
                        "hours": _hours_between(checkin_time, checkout_time),
                    }
                )
    return attendance


# -----------------------------------------------------------------------


def update_attendance(user_id, event_id, checkin_time, checkout_time, approved):

    # Replace both rows in one transaction. None time = no row.
    with _get_pool().connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                DELETE FROM attendance
                WHERE user_id = %s AND event_id = %s
                """,
                [user_id, event_id],
            )
            for is_checkin, time in [(True, checkin_time), (False, checkout_time)]:
                if time is not None:
                    cursor.execute(
                        """
                        INSERT INTO attendance
                            (user_id, event_id, time, approved, is_checkin)
                        VALUES (%s, %s, %s, %s, %s)
                        """,
                        [user_id, event_id, time, approved, is_checkin],
                    )
            connection.commit()


# -----------------------------------------------------------------------
# Hours (approved check-in + check-out pairs only)
# -----------------------------------------------------------------------


def get_hours(user_id, start_date, end_date):

    hours = []
    with _get_pool().connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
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
            )
            for row in cursor.fetchall():
                hours.append(
                    {
                        "event_id": row[0],
                        "event_title": row[1],
                        "event_date": _date_text(row[2]),
                        "hours": _hours_between(
                            _timestamp_text(row[4]), _timestamp_text(row[5])
                        ),
                        "cert_description": row[3],
                    }
                )
    return hours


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


def _hours_between(checkin_time, checkout_time):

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


# Account linking, membership, and event poster operations.
def get_account(user_id):
    with _get_pool().connection() as connection:
        row = connection.execute(
            """
            SELECT user_id, username, email, display_name, is_admin, auth0_sub, approved, pending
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
    }


def set_display_name(user_id, display_name):
    with _get_pool().connection() as connection:
        connection.execute(
            "UPDATE accounts SET display_name = %s WHERE user_id = %s",
            [display_name, user_id],
        )


def link_auth0_user(subject, email, bootstrap_admin=False):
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
    with _get_pool().connection() as connection:
        matches = connection.execute(
            "SELECT user_id FROM accounts WHERE lower(email) = %s AND auth0_sub IS NOT NULL",
            [email],
        ).fetchall()
        if len(matches) != 1:
            return False
        connection.execute(
            "UPDATE accounts SET is_admin = %s WHERE user_id = %s",
            [enabled, matches[0][0]],
        )
    return True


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


def get_members():
    with _get_pool().connection() as connection:
        rows = connection.execute("""
            SELECT user_id, display_name, email, is_admin, approved, pending, auth0_sub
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
        }
        for row in rows
    ]


def set_membership(user_id, approved):
    # Keep the account and its volunteer history. Admins cannot be disabled here.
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


def update_post(post_id, post_title, body, images=(), removed_image_ids=()):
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
            position = connection.execute(
                "SELECT COALESCE(MAX(position), -1) + 1 FROM post_images WHERE post_id = %s",
                [post_id],
            ).fetchone()[0]
            for offset, image in enumerate(images):
                connection.execute(
                    """
                    INSERT INTO post_images (post_id, image_url, public_id, position)
                    VALUES (%s, %s, %s, %s)
                    """,
                    [post_id, image["image_url"], image["public_id"], position + offset],
                )
    return [row[0] for row in removed]


def add_post(author_id, post_title, body, images=()):
    # Save the post and its ordered Cloudinary references in one transaction.
    with _get_pool().connection() as connection:
        post_id = connection.execute(
            "INSERT INTO posts (author_id, post_title, body) VALUES (%s, %s, %s) RETURNING post_id",
            [author_id, post_title, body],
        ).fetchone()[0]
        for position, image in enumerate(images):
            connection.execute(
                """
                INSERT INTO post_images (post_id, image_url, public_id, position)
                VALUES (%s, %s, %s, %s)
            """,
                [post_id, image["image_url"], image["public_id"], position],
            )
    return post_id


def get_reaction_counts(post_id=None):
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

NOTIFY_FLAGS = ("notify_new_event", "notify_rsvp", "notify_changes",
                "notify_reminder", "notify_sms")
# admin-only ones. the weekly digest is always on for admins, no flag.
ADMIN_FLAGS = ("notify_admin_signup", "notify_admin_hours")


def get_notify_prefs(user_id):
    with _get_pool().connection() as connection:
        row = connection.execute(
            """
            SELECT phone, notify_new_event, notify_rsvp, notify_changes,
                   notify_reminder, notify_sms, notify_admin_signup, notify_admin_hours
            FROM accounts WHERE user_id = %s
        """,
            [user_id],
        ).fetchone()
    if row is None:
        return None
    prefs = {"phone": row[0] or ""}
    for i, flag in enumerate(NOTIFY_FLAGS + ADMIN_FLAGS):
        prefs[flag] = bool(row[i + 1])
    return prefs


def set_notify_prefs(user_id, phone, flags):
    # flags is a dict with the NOTIFY_FLAGS keys, missing ones count as off
    with _get_pool().connection() as connection:
        connection.execute(
            """
            UPDATE accounts SET phone = %s, notify_new_event = %s, notify_rsvp = %s,
                   notify_changes = %s, notify_reminder = %s, notify_sms = %s
            WHERE user_id = %s
        """,
            [phone or None] + [bool(flags.get(f)) for f in NOTIFY_FLAGS] + [user_id],
        )


def set_admin_notify_prefs(user_id, flags):
    with _get_pool().connection() as connection:
        connection.execute(
            """
            UPDATE accounts SET notify_admin_signup = %s, notify_admin_hours = %s
            WHERE user_id = %s AND is_admin = TRUE
        """,
            [bool(flags.get(f)) for f in ADMIN_FLAGS] + [user_id],
        )


def get_admins_to_notify(flag=None):
    # flag None means every admin with an email (used for the digest)
    if flag is not None and flag not in ADMIN_FLAGS:
        raise ValueError(flag)
    extra = f"AND {flag} = TRUE" if flag else ""
    with _get_pool().connection() as connection:
        rows = connection.execute(
            f"""
            SELECT user_id, display_name, email, phone, FALSE
            FROM accounts
            WHERE is_admin = TRUE AND email IS NOT NULL {extra}
        """
        ).fetchall()
    return _recipients(rows)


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


def get_members_to_notify(flag):
    # approved volunteers (not admins) who have this flag on
    if flag not in NOTIFY_FLAGS:
        raise ValueError(flag)
    with _get_pool().connection() as connection:
        rows = connection.execute(
            f"""
            SELECT user_id, display_name, email, phone, notify_sms
            FROM accounts
            WHERE approved = TRUE AND COALESCE(is_admin, FALSE) = FALSE
              AND {flag} = TRUE AND email IS NOT NULL
        """
        ).fetchall()
    return _recipients(rows)


def get_rsvped_to_notify(event_id, flag):
    # people whose latest rsvp for this event is yes, and who have the flag on
    if flag not in NOTIFY_FLAGS:
        raise ValueError(flag)
    with _get_pool().connection() as connection:
        rows = connection.execute(
            f"""
            SELECT a.user_id, a.display_name, a.email, a.phone, a.notify_sms
            FROM (SELECT DISTINCT ON (user_id) user_id, accepted FROM rsvps
                  WHERE event_id = %s ORDER BY user_id, time DESC) latest
            JOIN accounts a ON a.user_id = latest.user_id
            WHERE latest.accepted = TRUE AND a.approved = TRUE
              AND COALESCE(a.is_admin, FALSE) = FALSE AND a.{flag} = TRUE
        """,
            [event_id],
        ).fetchall()
    return _recipients(rows)


def _recipients(rows):
    return [
        {
            "user_id": row[0],
            "name": row[1] or row[2],
            "email": row[2],
            "phone": row[3] or "",
            "notify_sms": bool(row[4]),
        }
        for row in rows
    ]


def get_reminders_due(start, end):
    # rsvp'd (yes) events that start between start and end (local naive
    # datetimes) where we haven't sent that person a reminder yet
    with _get_pool().connection() as connection:
        rows = connection.execute(
            """
            SELECT a.user_id, a.display_name, a.email, a.phone, a.notify_sms,
                   e.event_id, e.event_title, e.event_date, e.event_starttime,
                   e.event_locat
            FROM events e
            JOIN (SELECT DISTINCT ON (user_id, event_id) user_id, event_id, accepted
                  FROM rsvps ORDER BY user_id, event_id, time DESC) latest
              ON latest.event_id = e.event_id
            JOIN accounts a ON a.user_id = latest.user_id
            WHERE latest.accepted = TRUE AND a.approved = TRUE
              AND COALESCE(a.is_admin, FALSE) = FALSE AND a.notify_reminder = TRUE
              AND (e.event_date + e.event_starttime) BETWEEN %s AND %s
              AND NOT EXISTS (SELECT 1 FROM reminders_sent r
                              WHERE r.user_id = a.user_id AND r.event_id = e.event_id)
            ORDER BY e.event_date, e.event_starttime
        """,
            [start, end],
        ).fetchall()
    due = []
    for row in rows:
        person = _recipients([row[:5]])[0]
        person["event"] = {
            "event_id": row[5],
            "event_title": row[6],
            "event_date": _date_text(row[7]),
            "start_time": _time_text(row[8]),
            "event_locat": row[9],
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


def get_admin_digest(since_utc, until_utc, since_date, until_date):
    # everything the monday admin email needs, in one trip. timestamps are
    # utc (attendance/rsvps/posts), dates are local (events)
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


# -----------------------------------------------------------------------
# GroupMe posts and admin settings
# -----------------------------------------------------------------------

def get_setting(key):
    with _get_pool().connection() as connection:
        row = connection.execute("SELECT value FROM settings WHERE key = %s", [key]).fetchone()
    return None if row is None else row[0]


def set_setting(key, value):
    with _get_pool().connection() as connection:
        connection.execute(
            """
            INSERT INTO settings (key, value) VALUES (%s, %s)
            ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
        """,
            [key, value],
        )


def get_event_groupme_flags(event_id):
    with _get_pool().connection() as connection:
        row = connection.execute(
            "SELECT groupme_announce, groupme_remind FROM events WHERE event_id = %s", [event_id]
        ).fetchone()
    if row is None:
        return None
    return {"groupme_announce": bool(row[0]), "groupme_remind": bool(row[1])}


def set_event_groupme_flags(event_id, announce, remind):
    with _get_pool().connection() as connection:
        connection.execute(
            "UPDATE events SET groupme_announce = %s, groupme_remind = %s WHERE event_id = %s",
            [bool(announce), bool(remind), event_id],
        )


def get_events_to_post(kind, start, end):
    # events starting between start and end (local naive datetimes) that
    # have the switch on and haven't had this kind of post yet
    flag = {"announce": "groupme_announce", "remind": "groupme_remind"}[kind]
    with _get_pool().connection() as connection:
        rows = connection.execute(
            f"""
            SELECT event_id FROM events e
            WHERE {flag} = TRUE
              AND (e.event_date + e.event_starttime) BETWEEN %s AND %s
              AND NOT EXISTS (SELECT 1 FROM event_posts p
                              WHERE p.event_id = e.event_id AND p.kind = %s)
            ORDER BY e.event_date, e.event_starttime
        """,
            [start, end, kind],
        ).fetchall()
    return [row[0] for row in rows]


def add_event_post(event_id, kind, time):
    with _get_pool().connection() as connection:
        connection.execute(
            """
            INSERT INTO event_posts (event_id, kind, sent_at) VALUES (%s, %s, %s)
            ON CONFLICT DO NOTHING
        """,
            [event_id, kind, time],
        )


def event_post_sent(event_id, kind):
    with _get_pool().connection() as connection:
        row = connection.execute(
            "SELECT 1 FROM event_posts WHERE event_id = %s AND kind = %s", [event_id, kind]
        ).fetchone()
    return row is not None
