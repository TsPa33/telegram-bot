"""Oracle catalogue sources for the resolver (read-only, identity-level only).

Production: the authenticated catalogue-api used by the Warehouse
(``vin_source_directory``), read with FULL pagination: a correct modification is
never lost behind the first page. Evaluation/tests: a local read-only snapshot
(SQLite) with the same rows. Discovering a modification never proves VIN fitment.
"""
import json
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor

from app.services.vin_intelligence import normalize as nz


class CatalogueUnavailable(RuntimeError):
    pass


class SnapshotCatalogue:
    """SQLite snapshot exported read-only from Oracle td1q2018 (see scripts/oracle_snapshot.py)."""

    def __init__(self, path):
        self.path = path
        self._local = threading.local()

    def _db(self):
        db = getattr(self._local, "db", None)
        if db is None:
            db = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True, check_same_thread=False)
            self._local.db = db
        return db

    def makers(self, name):
        key = maker_key(name)
        rows = self._db().execute("SELECT kind, id, name FROM makers").fetchall()
        return [{"kind": k, "manufacturer_id": i, "manufacturer": n} for k, i, n in rows if maker_key(n) == key]

    def models(self, kind, manufacturer_id):
        rows = self._db().execute("SELECT id, name, interval FROM models WHERE kind=? AND manufacturer_id=? ORDER BY id",
                                  (kind, manufacturer_id)).fetchall()
        return [{"id": i, "name": n, "construction_interval": iv} for i, n, iv in rows]

    def modifications(self, kind, model_id):
        rows = self._db().execute("SELECT id, name, interval FROM modifications WHERE kind=? AND model_id=? ORDER BY id",
                                  (kind, model_id)).fetchall()
        return [{"id": i, "name": n, "construction_interval": iv} for i, n, iv in rows]

    def attributes(self, kind, modification_id):
        row = self._db().execute("SELECT attributes FROM modifications WHERE kind=? AND id=?",
                                 (kind, modification_id)).fetchone()
        return json.loads(row[0]) if row else []


class DirectoryCatalogue:
    """The Warehouse catalogue-api through vin_source_directory, all pages, bounded concurrency."""

    def __init__(self, adapter=None, max_pages=200):
        from app.services.unified_catalogue import CatalogueAdapter
        self.adapter = adapter or CatalogueAdapter()
        self.max_pages = max_pages

    def _all(self, endpoint, source_id, kind):
        from fastapi import HTTPException
        from app.services import vin_source_directory as directory
        items, after = [], 0
        for _ in range(self.max_pages):
            try:
                page = directory.source_page(endpoint, source_id=source_id, kind=kind, after=after, adapter=self.adapter)
            except HTTPException as error:
                raise CatalogueUnavailable(str(error.detail)) from None
            items += page["items"]
            after = page["next_after"]
            if after is None:
                return items
        raise CatalogueUnavailable("pagination limit")

    def makers(self, name):
        from fastapi import HTTPException
        from app.services import vin_source_directory as directory
        try:
            found = directory.manufacturer_choices(name, self.adapter)
        except HTTPException as error:
            if error.status_code == 422:
                return []
            raise CatalogueUnavailable(str(error.detail)) from None
        if found["partial"] and not found["items"]:
            raise CatalogueUnavailable("makers")
        return found["items"]

    def models(self, kind, manufacturer_id):
        return self._all("models", manufacturer_id, kind)

    def modifications(self, kind, model_id):
        return self._all("modifications", model_id, kind)

    def attributes(self, kind, modification_id):
        from fastapi import HTTPException
        from app.services import vin_source_directory as directory
        try:
            result = directory.fetch(self.adapter, "attributes",
                                     {"car_id": modification_id, "kind": kind, "limit": 50}, kind)
        except HTTPException as error:
            raise CatalogueUnavailable(str(error.detail)) from None
        return [{"attribute_type": r.get("attribute_type", r.get("attributetype")),
                 "display_value": r.get("display_value", r.get("displayvalue"))} for r in result["items"]]


_ALIASES = {"volkswagen": "volkswagen", "vw": "volkswagen", "mercedesbenz": "mercedesbenz",
            "mercedes": "mercedesbenz", "skoda": "skoda", "škoda": "skoda"}


def maker_key(name):
    import re
    text = re.sub(r"\s*\((?:usa|us|nordamerika|north america|europa|europe|japan|china|brasil|brazil)\)$", "",
                  str(name or ""), flags=re.I)
    k = nz.key(text)
    return _ALIASES.get(k, k)


def model_matches(model_name, families):
    """Oracle model 'XF 105' vs family 'xf105'; 'GOLF VII Variant (BA5)' vs 'golf';
    '95 XF' is NOT 'xf105'. Token prefixes up to the first Roman numeral."""
    import re
    label = re.sub(r"\([^)]*\)", " ", str(model_name or "")).casefold()
    tokens = [nz.key(t) for t in re.split(r"[\s\-/]+", label) if nz.key(t)]
    prefixes, joined = set(), ""
    for t in tokens[:3]:
        if t in ("i", "ii", "iii", "iv", "v", "vi", "vii", "viii", "ix", "x"):
            break
        joined += t
        prefixes.add(joined)
    return bool(prefixes & {f for f in families if f})


def gather(source, *, makers_hint, families, kind=None, year=None, year_hard=False, workers=8):
    """All modifications of the scoped models with attributes. Returns (candidates, scope)."""
    from app.services import vin_resolution_policy as policy
    scope = {"makers": [], "models": [], "modifications": 0, "complete": True}
    makers = []
    for name in makers_hint:
        for m in source.makers(name):
            if kind and m["kind"] != kind:
                continue
            if (m["kind"], m["manufacturer_id"]) not in {(x["kind"], x["manufacturer_id"]) for x in makers}:
                makers.append(m)
    scope["makers"] = makers
    models = []
    for maker in makers:
        for model in source.models(maker["kind"], maker["manufacturer_id"]):
            if families and not model_matches(model["name"], families):
                continue
            period = policy.interval(model.get("construction_interval"))
            if year and year_hard and policy.year_relation(year, period) == "mismatch":
                continue
            models.append((maker, model))
    scope["models"] = [{"kind": m["kind"], "manufacturer_id": m["manufacturer_id"], "model_id": md["id"],
                        "model": md["name"], "construction_interval": md.get("construction_interval")}
                       for m, md in models]
    rows = []
    for maker, model in models:
        for mod in source.modifications(maker["kind"], model["id"]):
            rows.append((maker, model, mod))
    scope["modifications"] = len(rows)

    def build(row):
        maker, model, mod = row
        return {"kind": maker["kind"], "manufacturer_id": maker["manufacturer_id"], "manufacturer": maker["manufacturer"],
                "model_id": model["id"], "model": model["name"], "model_interval": model.get("construction_interval"),
                "source_modification_id": mod["id"], "modification": mod["name"],
                "construction_interval": mod.get("construction_interval"),
                "attributes": source.attributes(maker["kind"], mod["id"])}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        candidates = list(pool.map(build, rows))
    return candidates, scope
