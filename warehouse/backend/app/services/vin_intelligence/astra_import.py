"""Idempotent ASTRA TAS/TARGA import into an isolated PostgreSQL schema.

    python -m app.services.vin_intelligence.astra_import --dsn postgresql://... \
        --tas TAS_Automobil.csv --targa TG-Automobil.txt --dataset astra-2026-12

* TAS (CSV, ';', UTF-8) is primary, TARGA (TAB, cp1252) a historical supplement.
  TARGA rows have one column fewer than its header (an empty trailing column):
  only empty tails are padded/trimmed, interior columns never shift.
* A row is one approval (type approval number) with one technical configuration.
  Configurations are deduplicated by a normalized technical key; TAS and TARGA rows
  describing the same approval + configuration are ONE observation group.
* Masks (``chVinPrefix``/"06 Vorziffer") are indexed by WMI; lookups never scan the
  whole data set. Weak masks (fewer than 5 fixed characters or a partial WMI) are
  stored separately and are never used as identity.
* Approval dates are NOT production or model years.
"""
import argparse
import csv
import hashlib
import io
import json
import re
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

from app.services.vin_intelligence import normalize as nz

SCHEMA_VERSION = "astra-v1"
MASK = re.compile(r"^[A-HJ-NPR-Z0-9.]{17}$")
WMI = re.compile(r"^[A-HJ-NPR-Z0-9]{3}$")

# ASTRA field meanings: field names in TAS/TARGA + official "Basisdaten" workbook
# (Fahrzeugart list) + verified record examples. See docs/VIN_INTELLIGENCE_DATA_SOURCES.md.
DRIVE = {"V": "FWD", "H": "RWD", "A": "AWD"}            # G/R (several axles / switchable): kept raw only
FUEL = {"D": ("diesel", "none"), "B": ("petrol", "none"), "C": ("petrol", "hybrid"), "F": ("diesel", "hybrid"),
        "E": ("electric", "bev"), "K": ("ethanol", "none"), "Y": ("cng", "none"), "N": ("cng", "none"),
        "Z": ("lpg", "none"), "R": ("electric", "rex"), "X": ("hydrogen", "fcev")}
KIND = {"M1": "passenger", "M2": "commercial", "M3": "commercial", "N2": "commercial", "N3": "commercial",
        "N2/N3": "commercial"}                         # N1 is in both TecDoc trees: no kind


def gearbox(raw):
    """'m6' manual 6, 'a8' automatic 8, 'm7a' automated manual 7, 's' stepless."""
    raw = (raw or "").strip().casefold()
    if not raw or raw in {"-", "0"}:
        return None
    m = re.fullmatch(r"([mah])(\d+|\?)?(a)?.*", raw)
    if raw.startswith("s"):
        return {"raw": raw, "kind": "automatic", "speeds": None}
    if not m:
        return {"raw": raw, "kind": None, "speeds": None}
    kind = "automatic" if m[1] == "a" or m[3] else ("manual" if m[1] == "m" else None)
    return {"raw": raw, "kind": kind, "speeds": int(m[2]) if m[2] and m[2].isdigit() else None}


def mask_of(token):
    token = token.strip().upper()
    if MASK.fullmatch(token):
        fixed = sum(c != "." for c in token)
        strong = bool(WMI.fullmatch(token[:3])) and fixed >= 5
        return token, fixed, strong
    if re.fullmatch(r"[A-HJ-NPR-Z0-9]{5,16}", token):            # documented as a literal VIN prefix
        return token.ljust(17, "."), len(token), True
    return None, 0, False


def number(raw):
    raw = (raw or "").strip().replace("'", "").replace(",", ".")
    try:
        value = float(raw)
    except ValueError:
        return None
    return value if value > 0 else None


