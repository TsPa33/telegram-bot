"""Read-only Warehouse view of a saved catalogue. Opening a card never starts a provider request and never writes stock."""
import gzip
import json
import os
import re
import threading
from collections import OrderedDict
from pathlib import Path

from app.partsbond import CONTRACT, SCHEMA, PartsBondError, media

PLAN_PARTS, PARTSBOND_CACHE = "plan_parts", "partsbond_cache"
APPLICABILITY = {"condition_matched": "Підходить за кодами VIN", "marked": "Позначено каталогом", "conflict": "Інша комплектація",
                 "not_marked": "Інший варіант", "unknown": "Не визначено"}
STATUS = {"confirmed": "Підтверджено", "candidate": "Потребує перевірки", "unresolved": "Немає типу в довіднику", "excluded_from_sale": "Не продається окремо"}
_loaded, _lock = OrderedDict(), threading.Lock()


def provider(env=os.environ):
    """The configured source of vehicle data. Plan.Parts stays the default and nothing falls back from one to another."""
    value = env.get("WAREHOUSE_VEHICLE_DATA_PROVIDER", "").strip() or PLAN_PARTS
    if value not in (PLAN_PARTS, PARTSBOND_CACHE):
        raise PartsBondError("Невідомий постачальник даних автомобіля")
    return value


def folder(account_id, env=os.environ):
    """The private directory, only for workspaces named in the pilot list."""
    allowed = {a.strip() for a in env.get("WAREHOUSE_PARTSBOND_ACCOUNTS", "").split(",") if a.strip()}
    root = env.get("WAREHOUSE_PARTSBOND_DIR", "").strip()
    try:
        enabled = provider(env) == PARTSBOND_CACHE
    except PartsBondError:
        return None
    return Path(root) if enabled and root and str(account_id) in allowed else None


def catalogue_path(root, vin):
    return Path(root) / "catalogues" / (vin + ".json.gz")


def save(root, catalogue):
    from app.partsbond.store import write_atomic

    write_atomic(catalogue_path(root, catalogue["vehicle"]["vin"]),
                 gzip.compress(json.dumps(catalogue, ensure_ascii=False, separators=(",", ":")).encode(), mtime=0))


def load(root, vin):
    """Built catalogue of this exact VIN or None."""
    if not re.fullmatch(r"[A-HJ-NPR-Z0-9]{17}", vin or ""):
        return None
    path = catalogue_path(root, vin)
    try:
        stamp = path.stat().st_mtime_ns
    except OSError:
        return None
    with _lock:
        saved = _loaded.get(str(path))
        if saved and saved[0] == stamp:
            _loaded.move_to_end(str(path))
            return saved[1]
        data = json.loads(gzip.decompress(path.read_bytes()))
        if data.get("contract") != CONTRACT or data.get("schema") != SCHEMA or data["vehicle"]["vin"] != vin:
            return None
        data["by_node"] = {}
        for row in data["rows"]:
            data["by_node"].setdefault(row["node"], []).append(row)
        data["node_ids"] = {key: f"n{i}" for i, key in enumerate(data["tree"]["order"])}
        data["node_keys"] = {i: key for key, i in data["node_ids"].items()}
        _loaded[str(path)] = (stamp, data)
        while len(_loaded) > 3:
            _loaded.popitem(last=False)
        return data


def title(node):
    """A readable node name: the provider repeats it for every variant after a dollar sign."""
    if node.get("name_uk"):
        return node["name_uk"]
    return re.sub(r"\s+", " ", node["name"].split("$")[0]).strip(" ,")


def breadcrumbs(data, key):
    out = []
    while key:
        node = data["tree"]["nodes"][key]
        out.append(dict(id=data["node_ids"][key], name=title(node)))
        key = node["parent"]
    return out[::-1]


