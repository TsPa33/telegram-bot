"""VIN Rules Engine: declarative JSON rules + the WMI registry.

A rule file has an id, a source, a scope (wmi/region), a status and control tests.
Only ``verified`` rules produce filtering evidence; ``unverified`` rules are shown
as hints. New rules are new files: the core does not change. No rule is written
for one test VIN.
"""
import json
import time
from pathlib import Path

from app.services.vin_intelligence import evidence as ev
from app.services.vin_intelligence import normalize as nz
from app.services.vin_intelligence.providers.base import NO_DATA, OK, RULES, ProviderInfo, ProviderResult

RULES_DIR = Path(__file__).resolve().parents[1] / "rules"

INFO = ProviderInfo(name="vin_rules", version="rules-1.0", kind="rules", capabilities=(RULES,),
                    license="CarPot rules; each rule names its source", retention_allowed=True,
                    cost_per_request=0.0, independence_group="rules",
                    fields=("manufacturer", "year", "body", "axle_configuration", "model_family", "displacement_cc"))

_FIELD_TYPES = {"displacement_cc": int, "axles": int, "year": int}


def model_aliases(directory=RULES_DIR):
    """{MAKE: {family: [catalogue families]}} used only to widen the model scope."""
    out = {}
    for rule in load_rules(directory):
        for make, table in (rule.get("aliases") or {}).items():
            out.setdefault(make.upper(), {}).update(table)
    return out


def load_rules(directory=RULES_DIR):
    rules = []
    for path in sorted(Path(directory).glob("*.json")):
        rule = json.loads(path.read_text(encoding="utf-8"))
        for required in ("id", "status", "source", "scope", "tests"):
            if required not in rule:
                raise ValueError(f"{path.name}: rule lacks '{required}'")
        if rule["status"] not in ("verified", "unverified"):
            raise ValueError(f"{path.name}: status must be verified|unverified")
        rules.append(rule)
    return rules


def _in_scope(rule, vin):
    scope = rule["scope"]
    if "wmi" in scope and vin["wmi"][:3] not in scope["wmi"]:
        return False
    if "region" in scope and vin["region"] not in scope["region"]:
        return False
    return True


def _builtin(name, vin):
    if name == "north_america_model_year" and vin.get("north_america_model_year"):
        return {"year": vin["north_america_model_year"]}
    return {}


def apply(rules, vin):
    """Observations of every in-scope rule for a validated VIN (pure)."""
    out = []
    for rule in rules:
        if not _in_scope(rule, vin):
            continue
        verified = rule["status"] == "verified"
        found = dict(_builtin(rule["builtin"], vin)) if rule.get("builtin") else {}
        for span, table in (rule.get("positions") or {}).items():
            a, _, b = span.partition("-")
            chars = vin["vin"][int(a) - 1:int(b or a)]
            found.update(table.get(chars, {}))
        for field, value in found.items():
            value = _FIELD_TYPES.get(field, lambda x: x)(value)
            out.append(ev.Observation(field, value, f"rule:{rule['id']}",
                                      ev.MANUFACTURER_RULE if verified else ev.UNVERIFIED_RULE,
                                      85 if verified else 0, group=f"rule:{rule['id']}",
                                      raw=rule["source"][:160], source_version=INFO.version,
                                      detail={"rule": rule["id"], "status": rule["status"]}))
    return out


class Rules:
    info = INFO

    def __init__(self, rules=None, wmi_lookup=None):
        self.rules = load_rules() if rules is None else rules
        self.wmi_lookup = wmi_lookup            # callable(wmi) -> [(make, source, reliability)]

    def lookup(self, vin):
        started = time.perf_counter()
        observations = apply(self.rules, vin)
        detail = {"rules_in_scope": sorted({o.detail["rule"] for o in observations})}
        if self.wmi_lookup:
            try:
                for make, source, reliability in self.wmi_lookup(vin["wmi"]) or ():
                    observations.append(ev.Observation(
                        "manufacturer", make.upper(), source,
                        ev.MANUFACTURER_RULE, reliability, group=source, raw=f"WMI {vin['wmi']}",
                        source_version=INFO.version))
            except Exception as error:                   # a registry outage does not fail the rules
                detail["wmi_registry_error"] = type(error).__name__
        return ProviderResult(INFO.name, OK if observations else NO_DATA, observations, detail=detail,
                              elapsed_ms=(time.perf_counter() - started) * 1000)


def vpic_wmi_lookup(dsn):
    """Official NHTSA WMI registration (vpic.wmi) -> make; read-only."""
    import psycopg

    def lookup(wmi):
        with psycopg.connect(dsn, connect_timeout=3, autocommit=True,
                             options="-c statement_timeout=1500") as conn:
            makes = [r[0] for r in conn.execute(
                "SELECT DISTINCT mk.name FROM vpic.wmi w JOIN vpic.wmi_make wm ON wm.wmiid = w.id "
                "JOIN vpic.make mk ON mk.id = wm.makeid WHERE w.wmi = %s", (wmi,)).fetchall()]
            if not makes:
                row = conn.execute("SELECT mk.name FROM vpic.wmi w JOIN vpic.make mk ON mk.id = w.makeid "
                                   "WHERE w.wmi = %s", (wmi,)).fetchone()
                makes = [row[0]] if row else []
        # A WMI shared by several brands names no single make.
        return [(_make_name(makes[0]), "nhtsa_wmi_registry", 80)] if len(makes) == 1 else []
    return lookup


_MAKERS = {"VOLKSWAGENAG": "VOLKSWAGEN", "AUDIAG": "AUDI", "DRINGHCFPORSCHEAG": "PORSCHE",
           "VOLVOCARCORPORATION": "VOLVO", "SKODAAUTOAS": "SKODA"}


def _make_name(name):
    k = nz.key(name).upper()
    return _MAKERS.get(k, name.upper())