def tas_rows(path):
    with open(path, encoding="utf-8-sig", newline="") as f:
        reader = csv.reader(f, delimiter=";")
        header = next(reader)
        ix = {name: i for i, name in enumerate(header)}
        required = ["chTypeApprovalNumber", "makeName", "commercialName", "chVinPrefix", "engineType",
                    "maximumNetPower", "chFuelType", "driveType", "gearboxEmissions1.chGearboxType"]
        missing = [r for r in required if r not in ix]
        if missing:
            raise ValueError(f"TAS header lacks {missing}")
        g = lambda row, name: row[ix[name]].strip() if name in ix and ix[name] < len(row) else ""
        for n, row in enumerate(reader, 1):
            if len(row) != len(header):
                yield n, None, f"width {len(row)} != {len(header)}"
                continue
            yield n, {
                "approval": g(row, "chTypeApprovalNumber"), "make": g(row, "makeName"),
                "commercial_name": g(row, "commercialName"), "type_code": g(row, "type"),
                "variant": g(row, "variant"), "version": g(row, "version"), "mask_raw": g(row, "chVinPrefix"),
                "category": g(row, "vehicleCategoryCode"), "vehicle_type_code": g(row, "chVehicleType"),
                "body_code": g(row, "chVehicleBodyFormCode"), "axles": g(row, "numberOfAxles"),
                "wheels": g(row, "numberOfWheels"), "drive_raw": g(row, "driveType"),
                "engine_raw": g(row, "engineType"), "engine_marking": g(row, "chEngineCodeAsMarkedOnTheEngine"),
                "fuel_raw": g(row, "chFuelType"), "cc": g(row, "engineCapacity"), "kw": g(row, "maximumNetPower"),
                "charging": g(row, "offVehicleChargingIndex"), "working_principle": g(row, "chWorkingPrinciple"),
                "gearboxes": [g(row, f"gearboxEmissions{i}.chGearboxType") for i in range(1, 5)],
                "eu_approval": g(row, "typeApprovalNumber"), "approval_date": g(row, "dateOfApproval"),
                "approval_expiry": g(row, "dateOfApprovalExpiry"), "cylinders": g(row, "numberOfCylinders"),
            }, None


def targa_rows(path):
    with open(path, encoding="cp1252", newline="") as f:
        header = f.readline().rstrip("\r\n").split("\t")
        norm = [re.sub(r"[^a-z0-9]", "", h.casefold()) for h in header]

        def col(*names):
            for name in names:
                k = re.sub(r"[^a-z0-9]", "", name.casefold())
                if k in norm:
                    return norm.index(k)
            raise ValueError(f"TARGA header lacks {names}")
        ix = {"approval": col("Typengenehmigungsnummer"), "approval_date": col("Typengenehmigung erteilt"),
              "vehicle_type_code": col("01 Fahrzeugart"), "category": col("03 Fahrzeugklasse"),
              "make": col("04 Marke"), "commercial_name": col("04 Typ"), "variant": col("05 Typ; Variante/Version"),
              "mask_raw": col("06 Vorziffer"), "body_code": col("07 Karosserieform Code"),
              "eu_approval": col("09 EU-Gesamtgenehmigung"), "axles_wheels": col("14 Achsen/Räder"),
              "drive_raw": col("17 Achsantrieb"), "gearbox1": col("18 Getriebe 1"), "gearbox2": col("18 Getriebe 2"),
              "gearbox3": col("18 Getriebe 3"), "gearbox4": col("18 Getriebe 4"), "engine_raw": col("25 Motor Typ"),
              "fuel_raw": col("26 Bauart Treibstoff"), "cc": col("27 Hubraum"), "kw": col("28 Leistung kW"),
              "engine_marking": col("34 Motorkennzeichen")}
        width = len(header)
        for n, line in enumerate(f, 1):
            row = line.rstrip("\r\n").split("\t")
            if len(row) < width and all(not h.strip() for h in header[len(row):]):
                row = row + [""] * (width - len(row))
            elif len(row) > width and all(not c.strip() for c in row[width:]):
                row = row[:width]
            if len(row) != width:
                yield n, None, f"width {len(row)} != {width}"
                continue
            g = lambda name: row[ix[name]].strip()
            aw = re.findall(r"\d+", g("axles_wheels"))
            yield n, {
                "approval": g("approval"), "make": g("make"), "commercial_name": g("commercial_name"),
                "type_code": "", "variant": g("variant"), "version": "", "mask_raw": g("mask_raw"),
                "category": g("category"), "vehicle_type_code": g("vehicle_type_code"), "body_code": g("body_code"),
                "axles": aw[0] if len(aw) >= 1 else "", "wheels": aw[1] if len(aw) >= 2 else "",
                "drive_raw": g("drive_raw"), "engine_raw": g("engine_raw"), "engine_marking": g("engine_marking"),
                "fuel_raw": g("fuel_raw"), "cc": g("cc"), "kw": g("kw"), "charging": "", "working_principle": "",
                "gearboxes": [g(f"gearbox{i}") for i in range(1, 5)], "eu_approval": g("eu_approval"),
                "approval_date": g("approval_date"), "approval_expiry": "", "cylinders": "",
            }, None


