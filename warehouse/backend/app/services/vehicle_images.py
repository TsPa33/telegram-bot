"""Manufacturer picture of a VIN, taken from a VIN answer that is already saved (``data.full_imglogo``). No paid request is made for it.

The picture is kept once per content (SHA-256) and bound to the VIN, with the model and the generation it shows, in the shared
catalogue: every workspace that enters the VIN sees the same file without asking PartsBond again. A workspace's own photo of the
car always comes first; a missing picture never stops adding a car.

Storage backend: ``WAREHOUSE_VEHICLE_IMAGE_STORE`` = ``db`` (default, rows of ``vin_evidence_snapshots``). A file store on the
Debian server is a separate backend and is not connected yet (see docs/CARPOT_PARTSBOND_LIVE.md).
"""
import base64
import hashlib
import io
import logging
import os
import re
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.models.vin_evidence import VinEvidenceSnapshot as Evidence
from app.partsbond import PartsBondError

log = logging.getLogger(__name__)
PROVIDER = "partsbond"
BLOB, BINDING = "vehicle_image_blob", "vehicle_image"
BINDING_VERSION = "img-vin-v1"
NO_VIN = "00000000000000000"
MAX_SHOWN = 400_000                 # bytes of the stored WEBP, the limit of the vehicle package as well
LABEL = "Заводське зображення за VIN"


def backend():
    return os.getenv("WAREHOUSE_VEHICLE_IMAGE_STORE", "db")


def blob_version(sha):
    return "i" + sha[:19]


def binding(db, vin):
    return db.scalar(select(Evidence).where(Evidence.provider == PROVIDER, Evidence.vin == vin, Evidence.contract_version == BINDING_VERSION,
                                            Evidence.source == BINDING))


def blob(db, sha):
    row = db.scalar(select(Evidence).where(Evidence.provider == PROVIDER, Evidence.vin == NO_VIN, Evidence.contract_version == blob_version(sha),
                                           Evidence.source == BLOB))
    return row if row is not None and row.vehicle.get("sha256") == sha else None


def prepare(data):
    """Checked bytes -> WEBP with the transparent background kept and empty margins cut; refused when it stays too big."""
    from PIL import Image

    from app.partsbond import media

    original = media.inspect(data)
    with Image.open(io.BytesIO(data)) as image:
        image = image.convert("RGBA" if original["transparent"] else "RGB")
        if original["transparent"]:
            box = image.getchannel("A").getbbox()
            if box:
                image = image.crop(box)
        if max(image.size) > 1600:
            image.thumbnail((1600, 1600))
        for quality in (90, 80, 70, 60):
            out = io.BytesIO()
            image.save(out, "WEBP", quality=quality, method=6)
            shown = out.getvalue()
            if len(shown) <= MAX_SHOWN:
                break
        else:
            raise PartsBondError("Зображення завелике навіть після стиснення")
    info = media.inspect(shown)
    return shown, dict(info, original=original)


def keep(db, data, *, url, received):
    """One stored file per content. Returns its SHA-256."""
    shown, info = prepare(data)
    sha = info["sha256"]
    if blob(db, sha) is None:
        try:
            with db.begin_nested():
                db.add(Evidence(provider=PROVIDER, vin=NO_VIN, contract_version=blob_version(sha), source=BLOB, status="validated", missing=[],
                                logo_field_available=True, vehicle=dict(sha256=sha, media_type=info["media_type"], width=info["width"], height=info["height"],
                                                                        transparent=info["transparent"], original=info["original"], url=url,
                                                                        received=received, storage=backend(), webp=base64.b64encode(shown).decode())))
        except IntegrityError:
            pass                                    # the same picture stored by a parallel request
    return sha


