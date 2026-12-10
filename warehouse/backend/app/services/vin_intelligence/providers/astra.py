"""ASTRA TAS/TARGA (Swiss type approvals) — VIN-pattern candidates, read-only.

A mask match says "vehicles of this approval have VINs of this shape"; it is a
candidate, never the identity of a VIN. Per approval, TAS is primary and TARGA only
fills missing fields (they duplicate each other: one independence group). Facts are
produced only as *consensus* of all remaining configurations or as data-derived
positional inferences; weak masks are reported but never used.
"""
import time
from collections import defaultdict

from app.services.vin_intelligence import evidence as ev
from app.services.vin_intelligence import normalize as nz
from app.services.vin_intelligence.providers.base import (NO_DATA, OK, PATTERN, TECHNICAL, UNAVAILABLE,
                                                            ProviderInfo, ProviderResult)

INFO = ProviderInfo(
    name="astra_tas_targa", version="astra-2026-12", kind="open_data",
    capabilities=(PATTERN, TECHNICAL),
    license="ASTRA open government data (opendata.swiss, terms 'open use; must provide the source')",
    retention_allowed=True, cost_per_request=0.0, independence_group="astra",
    fields=("manufacturer", "model_family", "vehicle_kind", "body", "fuel", "electrification", "displacement_cc",
            "power_kw", "drive", "axles", "axle_configuration", "transmission", "engine_code"))

CONSENSUS_FIELDS = ("manufacturer", "model_family", "vehicle_kind", "body", "fuel", "electrification",
                    "displacement_cc", "power_kw", "drive", "axles", "axle_configuration", "transmission",
                    "engine_code")
POSITIONAL_FIELDS = {"axles": int, "axle_configuration": str, "fuel": str, "drive": str, "vehicle_kind": str,
                     "body": str}
MAKE_ALIASES = {"VW": "VOLKSWAGEN", "MERCEDES": "MERCEDES-BENZ", "MB": "MERCEDES-BENZ"}

SQL_MATCH = """
SELECT m.mask, m.fixed, m.strong, mc.approval, mc.source, c.data, c.approval_dates
FROM astra.mask m
JOIN astra.mask_config mc ON mc.dataset = m.dataset AND mc.mask = m.mask
JOIN astra.config c ON c.dataset = mc.dataset AND c.config_key = mc.config_key
WHERE m.dataset = %(ds)s AND m.mask = ANY(%(masks)s)
"""
SQL_MASKS = "SELECT wmi, mask, strong FROM astra.mask WHERE dataset = %(ds)s"
SQL_WMI_MAKE = "SELECT make, approvals FROM astra.wmi_make WHERE dataset = %(ds)s AND wmi = %(wmi)s"


def mask_matches(mask, vin):
    return all(m == "." or m == v for m, v in zip(mask, vin))
SQL_WEAK = """SELECT count(DISTINCT mc.approval) FROM astra.mask m
JOIN astra.mask_config mc ON mc.dataset = m.dataset AND mc.mask = m.mask
WHERE m.dataset = %(ds)s AND NOT m.strong AND left(m.wmi, 2) = left(%(vin)s, 2) AND %(vin)s ~ m.pattern"""
SQL_POSITIONAL = """SELECT pos, ch, field, value, support FROM astra.positional
WHERE dataset = %(ds)s AND wmi = %(wmi)s AND substr(%(vin)s, pos, 1) = ch"""


def _value(cfg, field):
    if field == "manufacturer":
        make = (cfg.get("make") or "").upper()
        return MAKE_ALIASES.get(make, make) or None
    if field == "engine_code":
        codes = cfg.get("engine_codes") or []
        return codes[0] if len(codes) == 1 else None
    if field == "transmission":
        kinds = cfg.get("transmissions") or []
        return kinds[0] if len(kinds) == 1 else None          # alternative gearboxes: no single value
    if field == "power_kw":
        return cfg.get("power_kw")
    return cfg.get(field)