def configuration(r):
    """Normalized technical configuration of one approval row (no inference)."""
    fuel, electric = FUEL.get(r["fuel_raw"].upper(), (None, None))
    if electric == "hybrid":
        charging = r["charging"].upper()
        electric = "phev" if charging == "TRUE" else ("hev_or_mhev" if charging == "FALSE" else "electrified")
    axles, wheels = (int(r["axles"]) if r["axles"].isdigit() else None), (int(r["wheels"]) if r["wheels"].isdigit() else None)
    drive = DRIVE.get(r["drive_raw"].upper())
    axle_cfg = None
    if axles and wheels and axles >= 2 and r["drive_raw"].upper() in {"V", "H"}:
        axle_cfg = f"{axles * 2}x2"                     # one driven axle (front or rear)
    if axles == 2 and r["drive_raw"].upper() == "A":
        axle_cfg = "4x4"
    stated = nz.axle_configuration(r["commercial_name"])   # 'XF105.460 4x2' states it explicitly
    if stated:
        axle_cfg = stated
    body = None
    kind_text = r["vehicle_type_code"].casefold()
    if r["vehicle_type_code"] in {"34", "35"} or "sattelschlepper" in kind_text:
        body = "tractor"                                 # Fahrzeugart 34/35 'Sattelschlepper' (Basisdaten)
    gears = [g for g in (gearbox(x) for x in r["gearboxes"]) if g]
    engines = []
    for raw in (r["engine_raw"], r["engine_marking"]):
        for code in nz.engine_codes(raw, designated=True):
            if code not in engines:
                engines.append(code)
    cfg = {
        "make": r["make"].strip().upper(), "commercial_name": r["commercial_name"], "type_code": r["type_code"],
        "model_family": nz.model_family(r["commercial_name"]), "category": r["category"],
        "vehicle_kind": KIND.get(r["category"].upper()), "vehicle_type_code": r["vehicle_type_code"],
        "body_code": r["body_code"], "body": body, "axles": axles, "wheels": wheels, "drive_raw": r["drive_raw"],
        "drive": drive, "axle_configuration": axle_cfg, "engine_codes": engines, "fuel_raw": r["fuel_raw"],
        "fuel": fuel, "electrification": electric,
        "displacement_cc": int(number(r["cc"])) if number(r["cc"]) else None,
        "power_kw": round(number(r["kw"]), 1) if number(r["kw"]) else None,
        "transmissions": sorted({g["kind"] for g in gears if g["kind"]}),
        "gearboxes_raw": sorted({g["raw"] for g in gears}),
    }
    ident = json.dumps({k: cfg[k] for k in sorted(cfg)}, sort_keys=True, ensure_ascii=False)
    cfg["config_key"] = hashlib.sha256(ident.encode()).hexdigest()[:24]
    return cfg


