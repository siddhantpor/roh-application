#!/usr/bin/env python

import io
import os
import sys
import unittest
from unittest import mock

from PIL import Image
from werkzeug.datastructures import FileStorage

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["APP_SECRET_KEY"] = "mock-secret-key"
os.environ["DATABASE_URL"] = "mock/database/url"

import app as roh
import posters
from cloudinary.exceptions import Error as CloudinaryError

MIB = 1024 * 1024


def image_bytes(image_format="PNG", size=(4, 3), mode="RGB"):
    stream = io.BytesIO()
    Image.new(mode, size).save(stream, image_format)
    return stream.getvalue()


def image_file(filename="photo.png", data=None):
    if data is None:
        data = image_bytes()
    return FileStorage(stream=io.BytesIO(data), filename=filename)


class TestImageUploads(unittest.TestCase):

    def setUp(self):
        self.upload = mock.Mock(
            return_value={
                "secure_url": "https://res.cloudinary.com/mock/photo.png",
                "public_id": "roh/posters/mock",
            }
        )
        self.destroy = mock.Mock(return_value={"result": "ok"})
        self.patches = [
            mock.patch.object(posters.cloudinary.uploader, "upload", self.upload),
            mock.patch.object(posters.cloudinary.uploader, "destroy", self.destroy),
            mock.patch.dict(
                roh.app.config,
                {
                    "CLOUDINARY_CLOUD_NAME": "mock-cloud",
                    "CLOUDINARY_API_KEY": "mock-key",
                    "CLOUDINARY_API_SECRET": "mock-secret",
                },
            ),
        ]
        for patch in self.patches:
            patch.start()
        self.context = roh.app.app_context()
        self.context.push()

    def tearDown(self):
        self.context.pop()
        for patch in self.patches:
            patch.stop()

    def assert_rejected(self, file, message):
        with self.assertRaises(posters.ImageValidationError) as context:
            posters.upload(file)
        self.assertIn(message, str(context.exception))
        self.assertEqual(context.exception.status_code, 400)
        self.upload.assert_not_called()

    # ------------------------------------------------------------------
    # Formats

    def test_upload_valid_formats(self):
        for filename, image_format in (
            ("a.png", "PNG"),
            ("b.jpg", "JPEG"),
            ("c.jpeg", "JPEG"),
            ("d.webp", "WEBP"),
            ("E.PNG", "PNG"),
            ("f.JpEg", "JPEG"),
        ):
            self.upload.reset_mock()
            url, public_id = posters.upload(
                image_file(filename, image_bytes(image_format))
            )
            self.assertEqual(url, "https://res.cloudinary.com/mock/photo.png")
            self.assertEqual(public_id, "roh/posters/mock")
            self.upload.assert_called_once()

    def test_upload_arguments(self):
        posters.upload(image_file("photo.png"), folder="roh/posts")
        kwargs = self.upload.call_args.kwargs
        self.assertTrue(kwargs["public_id"].startswith("roh/posts/"))
        self.assertEqual(kwargs["overwrite"], False)
        self.assertEqual(kwargs["resource_type"], "image")
        self.assertEqual(kwargs["allowed_formats"], ["jpg", "png", "webp"])
        self.assertEqual(kwargs["api_key"], "mock-key")
        stream = self.upload.call_args.args[0]
        self.assertEqual(stream.name, "poster.png")
        self.assertEqual(stream.getvalue(), image_bytes())

        # Every upload gets its own random name so files never overwrite each other.
        posters.upload(image_file("photo.png"), folder="roh/posts")
        self.assertNotEqual(
            self.upload.call_args.kwargs["public_id"], kwargs["public_id"]
        )
        posters.upload(image_file("photo.png"))
        self.assertTrue(
            self.upload.call_args.kwargs["public_id"].startswith("roh/posters/")
        )

    def test_upload_invalid_extensions(self):
        for filename in (
            "photo.gif",
            "photo.bmp",
            "photo.txt",
            "photo",
            "photo.png.exe",
            ".png",
            "photo.svg",
        ):
            self.assert_rejected(
                image_file(filename), "Choose a JPEG, PNG, or WebP image."
            )

        gif = image_bytes("GIF")
        self.assert_rejected(
            image_file("animation.gif", gif), "Choose a JPEG, PNG, or WebP"
        )

    def test_upload_extension_must_match_format(self):
        self.assert_rejected(
            image_file("photo.jpg", image_bytes("PNG")),
            "The image format must match its file extension.",
        )
        self.assert_rejected(
            image_file("photo.png", image_bytes("JPEG")),
            "The image format must match its file extension.",
        )
        self.assert_rejected(
            image_file("photo.webp", image_bytes("GIF")),
            "The image format must match its file extension.",
        )

    def test_upload_unreadable_images(self):
        message = "This image could not be read. Choose a valid JPEG, PNG, or WebP."
        self.assert_rejected(image_file("empty.png", b""), message)
        self.assert_rejected(image_file("text.png", b"This is not an image."), message)
        self.assert_rejected(image_file("random.jpg", os.urandom(2048)), message)
        truncated = image_bytes("PNG", (64, 64))[:60]
        self.assert_rejected(image_file("truncated.png", truncated), message)
        self.assert_rejected(
            image_file("script.png", b"<script>alert(1)</script>"), message
        )

    # ------------------------------------------------------------------
    # Size and dimension boundaries

    def test_check_image_size_boundary(self):
        # IMAGE_MAX_MB is 10 so 10 MiB is largest accepted file
        limit = roh.app.config["IMAGE_MAX_MB"] * MIB
        self.assertEqual(posters.check_image_size(image_file(data=b"")), 0)
        self.assertEqual(
            posters.check_image_size(image_file(data=b"x" * (limit - 1))), limit - 1
        )
        file = image_file(data=b"x" * limit)
        self.assertEqual(posters.check_image_size(file), limit)
        self.assertEqual(file.stream.tell(), 0)

        with self.assertRaises(posters.ImageValidationError) as context:
            posters.check_image_size(image_file("folder/big.png", b"x" * (limit + 1)))
        self.assertEqual(
            str(context.exception), "big.png exceeds 10 MB. Choose a smaller image."
        )

    def test_upload_too_large_file(self):
        limit = roh.app.config["IMAGE_MAX_MB"] * MIB
        data = image_bytes()
        self.assert_rejected(
            image_file("big.png", data + b"\0" * (limit + 1 - len(data))),
            "big.png exceeds 10 MB",
        )

    def test_upload_megapixel_boundary(self):
        # 25,000,000 pixels is allowed, an additional row not allowed
        posters.upload(image_file("max.png", image_bytes("PNG", (5000, 5000), "L")))
        self.upload.assert_called_once()
        self.upload.reset_mock()
        self.assert_rejected(
            image_file("over.png", image_bytes("PNG", (5000, 5001), "L")),
            "Images must be 25 megapixels or smaller.",
        )
        self.assert_rejected(
            image_file("wide.png", image_bytes("PNG", (25_000_001, 1), "L")),
            "Images must be 25 megapixels or smaller.",
        )

    def test_upload_decompression_bomb(self):
        # Fault injection
        with mock.patch.object(posters.Image, "MAX_IMAGE_PIXELS", 100):
            self.assert_rejected(
                image_file("bomb.png", image_bytes("PNG", (20, 20))),
                "This image could not be read.",
            )

    # ------------------------------------------------------------------
    # Storage failures

    def test_upload_storage_failures(self):
        for error in (
            CloudinaryError("Server error"),
            OSError("Timed out"),
            TimeoutError("Timed out"),
        ):
            self.upload.side_effect = error
            with self.assertRaises(posters.ImageUploadError) as context:
                posters.upload(image_file())
            self.assertEqual(context.exception.status_code, 502)
            self.assertEqual(
                str(context.exception),
                "The image service could not save your upload. Please try again.",
            )

    def test_upload_unexpected_storage_failure_is_not_hidden(self):
        self.upload.side_effect = KeyError("secure_url")
        with self.assertRaises(KeyError):
            posters.upload(image_file())

    def test_delete(self):
        self.assertTrue(posters.delete(None))
        self.assertTrue(posters.delete(""))
        self.destroy.assert_not_called()

        self.assertTrue(posters.delete("roh/posts/abc"))
        self.assertEqual(self.destroy.call_args.args, ("roh/posts/abc",))
        self.assertEqual(self.destroy.call_args.kwargs["invalidate"], True)

        self.destroy.return_value = {"result": "not found"}
        self.assertTrue(posters.delete("roh/posts/missing"))

    def test_delete_failures(self):
        self.destroy.return_value = {"result": "error"}
        self.assertFalse(posters.delete("roh/posts/abc"))
        self.destroy.return_value = {}
        self.assertFalse(posters.delete("roh/posts/abc"))
        for error in (
            CloudinaryError("Server error"),
            OSError("Timed out"),
            ValueError("Bad"),
        ):
            self.destroy.side_effect = error
            self.assertFalse(posters.delete("roh/posts/abc"))


if __name__ == "__main__":
    unittest.main(verbosity=2, module="test_imageuploads")
