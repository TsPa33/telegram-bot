"""Local exact-lookup index of the full Oracle TecDoc export (td1q2018): manufacturerId + OEM -> supplier articles -> names.

Input (read only, never modified): the owner's export folder with
  article_oe.tsv.gz   supplierid, HEX(datasupplierarticlenumber), manufacturerId, HEX(OENbr)       (IsAdditive not exported)
  articles.tsv.gz     supplierId, HEX(DataSupplierArticleNumber), HEX(Description), HEX(NormalizedDescription), 3 flags
  manufacturers.hex.tsv, suppliers.hex.tsv (id, HEX(name) ...), carpot-prd.csv (PRD id, group, description, normalized)
Output: one SQLite file (a new file; the export is not touched). The OEM code is normalised exactly as oem.code_of, so a
listing's "8W0 857 562 A 4PK" and the catalogue's "8W0857562A4PK" meet; the raw catalogue spelling is kept.

Identity rules: an OEM belongs to the manufacturer that issued it (manufacturerId); a scope (VAG, HONDA, FCA ...) lists the
manufacturer ids whose numbers it shares. Supplier articles are evidence ABOUT the number (what the part is), never a fitment.
"""
from __future__ import annotations

import csv
import gzip
import sqlite3
import time
from collections import defaultdict
from pathlib import Path

from app.recognition import oem as oemlib

VERSION = "carpot.oracle.index.v1"
# TecDoc manufacturer ids (td1q2018.manufacturers, checked 2026-12-09) per CarPot OEM scope.
SCOPE_MANUFACTURERS = {"VOLVO": (120,), "VAG": (5, 121, 106, 104, 92), "HONDA": (45, 1505), "FCA": (2, 35),
                       "BMW": (16,), "TOYOTA": (111,), "RENAULT": (93,), "DAF": (24,)}


def _hex(s):
    try:
        return bytes.fromhex(s).decode("utf-8", "replace") if s else ""
    except ValueError:
        return s


def build(export_dir, out_path, *, batch=200_000, log=print):
    export = Path(export_dir)
    out = Path(out_path)
    if out.exists():
        raise FileExistsError(f"{out} exists; the index is built into a new file only")
    con = sqlite3.connect(out)
    con.executescript("""
        PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF; PRAGMA temp_store=MEMORY; PRAGMA cache_size=-400000;
        CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE manufacturers(id INTEGER, name TEXT, full_name TEXT, passenger TEXT, commercial TEXT);
        CREATE TABLE suppliers(id INTEGER PRIMARY KEY, name TEXT, articles INTEGER);
        CREATE TABLE prd(id INTEGER PRIMARY KEY, assembly_group TEXT, description TEXT, normalized TEXT);
        CREATE TABLE oe(manufacturer INTEGER, code TEXT, raw TEXT, supplier INTEGER, article TEXT);
        CREATE TABLE art(supplier INTEGER, article TEXT, description TEXT, normalized TEXT, f1 TEXT, f2 TEXT, f3 TEXT);
    """)
    t0 = time.perf_counter()
    for line in open(export / "manufacturers.hex.tsv", encoding="utf-8"):
        r = line.rstrip("\n").split("\t")
        con.execute("INSERT INTO manufacturers VALUES (?,?,?,?,?)", (int(r[0]), _hex(r[1]), _hex(r[2]), r[3], r[4]))
    for line in open(export / "suppliers.hex.tsv", encoding="utf-8"):
        r = line.rstrip("\n").split("\t")
        con.execute("INSERT OR REPLACE INTO suppliers VALUES (?,?,?)", (int(r[0]), _hex(r[1]), int(r[2] or 0)))
    with open(export / "carpot-prd.csv", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            con.execute("INSERT OR REPLACE INTO prd VALUES (?,?,?,?)", (int(r["id"]), r["assemblygroupdescription"], r["description"],
                                                                      r["normalizeddescription"]))
    rows, n = [], 0
    with gzip.open(export / "article_oe.tsv.gz", "rt", encoding="ascii") as f:
        for line in f:
            s, art, mfr, oe = line.rstrip("\n").split("\t")[:4]
            raw = _hex(oe)
            rows.append((int(mfr), oemlib.code_of(raw), raw, int(s), _hex(art)))
            if len(rows) >= batch:
                con.executemany("INSERT INTO oe VALUES (?,?,?,?,?)", rows)
                n += len(rows)
                rows = []
                log(f"oe {n:,} rows {time.perf_counter() - t0:.0f}s")
    con.executemany("INSERT INTO oe VALUES (?,?,?,?,?)", rows)
    n_oe = n + len(rows)
    rows, n = [], 0
    with gzip.open(export / "articles.tsv.gz", "rt", encoding="ascii") as f:
        for line in f:
            r = line.rstrip("\n").split("\t")
            rows.append((int(r[0]), _hex(r[1]), _hex(r[2]), _hex(r[3]), r[4], r[5], r[6]))
            if len(rows) >= batch:
                con.executemany("INSERT INTO art VALUES (?,?,?,?,?,?,?)", rows)
                n += len(rows)
                rows = []
    con.executemany("INSERT INTO art VALUES (?,?,?,?,?,?,?)", rows)
    n_art = n + len(rows)
    log("indexing")
    con.executescript("""
        CREATE INDEX ix_oe_code ON oe(manufacturer, code);
        CREATE INDEX ix_art ON art(supplier, article);
        CREATE INDEX ix_prd_norm ON prd(normalized);
    """)
    con.executemany("INSERT INTO meta VALUES (?,?)", [("version", VERSION), ("article_oe_rows", str(n_oe)), ("articles_rows", str(n_art)),
                                                      ("built_seconds", str(round(time.perf_counter() - t0)))])
    con.commit()
    con.close()
    return dict(article_oe_rows=n_oe, articles_rows=n_art, seconds=round(time.perf_counter() - t0))


class OracleIndex:
    """Read-only lookups. One connection; safe for one thread."""

    def __init__(self, path):
        self.path = str(path)
        self.con = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True)
        self.meta = dict(self.con.execute("SELECT key, value FROM meta"))
        self.prd_by_norm = defaultdict(set)
        for pid, norm in self.con.execute("SELECT id, normalized FROM prd"):
            if norm:
                self.prd_by_norm[norm.strip().lower()].add(pid)
        self.supplier_names = dict(self.con.execute("SELECT id, name FROM suppliers"))

    def fingerprint(self):
        return f"{self.meta.get('version')}:{self.meta.get('article_oe_rows')}:{self.meta.get('articles_rows')}"

    def lookup(self, scope, code):
        """All supplier articles that list this OEM under the scope's manufacturers, with their catalogue names."""
        mfrs = SCOPE_MANUFACTURERS.get(scope, ())
        if not mfrs:
            return []
        q = (f"SELECT o.manufacturer, o.raw, o.supplier, o.article, a.description, a.normalized FROM oe o "
             f"LEFT JOIN art a ON a.supplier = o.supplier AND a.article = o.article "
             f"WHERE o.code = ? AND o.manufacturer IN ({','.join('?' * len(mfrs))})")
        out = []
        for mfr, raw, sup, art, desc, normd in self.con.execute(q, (code, *mfrs)):
            out.append(dict(manufacturer=mfr, raw=raw, supplier=sup, supplier_name=self.supplier_names.get(sup), article=art,
                            description=desc, normalized=(normd or "").strip(),
                            prds=sorted(self.prd_by_norm.get((normd or "").strip().lower(), ()))))
        return out