def bind(db, vin, sha, *, url, manufacturer=None, model=None, generation=None, origin):
    row = binding(db, vin)
    value = dict(sha256=sha, url=url, manufacturer=manufacturer, model=model, generation=generation, origin=origin,
                 bound_at=datetime.now(timezone.utc).isoformat())
    if row is None:
        try:
            with db.begin_nested():
                db.add(Evidence(provider=PROVIDER, vin=vin, contract_version=BINDING_VERSION, source=BINDING, status="validated", missing=[],
                                logo_field_available=True, vehicle=value))
        except IntegrityError:
            return binding(db, vin)
    elif row.vehicle.get("sha256") != sha:
        row.vehicle = {**value, "previous": row.vehicle.get("sha256")}
    db.flush()
    return binding(db, vin)


def identity_of(answer):
    from app.partsbond import vehicle

    car = vehicle.normalize(answer)
    facts = {f["key"]: f["value"] for f in car["facts"]}
    return car["image_url"], dict(manufacturer=facts.get("manufacturer"), model=facts.get("model"), generation=facts.get("generation_code"))


def capture(db, vin, *, download=None):
    """The picture of a VIN from its saved answer. Never raises: a missing picture only means the card keeps its illustration."""
    from app.partsbond import media
    from app.services import partsbond_epc, vehicle_source

    try:
        found = binding(db, vin)
        if found is not None and blob(db, found.vehicle["sha256"]) is not None:
            return found.vehicle["sha256"]
        answer = partsbond_epc.Store(db, vin).get("vin", {"vin": vin})
        if answer is None:
            return None
        url, names = identity_of(answer)
        package = vehicle_source.find(db, vin)
        image = (package or {}).get("image")
        if image:                                   # already reviewed in the shared package of this VIN: no download
            sha = keep(db, base64.b64decode(image["webp"]), url=url or None, received=package["received"])
            return bind(db, vin, sha, url=url or None, origin="vehicle_package", **names).vehicle["sha256"]
        if not url:
            return None
        same = db.scalar(select(Evidence).where(Evidence.provider == PROVIDER, Evidence.source == BLOB, Evidence.vehicle["url"].as_string() == url).limit(1))
        if same is not None:                        # one picture serves every VIN that names the same file
            return bind(db, vin, same.vehicle["sha256"], url=url, origin="same_url", **names).vehicle["sha256"]
        data = (download or media.download)(url)    # https, provider host, public address, size and format checked
        sha = keep(db, data, url=url, received=datetime.now(timezone.utc).date().isoformat())
        return bind(db, vin, sha, url=url, origin="partsbond_cdn", **names).vehicle["sha256"]
    except Exception:                               # the picture is optional by design
        log.warning("Vehicle image of a VIN is not available", exc_info=True)
        return None


def capture_later(vin):
    """After a VIN answer was saved: fetch the picture in the background, in its own session."""
    import threading

    from sqlalchemy.orm import Session

    from app.db import engine as make_engine

    def work():
        engine = None
        try:
            engine = make_engine()
            with Session(engine) as db, db.begin():
                capture(db, vin)
        except Exception:                           # no database or a lost connection: the card keeps its illustration
            log.warning("Vehicle image was not kept", exc_info=True)
        finally:
            if engine is not None:
                engine.dispose()

    thread = threading.Thread(target=work, name="vehicle-image-" + vin, daemon=True)
    RUNNING.append(thread)
    thread.start()
    RUNNING[:] = [t for t in RUNNING if t.is_alive()]


RUNNING = []                                        # background pictures of this process; tests wait for them


def images(db, vins):
    """{VIN: SHA-256} of stored pictures."""
    if not vins:
        return {}
    rows = db.execute(select(Evidence.vin, Evidence.vehicle["sha256"].as_string()).where(
        Evidence.provider == PROVIDER, Evidence.source == BINDING, Evidence.vin.in_(set(vins))))
    return {vin: sha for vin, sha in rows if sha and re.fullmatch("[a-f0-9]{64}", sha)}


def image(key):
    """Bytes of a stored picture by its SHA-256."""
    if not re.fullmatch("[a-f0-9]{64}", key or ""):
        return None
    from sqlalchemy.orm import Session

    from app.db import engine

    with Session(engine()) as db:
        row = blob(db, key)
        return base64.b64decode(row.vehicle["webp"]) if row is not None else None