def merge_approvals(rows):
    """rows: dicts with mask, fixed, strong, approval, source, data. One config per
    (approval, TAS config): TARGA fills missing fields of the TAS row of the same approval."""
    by_approval = defaultdict(lambda: {"TAS": [], "TARGA": [], "fixed": 0, "masks": set()})
    for r in rows:
        a = by_approval[r["approval"]]
        a[r["source"]].append(r["data"])
        a["fixed"] = max(a["fixed"], r["fixed"])
        a["masks"].add(r["mask"])
        a.setdefault("dates", set()).update(r.get("approval_dates") or [])
    configs = []
    for approval, a in by_approval.items():
        primary = a["TAS"] or a["TARGA"]
        seen = set()
        for cfg in primary:
            if cfg["config_key"] in seen:
                continue
            seen.add(cfg["config_key"])
            merged = dict(cfg)
            if a["TAS"]:
                for sup in a["TARGA"]:
                    if nz.power_compatible(sup.get("power_kw"), cfg.get("power_kw")) is not False:
                        for k, v in sup.items():
                            if merged.get(k) in (None, "", []) and v not in (None, "", []):
                                merged[k] = v
            merged["approval"] = approval
            merged["sources"] = sorted(s for s in ("TAS", "TARGA") if a[s])
            merged["mask_fixed"] = a["fixed"]
            merged["masks"] = sorted(a["masks"])
            merged["approval_dates"] = sorted(a.get("dates", ()))   # NOT production/model years
            configs.append(merged)
    return configs


def analyse(vin, rows, positional, weak_count=0):
    """Pure part of the adapter (unit-tested without a database)."""
    configs = merge_approvals(rows)
    observations = []
    rules = []
    for pos, ch, field, value, support in positional:
        if field in POSITIONAL_FIELDS and support >= 3:
            v = POSITIONAL_FIELDS[field](value)
            rules.append({"position": pos, "char": ch, "field": field, "value": v, "support": support})
            observations.append(ev.Observation(field, v, INFO.name, ev.POSITIONAL, 60, group="astra",
                                               raw=f"pos {pos} = {ch}", source_version=INFO.version,
                                               detail={"support_approvals": support}))
    excluded = []
    for cfg in configs:
        reasons = [r for r in rules if cfg.get(r["field"]) not in (None, "") and str(cfg.get(r["field"])) != str(r["value"])]
        if reasons:
            cfg["excluded_by"] = [f'{r["field"]}={r["value"]} (pos {r["position"]})' for r in reasons]
            excluded.append(cfg)
    kept = [c for c in configs if "excluded_by" not in c]
    top = max((c["mask_fixed"] for c in kept), default=0)
    for c in kept:
        c["tier"] = "top" if c["mask_fixed"] == top else "lower"
    if kept:
        for field in CONSENSUS_FIELDS:
            values = [_value(c, field) for c in kept]
            stated = [v for v in values if v not in (None, "", [])]
            if not stated or len(stated) * 2 < len(values):
                continue
            first = stated[0]
            if all(ev.same(field, first, v) for v in stated):
                if field == "power_kw" or field == "displacement_cc":
                    if len({v for v in stated}) > 1 and field == "power_kw":
                        continue
                observations.append(ev.Observation(
                    field, first, INFO.name, ev.PATTERN_CONSENSUS, 65, group="astra",
                    raw=f"{len(stated)}/{len(kept)} configurations", source_version=INFO.version,
                    detail={"configurations": len(kept), "approvals": len({c["approval"] for c in kept})}))
    detail = {"matched_approvals": len({c["approval"] for c in configs}),
              "configurations": len(kept), "excluded_configurations": len(excluded),
              "weak_mask_approvals": weak_count, "positional_rules": rules,
              "top_tier_fixed_chars": top,
              "sources_per_approval": {"both": sum(1 for c in configs if len(c["sources"]) == 2),
                                       "tas_only": sum(1 for c in configs if c["sources"] == ["TAS"]),
                                       "targa_only": sum(1 for c in configs if c["sources"] == ["TARGA"])}}
    return observations, kept, excluded, detail