DDL = f"""
CREATE SCHEMA IF NOT EXISTS astra;
CREATE TABLE IF NOT EXISTS astra.dataset (dataset text PRIMARY KEY, schema_version text NOT NULL,
  imported_at timestamptz NOT NULL DEFAULT now(), manifest jsonb NOT NULL, active boolean NOT NULL DEFAULT false);
CREATE TABLE IF NOT EXISTS astra.config (dataset text NOT NULL, config_key text NOT NULL, data jsonb NOT NULL,
  approvals text[] NOT NULL, sources text[] NOT NULL, approval_dates text[] NOT NULL, PRIMARY KEY (dataset, config_key));
CREATE TABLE IF NOT EXISTS astra.mask (dataset text NOT NULL, mask text NOT NULL, wmi text NOT NULL,
  fixed smallint NOT NULL, strong boolean NOT NULL, pattern text NOT NULL, PRIMARY KEY (dataset, mask));
CREATE INDEX IF NOT EXISTS astra_mask_wmi ON astra.mask (dataset, wmi, strong);
CREATE INDEX IF NOT EXISTS astra_mask_wmi2 ON astra.mask (dataset, left(wmi, 2));
CREATE TABLE IF NOT EXISTS astra.mask_config (dataset text NOT NULL, mask text NOT NULL, config_key text NOT NULL,
  approval text NOT NULL, source text NOT NULL, PRIMARY KEY (dataset, mask, config_key, approval, source));
CREATE INDEX IF NOT EXISTS astra_mask_config_cfg ON astra.mask_config (dataset, config_key);
CREATE INDEX IF NOT EXISTS astra_config_engine ON astra.config USING gin ((data->'engine_codes'));
CREATE INDEX IF NOT EXISTS astra_config_model ON astra.config (dataset, (data->>'make'), (data->>'model_family'));
CREATE INDEX IF NOT EXISTS astra_config_approval ON astra.config USING gin (approvals);
CREATE TABLE IF NOT EXISTS astra.wmi_make (dataset text NOT NULL, wmi text NOT NULL, make text NOT NULL,
  approvals integer NOT NULL, PRIMARY KEY (dataset, wmi));
CREATE TABLE IF NOT EXISTS astra.positional (dataset text NOT NULL, wmi text NOT NULL, pos smallint NOT NULL,
  ch text NOT NULL, field text NOT NULL, value text NOT NULL, support integer NOT NULL,
  PRIMARY KEY (dataset, wmi, pos, ch, field));
"""


def positional_inferences(mask_configs, configs, min_support=3):
    """Data-derived position rules: every strong mask of a WMI that fixes char C at
    position P describes configurations with ONE value of a field, supported by at
    least ``min_support`` distinct approvals, while other characters at P carry
    other values. Labelled 'astra_positional' evidence, never a manufacturer rule."""
    fields = ("axles", "axle_configuration", "fuel", "drive", "vehicle_kind", "body")
    by = defaultdict(lambda: defaultdict(set))          # (wmi,pos,ch,field) -> value -> approvals
    for mask, items in mask_configs.items():
        if not items["strong"]:
            continue
        for pos in range(3, 9):                          # VDS only
            ch = mask[pos]
            if ch == ".":
                continue
            for cfg_key, approval in items["configs"]:
                cfg = configs[cfg_key]
                for field in fields:
                    if cfg.get(field):
                        by[(mask[:3], pos, ch, field)][str(cfg[field])].add(approval)
    rows = []
    variety = defaultdict(set)
    for (w, pos, ch, field), values in by.items():
        if len(values) == 1:
            variety[(w, pos, field)].add(next(iter(values)))
        else:
            variety[(w, pos, field)].add(None)
    for (w, pos, ch, field), values in by.items():
        if len(values) != 1:
            continue
        value, approvals = next(iter(values.items()))
        others = variety[(w, pos, field)] - {value}
        if len(approvals) >= min_support and others - {None}:
            rows.append((w, pos + 1, ch, field, value, len(approvals)))
    return rows


