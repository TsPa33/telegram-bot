"""Vehicle renders and diagrams. Files come from the private package; a download needs an allowlisted host and a person."""
import hashlib
import io
import ipaddress
import socket
from urllib.parse import urlsplit

import httpx
from PIL import Image

from app.partsbond import PartsBondError

HOSTS = {"bigfiles.007vin.com", "structimgsnew.007vin.com", "phyimgs.007vin.com"}
MAX_BYTES, MAX_PIXELS = 12 * 1024 * 1024, 24_000_000
FORMATS = {"PNG": "image/png", "WEBP": "image/webp", "JPEG": "image/jpeg"}


def check_url(url, resolve=socket.getaddrinfo):
    """https, a host of the provider and a public address: the URL itself comes from an external response."""
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.hostname not in HOSTS or parts.port not in (None, 443) or parts.username or parts.password:
        raise PartsBondError("Адреса зображення не дозволена")
    for *_, address in resolve(parts.hostname, 443, proto=socket.IPPROTO_TCP):
        if not ipaddress.ip_address(address[0]).is_global:
            raise PartsBondError("Адреса зображення не дозволена")
    return url


def inspect(data):
    """Format, size and transparency from the bytes themselves, never from a name or a header."""
    if not data or len(data) > MAX_BYTES:
        raise PartsBondError("Некоректний розмір файла зображення")
    try:
        with Image.open(io.BytesIO(data)) as image:
            if image.format not in FORMATS or image.width * image.height > MAX_PIXELS or getattr(image, "is_animated", False):
                raise PartsBondError("Формат зображення не підтримується")
            image.load()
            return dict(sha256=hashlib.sha256(data).hexdigest(), media_type=FORMATS[image.format], width=image.width,
                        height=image.height, transparent="A" in image.getbands())
    except PartsBondError:
        raise
    except Exception:
        raise PartsBondError("Файл не є зображенням") from None


def trimmed(data):
    """The same picture without empty transparent margins, so the car fills the card. Nothing visible is cut."""
    info = inspect(data)
    if not info["transparent"]:
        return data
    with Image.open(io.BytesIO(data)) as image:
        image = image.convert("RGBA")
        box = image.getchannel("A").getbbox()
        if not box or box == (0, 0, *image.size):
            return data
        out = io.BytesIO()
        image.crop(box).save(out, "WEBP", quality=90, method=6)
        return out.getvalue()


def download(url, transport=None, resolve=socket.getaddrinfo):
    """One picture. Called by a person from the command line only."""
    check_url(url, resolve)
    from app.partsbond.transport import _paid_guard
    _paid_guard()                                       # images are part of the paid PartsBond service
    with httpx.Client(transport=transport, timeout=30, follow_redirects=False) as client, client.stream("GET", url) as response:
        if response.status_code != 200:
            raise PartsBondError(f"Зображення недоступне ({response.status_code})")
        data = bytearray()
        for chunk in response.iter_bytes():
            data.extend(chunk)
            if len(data) > MAX_BYTES:
                raise PartsBondError("Файл зображення завеликий")
    inspect(bytes(data))
    return bytes(data)