class Astra:
    info = INFO

    def __init__(self, dsn, dataset=None, timeout_ms=2500):
        import threading
        self.dsn, self.timeout_ms = dsn, timeout_ms
        self.dataset = dataset
        self._local = threading.local()
        self._masks = None                       # {wmi: [mask]} of strong masks, ~26k strings in memory
        self._masks_lock = threading.Lock()

    def _mask_index(self, conn):
        with self._masks_lock:
            if self._masks is None:
                index = {}
                with conn.cursor() as cur:
                    cur.execute(SQL_MASKS, {"ds": self.dataset})
                    for row in cur.fetchall():
                        if row["strong"]:
                            index.setdefault(row["wmi"], []).append(row["mask"])
                self._masks = index
            return self._masks

    def _conn(self):
        import psycopg
        from psycopg.rows import dict_row
        conn = getattr(self._local, "conn", None)
        if conn is None or conn.closed:
            conn = psycopg.connect(self.dsn, connect_timeout=3, autocommit=True, row_factory=dict_row,
                                   options=f"-c statement_timeout={self.timeout_ms} -c default_transaction_read_only=on")
            self._local.conn = conn
            if not self.dataset:
                with conn.cursor() as cur:
                    cur.execute("SELECT dataset FROM astra.dataset WHERE active ORDER BY imported_at DESC LIMIT 1")
                    row = cur.fetchone()
                    self.dataset = row["dataset"] if row else None
        return conn

    def lookup(self, vin):
        started = time.perf_counter()
        try:
            conn = self._conn()
            if not self.dataset:
                raise RuntimeError("no active ASTRA dataset")
            masks = [m for m in self._mask_index(conn).get(vin["vin"][:3], ()) if mask_matches(m, vin["vin"])]
            args = {"ds": self.dataset, "wmi": vin["vin"][:3], "vin": vin["vin"], "masks": masks}
            with conn.cursor() as cur:
                cur.execute(SQL_MATCH, args)
                rows = cur.fetchall()
                cur.execute(SQL_POSITIONAL, args)
                positional = [tuple(r.values()) for r in cur.fetchall()]
                cur.execute(SQL_WEAK, args)
                weak = list(cur.fetchone().values())[0]
                cur.execute(SQL_WMI_MAKE, args)
                wmi_make = cur.fetchone()
        except Exception as error:
            self._local.conn = None
            return ProviderResult(INFO.name, UNAVAILABLE, error=type(error).__name__,
                                  elapsed_ms=(time.perf_counter() - started) * 1000)
        observations, kept, excluded, detail = analyse(vin, rows, positional, weak)
        detail["dataset"] = self.dataset
        if wmi_make:
            # Every ASTRA approval with this WMI names one make (data-derived, not a VIN identity).
            make = MAKE_ALIASES.get(wmi_make["make"].upper(), wmi_make["make"].upper())
            observations.append(ev.Observation("manufacturer", make, INFO.name, ev.POSITIONAL, 70, group="astra",
                                               raw=f"WMI {vin['vin'][:3]}", source_version=INFO.version,
                                               detail={"approvals": wmi_make["approvals"]}))
        if not rows:
            return ProviderResult(INFO.name, NO_DATA, observations=[o for o in observations], detail=detail,
                                  elapsed_ms=(time.perf_counter() - started) * 1000)
        return ProviderResult(INFO.name, OK, observations, configurations=kept,
                              detail={**detail, "excluded": [{"approval": c["approval"], "commercial_name": c.get("commercial_name"),
                                                               "excluded_by": c["excluded_by"]} for c in excluded]},
                              elapsed_ms=(time.perf_counter() - started) * 1000)
