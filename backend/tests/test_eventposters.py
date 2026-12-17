#!/usr/bin/env python

# Integration tests for event flyer images

import io
import os
import sys
import unittest
from unittest import mock

from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["APP_SECRET_KEY"] = "mock-secret-key"
os.environ["DATABASE_URL"] = "mock/database/url"

import app as roh
import databasepostgresql as database
import notifications
import posters
from cloudinary.exceptions import Error as CloudinaryError

MIB = 1024 * 1024
ADMIN = {
    "user_id": 1,
    "display_name": "Alice",
    "is_admin": True,
    "approved": True,
    "auth0_sub": "auth0|mock_admin",
}
MEMBER = {
    "user_id": 2,
    "display_name": "Bob",
    "is_admin": False,
    "approved": True,
    "auth0_sub": "auth0|mock_member",
}

# Far-future and far-past dates to keep tests independent of today's date
FUTURE = "2099-06-01"
PAST = "2000-06-01"


def image_bytes(image_format="PNG", size=(4, 3)):
    stream = io.BytesIO()
    Image.new("RGB", size).save(stream, image_format)
    return stream.getvalue()


class MockDatabase:

    def __init__(self):
        self.accounts = {u["user_id"]: u for u in (ADMIN, MEMBER)}
        self.events = {}
        self.curr_event_id = 0

    def get_account(self, user_id):
        return dict(self.accounts[user_id])

    def get_event(self, event_id):
        event = self.events.get(event_id)
        return dict(event) if event else None

    def add_event(
        self,
        date,
        start_time,
        end_time,
        title,
        description,
        cert_description,
        location,
        url,
        public_id,
        event_lat=None,
        event_lng=None,
    ):
        self.curr_event_id += 1
        self.events[self.curr_event_id] = {
            "event_id": self.curr_event_id,
            "event_date": date,
            "start_time": start_time,
            "end_time": end_time,
            "event_title": title,
            "event_descrip": description,
            "cert_description": cert_description,
            "event_locat": location,
            "graphic_link": url,
            "graphic_public_id": public_id,
            "event_lat": event_lat,
            "event_lng": event_lng,
            "checkin_code": None,
            "checkout_code": None,
            "attending": 0,
        }
        return self.curr_event_id

    def update_event(
        self,
        event_id,
        date,
        start_time,
        end_time,
        title,
        description,
        cert_description,
        location,
        url,
        public_id,
        event_lat=None,
        event_lng=None,
    ):
        self.events[event_id].update(
            event_date=date,
            start_time=start_time,
            end_time=end_time,
            event_title=title,
            event_descrip=description,
            cert_description=cert_description,
            event_locat=location,
            graphic_link=url,
            graphic_public_id=public_id,
            event_lat=event_lat,
            event_lng=event_lng,
        )

    def set_event_codes(self, event_id, checkin_code, checkout_code):
        self.events[event_id].update(
            checkin_code=checkin_code, checkout_code=checkout_code
        )


