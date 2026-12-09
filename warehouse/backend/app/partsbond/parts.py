"""One catalogue row = one occurrence of a part in a node. Rows, parts, OEM and physical pieces are different things."""
import re

from app.partsbond import PartsBondError

SIDES = {"left": "left", "l.h": "left", "lh": "left", "right": "right", "r.h": "right", "rh": "right"}
POSITIONS = {"front": "front", "forward": "front", "ago": "front", "rear": "rear", "behind": "rear", "back": "rear"}


def split_label(label):
    """(base name, qualifiers). The provider joins them with Latin or Chinese commas and marks sub-positions with '*'."""
    text = re.sub(r"\s+", " ", str(label or "").replace("，", ",").replace("*", " ")).strip()
    parts = [p.strip(" .;") for p in text.split(",")]
    parts = [p for p in parts if p]
    return (parts[0], parts[1:]) if parts else ("", [])


def stated(text):
    """(sides, positions) named in a text. 'L.H.D' is the steering side of the car, not the side of a part."""
    words = re.findall(r"[a-z]+(?:\.[a-z]+)?", re.sub(r"\b[lr]\.?h\.?d\b", " ", text.casefold()))
    return {SIDES[w] for w in words if w in SIDES}, {POSITIONS[w] for w in words if w in POSITIONS}


def placement(base, qualifiers, model, node_name):
    """Stated by the row, then by its node, otherwise unknown. Two different sides in one text prove nothing."""
    own = " ".join([*qualifiers, str(model or ""), base if "door" in base.casefold() else ""])
    node = re.sub(r"\(.*?\)|（.*?）", " ", node_name.split("$")[0])
    result = []
    for mine, theirs in zip(stated(own), stated(node)):
        found = mine or theirs
        result.append(found.pop() if len(found) == 1 else "unknown")
    return tuple(result)


def quantity(value):
    """The stated number for this position, or None. Zero, negative and textual values say nothing about the car."""
    text = str(value or "").strip()
    return int(text) if text.isdigit() and 0 < int(text) <= 500 else None


def occurrence(node, row, index):
    base, qualifiers = split_label(row.get("label"))
    side, position = placement(base, qualifiers, row.get("model"), node["name"])
    raw = str(row.get("pid") or "").strip()
    flag = row.get("colorvalue")
    flag = int(flag) if isinstance(flag, str) and flag.strip() in ("0", "1") else flag
    if flag not in (0, 1, None):
        flag = None                                 # an unknown mark says nothing: applicability stays «unknown»
    return dict(id=f"{node['key']}#{index}", node=node["key"], pnum=str(row.get("pnum") or "").strip(), oem_raw=raw,
                oem=re.sub(r"\s+", "", raw).upper(), name=str(row.get("label") or ""), base=base, qualifiers=qualifiers,
                side=side, position=position, quantity_raw=str(row.get("quantity") or ""), quantity=quantity(row.get("quantity")),
                model=str(row.get("model") or ""), remark=str(row.get("remark") or ""), condition=str(row.get("condition") or ""),
                supersession=str(row.get("isreplace") or ""), marked=None if flag is None else flag == 1)


def number(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def diagram(body):
    """Hotspots as fractions of the image, so they fit any displayed size. None when the size is not known."""
    image = body.get("img") or {}
    points = image.get("imgPoints") or {}
    width, height = number(points.get("imageWidth")), number(points.get("imageHeight"))
    spots = []
    for h in points.get("hotspots") or []:
        x, y, x2, y2 = (number(h.get(k)) for k in ("hsX", "hsY", "maxX", "maxY"))
        if None in (x, y, x2, y2) or not width or not height:
            continue
        left, right, top, bottom = min(x, x2), max(x, x2), min(y, y2), max(y, y2)
        if right <= 0 or bottom <= 0 or left >= width or top >= height:
            continue  # wholly outside the picture
        left, top, right, bottom = max(0, left), max(0, top), min(width, right), min(height, bottom)
        spots.append(dict(key=str(h.get("hsKey") or "").strip(), x=round(left / width, 5), y=round(top / height, 5),
                          w=round((right - left) / width, 5), h=round((bottom - top) / height, 5)))
    return dict(url=str(image.get("imagePath") or ""), width=int(width) if width else None, height=int(height) if height else None,
                hotspots=spots, hotspots_raw=len(points.get("hotspots") or []))


def normalize_node(node, body):
    detail = body["data"].get("part_detail") if isinstance(body.get("data"), dict) else None
    if isinstance(detail, list) and detail and all(isinstance(g, dict) for g in detail):
        detail = [detail]                           # one group written without its own list
    if not isinstance(detail, list) or not all(isinstance(g, list) for g in detail):
        raise PartsBondError("Невідомий формат списку деталей вузла")
    if str(body["data"].get("mid", node["mid"])) != node["mid"]:
        raise PartsBondError("Відповідь належить іншому вузлу")
    rows = [occurrence(node, row, i) for i, row in enumerate(r for g in detail for r in g if isinstance(r, dict))]
    picture = diagram(body)
    numbers = {r["pnum"] for r in rows if r["pnum"]}
    for spot in picture["hotspots"]:  # a number is meaningful only inside its own node
        spot["linked"] = spot["key"] in numbers
    return rows, picture
