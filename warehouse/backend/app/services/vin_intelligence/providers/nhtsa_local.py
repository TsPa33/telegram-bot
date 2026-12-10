"""NHTSA vPIC (lite backup 2026-11) decoded locally with vpic.spVinDecode, read-only.

ErrorCode 0 is not a guarantee: values are decoder evidence. Reliability depends
on the region the VIN was built for and on the decoder's own error codes. A model
year is kept only when the decoder reports no year error and either the VIN is
North-American or the decode is clean (code 0); a European VIN decoded with
code 8 can come back as "1989" for a 2019 car and that year is discarded.
"""
import re
import threading
import time

from app.services.vin_intelligence import evidence as ev
from app.services.vin_intelligence import normalize as nz
from app.services.vin_intelligence.providers.base import (EXACT_VIN, NO_DATA, OK, PATTERN, UNAVAILABLE,
                                                            ProviderInfo, ProviderResult)

INFO = ProviderInfo(
    name="nhtsa_vpic_local", version="vPICList_lite_2026_11", kind="local_database",
    capabilities=(PATTERN, EXACT_VIN), license="US Government work (public domain), NHTSA vPIC",
    retention_allowed=True, cost_per_request=0.0, independence_group="nhtsa",
    fields=("manufacturer", "model", "year", "engine_code", "displacement_cc", "power_kw", "fuel",
            "electrification", "drive", "body", "vehicle_kind", "transmission", "cylinders"))

_HYBRID = re.compile(r"hybrid|phev|\bhev\b|plug-?in|recharge", re.I)


def _kind(vehicle_type):
    t = (vehicle_type or "").upper()
    if "PASSENGER" in t or "MULTIPURPOSE" in t:
        return "passenger"
    if "TRUCK" in t or "BUS" in t:
        return "commercial"
    return None


def observations_from_decode(rows, vin):
    """rows: {Variable: Value} of spVinDecode. Pure function (unit-tested without a DB)."""
    get = lambda k: (rows.get(k) or "").strip()
    present = lambda k: not nz.blank(get(k)) and get(k).casefold() != "not applicable"
    codes = {c.strip() for c in get("Error Code").split(",") if c.strip()}
    clean = codes <= {"0"}
    na = vin["region"] == "north_america"
    base = 70 if (clean and na) else 60 if clean else 35
    out, notes = [], []

    def add(field, value, reliability, raw, **kw):
        if value not in (None, "", []):
            out.append(ev.Observation(field, value, INFO.name, ev.DECODER, reliability, group="nhtsa",
                                      raw=str(raw)[:120], source_version=INFO.version, **kw))

    if present("Make"):
        # The make comes from the registered WMI: reliable even when details are missing.
        add("manufacturer", get("Make").upper(), 75 if "7" not in codes else 45, get("Make"))
    if present("Model"):
        add("model", get("Model"), base, get("Model"))
        add("model_family", nz.model_family(get("Model")), base, get("Model"))
    year = get("Model Year")
    if year.isdigit() and not codes & {"11", "6", "5"} and (na or clean):
        add("year", int(year), 65 if na else 50, year)
    elif year.isdigit():
        notes.append({"field": "year", "reported": year, "reason": "decoder_year_not_reliable", "codes": sorted(codes)})
    if present("Engine Model"):
        code = nz.engine_code(get("Engine Model"))
        if code and re.fullmatch(r"[A-Z]{1,4}\d{2,}[A-Z0-9]*", code):
            add("engine_code", code, base - 5, get("Engine Model"))
    if present("Displacement (CC)"):
        cc = nz.displacement_cc(get("Displacement (CC)"), "cc")
        add("displacement_cc", cc, base, get("Displacement (CC)"), precision=100)   # nominal volume
    elif present("Displacement (L)"):
        add("displacement_cc", nz.displacement_cc(get("Displacement (L)"), "l"), base, get("Displacement (L)"),
            precision=100)
    if present("Engine Brake (hp) From"):
        add("power_kw", nz.power_kw(get("Engine Brake (hp) From"), "hp"), base, get("Engine Brake (hp) From") + " hp")
    elif present("Engine Power (kW)"):
        add("power_kw", nz.power_kw(get("Engine Power (kW)"), "kw"), base, get("Engine Power (kW)"))
    if present("Fuel Type - Primary"):
        add("fuel", nz.fuel(get("Fuel Type - Primary")), base, get("Fuel Type - Primary"))
    electric = get("Electrification Level")
    if present("Electrification Level"):
        add("electrification", nz.electrification(electric), base, electric)
    hybrid_words = [k for k in ("Trim", "Trim2", "Series", "Series2", "Other Engine Info") if _HYBRID.search(get(k))]
    if hybrid_words and not present("Electrification Level"):
        # Internal inconsistency (e.g. Trim2=Hybrid next to a plain petrol B4204T27):
        # recorded as a weak hint, never used to filter.
        add("electrification", "hev_or_mhev", 30, ", ".join(f"{k}={get(k)}" for k in hybrid_words))
        notes.append({"field": "electrification", "reason": "trim_mentions_hybrid_without_electrification_level",
                      "values": {k: get(k) for k in hybrid_words}})
    if present("Drive Type"):
        add("drive", nz.drive(get("Drive Type")), base, get("Drive Type"))
    if present("Body Class"):
        body = "tractor" if "TRACTOR" in get("Body Class").upper() else nz.key(get("Body Class"))
        add("body", body, base - 10, get("Body Class"))
    if present("Vehicle Type"):
        add("vehicle_kind", _kind(get("Vehicle Type")), base, get("Vehicle Type"))
    if present("Transmission Style"):
        add("transmission", nz.transmission(get("Transmission Style")), base, get("Transmission Style"))
    if present("Engine Number of Cylinders") and get("Engine Number of Cylinders").isdigit():
        add("cylinders", int(get("Engine Number of Cylinders")), base, get("Engine Number of Cylinders"))
    return out, {"error_codes": sorted(codes), "error_text": get("Error Text")[:300], "notes": notes}


class NhtsaLocal:
    info = INFO

    def __init__(self, dsn, timeout_ms=2500):
        self.dsn = dsn
        self.timeout_ms = timeout_ms
        self._local = threading.local()

    def _conn(self):
        import psycopg
        conn = getattr(self._local, "conn", None)
        if conn is None or conn.closed:
            conn = psycopg.connect(self.dsn, connect_timeout=3, autocommit=True,
                                   options=f"-c statement_timeout={self.timeout_ms}")
            # spVinDecode needs TEMP tables: read-only is enforced by the runtime role
            # (SELECT/EXECUTE/TEMPORARY only, see deploy/vin-intelligence/sql/roles.sql).
            self._local.conn = conn
        return conn

    def lookup(self, vin):
        started = time.perf_counter()
        try:
            with self._conn().cursor() as cur:
                cur.execute("SELECT variable, value FROM vpic.spVinDecode(%s)", (vin["vin"],))
                rows = {}
                for variable, value in cur.fetchall():
                    if value not in (None, "") and variable not in rows:
                        rows[variable] = value
        except Exception as error:                      # outage is not "no data"
            self._local.conn = None
            return ProviderResult(INFO.name, UNAVAILABLE, error=type(error).__name__,
                                  elapsed_ms=(time.perf_counter() - started) * 1000)
        observations, detail = observations_from_decode(rows, vin)
        status = OK if any(o.field != "manufacturer" for o in observations) else (OK if observations else NO_DATA)
        return ProviderResult(INFO.name, status, observations, detail=detail,
                              elapsed_ms=(time.perf_counter() - started) * 1000)