RELIABLE_MIN_SUPPLIERS = 2       # independent suppliers naming the same function
RELIABLE_MIN_SHARE = 0.75        # of all suppliers that name any function for the number


class OracleFunctions:
    """OEM -> what the part is, from the PRD (generic article) of every supplier article that lists the number.

    articles.NormalizedDescription is a coarse word ("Датчик", "Насос") shared by many PRDs, so the function comes from the PRD of
    each article (article_links.productid, fetched read-only for the matched articles only: article_prd file). One supplier is
    one vote however many articles it has. A function is RELIABLE with >= 2 suppliers and >= 75% of the voting suppliers;
    otherwise the number keeps the names as evidence but no function. VAG revision fallback: when the exact number is absent,
    the longest base number (>= 9 characters, revision letters dropped) is used and marked as such."""

    def __init__(self, index: OracleIndex, article_prd_path):
        from app.services.canonical_rules import CATALOGUE_TYPES, PRD_TYPES, TYPES
        self.index = index
        self.ap = defaultdict(set)
        for line in open(article_prd_path, encoding="utf-8"):
            s, h, p = line.rstrip("\n").split("\t")
            self.ap[(int(s), bytes.fromhex(h).decode("utf-8", "replace"))].add(int(p))
        self.prd_name = dict(index.con.execute("SELECT id, description FROM prd"))
        self.prd_type = {p: TYPES[t]["name"] for p, t in {**CATALOGUE_TYPES, **PRD_TYPES}.items()}
        self.sha = f"{index.fingerprint()}:{len(self.ap)}"

    def fingerprint(self):
        return self.sha

    def function(self, scope, code):
        hits, used = self.index.lookup(scope, code), code
        if not hits and scope == "VAG":
            for n in range(len(code) - 1, 8, -1):
                hits = self.index.lookup(scope, code[:n])
                if hits:
                    used = code[:n]
                    break
        if not hits:
            return None
        votes, names = defaultdict(set), defaultdict(set)
        for h in hits:
            for p in self.ap.get((h["supplier"], h["article"]), ()):
                f = self.prd_type.get(p) or "∅" + (self.prd_name.get(p) or str(p))
                votes[f].add(h["supplier"])
                names[f].add(self.prd_name.get(p) or str(p))
        suppliers = {h["supplier"] for h in hits}
        out = dict(code_used=used, base_number=used != code, suppliers=len(suppliers), articles=len(hits),
                   raw=sorted({h["raw"] for h in hits})[:5], votes={f: len(s) for f, s in votes.items()},
                   prd_names={f: sorted(n)[:3] for f, n in names.items()}, function=None, reliable=False)
        if votes:
            voting = {s for v in votes.values() for s in v}
            top = max(votes, key=lambda f: (len(votes[f]), f))
            share = len(votes[top]) / len(voting)
            out.update(top=top, share=round(share, 2))
            if len(votes[top]) >= RELIABLE_MIN_SUPPLIERS and share >= RELIABLE_MIN_SHARE:
                out.update(function=top, reliable=True)
        return out
