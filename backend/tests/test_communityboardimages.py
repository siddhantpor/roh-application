#!/usr/bin/env python

# Integration tests for images on Community Board posts

import datetime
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


def image_bytes(image_format="PNG", size=(4, 3)):
    stream = io.BytesIO()
    Image.new("RGB", size).save(stream, image_format)
    return stream.getvalue()


class MockDatabase:

    def __init__(self):
        self.accounts = {u["user_id"]: u for u in (ADMIN, MEMBER)}
        self.posts = {}
        self.curr_post_id = 0
        self.curr_image_id = 0

    def get_account(self, user_id):
        return dict(self.accounts[user_id])

    def _images(self, images):
        result = []
        for image in images:
            self.curr_image_id += 1
            result.append(
                {
                    "image_id": self.curr_image_id,
                    "image_url": image["image_url"],
                    "public_id": image["public_id"],
                }
            )
        return result

    def add_post(self, author_id, post_title, body, images=()):
        self.curr_post_id += 1
        self.posts[self.curr_post_id] = {
            "post_id": self.curr_post_id,
            "post_title": post_title,
            "body": body,
            "author": self.accounts[author_id]["display_name"],
            "created_at": datetime.datetime.now(datetime.timezone.utc),
            "edited_at": None,
            "images": self._images(images),
        }
        return self.curr_post_id

    def update_post(self, post_id, post_title, body, images=(), removed_image_ids=()):
        post = self.posts[post_id]
        removed = [i for i in post["images"] if i["image_id"] in removed_image_ids]
        kept = [i for i in post["images"] if i["image_id"] not in removed_image_ids]
        if len(kept) + len(images) > roh.app.config["POST_MAX_IMAGES"]:
            raise database.PostImageLimitError("This post now has too many images.")
        post.update(
            post_title=post_title, body=body, images=kept + self._images(images)
        )
        return [image["public_id"] for image in removed]

    def get_post(self, post_id):
        post = self.posts.get(post_id)
        return None if post is None else dict(post, images=list(post["images"]))

    def get_posts(self):
        return [self.get_post(post_id) for post_id in sorted(self.posts, reverse=True)]

    def delete_post(self, post_id):
        post = self.posts.pop(post_id, None)
        return (
            None if post is None else [image["public_id"] for image in post["images"]]
        )