def children(data, key):
    out = []
    for k in data["tree"]["order"]:
        node = data["tree"]["nodes"][k]
        if node["parent"] != key:
            continue
        rows = data["by_node"].get(k, [])
        out.append(dict(id=data["node_ids"][k], name=title(node), has_children=node["has_child"],
                        loaded=node["has_child"] or k in data["diagrams"], available=node["marked"] is not False and not node.get("contradiction"),
                        note=node.get("contradiction") or ("" if node["marked"] is not False else "інший варіант комплектації"),
                        parts=sum(r["applicability"] in ("condition_matched", "marked") for r in rows)))
    return out


def summary(data, vehicle, *, can_edit, admin):
    """Texts are sent as `text`: the permission filter of the API removes every `value` as money."""
    car = data["vehicle"]
    out = dict(
        available=True, name=" ".join(f["value"] for f in car["facts"] if f["key"] in ("manufacturer", "model", "model_year")),
        facts=[dict(key=f["key"], label=f["label"], text=f["value"]) for f in car["facts"]],
        equipment=[dict(group=group, items=[dict(name=i["name"], present=i["present"]) for i in items]) for group, items in car["equipment"].items()],
        image=dict(url=f"/api/v1/vehicles/{vehicle.id}/factory-catalogue/image", width=data["image"]["shown"]["width"], height=data["image"]["shown"]["height"],
                   note="Заводське зображення моделі, не фото цього автомобіля") if data.get("image") else None,
        groups=children(data, None), plan_total=len(data["plan"]), suggestions=suggestions(car, vehicle) if can_edit else [],
        complete=data["stats"]["tree"]["complete"], private=[dict(label=p["label"], text=p["value"]) for p in car["private"]] if can_edit else [])
    if admin:
        out["diagnostics"] = dict(stats=data["stats"], comparison=data.get("comparison"), agreement=data["agreement"], provider=data["provider"])
    return out


# card field -> fact; the value must be one the card already understands
FIELDS = {"fuel_type": ("fuel", "Паливо"), "transmission": ("transmission", "КПП"), "drive_type": ("drive", "Привід"),
          "engine_displacement_l": ("displacement", "Об’єм двигуна"), "engine_code": ("engine_code", "Код двигуна")}
RESETS_KTYPE = {"fuel_type", "engine_displacement_l", "engine_code"}  # changing these makes the Warehouse drop the saved modification
CARD_DRIVE = {"Повний": "AWD", "Передній": "FWD", "Задній": "RWD"}


def suggestions(car, vehicle):
    """Values for empty fields of the card. A filled field belongs to the user and is never proposed for replacement."""
    facts, out = {f["key"]: f["value"] for f in car["facts"]}, []
    for field, (key, label) in FIELDS.items():
        value = facts.get(key)
        if not value or getattr(vehicle, field, None) not in (None, "") or field in RESETS_KTYPE and vehicle.ktype:
            continue
        if field == "engine_displacement_l":
            value = value.split(" ")[0].replace(",", ".")
        if field == "drive_type":
            value = CARD_DRIVE.get(value)
        if value:
            out.append(dict(field=field, label=label, text=value))
    return out


def public_row(row, admin=False):
    """Factory condition codes are diagnostics: an ordinary user sees only the conclusion."""
    m = row["mapping"]
    out = dict(id=row["id"].rsplit("#", 1)[1], number=row["pnum"], oem=row["oem_raw"], name=m["name"] or row["name_uk"] or row["name"], original=row["name"],
                side=row["side"], position=row["position"], quantity=row["quantity"], detail=row["model"] if admin or len(row["model"]) <= 40 else "",
                applicability=row["applicability"], applicability_label=APPLICABILITY[row["applicability"]],
                status=m["status"], status_label=STATUS[m["status"]], part_class=m["part_class"])
    if admin:
        out.update(remark=row["remark"], conditions=[c for c in row["conditions"] if c["met"] is not None])
    return out