class TestEventPosters(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        roh.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)

    def setUp(self):
        self.db = MockDatabase()
        self.upload = mock.Mock(
            return_value={
                "secure_url": "https://res.cloudinary.com/mock/new.png",
                "public_id": "roh/posters/new",
            }
        )
        self.destroy = mock.Mock(return_value={"result": "ok"})
        self.patches = [
            mock.patch.object(
                database,
                "_get_pool",
                mock.Mock(
                    side_effect=RuntimeError(
                        "Do not use the production database for tests."
                    )
                ),
            ),
            mock.patch.object(posters.cloudinary.uploader, "upload", self.upload),
            mock.patch.object(posters.cloudinary.uploader, "destroy", self.destroy),
            mock.patch.object(
                database, "count_unread_notifications", mock.Mock(return_value=0)
            ),
            mock.patch.object(notifications, "strip_rows", mock.Mock(return_value=[])),
            mock.patch.object(notifications, "new_event", mock.Mock()),
            mock.patch.object(notifications, "event_updated", mock.Mock()),
        ]
        self.patches += [
            mock.patch.object(database, name, getattr(self.db, name))
            for name in (
                "get_account",
                "get_event",
                "add_event",
                "update_event",
                "set_event_codes",
            )
        ]
        for patch in self.patches:
            patch.start()
        self.client = roh.app.test_client()
        self.login(ADMIN)
        self.event_id = self.db.add_event(
            FUTURE,
            "10:00",
            "12:00",
            "Park Cleanup",
            "Bring gloves.",
            "",
            "Central Park",
            "https://res.cloudinary.com/mock/old.png",
            "roh/posters/old",
        )

    def tearDown(self):
        for patch in self.patches:
            patch.stop()

    def login(self, user):
        with self.client.session_transaction() as session:
            session["user_id"] = user["user_id"]
            session["auth0_sub"] = user["auth0_sub"]

    def save(self, path, flyer=None, **fields):
        data = {
            "date": FUTURE,
            "start_time": "10:00",
            "end_time": "12:00",
            "title": "Park Cleanup",
            "location": "Central Park",
            "description": "Bring gloves.",
            "cert_description": "",
        }
        data.update(fields)
        if flyer is not None:
            data["flyer"] = (io.BytesIO(flyer[1]), flyer[0])
        return self.client.post(path, data=data)

    def create(self, flyer=None, **fields):
        return self.save("/admin/events/create", flyer, **fields)

    def edit(self, flyer=None, **fields):
        return self.save(f"/admin/events/{self.event_id}/edit", flyer, **fields)

    def event(self, event_id=None):
        return self.db.events[event_id or self.event_id]

    def test_create_with_flyer_and_view(self):
        response = self.create(("flyer.png", image_bytes()))
        self.assertEqual(response.status_code, 302)
        event = self.event(2)
        self.assertEqual(
            event["graphic_link"], "https://res.cloudinary.com/mock/new.png"
        )
        self.assertEqual(event["graphic_public_id"], "roh/posters/new")
        self.assertTrue(
            self.upload.call_args.kwargs["public_id"].startswith("roh/posters/")
        )
        notifications.new_event.assert_called_once()

        html = self.client.get("/admin/events/2").get_data(as_text=True)
        self.assertIn(
            '<img class="event-poster" src="https://res.cloudinary.com/mock/new.png" '
            'alt="Poster for Park Cleanup">',
            html,
        )

    def test_create_without_flyer(self):
        self.assertEqual(self.create().status_code, 302)
        self.assertIsNone(self.event(2)["graphic_link"])
        self.assertEqual(self.create(("", b"")).status_code, 302)
        self.upload.assert_not_called()

    def test_create_invalid_flyer(self):
        for name, data, message in (
            ("flyer.gif", image_bytes("GIF"), "Choose a JPEG, PNG, or WebP image."),
            ("flyer.png", b"not an image", "This image could not be read."),
            ("flyer.jpg", image_bytes("PNG"), "must match its file extension"),
        ):
            response = self.create((name, data))
            self.assertEqual(response.status_code, 400)
            html = response.get_data(as_text=True)
            self.assertIn(message, html)
            self.assertIn('value="Park Cleanup"', html)
        self.upload.assert_not_called()
        self.assertEqual(len(self.db.events), 1)

    def test_invalid_form_does_not_upload(self):
        response = self.create(("flyer.png", image_bytes()), title="")
        self.assertEqual(response.status_code, 400)
        self.assertIn("Enter an event title.", response.get_data(as_text=True))
        self.upload.assert_not_called()

    def test_flyer_size_boundary(self):
        limit = roh.app.config["IMAGE_MAX_MB"] * MIB
        png = image_bytes()
        response = self.create(("big.png", png + b"\0" * (limit + 1 - len(png))))
        self.assertEqual(response.status_code, 400)
        self.assertIn("big.png exceeds 10 MB.", response.get_data(as_text=True))
        self.upload.assert_not_called()
        self.assertEqual(
            self.create(("max.png", png + b"\0" * (limit - len(png)))).status_code, 302
        )

    def test_request_too_large(self):
        response = self.create(("huge.png", b"\0" * (12 * MIB)))
        self.assertEqual(response.status_code, 303)
        self.assertTrue(response.headers["Location"].endswith("/admin/events/create"))
        response = self.edit(("huge.png", b"\0" * (12 * MIB)))
        self.assertEqual(response.status_code, 303)
        self.assertTrue(
            response.headers["Location"].endswith(f"/admin/events/{self.event_id}/edit")
        )
        html = self.client.get("/admin/events/create").get_data(as_text=True)
        self.assertIn("The upload was too large. Choose a flyer up to 10 MB.", html)
        self.upload.assert_not_called()
        self.assertEqual(len(self.db.events), 1)

    def test_request_limit_is_raised_only_for_upload_pages(self):
        # The app-wide limit is 6 MB; the event form allows a 10 MB flyer.
        png = image_bytes()
        seven_mb = png + b"\0" * (7 * MIB - len(png))
        self.assertEqual(self.create(("flyer.png", seven_mb)).status_code, 302)
        response = self.client.post(
            "/admin/members/2/membership",
            data={"action": "approve", "padding": "x" * (7 * MIB)},
        )
        self.assertEqual(response.status_code, 413)

    def test_edit_unknown_event(self):
        response = self.save("/admin/events/999/edit", ("flyer.png", image_bytes()))
        self.assertEqual(response.status_code, 404)
        self.upload.assert_not_called()

    def test_storage_failure(self):
        self.upload.side_effect = CloudinaryError("Service unavailable")
        response = self.create(("flyer.png", image_bytes()))
        self.assertEqual(response.status_code, 502)
        self.assertIn(
            "The image service could not save your upload.",
            response.get_data(as_text=True),
        )
        self.assertEqual(len(self.db.events), 1)
        notifications.new_event.assert_not_called()

    def test_database_failure_deletes_new_flyer(self):
        with mock.patch.object(
            database,
            "add_event",
            mock.Mock(side_effect=RuntimeError("Database is down")),
        ):
            with self.assertRaises(RuntimeError):
                self.create(("flyer.png", image_bytes()))
        self.destroy.assert_called_once()
        self.assertEqual(self.destroy.call_args.args[0], "roh/posters/new")

        self.destroy.reset_mock()
        with mock.patch.object(
            database,
            "update_event",
            mock.Mock(side_effect=RuntimeError("Database is down")),
        ):
            with self.assertRaises(RuntimeError):
                self.edit(("flyer.png", image_bytes()))
        # Only the new upload is removed; the event keeps its old flyer.
        self.assertEqual(
            [c.args[0] for c in self.destroy.call_args_list], ["roh/posters/new"]
        )
        self.assertEqual(self.event()["graphic_public_id"], "roh/posters/old")

    def test_edit_replace_flyer(self):
        response = self.edit(("new.webp", image_bytes("WEBP")))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.event()["graphic_public_id"], "roh/posters/new")
        self.destroy.assert_called_once()
        self.assertEqual(self.destroy.call_args.args[0], "roh/posters/old")

    def test_edit_keeps_flyer(self):
        html = self.client.get(f"/admin/events/{self.event_id}/edit").get_data(
            as_text=True
        )
        self.assertIn(f'data-current="{self.event()["graphic_link"]}"', html)
        self.assertIn("Remove Flyer", html)

        self.assertEqual(self.edit(title="Renamed Cleanup").status_code, 302)
        self.assertEqual(self.event()["graphic_public_id"], "roh/posters/old")
        self.assertEqual(self.event()["event_title"], "Renamed Cleanup")
        self.upload.assert_not_called()
        self.destroy.assert_not_called()

    def test_edit_remove_flyer(self):
        response = self.edit(remove_poster="yes")
        self.assertEqual(response.status_code, 302)
        self.assertIsNone(self.event()["graphic_link"])
        self.assertIsNone(self.event()["graphic_public_id"])
        self.destroy.assert_called_once()
        html = self.client.get(f"/admin/events/{self.event_id}").get_data(as_text=True)
        self.assertNotIn('class="event-poster"', html)

    def test_edit_remove_then_upload_replaces_flyer(self):
        response = self.edit(("new.png", image_bytes()), remove_poster="yes")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.event()["graphic_public_id"], "roh/posters/new")
        self.destroy.assert_called_once()
        self.assertEqual(self.destroy.call_args.args[0], "roh/posters/old")

    def test_edit_old_flyer_cleanup_failure(self):
        self.destroy.side_effect = CloudinaryError("Service unavailable")
        response = self.edit(("new.png", image_bytes()))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.event()["graphic_public_id"], "roh/posters/new")

    def test_past_event_flyer_cannot_change(self):
        past_id = self.db.add_event(
            PAST,
            "10:00",
            "12:00",
            "Old Event",
            "",
            "",
            "Library",
            "https://res.cloudinary.com/mock/past.png",
            "roh/posters/past",
        )
        response = self.save(
            f"/admin/events/{past_id}/edit", ("new.png", image_bytes())
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            response.headers["Location"].endswith(f"/admin/events/{past_id}")
        )
        self.assertEqual(self.event(past_id)["graphic_public_id"], "roh/posters/past")
        self.upload.assert_not_called()

    def test_member_cannot_upload_flyer(self):
        self.login(MEMBER)
        self.assertEqual(self.create(("flyer.png", image_bytes())).status_code, 403)
        self.assertEqual(self.edit(remove_poster="yes").status_code, 403)
        self.upload.assert_not_called()
        self.destroy.assert_not_called()
        self.assertEqual(self.event()["graphic_public_id"], "roh/posters/old")


if __name__ == "__main__":
    unittest.main(verbosity=2, module="test_eventposters")