def run(dsn, tas, targa, dataset, activate=True, log=print):
    import psycopg
    started = time.monotonic()
    configs, cfg_meta = {}, defaultdict(lambda: {"approvals": set(), "sources": set(), "dates": set()})
    mask_configs = defaultdict(lambda: {"strong": False, "fixed": 0, "configs": set(), "links": set()})
    stats = {}
    for source, path, reader in (("TAS", tas, tas_rows), ("TARGA", targa, targa_rows)):
        if not path:
            continue
        s = Counter()
        for n, row, error in reader(path):
            s["records"] += 1
            if error:
                s["rejected_width"] += 1
                continue
            if not row["approval"] or not row["make"]:
                s["rejected_identity"] += 1
                continue
            cfg = configuration(row)
            configs.setdefault(cfg["config_key"], cfg)
            meta = cfg_meta[cfg["config_key"]]
            meta["approvals"].add(row["approval"]); meta["sources"].add(source)
            if row["approval_date"]:
                meta["dates"].add(row["approval_date"][:10])
            tokens = [t for t in re.split(r"[\s,;|]+", row["mask_raw"].upper()) if t]
            any_mask = False
            for token in tokens:
                mask, fixed, strong = mask_of(token)
                if not mask:
                    s["unsupported_mask_tokens"] += 1
                    continue
                any_mask = True
                m = mask_configs[mask]
                m["strong"] |= strong; m["fixed"] = fixed
                m["configs"].add((cfg["config_key"], row["approval"]))
                m["links"].add((cfg["config_key"], row["approval"], source))
            s["with_mask" if any_mask else "without_mask"] += 1
            for field in ("engine_codes", "power_kw", "fuel", "drive", "displacement_cc"):
                if cfg.get(field):
                    s["filled_" + field] += 1
        stats[source] = dict(s, path=str(Path(path).name), bytes=Path(path).stat().st_size)
        log(f"{source}: {dict(s)}")
    positional = positional_inferences(mask_configs, configs)
    manifest = {"dataset": dataset, "schema_version": SCHEMA_VERSION, "sources": stats,
                "configurations": len(configs), "masks": len(mask_configs),
                "strong_masks": sum(m["strong"] for m in mask_configs.values()),
                "positional_rules": len(positional), "build_seconds": round(time.monotonic() - started, 1)}
    with psycopg.connect(dsn, autocommit=False) as conn, conn.cursor() as cur:
        cur.execute(DDL)
        for table in ("config", "mask", "mask_config", "positional", "wmi_make", "dataset"):
            cur.execute(f"DELETE FROM astra.{table} WHERE dataset=%s", (dataset,))   # idempotent re-import
        with cur.copy("COPY astra.config (dataset, config_key, data, approvals, sources, approval_dates) FROM STDIN") as cp:
            for k, cfg in configs.items():
                m = cfg_meta[k]
                cp.write_row((dataset, k, json.dumps(cfg, ensure_ascii=False), sorted(m["approvals"]),
                              sorted(m["sources"]), sorted(m["dates"])))
        with cur.copy("COPY astra.mask (dataset, mask, wmi, fixed, strong, pattern) FROM STDIN") as cp:
            for mask, m in mask_configs.items():
                cp.write_row((dataset, mask, mask[:3], m["fixed"], m["strong"], "^" + mask + "$"))
        with cur.copy("COPY astra.mask_config (dataset, mask, config_key, approval, source) FROM STDIN") as cp:
            for mask, m in mask_configs.items():
                for link in m["links"]:
                    cp.write_row((dataset, mask, *link))
        with cur.copy("COPY astra.positional (dataset, wmi, pos, ch, field, value, support) FROM STDIN") as cp:
            for row in positional:
                cp.write_row((dataset, *row))
        makes = defaultdict(lambda: defaultdict(set))
        for mask, m in mask_configs.items():
            if m["strong"]:
                for cfg_key, approval in m["configs"]:
                    makes[mask[:3]][configs[cfg_key]["make"]].add(approval)
        unique = [(w, next(iter(v)), len(next(iter(v.values())))) for w, v in makes.items()
                  if len(v) == 1 and len(next(iter(v.values()))) >= 3]
        with cur.copy("COPY astra.wmi_make (dataset, wmi, make, approvals) FROM STDIN") as cp:
            for row in unique:
                cp.write_row((dataset, *row))
        manifest["wmi_makes"] = len(unique)
        manifest["import_seconds"] = round(time.monotonic() - started, 1)
        if activate:
            cur.execute("UPDATE astra.dataset SET active=false")
        cur.execute("INSERT INTO astra.dataset (dataset, schema_version, manifest, active) VALUES (%s,%s,%s,%s)",
                    (dataset, SCHEMA_VERSION, json.dumps(manifest), activate))
        conn.commit()
        cur.execute("ANALYZE astra.mask"); cur.execute("ANALYZE astra.mask_config"); cur.execute("ANALYZE astra.config")
        conn.commit()
    log(json.dumps(manifest, indent=2))
    return manifest


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--dsn", required=True)
    p.add_argument("--tas", required=True)
    p.add_argument("--targa")
    p.add_argument("--dataset", required=True)
    p.add_argument("--no-activate", action="store_true")
    a = p.parse_args(argv)
    run(a.dsn, a.tas, a.targa, a.dataset, activate=not a.no_activate)


if __name__ == "__main__":
    sys.exit(main())
