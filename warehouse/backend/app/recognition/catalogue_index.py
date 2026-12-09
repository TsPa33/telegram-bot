"""Catalogue evidence from already stored exports (no network, no paid call): brand-scoped OEM -> catalogue facts.

  * Oracle article graph exports (oracle-graph-<car_id>.json): article -> OEM list, PRD links via `product_links`
    (an item's first field is the supplier id, not a PRD). OEM lists of aftermarket articles may hold numbers of other
    makes, so a code counts only under the scope of the car's make AND in that make's number format;
  * PartsBond EPC of one VIN (ALL_PARTS.csv of the saved response archive): OEM -> EPC group / node / side. It verifies
    that the number exists for that vehicle; its machine-translated labels are not used as types.
Identifiers of different catalogues are never merged: an Oracle car_id, a PRD id and an EPC node live in their own spaces.
"""
from __future__ import annotations

import csv
import glob
import io
import json
import zipfile
from collections import defaultdict
from pathlib import Path

from app.recognition import oem as oemlib

ORACLE_MAKES = {120: "VOLVO", 5: "AUDI", 16: "BMW", 93: "RENAULT", 111: "TOYOTA", 24: "DAF"}


class CatalogueIndex:
    def __init__(self):
        self.oracle = defaultdict(lambda: dict(prds=set(), cars=set()))     # scope:code -> PRDs, car ids
        self.epc = defaultdict(list)                                         # scope:code -> [(vin_tag, group, node, side)]
        self.sources = []

    def load_oracle_graphs(self, folder):
        for f in sorted(glob.glob(str(Path(folder) / "oracle-graph-*.json"))):
            d = json.loads(Path(f).read_text(encoding="utf-8"))
            ident = d["identity"]
            make = ORACLE_MAKES.get(ident["manufacturer_id"])
            if not make:
                continue
            scope = oemlib.scope_of(make)
            fmt = oemlib.FORMATS.get(scope)
            inv = defaultdict(set)
            for prd, idx in d["article_graph"]["product_links"].items():
                for i in idx:
                    inv[i].add(int(prd))
            for i, (_supplier, _number, _name, oems) in enumerate(d["article_graph"]["items"]):
                for raw in oems:
                    code = oemlib.code_of(raw)
                    if fmt and not fmt.match(code):
                        continue
                    e = self.oracle[f"{scope}:{code}"]
                    e["prds"] |= inv[i]
                    e["cars"].add(ident["car_id"])
            self.sources.append(f"oracle-graph:{ident['car_id']}")
        return self

    def load_partsbond_epc(self, archive, *, make="VOLVO", tag="partsbond-epc"):
        z = zipfile.ZipFile(archive)
        scope = oemlib.scope_of(make)
        for r in csv.DictReader(io.StringIO(z.read("ALL_PARTS.csv").decode("utf-8-sig"))):
            if r["oem"].strip():
                side = "left" if "left" in (r["model"] + r["label"]).lower() else "right" if "right" in (r["model"] + r["label"]).lower() else "unknown"
                self.epc[f"{scope}:{oemlib.code_of(r['oem'])}"].append((tag, r["main_group"], r["node_name"].split(",")[0].strip(), side))
        self.sources.append(tag)
        return self

    def fingerprint(self):
        import hashlib
        payload = [sorted(self.sources), len(self.oracle), len(self.epc)]
        return hashlib.sha256(json.dumps(payload).encode()).hexdigest()[:16]

    def lookup(self, entries, offer):
        from app.services.canonical_rules import PRD_TYPES, TYPES

        keys, prds, cars, sides = set(), set(), set(), set()
        for e in entries:
            o = self.oracle.get(e.key)
            if o:
                keys.add(e.key)
                prds |= o["prds"]
                cars |= o["cars"]
            for _tag, _g, _node, side in self.epc.get(e.key, ()):
                keys.add(e.key)
                if side != "unknown":
                    sides.add(side)
        if not keys:
            return {}
        # Stored exports carry no supplier consensus (a bushing article lists the OEM of its arm), so here only the 151 Master-seed
        # PRDs type a number; the full PRD vocabulary (CATALOGUE_TYPES) is used by oracle_index.OracleFunctions, which requires
        # >= 2 independent suppliers (CP-01.8 corpus check: CATALOGUE_TYPES here produced false conflicts).
        types = {TYPES[PRD_TYPES[p]]["name"] for p in prds if p in PRD_TYPES}
        return dict(oem_keys=sorted(keys), prds=sorted(prds), modifications=sorted(cars), epc_sides=sorted(sides),
                    type_name=next(iter(types)) if len(types) == 1 else None, sources=self.sources,
                    note="brand-scoped; PRD -> type only through the Master seed (PRD_TYPES)")