def node_view(data, node_id, root=None, admin=False):
    key = data["node_keys"].get(node_id)
    if key is None:
        return None
    node = data["tree"]["nodes"][key]
    out = dict(id=node_id, name=title(node), original=node["name"], path=breadcrumbs(data, key), note=node.get("contradiction") or "", children=[], parts=[], diagram=None)
    if node["has_child"]:
        return {**out, "children": children(data, key)}
    picture = data["diagrams"].get(key)
    if picture is None:
        return {**out, "note": "Вміст цього вузла ще не завантажено"}
    out["parts"] = [public_row(r, admin) for r in data["by_node"].get(key, [])]
    out["diagram"] = dict(width=picture["width"], height=picture["height"], has_image=diagram_file(root, picture) is not None, hotspots=picture["hotspots"])
    return out


def diagram_file(root, picture):
    """A diagram that was lawfully saved on this server, found by the checksum of its address."""
    if root is None or not picture or not picture["url"]:
        return None
    import hashlib

    path = Path(root) / "media" / "diagrams" / hashlib.sha256(picture["url"].encode()).hexdigest()
    return path if path.is_file() else None


def search(data, query, limit=60, admin=False):
    """By OEM number (at least 4 characters, any separators) or by name in either language."""
    query = re.sub(r"\s+", " ", query).strip()
    code, words = re.sub(r"[^A-Za-z0-9]", "", query).upper(), query.casefold().split()
    numeric = len(code) >= 4 and any(c.isdigit() for c in code)
    if not numeric and len(query) < 3:
        return dict(items=[], total=0)
    found = []
    for row in data["rows"]:
        if numeric:
            hit = re.sub(r"[^A-Za-z0-9]", "", row["oem_raw"]).upper().startswith(code)
        else:
            text = " ".join((row["mapping"]["name"] or "", row["name_uk"], row["name"])).casefold()
            hit = all(w in text for w in words)
        if hit:
            found.append(row)
    order = list(APPLICABILITY)
    found.sort(key=lambda r: order.index(r["applicability"]))
    return dict(total=len(found), items=[dict(public_row(r, admin), node=data["node_ids"][r["node"]], path=breadcrumbs(data, r["node"])) for r in found[:limit]])


def plan_view(data, *, q="", category="", status="", priced=False, offset=0, limit=100):
    words = q.casefold().split()
    items = [p for p in data["plan"] if (not category or p["category"] == category) and (not status or p["status"] == status)
             and (not priced or p.get("reference"))
             and all(w in (p["name"] + " " + " ".join(p["oem"])).casefold() for w in words)]
    categories = {}
    for p in data["plan"]:
        categories[p["category"]] = categories.get(p["category"], 0) + 1
    return dict(total=len(items), priced=sum(bool(p.get("reference")) for p in data["plan"]), categories=[dict(name=k, count=v) for k, v in sorted(categories.items())],
                items=[dict(id=p["id"], name=p["name"], category=p["category"], subcategory=p["subcategory"], side=p["side"], position=p["position"],
                            part_class=p["part_class"], status=p["status"], status_label=STATUS[p["status"]], fitment=p["fitment"],
                            fitment_label=APPLICABILITY[p["fitment"]], oem=p["oem"][:12], oem_total=len(p["oem"]), reference_quantity=p["reference_quantity"],
                            part_of=p["part_of"], reference=p.get("reference"), nodes=[dict(id=data["node_ids"][n], name=title(data["tree"]["nodes"][n])) for n in p["nodes"][:4]])
                       for p in items[offset:offset + limit]])


def image_bytes(root, data):
    """The trimmed render, checked against the checksum recorded at import."""
    if not data.get("image"):
        return None
    path = Path(root) / "media" / (data["image"]["shown"]["sha256"] + ".webp")
    if not path.is_file():
        return None
    raw = path.read_bytes()
    return raw if media.inspect(raw)["sha256"] == data["image"]["shown"]["sha256"] else None
