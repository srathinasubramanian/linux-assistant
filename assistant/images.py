"""Pictures the user attaches to a message: checked here before they reach a model or a file."""
from __future__ import annotations

import base64
import binascii
import re

MAX_IMAGES = 4                    # per message
MAX_BYTES = 5 * 1024 * 1024       # per picture (Claude's limit)
MAX_THUMB = 80_000                # characters, for the small preview kept in the chat
RECENT_TURNS = 3                  # pictures from older messages aren't sent to the model again

_MAGIC = {
    "image/png": lambda b: b.startswith(b"\x89PNG\r\n\x1a\n"),
    "image/jpeg": lambda b: b.startswith(b"\xff\xd8\xff"),
    "image/gif": lambda b: b[:6] in (b"GIF87a", b"GIF89a"),
    "image/webp": lambda b: b[:4] == b"RIFF" and b[8:12] == b"WEBP",
}
_THUMB = re.compile(r"^data:image/(png|jpeg|webp);base64,[A-Za-z0-9+/]+={0,2}$")


class BadImage(ValueError):
    pass


def check(image) -> dict:
    """{"media_type", "data" (base64)} from the browser -> the same, verified."""
    if not isinstance(image, dict):
        raise BadImage("not a picture")
    media_type, data = image.get("media_type"), image.get("data")
    if media_type not in _MAGIC or not isinstance(data, str):
        raise BadImage("only PNG, JPEG, GIF and WebP pictures can be attached")
    if len(data) > MAX_BYTES * 4 // 3 + 4:
        raise BadImage("the picture is larger than 5 MB")
    try:
        raw = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        raise BadImage("the picture data is damaged") from None
    if not raw or len(raw) > MAX_BYTES:
        raise BadImage("the picture is empty or larger than 5 MB")
    if not _MAGIC[media_type](raw):
        raise BadImage(f"the file is not really a {media_type.split('/')[1].upper()} picture")
    return {"media_type": media_type, "data": data}


def check_thumb(thumb) -> str:
    if not isinstance(thumb, str) or len(thumb) > MAX_THUMB or not _THUMB.match(thumb):
        raise BadImage("bad picture preview")
    return thumb


def size_kb(image: dict) -> int:
    return len(image.get("data", "")) * 3 // 4 // 1024


def recent_image_entries(history: list) -> set:
    """Indexes of the user messages whose pictures are still sent to the model."""
    idx = [i for i, e in enumerate(history) if e.get("role") == "user" and e.get("images")]
    return set(idx[-RECENT_TURNS:])
