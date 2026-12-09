"""Prepare a saved vehicle package from a catalogue the PartsBond adapter has already built. Offline: files in, one file out.

    python -m app.services.vehicle_source_partsbond CATALOGUE.json.gz SETTINGS.json OUT.json.gz [RENDER.webp]

SETTINGS is private and belongs to one vehicle: the confirmed modification, card values, construction facts with the factory
option that states each of them, reviewed decisions about functions the Master has no type for, and catalogue lines of other
equipment levels. The licensed data, the settings and the result never enter the repository.
"""
import base64
import gzip
import hashlib
import json
import re
import sys
from pathlib import Path

from app.services.constructive_engine import master
from app.services.vehicle_source import SCHEMA, PackageError, pack

FITMENT = {"condition_matched": "vin_codes", "marked": "catalogue"}
WHERE = {"above": "верхній", "upper": "верхній", "below": "нижній", "lower": "нижній", "inner": "внутрішній", "outer": "зовнішній", "centre": "центральний", "center": "центральний"}
ADDITIONAL = ("power", "seats", "steering_side", "colour", "colour_code", "interior", "interior_code", "produced", "generation_code")


def report_of(facts, identity, settings):
    """Fields of the VIN answer in the words the card uses; a value the provider did not state is absent."""
    size = re.match(r"\d[.,]\d", facts.get("displacement", ""))
    power = re.match(r"\d+", facts.get("power", ""))
    year = re.match(r"(?:19|20)\d\d", str(facts.get("model_year") or settings.get("report", {}).get("year") or ""))
    values = dict(manufacturer=identity["manufacturer"], model=identity["model"], year=int(year[0]) if year else None, engine_code=facts.get("engine_code"),
                  engine_displacement_l=size and size[0].replace(",", "."), engine_power_kw=power and str(round(int(power[0]) * 0.73549875)), fuel_type=facts.get("fuel"), transmission=facts.get("transmission"),
                  transmission_code=facts.get("transmission_code"), drive_type={"Повний": "AWD", "Передній": "FWD", "Задній": "RWD"}.get(facts.get("drive")),
                  trim=facts.get("trim"), doors=facts.get("doors"), market=facts.get("market"))
    # values the card cannot hold are cut, never a reason to lose the whole package
    return {k: (v[:160] if isinstance(v, str) else v) for k, v in {**values, **settings.get("report", {})}.items() if v}


def additional_of(car, values):
    """The other factory characteristics: labelled values and the equipment by group, installed and not installed apart."""
    facts = {f["key"]: f for f in car["facts"]}
    rows = [dict(key="factory_" + k, label=facts[k]["label"], value=values.get(k, facts[k]["value"])) for k in ADDITIONAL if k in facts]
    for number, (group, items) in enumerate(car["equipment"].items(), 1):
        if present := [i["name"] for i in items if i["present"]]:
            rows.append(dict(key=f"factory_equipment_{number}", label="Комплектація: " + group, value="; ".join(present)))
    absent = [i["name"] for items in car["equipment"].values() for i in items if not i["present"]]
    if absent:
        rows.append(dict(key="factory_not_installed", label="Не встановлено заводом", value="; ".join(absent)))
    return [dict(key=r["key"][:60], label=str(r["label"])[:80], value=str(r["value"])[:1500]) for r in rows if str(r["value"]).strip()]


def facts_of(car, settings):
    """{construction fact: value}; every one names the factory option that states it and is refused when the VIN has no such option."""
    known = {i["code"]: i["present"] for items in car["equipment"].values() for i in items}
    out = {}
    for path, (code, value) in settings.get("facts", {}).items():
        if code not in known:
            raise PackageError(f"Опції {code} немає у цьому VIN")
        out[path] = value
    return out


def detail_of(row, name, reviewed):
    """Words that tell apart several lines of one function."""
    words = row.get("name_uk") or ""
    if "службова назва" in words or words.casefold() == name.casefold():
        words = ""
    if words.startswith("Табличка"):
        words = row["model"] if re.fullmatch(r"[A-Za-z0-9 -]{2,20}", row["model"]) else ""
    words = reviewed.get(words, words)                      # a reviewed wording, or none when the catalogue word says nothing
    place = next((WHERE[w] for w in re.split(r"[;,\s]+", (row.get("model") or "").casefold()) if w in WHERE), "")
    return ", ".join(w for w in (words, place) if w)[:80]


