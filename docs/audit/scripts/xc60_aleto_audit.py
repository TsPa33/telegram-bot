"""Read-only audit of Aleto offers for VOLVO XC60 II (2018-): parser SQLite, release supplement, release CSVs."""
import csv, io, json, sqlite3, sys, zipfile, glob
from collections import Counter, defaultdict
sys.path.insert(0, "/opt/carpot/app/current/warehouse/backend")
from app.services.canonical_rules import classify, surface, TYPES
from app.services import aleto_evidence
from app.services.data_engine import normalize_oem

A = "/srv/carpot/data/aleto"
def ro(p): return sqlite3.connect(f"file:{p}?mode=ro", uri=True)
offers = {}          # article -> dict
rows = Counter()
db = ro(A + "/local_aleto.sqlite3")
for (payload,) in db.execute("select payload from parts where job_id=2"):
    p = json.loads(payload); rows["parser"] += 1
    o = offers.setdefault(p["source_article"], dict(article=p["source_article"], title=p["part_name"], oem=p.get("oem") or "",
                                                     condition=p.get("condition") or "", price=p.get("price_uah"), paths=set(), src="parser"))
    o["paths"].add((p.get("category") or "", p.get("subcategory") or ""))
sup = ro(A + "/release_supplement.sqlite3")
for (payload,) in sup.execute("select p.payload from parts p join jobs j on j.id=p.job_id where upper(j.model)='XC60' and j.year>=2018"):
    p = json.loads(payload); rows["supplement"] += 1
    o = offers.setdefault(p["source_article"], dict(article=p["source_article"], title=p["part_name"], oem=p.get("oem") or "",
                                                     condition=p.get("condition") or "", price=p.get("price_uah"), paths=set(), src="supplement"))
    o["paths"].add((p.get("category") or "", p.get("subcategory") or ""))
csv_articles, csv_rows = set(), 0
for z in sorted(glob.glob("/opt/carpot/tmp/release-prices/prices-0*.zip")):
    with zipfile.ZipFile(z) as f:
        m = json.loads(f.read("manifest.json"))
        for r in csv.DictReader(io.StringIO(f.read(m["file"]).decode("utf-8-sig"))):
            if r["manufacturer"].upper() == "VOLVO" and r["model"].upper() == "XC60" and (r["year_from"] or "0") >= "2018":
                csv_rows += 1; csv_articles.add(r["source_article"])
by_src = Counter(o["src"] for o in offers.values())
oems = {}
for o in offers.values():
    n = normalize_oem(o["oem"]) if o["oem"] else None
    if n and n.get("code"): oems.setdefault(n["code"], set()).add(o["article"])
priced = sum(1 for o in offers.values() if o["price"] not in (None, "", "0", "0.00"))
quality, types, places, unrec = Counter(), defaultdict(set), defaultdict(set), Counter()
per_offer = {}
for o in offers.values():
    base = dict(title=o["title"], manufacturer="VOLVO", model="XC60", oem=o["oem"], article=o["article"])
    got = set()
    for c, s in o["paths"] or {("", "")}:
        r = classify(dict(base, category=c, subcategory=s))
        quality[r["quality"]] += 1
        if r.get("type_id"): got.add(r["type_id"])
    parsed = surface(base)
    if not got:
        unrec[parsed["phrase"].split(" ")[0] if parsed["phrase"] else "(empty)"] += 1
    place = ("unknown", "unknown") if parsed["conflicts"] else (parsed["position"], parsed["side"])
    per_offer[o["article"]] = (sorted(got), place)
    for t in got:
        types[t].add(o["article"]); places[(t,) + place].add(o["article"])
ambiguous = sum(1 for g, _ in per_offer.values() if len(g) > 1)
rec = sum(1 for g, _ in per_offer.values() if g)
out = dict(
    parser_rows=rows["parser"], supplement_rows=rows["supplement"], csv_rows=csv_rows, csv_unique_offers=len(csv_articles),
    unique_offers=len(offers), offers_by_source=dict(by_src),
    csv_articles_missing_from_union=len(csv_articles - set(offers)), union_missing_from_csv=len(set(offers) - csv_articles),
    offers_with_oem=sum(1 for o in offers.values() if o["oem"]), unique_oem=len(oems), offers_with_price=priced,
    offers_recognised_type=rec, offers_ambiguous_type=ambiguous, offers_unrecognised=len(offers) - rec,
    unique_types=len(types), unique_type_places=len(places), classify_quality=dict(quality),
    top_unrecognised_heads=unrec.most_common(25),
    top_types=[(TYPES[t]["name"], len(a)) for t, a in sorted(types.items(), key=lambda x: -len(x[1]))[:15]],
)
print(json.dumps(out, ensure_ascii=False, indent=1))
json.dump(dict(types={t: sorted(a) for t, a in types.items()}, oems={k: sorted(v) for k, v in oems.items()},
               offers={a: dict(title=o["title"], oem=o["oem"], condition=o["condition"], price=o["price"], src=o["src"],
                               types=per_offer[a][0], place=per_offer[a][1]) for a, o in offers.items()}),
          open("/srv/carpot/exports/xc60ii_aleto_audit.json", "w"), ensure_ascii=False)
