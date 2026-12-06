"""Small, server-side Cloudinary integration. No credentials reach templates."""

import io
import uuid
import warnings
from pathlib import Path

import cloudinary.uploader
from cloudinary.exceptions import Error
from flask import current_app
from PIL import Image, UnidentifiedImageError

MIB = 1024 * 1024


class ImageValidationError(ValueError):
    status_code = 400


class ImageUploadError(RuntimeError):
    status_code = 502


def _credentials():
    config = current_app.config
    return {
        key: config["CLOUDINARY_" + key.upper()]
        for key in ("cloud_name", "api_key", "api_secret")
    }


def check_image_size(file):
    max_mb = current_app.config["IMAGE_MAX_MB"]
    size = file.stream.seek(0, io.SEEK_END)
    file.stream.seek(0)
    if size > max_mb * MIB:
        raise ImageValidationError(f"{Path(file.filename).name} exceeds {max_mb} MB. Choose a smaller image.")
    return size


def upload(file, folder="roh/posters"):
    check_image_size(file)
    data = file.stream.read()
    formats = {".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG", ".webp": "WEBP"}
    extension = Path(file.filename).suffix.lower()
    if extension not in formats:
        raise ImageValidationError("Choose a JPEG, PNG, or WebP image.")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data)) as image:
                if image.format != formats[extension]:
                    raise ImageValidationError("The image format must match its file extension.")
                if image.width * image.height > 25_000_000:
                    raise ImageValidationError("Images must be 25 megapixels or smaller.")
                image.verify()
    except (
        UnidentifiedImageError,
        OSError,
        SyntaxError,
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
    ) as error:
        raise ImageValidationError("This image could not be read. Choose a valid JPEG, PNG, or WebP.") from error
    stream = io.BytesIO(data)
    stream.name = "poster" + extension
    try:
        result = cloudinary.uploader.upload(
            stream,
            **_credentials(),
            resource_type="image",
            public_id=folder + "/" + uuid.uuid4().hex,
            overwrite=False,
            allowed_formats=["jpg", "png", "webp"],
            timeout=30,
        )
    except (Error, OSError) as error:
        current_app.logger.warning("Cloudinary image upload failed: %s", type(error).__name__)
        raise ImageUploadError("The image service could not save your upload. Please try again.") from error
    return result["secure_url"], result["public_id"]


def delete(public_id):
    if not public_id:
        return True
    try:
        result = cloudinary.uploader.destroy(
            public_id,
            **_credentials(),
            resource_type="image",
            invalidate=True,
            timeout=30,
        )
        if result.get("result") in ("ok", "not found"):
            return True
    except (Error, OSError, ValueError):
        pass
    current_app.logger.error("Cloudinary cleanup needs retry: public_id=%s", public_id)
    return False