def parts_of(catalogue, settings):
    """(parts, {reason: number of lines left out}) of the practical plan of the built catalogue."""
    types = master()["types"]
    by_name = {t["name"]: i for i, t in types.items() if t["status"] == "accepted"}
    nodes, rows = catalogue["tree"]["nodes"], {r["id"]: r for r in catalogue["rows"]}
    decisions, drop = settings.get("functions", {}), [(re.compile(a, re.I), why) for a, why in settings.get("other_equipment", [])]
    parts, left = [], {}

    def path(key):
        words = []
        while key:
            words.append(nodes[key]["name_uk"] or re.sub(r"\s+", " ", nodes[key]["name"].split("$")[0]).strip(" ,"))
            key = nodes[key]["parent"]
        return " › ".join(words[::-1])[:400]

    def out(reason):
        left[reason] = left.get(reason, 0) + 1

    for item in catalogue["plan"]:
        lines, reasons = [], []
        for row in (rows[i] for i in item["rows"]):
            text = " | ".join((item["name"], row["name"], row["model"] or "", nodes[row["node"]]["name"]))
            why = next((why for pattern, why in drop if pattern.search(text)), None)
            reasons.append(why) if why else lines.append(row)
        if not lines:
            out(reasons[0])
            continue
        # the package keeps numbers as letters and digits (52119-02A10 -> 5211902A10); the saved catalogue keeps them as written
        codes = list(dict.fromkeys(re.sub("[^A-Z0-9]", "", c.upper()) for c in item["oem"] if c in {r["oem"] for r in lines}))
        codes = [c for c in codes if 3 <= len(c) <= 40][:60]
        if not codes:
            out("немає придатного номера OEM")
            continue
        name, tid, status, category, subcategory = item["name"], item["type_id"], item["status"], None, None
        if tid is None:
            decision = decisions.get(name) or settings.get("unreviewed")      # automatic settings: no decision yet
            if decision is None:
                raise PackageError(f"Немає рішення для функції «{name}»")
            if decision["action"] == "skip":
                out(decision.get("reason") or "не є окремою деталлю розбирання")
                continue
            name = decision["name"]
            if decision["action"] == "existing":
                if name not in by_name:
                    out("тип із рішення відсутній у чинному Master")
                    continue
                tid, status = by_name[name], "candidate"
            else:
                status, category, subcategory = "new_type", decision["category"], decision["subcategory"]
        quantity = item["reference_quantity"] if isinstance(item["reference_quantity"], int) and 0 < item["reference_quantity"] <= 99 else None
        parts.append(dict(type_id=tid, name=str(name)[:200], category=category, subcategory=subcategory, status=status, fitment=FITMENT[item["fitment"]],
                          side=item["side"], position=item["position"], oem=codes, quantity=quantity, detail=detail_of(lines[0], name, settings.get("words", {})),
                          path=path(item["nodes"][0]) or "Заводський каталог"))
    return parts, left


def build(catalogue, settings, render=None):
    car = catalogue["vehicle"]
    if car["vin"] != settings["vin"]:
        raise PackageError("Налаштування належать іншому VIN")
    parts, left = parts_of(catalogue, settings)
    package = dict(schema=SCHEMA, provider=catalogue["provider"], vin=car["vin"], received=settings["received"], identities=[settings["identity"]],
                   report=report_of({f["key"]: f["value"] for f in car["facts"]}, settings["identity"], settings), additional=additional_of(car, settings.get("values", {})),
                   card=settings.get("card", {}), facts=facts_of(car, settings), parts=parts)
    if render:
        package["image"] = dict(webp=base64.b64encode(render).decode(), sha256=hashlib.sha256(render).hexdigest(), kind="factory_render", licence="not_confirmed")
    return package, left


def main(argv):
    catalogue = json.loads(gzip.decompress(Path(argv[0]).read_bytes()))
    settings = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    package, left = build(catalogue, settings, Path(argv[3]).read_bytes() if len(argv) > 3 else None)
    body = pack(package)
    Path(argv[2]).write_bytes(body)
    print(json.dumps(dict(bytes=len(body), sha256=hashlib.sha256(body).hexdigest(), parts=len(package["parts"]), oem=len({c for p in package["parts"] for c in p["oem"]}),
                          characteristics=len(package["report"]) + len(package["additional"]), left_out=left), ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main(sys.argv[1:])