class TestCommunityBoardImages(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        roh.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)

    def setUp(self):
        self.db = MockDatabase()
        self.uploaded = []
        self.upload = mock.Mock(side_effect=self.fake_upload)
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
            mock.patch.object(notifications, "new_post", mock.Mock()),
            mock.patch.object(
                database, "get_reaction_counts", mock.Mock(return_value={})
            ),
            mock.patch.object(
                database, "get_user_reactions", mock.Mock(return_value={})
            ),
        ]
        self.patches += [
            mock.patch.object(database, name, getattr(self.db, name))
            for name in (
                "get_account",
                "add_post",
                "update_post",
                "get_post",
                "get_posts",
                "delete_post",
            )
        ]
        for patch in self.patches:
            patch.start()
        self.client = roh.app.test_client()
        self.login(ADMIN)

    def tearDown(self):
        for patch in self.patches:
            patch.stop()

    def fake_upload(self, stream, **kwargs):
        number = len(self.uploaded) + 1
        self.uploaded.append(kwargs["public_id"])
        return {
            "secure_url": f"https://res.cloudinary.com/mock/{number}.png",
            "public_id": kwargs["public_id"],
        }

    def login(self, user):
        with self.client.session_transaction() as session:
            session["user_id"] = user["user_id"]
            session["auth0_sub"] = user["auth0_sub"]

    def create(self, files, title="Food Drive Photos", body=""):
        return self.client.post(
            "/admin/community-board/create",
            data={
                "post_title": title,
                "body": body,
                "images": [(io.BytesIO(data), name) for name, data in files],
            },
        )

    def edit(self, post_id, files=(), remove=(), title="Food Drive Photos", body=""):
        return self.client.post(
            f"/admin/community-board/{post_id}/edit",
            data={
                "post_title": title,
                "body": body,
                "remove_images": [str(i) for i in remove],
                "images": [(io.BytesIO(data), name) for name, data in files],
            },
        )

    def pngs(self, count):
        return [(f"photo{i}.png", image_bytes()) for i in range(count)]

    def add_post_with_images(self, count):
        images = [
            {
                "image_url": f"https://res.cloudinary.com/mock/old{i}.png",
                "public_id": f"roh/posts/old{i}",
            }
            for i in range(count)
        ]
        return self.db.add_post(ADMIN["user_id"], "Old Post", "Old Body", images)

    def public_ids(self, post_id):
        return [image["public_id"] for image in self.db.posts[post_id]["images"]]

    # ------------------------------------------------------------------
    # Creating posts with images

    def test_create_with_image_and_view(self):
        response = self.create([("flyer.png", image_bytes())])
        self.assertEqual(response.status_code, 302)
        self.assertIn("/community-board#post-1", response.headers["Location"])
        self.assertEqual(self.db.posts[1]["body"], "")
        self.assertEqual(self.public_ids(1), self.uploaded)
        self.assertTrue(self.uploaded[0].startswith("roh/posts/"))
        notifications.new_post.assert_called_once_with(1, "Food Drive Photos")

        self.login(MEMBER)
        html = self.client.get("/community-board").get_data(as_text=True)
        self.assertIn('src="https://res.cloudinary.com/mock/1.png"', html)
        self.assertIn('alt="Image attached to Food Drive Photos"', html)
        self.assertNotIn("swiper-slide", html)

    def test_create_with_text_and_images(self):
        response = self.create(
            [("a.jpg", image_bytes("JPEG")), ("b.webp", image_bytes("WEBP"))],
            body="Thanks to everyone who helped!",
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.db.posts[1]["body"], "Thanks to everyone who helped!")
        self.assertEqual(len(self.db.posts[1]["images"]), 2)

    def test_image_count_boundary(self):
        self.assertEqual(self.create(self.pngs(5)).status_code, 302)
        self.assertEqual(self.public_ids(1), self.uploaded)

        self.upload.reset_mock()
        response = self.create(self.pngs(6))
        self.assertEqual(response.status_code, 400)
        self.assertIn(
            "Keep at most 5 images per post, including existing images.",
            response.get_data(as_text=True),
        )
        self.upload.assert_not_called()
        self.assertEqual(len(self.db.posts), 1)

    def test_multiple_images_display_in_order(self):
        self.create(self.pngs(3))
        html = self.client.get("/community-board").get_data(as_text=True)
        self.assertEqual(html.count('class="swiper-slide"'), 3)
        self.assertLess(html.index("mock/1.png"), html.index("mock/2.png"))
        self.assertLess(html.index("mock/2.png"), html.index("mock/3.png"))
        self.assertIn("Image 3 of 3 attached to Food Drive Photos", html)

    def test_empty_file_field_is_ignored(self):
        response = self.create([("", b"")], body="Text only")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.db.posts[1]["images"], [])
        self.upload.assert_not_called()

        response = self.create([("", b"")])
        self.assertEqual(response.status_code, 400)
        self.assertIn(
            "Include post text, images, or both.", response.get_data(as_text=True)
        )

    def test_invalid_image_cleans_up_earlier_uploads(self):
        response = self.create(
            [("good.png", image_bytes()), ("bad.gif", image_bytes("GIF"))], body="Body"
        )
        self.assertEqual(response.status_code, 400)
        html = response.get_data(as_text=True)
        self.assertIn("Choose a JPEG, PNG, or WebP image.", html)
        self.assertIn("Food Drive Photos", html)
        self.assertEqual(self.db.posts, {})
        self.assertEqual(len(self.uploaded), 1)
        self.destroy.assert_called_once()
        self.assertEqual(self.destroy.call_args.args[0], self.uploaded[0])
        notifications.new_post.assert_not_called()

    def test_invalid_image_errors(self):
        for name, data, message in (
            ("photo.png", b"not an image", "This image could not be read."),
            ("photo.jpg", image_bytes("PNG"), "must match its file extension"),
            ("photo.txt", b"text", "Choose a JPEG, PNG, or WebP image."),
        ):
            response = self.create([(name, data)], body="Body")
            self.assertEqual(response.status_code, 400)
            self.assertIn(message, response.get_data(as_text=True))
        self.assertEqual(self.db.posts, {})
        self.upload.assert_not_called()

    def test_image_size_boundary(self):
        limit = roh.app.config["IMAGE_MAX_MB"] * MIB
        png = image_bytes()
        response = self.create([("big.png", png + b"\0" * (limit + 1 - len(png)))])
        self.assertEqual(response.status_code, 400)
        self.assertIn("big.png exceeds 10 MB.", response.get_data(as_text=True))
        self.upload.assert_not_called()

        # A valid PNG padded to exactly 10 MiB is accepted (trailing bytes are ignored)
        response = self.create([("max.png", png + b"\0" * (limit - len(png)))])
        self.assertEqual(response.status_code, 302)

    def test_total_upload_size_limit(self):
        with mock.patch.dict(roh.app.config, {"POST_UPLOAD_MAX_MB": 1}):
            png = image_bytes()
            half = png + b"\0" * (MIB // 2 - len(png))
            self.assertEqual(
                self.create([("a.png", half), ("b.png", half)]).status_code, 302
            )
            response = self.create([("a.png", half), ("b.png", half + b"\0")])
        self.assertEqual(response.status_code, 400)
        self.assertIn(
            "New images must total 1 MB or less per upload.",
            response.get_data(as_text=True),
        )
        self.assertEqual(len(self.db.posts), 1)

    def test_request_too_large(self):
        # Anything over POST_UPLOAD_MAX_MB + 1 (51 MB) is rejected before the route runs
        response = self.create([("huge.png", b"\0" * (52 * MIB))])
        self.assertEqual(response.status_code, 303)
        self.assertIn("/admin/community-board/create", response.headers["Location"])
        html = self.client.get("/admin/community-board/create").get_data(as_text=True)
        self.assertIn(
            "The upload was too large. Choose up to 5 images, 10 MB each and "
            "50 MB per upload.",
            html,
        )
        self.assertEqual(self.db.posts, {})
        self.upload.assert_not_called()

    # ------------------------------------------------------------------
    # Storage and database failures (fault injection)

    def test_storage_failure(self):
        self.upload.side_effect = [
            self.fake_upload(None, public_id="roh/posts/first"),
            CloudinaryError("Service unavailable"),
        ]
        self.uploaded.clear()
        response = self.create(self.pngs(2), body="Body")
        self.assertEqual(response.status_code, 502)
        self.assertIn(
            "The image service could not save your upload. Please try again.",
            response.get_data(as_text=True),
        )
        self.assertEqual(self.db.posts, {})
        self.destroy.assert_called_once()
        self.assertEqual(self.destroy.call_args.args[0], "roh/posts/first")

    def test_database_failure_cleans_up_uploads(self):
        with mock.patch.object(
            database,
            "add_post",
            mock.Mock(side_effect=RuntimeError("Database is down")),
        ):
            with self.assertRaises(RuntimeError):
                self.create(self.pngs(2))
        self.assertEqual(len(self.uploaded), 2)
        self.assertEqual(
            [c.args[0] for c in self.destroy.call_args_list], self.uploaded
        )
        notifications.new_post.assert_not_called()

    def test_cleanup_failure_does_not_hide_original_error(self):
        self.destroy.side_effect = CloudinaryError("Also down")
        self.upload.side_effect = [
            self.fake_upload(None, public_id="roh/posts/first"),
            OSError("Timed out"),
        ]
        response = self.create(self.pngs(2))
        self.assertEqual(response.status_code, 502)
        self.assertEqual(self.db.posts, {})

    # ------------------------------------------------------------------
    # Editing images

    def test_edit_shows_current_images(self):
        post_id = self.add_post_with_images(2)
        html = self.client.get(f"/admin/community-board/{post_id}/edit").get_data(
            as_text=True
        )
        self.assertIn("Current Image(s)", html)
        self.assertIn("mock/old0.png", html)
        self.assertIn("mock/old1.png", html)
        self.assertEqual(html.count('type="checkbox" name="remove_images"'), 2)

    def test_edit_add_image(self):
        post_id = self.add_post_with_images(1)
        response = self.edit(post_id, self.pngs(1))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.public_ids(post_id), ["roh/posts/old0"] + self.uploaded)
        self.destroy.assert_not_called()

    def test_edit_remove_image(self):
        post_id = self.add_post_with_images(2)
        first_id = self.db.posts[post_id]["images"][0]["image_id"]
        response = self.edit(post_id, remove=[first_id])
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.public_ids(post_id), ["roh/posts/old1"])
        self.destroy.assert_called_once()
        self.assertEqual(self.destroy.call_args.args[0], "roh/posts/old0")

    def test_edit_replace_all_images(self):
        post_id = self.add_post_with_images(2)
        old_ids = [image["image_id"] for image in self.db.posts[post_id]["images"]]
        response = self.edit(post_id, self.pngs(2), remove=old_ids)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.public_ids(post_id), self.uploaded)
        self.assertEqual(
            sorted(c.args[0] for c in self.destroy.call_args_list),
            ["roh/posts/old0", "roh/posts/old1"],
        )

    def test_edit_remove_last_image_requires_text(self):
        post_id = self.add_post_with_images(1)
        image_id = self.db.posts[post_id]["images"][0]["image_id"]
        response = self.edit(post_id, remove=[image_id])
        self.assertEqual(response.status_code, 400)
        self.assertIn(
            "Include post text, images, or both.", response.get_data(as_text=True)
        )
        self.assertEqual(self.public_ids(post_id), ["roh/posts/old0"])
        self.destroy.assert_not_called()

        self.assertEqual(
            self.edit(post_id, remove=[image_id], body="Text").status_code, 302
        )
        self.assertEqual(self.db.posts[post_id]["images"], [])

    def test_edit_image_count_includes_existing_images(self):
        post_id = self.add_post_with_images(5)
        response = self.edit(post_id, self.pngs(1))
        self.assertEqual(response.status_code, 400)
        self.assertIn(
            "Keep at most 5 images per post, including existing images.",
            response.get_data(as_text=True),
        )
        self.upload.assert_not_called()
        self.assertEqual(len(self.db.posts[post_id]["images"]), 5)

        first_id = self.db.posts[post_id]["images"][0]["image_id"]
        self.assertEqual(
            self.edit(post_id, self.pngs(1), remove=[first_id]).status_code, 302
        )
        self.assertEqual(len(self.db.posts[post_id]["images"]), 5)

    def test_edit_ignores_unknown_image_ids(self):
        post_id = self.add_post_with_images(1)
        other_id = self.add_post_with_images(1)
        other_image = self.db.posts[other_id]["images"][0]["image_id"]
        response = self.edit(post_id, remove=["999", "abc", "", other_image])
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.public_ids(post_id), ["roh/posts/old0"])
        self.assertEqual(len(self.db.posts[other_id]["images"]), 1)
        self.destroy.assert_not_called()

    def test_edit_concurrent_image_limit(self):
        # Fault injection
        post_id = self.add_post_with_images(4)
        with mock.patch.object(
            database,
            "update_post",
            mock.Mock(
                side_effect=database.PostImageLimitError(
                    "This post now has too many images."
                )
            ),
        ):
            response = self.edit(post_id, self.pngs(1))
        self.assertEqual(response.status_code, 400)
        self.assertIn(
            "This post now has too many images.", response.get_data(as_text=True)
        )
        self.assertEqual(
            [c.args[0] for c in self.destroy.call_args_list], self.uploaded
        )
        self.assertEqual(len(self.db.posts[post_id]["images"]), 4)

    def test_edit_error_keeps_removal_choices(self):
        post_id = self.add_post_with_images(2)
        first_id = self.db.posts[post_id]["images"][0]["image_id"]
        response = self.edit(post_id, remove=[first_id], title="")
        self.assertEqual(response.status_code, 400)
        html = response.get_data(as_text=True)
        self.assertIn(f'value="{first_id}" checked', html)
        self.assertEqual(len(self.db.posts[post_id]["images"]), 2)

    # ------------------------------------------------------------------
    # Deleting posts and permissions

    def test_delete_post_deletes_images(self):
        post_id = self.add_post_with_images(3)
        response = self.client.post(f"/admin/community-board/{post_id}/delete")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            sorted(c.args[0] for c in self.destroy.call_args_list),
            ["roh/posts/old0", "roh/posts/old1", "roh/posts/old2"],
        )

    def test_delete_post_storage_failure(self):
        post_id = self.add_post_with_images(1)
        self.destroy.side_effect = CloudinaryError("Service unavailable")
        response = self.client.post(f"/admin/community-board/{post_id}/delete")
        self.assertEqual(response.status_code, 302)
        self.assertNotIn(post_id, self.db.posts)

    def test_member_cannot_upload(self):
        post_id = self.add_post_with_images(1)
        self.login(MEMBER)
        self.assertEqual(self.create(self.pngs(1)).status_code, 403)
        image_id = self.db.posts[post_id]["images"][0]["image_id"]
        self.assertEqual(
            self.edit(post_id, self.pngs(1), remove=[image_id]).status_code, 403
        )
        self.upload.assert_not_called()
        self.destroy.assert_not_called()
        self.assertEqual(self.public_ids(post_id), ["roh/posts/old0"])

    def test_stress_many_posts_with_images(self):
        for count in range(1, 6):
            for _ in range(20):
                self.assertEqual(self.create(self.pngs(count)).status_code, 302)
        self.assertEqual(len(self.db.posts), 100)
        self.assertEqual(len(self.uploaded), 300)
        self.assertEqual(len(set(self.uploaded)), 300)
        html = self.client.get("/community-board").get_data(as_text=True)
        self.assertEqual(html.count('<img class="post-image"'), 300)


if __name__ == "__main__":
    unittest.main(verbosity=2, module="test_communityboardimages")
