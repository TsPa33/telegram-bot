"""Manufacturer picture of a VIN from a saved answer: stored once, shared, never a reason to fail. Invented data, no network."""
import base64
import io
import json
import os
import sys

import pytest
from PIL import Image, ImageDraw
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

sys.path.insert(0, os.path.dirname(__file__))
import partsbond_sample as sample  # noqa: E402
from app.models.vin_evidence import VinEvidenceSnapshot as Evidence  # noqa: E402
from app.partsbond import PartsBondError, media  # noqa: E402
from app.services import partsbond_epc as epc, vehicle_images as vi, vehicle_source  # noqa: E402

OTHER_VIN = "ZZZDEM0PK2G100002"


def render(size=(400, 200)):
    image = Image.new("RGBA", size, (0, 0, 0, 0))
    ImageDraw.Draw(image).ellipse((100, 40, 299, 159), fill=(200, 30, 30, 255))
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


@pytest.fixture
def db(tmp_path, monkeypatch):
    engine = create_engine("sqlite:///" + str(tmp_path / "img.sqlite"))
    Evidence.__table__.create(engine)
    __import__('app.models', fromlist=['Account']).Account.__table__.create(engine)   # e-mails of the paid-access list
    monkeypatch.setenv("WAREHOUSE_VEHICLE_SOURCES_ENABLED", "true")
    vehicle_source._packages.clear()
    with Session(engine) as session, session.begin():
        for vin in (sample.VIN, OTHER_VIN):
            answer = sample.vin_answer()
            answer["data"]["vin"] = vin
            session.add(Evidence(**epc.raw_values(vin, "vin", {"vin": vin}, json.dumps(answer), origin="test")))
    yield lambda: Session(engine)
    engine.dispose()


def test_the_picture_of_a_saved_answer_is_kept_once_and_shared(db):
    calls = []

    def fetch(url):
        calls.append(url)
        return render()
    with db() as session, session.begin():
        sha = vi.capture(session, sample.VIN, download=fetch)
        again = vi.capture(session, sample.VIN, download=fetch)              # bound already: nothing is fetched
        other = vi.capture(session, OTHER_VIN, download=fetch)               # another VIN naming the same file
    assert sha and sha == again == other and calls == ["https://bigfiles.007vin.com/demo.png"]
    with db() as session:
        assert session.scalar(select(func.count()).select_from(Evidence).where(Evidence.source == vi.BLOB)) == 1
        row = vi.binding(session, sample.VIN).vehicle
        assert (row["manufacturer"], row["model"], row["generation"], row["origin"]) == ("DEMO", "D90", "D1", "partsbond_cdn")
        stored = base64.b64decode(vi.blob(session, sha).vehicle["webp"])
    with Image.open(io.BytesIO(stored)) as image:
        assert image.format == "WEBP" and "A" in image.getbands() and image.size == (200, 120)   # transparent, margins cut


def test_an_unavailable_picture_never_fails(db):
    def broken(url):
        raise PartsBondError("Зображення недоступне (404)")
    with db() as session, session.begin():
        assert vi.capture(session, sample.VIN, download=broken) is None
        assert vi.capture(session, sample.VIN, download=lambda url: b"not an image") is None
        assert vi.capture(session, "ZZZDEM0PK2G199999", download=broken) is None              # no saved answer at all
        assert vi.binding(session, sample.VIN) is None


@pytest.mark.parametrize("url", ["http://bigfiles.007vin.com/a.png", "https://evil.example/a.png", "https://bigfiles.007vin.com:8443/a.png",
                                 "https://user:pw@bigfiles.007vin.com/a.png"])
def test_only_the_providers_public_https_hosts_are_fetched(url):
    with pytest.raises(PartsBondError):
        media.check_url(url, resolve=lambda *a, **k: [(None, None, None, None, ("93.184.216.34", 443))])


def test_a_provider_host_resolving_to_a_private_address_is_refused():
    with pytest.raises(PartsBondError):
        media.check_url("https://bigfiles.007vin.com/a.png", resolve=lambda *a, **k: [(None, None, None, None, ("10.0.0.5", 443))])


def test_oversized_or_foreign_files_are_refused():
    with pytest.raises(PartsBondError):
        vi.prepare(b"GIF89a" + b"\0" * 100)
    with pytest.raises(PartsBondError):
        vi.prepare(b"\0" * (media.MAX_BYTES + 1))
