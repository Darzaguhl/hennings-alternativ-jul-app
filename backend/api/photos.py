"""Profile pictures. Anyone may have one. Every upload is redrawn as a small square JPEG, so
nothing from the original file is kept: not where it was taken, nor anything that isn't a picture. Files get
random names; with the storage bucket anyone who has a picture's address can open it."""

import io
import logging
import uuid

from django.core.files.base import ContentFile
from PIL import Image, ImageOps

from .storage_errors import storing

log = logging.getLogger(__name__)

SIDE = 512
MAX_BYTES = 8 * 1024 * 1024
# A small file can unpack to an enormous picture; anyone who signs up may upload, so say no before decoding.
MAX_PIXELS = 60_000_000
FORMATS = {"JPEG", "PNG", "WEBP"}


class PhotoError(Exception):
    pass


def url(user, request=None):
    """The picture's address, or None."""
    if not user.avatar:
        return None
    address = user.avatar.url
    if request is not None and address.startswith("/"):
        return request.build_absolute_uri(address)  # local storage gives a path only
    return address


def _square(upload) -> bytes:
    if upload.size > MAX_BYTES:
        raise PhotoError("Bildet er for stort (maks 8 MB).")
    try:
        with Image.open(upload) as picture:
            if picture.format not in FORMATS:
                raise PhotoError("Bruk et bilde i JPEG-, PNG- eller WebP-format.")
            if picture.width * picture.height > MAX_PIXELS:
                raise PhotoError("Bildet har for mange piksler. Velg et mindre bilde.")
            picture.draft("RGB", (SIDE, SIDE))  # a large JPEG is read smaller, which saves memory
            upright = ImageOps.exif_transpose(picture).convert("RGB")
        square = ImageOps.fit(upright, (SIDE, SIDE))
        out = io.BytesIO()
        square.save(out, "JPEG", quality=85)
    except PhotoError:
        raise
    except Exception as err:  # noqa: BLE001 -- whatever Pillow can't read is simply not a picture
        raise PhotoError("Kunne ikke lese bildet.") from err
    return out.getvalue()


def _delete_file(name, storage):
    if not name:
        return
    try:
        storage.delete(name)
    except Exception:  # noqa: BLE001 -- a file left behind must not stop the change
        log.warning("Could not delete a profile picture", exc_info=True)


def save(user, upload):
    data = _square(upload)
    old = user.avatar.name if user.avatar else ""
    with storing():
        user.avatar.save(f"{uuid.uuid4().hex}.jpg", ContentFile(data), save=False)
    user.save(update_fields=["avatar"])
    _delete_file(old, user.avatar.storage)


def remove(user):
    old = user.avatar.name if user.avatar else ""
    if not old:
        return
    storage = user.avatar.storage
    user.avatar = None
    user.save(update_fields=["avatar"])
    _delete_file(old, storage)
