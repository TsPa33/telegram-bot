"""OEM First — read-only Oracle probe for the owner (CP-01.7). Run it yourself; it never writes anywhere but --out.

What it does, for the benchmark OEMs (OEM_FIRST_REFERENCE_LABELS.csv) or any CSV with columns manufacturer, oem_key:
  stage 1 (default): Railway copy  GET /api/v1/oem?number=<code>            -> catalogue_oem + catalogue_parts names
                     (runs on Railway MySQL; the Oracle VM is NOT touched)
  stage 2 (--live):  live Oracle   GET /api/v1/oracle/oem/by-number?...      -> article_cross on the Oracle VM
                     only after you have checked the load of the Oracle / Debian host; one request every --delay seconds,
                     stops at the first 5xx streak or when the median latency exceeds --max-ms.
Secrets: CATALOGUE_API_KEY is read from the environment and never printed or written.

  set CATALOGUE_API_KEY=...            (PowerShell: $env:CATALOGUE_API_KEY = "...")
  python oracle_probe.py --labels OEM_FIRST_REFERENCE_LABELS.csv --out probe_out            # stage 1 only
  python oracle_probe.py --labels OEM_FIRST_REFERENCE_LABELS.csv --out probe_out --live     # + stage 2
"""
import argparse, csv, json, os, statistics, sys, time, urllib.parse, urllib.request

BASE = "https://catalogue-api-catalogue-staging.up.railway.app"
MAKES = {"VOLVO": "Volvo", "AUDI": "Audi", "ACURA": "Acura", "ALFA ROMEO": "Alfa Romeo"}


def get(path, params, key, timeout=25):
    url = BASE + path + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"X-Catalogue-Key": key, "User-Agent": "carpot-oem-first-probe/1"})
    t = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8")), round((time.perf_counter() - t) * 1000)
    except urllib.error.HTTPError as e:
        return e.code, None, round((time.perf_counter() - t) * 1000)
    except Exception as e:  # network
        return None, repr(e), round((time.perf_counter() - t) * 1000)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--labels", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--live", action="store_true")
    p.add_argument("--delay", type=float, default=2.0)
    p.add_argument("--max-ms", type=int, default=1500)
    a = p.parse_args()
    key = os.environ.get("CATALOGUE_API_KEY")
    if not key:
        sys.exit("CATALOGUE_API_KEY is not set")
    os.makedirs(a.out, exist_ok=True)
    rows = list(csv.DictReader(open(a.labels, encoding="utf-8-sig")))
    makers = {}
    if a.live:
        for mk, name in MAKES.items():
            st, body, _ = get("/api/v1/oracle/vehicles/manufacturers", dict(name=name, kind="passenger", limit=5), key)
            makers[mk] = [m.get("id") for m in (body or {}).get("items", [])] if st == 200 else []
            time.sleep(a.delay)
    out, lat, fails = [], [], 0
    for r in rows:
        code = r["oem_key"].split(":", 1)[-1]
        rec = dict(bid=r.get("bid"), manufacturer=r["manufacturer"], oem=code)
        st, body, ms = get("/api/v1/oem", dict(number=code, limit=50), key)
        rec.update(copy_status=st, copy_ms=ms, copy_items=(body or {}).get("items") if st == 200 else None)
        if a.live:
            hits = []
            for mid in makers.get(r["manufacturer"], [])[:1]:
                st2, body2, ms2 = get("/api/v1/oracle/oem/by-number", dict(manufacturer_id=mid, oem_number=code, limit=50), key)
                lat.append(ms2)
                fails = fails + 1 if (st2 or 0) >= 500 or st2 is None else 0
                hits.append(dict(manufacturer_id=mid, status=st2, ms=ms2, body=body2 if st2 == 200 else None))
            rec["live"] = hits
            if fails >= 5 or (len(lat) >= 10 and statistics.median(lat[-10:]) > a.max_ms):
                out.append(rec)
                print("stopping: the Oracle host is slow or failing", file=sys.stderr)
                break
        out.append(rec)
        time.sleep(a.delay)
    json.dump(out, open(os.path.join(a.out, "oracle_probe.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    found = sum(1 for o in out if o.get("copy_items"))
    print(json.dumps(dict(numbers=len(out), found_in_railway_copy=found,
                          live_found=sum(1 for o in out for h in o.get("live", []) if h.get("body") and h["body"].get("items")),
                          live_median_ms=statistics.median(lat) if lat else None)))


if __name__ == "__main__":
    main()
