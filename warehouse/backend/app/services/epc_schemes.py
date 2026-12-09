"""Factory diagrams of the part numbers of one VIN, taken from its saved EPC answers. No paid request is made.

Every node answer names its diagram (``img.imagePath``, a file of the provider's CDN) and the hotspots of its position numbers.
For each OEM number of the vehicle package the diagrams of its nodes and the points of its position are kept as a shared
``part_reference`` (the same rows the plan already shows), so every workspace sees them. A diagram file is fetched once,
checked like any external file (https, provider host, public address, size, format) and stored as WEBP. Numbers that already
have diagrams are left as they are. A failure leaves the plan without that diagram; it never blocks anything.
"""
import io
import logging
from collections import defaultdict
from datetime import date

from PIL import Image

from app.partsbond import PartsBondError, media

log = logging.getLogger(__name__)
FULL, THUMB = 1600, 360
MAX_FILES = 450                    # diagrams of one VIN in one run; a full modern car has ~300


def webp(data, side, limit):
    """Proportional WEBP: points are shares of width and height, so they stay right after scaling. Nothing is cut."""
    with Image.open(io.BytesIO(data)) as image:
        image = image.convert("RGBA" if "A" in image.getbands() else "RGB")
        image.thumbnail((side, side))
        for quality in (85, 75, 65, 55):
            out = io.BytesIO()
            image.save(out, "WEBP", quality=quality, method=6)
            if len(out.getvalue()) <= limit:
                return out.getvalue()
    raise PartsBondError("Схема завелика")


def entries(data, codes):
    """{OEM: [(diagram url, position number, [(x, y)])]} from a saved normalised catalogue."""
    out = defaultdict(list)
    for row in data["rows"]:
        if row["oem"] not in codes or not row["pnum"]:
            continue
        diagram = data["diagrams"].get(row["node"]) or {}
        points = [(round(h["x"] + h["w"] / 2, 4), round(h["y"] + h["h"] / 2, 4)) for h in diagram.get("hotspots", []) if h["key"] == row["pnum"]]
        known = [u for u, _, _ in out[row["oem"]]]
        if diagram.get("url") and points and diagram["url"] not in known and len(out[row["oem"]]) < 3 and len(row["pnum"]) <= 10:
            out[row["oem"]].append((diagram["url"], row["pnum"], [p for p in points if 0 <= p[0] <= 1 and 0 <= p[1] <= 1][:40]))
    return {code: [s for s in found if s[2]] for code, found in out.items() if any(s[2] for s in found)}


def attach(factory, vin, *, download=None):
    """Keep the diagrams of one VIN. Returns counts; never raises."""
    from app.services import part_reference, partsbond_epc, vehicle_source

    try:
        with factory() as db:
            data = partsbond_epc.saved_catalogue(db, vin)
            package = vehicle_source.find(db, vin)
            if not data or not package:
                return dict(numbers=0, diagrams=0, reason="немає каталогу або пакета")
            manufacturer = package["report"]["manufacturer"]
            codes = {part_reference.number(c) for p in package["parts"] for c in p["oem"]}
            known = part_reference.find(db, [(manufacturer, c) for c in codes])
        todo = {c: s for c, s in entries(data, codes).items() if (part_reference.maker(manufacturer), c) not in known}
        files, failed, stored = {}, 0, 0
        for code, schemes in sorted(todo.items()):
            kept = []
            for url, pnum, points in schemes:
                if url not in files:
                    if len(files) >= MAX_FILES:
                        continue
                    try:
                        raw = (download or media.download)(url)
                        files[url] = (webp(raw, FULL, part_reference.MAX_IMAGE), webp(raw, THUMB, 120_000))
                    except Exception:                       # one missing diagram leaves only its own positions without a picture
                        files[url] = None
                        failed += 1
                if files.get(url):
                    kept.append(dict(image=files[url][0], thumb=files[url][1], number=pnum, points=points))
            if not kept:
                continue
            with factory() as db, db.begin():
                part_reference.store(db, dict(provider="partsbond", vin=vin, manufacturer=manufacturer, oem=code, observed=date.today().isoformat(),
                                              pictures=[], schemes=kept, price=None, attributes=[]))
            stored += 1
        return dict(numbers=stored, diagrams=sum(1 for v in files.values() if v), failed=failed, already=len(known))
    except Exception:
        log.warning("EPC diagrams of a VIN were not kept", exc_info=True)
        return dict(numbers=0, diagrams=0, reason="помилка обробки схем")
