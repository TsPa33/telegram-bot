"""Vehicle facts of one VIN response: only what the provider states, with the original text next to every value."""
import re

from app.partsbond import PartsBondError

# Serial numbers identify one physical car or its units: shown only to people who may edit the vehicle.
PRIVATE = {"chassis": "Номер шасі", "Engine serial number": "Серійний номер двигуна", "Transmission serial number": "Серійний номер КПП",
           "License plate": "Державний номер", "Registration date": "Дата реєстрації", "Engine part number": "Номер двигуна за каталогом",
           "Transmission part number": "Номер КПП за каталогом"}
FUEL = {"gasoline": "Бензин", "petrol": "Бензин", "diesel": "Дизель", "electric": "Електро", "hybrid": "Гібрид"}
DRIVE = {"four wheel drive": "Повний", "all wheel drive": "Повний", "awd": "Повний", "front wheel drive": "Передній",
         "rear wheel drive": "Задній"}
STEERING = {"l.h.d": "Ліве", "lhd": "Ліве", "left hand drive": "Ліве", "r.h.d": "Праве", "rhd": "Праве", "right hand drive": "Праве"}
MARKET = {"america": "Америка", "europe": "Європа", "japan": "Японія", "china": "Китай", "korea": "Корея"}


def clean(value):
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return "" if text.casefold() in ("", "no signification", "null", "none", "0") else text


def gearbox(value):
    low = value.casefold()
    if "(at)" in low or "automatic" in low:  # the provider writes "Manual automatic transmission(AT)" for a torque converter box
        return "Автомат"
    return {"mt": "Механіка", "manual": "Механіка", "cvt": "Варіатор", "dct": "Робот"}.get(low, "")


def week(value):
    found = re.fullmatch(r"(20\d\d)(\d\d)", value)
    return f"{int(found[2])} тиждень {found[1]} року" if found and 1 <= int(found[2]) <= 53 else ""


def normalize(body, *, options=()):
    """options: rows of the reviewed option dictionary of this brand (code, group, present, name)."""
    data = body.get("data")
    if not isinstance(data, dict) or not re.fullmatch(r"[A-HJ-NPR-Z0-9]{17}", str(data.get("vin") or "")):
        raise PartsBondError("Відповідь VIN не містить коректного VIN")
    if not isinstance(data.get("mcid"), str) or not data["mcid"] or not data.get("brandCode"):
        raise PartsBondError("Відповідь VIN без ідентифікатора каталогу")
    main, extra, sub = (data.get(k) if isinstance(data.get(k), dict) else {} for k in ("maindata", "new_maindata", "subdata"))
    standard = body.get("standard") if isinstance(body.get("standard"), dict) else {}
    facts = []

    def fact(key, label, raw, value=None, source=""):
        raw = clean(raw)
        if raw and key not in {f["key"] for f in facts}:
            value = raw if value is None else value
            if value:
                facts.append(dict(key=key, label=label, value=value, raw=raw, source=source))

    # Real Volvo responses can have empty standard AND new_maindata.
    # Only explicit provider labels (or the reviewed Volvo brand code), not VIN guesses.
    title = body.get("title") if isinstance(body.get("title"), list) else []
    brand = standard.get("brand") or body.get("brandCode_cn") or (title[0] if title and isinstance(title[0], str) else None)
    if not brand and data.get("brandCode") == "volvos": brand = "VOLVO"
    fact("manufacturer", "Марка", brand, source="standard" if standard.get("brand") else "provider_identity")
    fact("model", "Модель", standard.get("series") or extra.get("Vehicle model") or main.get("Vehicle model") or data.get("name"), source="standard" if standard.get("series") else "data")
    fact("generation_code", "Тип кузова виробника", main.get("type"), source="maindata")
    fact("model_year", "Модельний рік", data.get("year") or standard.get("produced_year"), source="data")
    fact("engine_code", "Код двигуна", main.get("engine") or standard.get("engine_model"), source="maindata")
    # Subdata contains explicit factory option families; use only an unambiguous value.
    def option(family):
        values = {clean(text.partition(",")[2]) for text in sub.values() if isinstance(text, str) and text.partition(",")[0].strip().casefold() == family.casefold()}
        values.discard("")
        return next(iter(values)) if len(values) == 1 else ""
    engine_size = re.search(r"(?<![\d.])(\d{1,2}(?:[.,]\d{1,3})?)\s*L\b", option("ENGINE"), re.I)
    displacement = clean(standard.get("displacement") or extra.get("Engine displacement") or (engine_size[1] if engine_size else ""))
    size = re.match(r"(\d(?:[.,]\d)?)\s*(T)?", displacement)
    fact("displacement", "Об’єм двигуна", displacement, f"{size[1]} л" + (", турбо" if size[2] else "") if size else "", "standard")
    fuel = clean(standard.get("fuel_type") or extra.get("Fuel method") or option("FUEL"))
    fact("fuel", "Паливо", fuel, FUEL.get(fuel.casefold(), ""), "standard")
    box = clean(standard.get("transmission_description") or extra.get("Transmission type") or option("GEARBOX"))
    if not box:
        # Volvo uses both GEARBOX and GEARBOX,TYPE. Select the explicit
        # speed/type pair only if all matching option values agree.
        pairs = set()
        for text in sub.values():
            if not isinstance(text, str) or text.partition(",")[0].strip().casefold() != "gearbox": continue
            match = re.search(r"\b(\d+)[- ]speed\s+(automatic|manual)\b", text, re.I)
            reverse = re.search(r"\b(automatic|manual)\s+(\d+)[- ]speed\b", text, re.I)
            if match: pairs.add((match[1],match[2].lower()))
            if reverse: pairs.add((reverse[2],reverse[1].lower()))
        if len(pairs)==1:
            count, kind = next(iter(pairs)); box = f"{count}-speed {kind}"
    speeds = re.search(r"\b(\d+)[- ]speed\s+(automatic|manual)\b", box, re.I)
    if speeds: box = f"{speeds[1]}-speed {speeds[2].lower()}"
    else:
        reverse = re.search(r"\b(automatic|manual)\s+(\d+)[- ]speed\b", box, re.I)
        if reverse: box = f"{reverse[2]}-speed {reverse[1].lower()}"
    fact("transmission", "КПП", box, gearbox(box), "standard")
    fact("transmission_code", "Код КПП", main.get("Transmission"), source="maindata")
    drive = clean(standard.get("drive_mode"))
    if not drive:
        explicit = re.search(r"\b(AWD|4WD|FWD|RWD)\b", clean(main.get("Transmission")), re.I)
        if explicit: drive = explicit[1].upper()
    fact("drive", "Привід", drive, DRIVE.get(drive.casefold(), drive if drive in {"4WD", "FWD", "RWD"} else ""), "standard")
    fact("engine_denomination", "Позначення двигуна", option("ENGINE DENOMINATION"), source="subdata")
    fact("trim", "Комплектація", main.get("Sales version"), source="maindata")
    side = clean(main.get("turn"))
    fact("steering_side", "Розташування керма", side, STEERING.get(side.casefold(), ""), "maindata")
    market = clean(main.get("Partner Group"))
    fact("market", "Ринок", market, MARKET.get(market.casefold(), market), "maindata")
    fact("colour", "Колір кузова", main.get("Body color") or extra.get("Appearance color"), source="maindata")
    fact("colour_code", "Код кольору", main.get("Body color code") or extra.get("Paint number"), source="maindata")
    fact("interior", "Салон", main.get("Interior/inside"), source="maindata")
    fact("interior_code", "Код салону", main.get("Interior code"), source="maindata")
    produced = clean(main.get("Production Week"))
    fact("produced", "Виготовлено", produced, week(produced), "maindata")

    known = {row["code"]: row for row in options}
    equipment, undescribed = {}, 0
    for code, text in sub.items():
        family, _, value = str(text).partition(",")
        row = known.get(code)
        if row:
            equipment.setdefault(row["group"], []).append(dict(code=code, name=row["name"], present=row["present"], raw=value.strip(),
                                                               family=family.strip()))
        else:
            undescribed += 1
    for row in options:  # engine power, seats and the like are equipment codes for some brands
        if row.get("fact") and row["code"] in sub and row["fact"][0] not in {f["key"] for f in facts}:
            key, label, value = row["fact"]
            facts.append(dict(key=key, label=label, value=value, raw=str(sub[row["code"]]), source="subdata"))
    chassis = clean(main.get("chassis"))
    return dict(
        vin=data["vin"], brand=data["brandCode"], mcid=data["mcid"], catalogue_code=str(data.get("code") or ""),
        facts=facts, equipment=equipment, equipment_total=len(sub), equipment_service=undescribed,
        private=[dict(label=label, value=clean(main.get(key)).lstrip("0") or clean(main.get(key))) for key, label in PRIVATE.items()
                 if clean(main.get(key))],
        image_url=str(data.get("full_imglogo") or ""),
        check=dict(codes=sorted(sub), chassis=int(chassis) if chassis.isdigit() else None, factory=clean(main.get("Factory code")),
                   interior=clean(main.get("Interior code")), colour=clean(main.get("Body color code"))))
