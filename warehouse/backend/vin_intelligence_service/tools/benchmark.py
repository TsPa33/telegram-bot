"""Measured (not theoretical) latency of VIN Intelligence on local databases.

    python benchmark.py --vins private.csv --vin-col VIN --out result.json [--threads 8]

Prints aggregates only (no VINs). Uses the same providers as the evaluation.
"""
import argparse
import csv
import json
import os
import statistics
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.services.vin_intelligence import warehouse  # noqa: E402
from app.services.vin_intelligence.catalogue import SnapshotCatalogue  # noqa: E402
from app.services.vin_intelligence.engine import Engine  # noqa: E402
from app.services.vin_intelligence.providers.astra import Astra  # noqa: E402
from app.services.vin_intelligence.providers.nhtsa_local import NhtsaLocal  # noqa: E402
from app.services.vin_intelligence.providers.rules import Rules, vpic_wmi_lookup  # noqa: E402


def stats(values):
    v = sorted(values)
    q = lambda p: round(v[min(len(v) - 1, int(p * len(v)))], 1)
    return {"n": len(v), "p50_ms": q(0.5), "p95_ms": q(0.95), "p99_ms": q(0.99), "max_ms": round(v[-1], 1),
            "mean_ms": round(statistics.mean(v), 1)}


def rss_mb():
    try:
        import psutil
        return round(psutil.Process(os.getpid()).memory_info().rss / 2 ** 20, 1)
    except ImportError:
        return None


def timed(fn, *args, **kw):
    t = time.perf_counter()
    fn(*args, **kw)
    return (time.perf_counter() - t) * 1000


def main(a):
    vins = [r[a.vin_col].strip().upper() for r in csv.DictReader(open(a.vins, encoding="utf-8-sig"))]
    rss0 = rss_mb()
    engine = Engine([NhtsaLocal(a.vpic), Astra(a.astra), Rules(wmi_lookup=vpic_wmi_lookup(a.vpic))],
                    SnapshotCatalogue(a.snapshot), timeout=6)
    warm = timed(engine.decode, vins[0])                      # connections + ASTRA mask index load
    out = {"vins": len(vins), "first_call_ms": round(warm, 1), "rss_before_mb": rss0}
    warehouse.clear_cache()
    out["decode_new_vin"] = stats([timed(warehouse._public_decode, v, engine) for v in vins])
    out["decode_cached_vin"] = stats([timed(warehouse._public_decode, v, engine) for v in vins])
    out["identify_with_oracle_snapshot"] = stats([timed(engine.identify, v) for v in vins])
    out["rss_after_single_mb"] = rss_mb()
    lock, lat = threading.Lock(), []

    def one(v):
        ms = timed(engine.decode, v)
        with lock:
            lat.append(ms)
    t = time.perf_counter()
    with ThreadPoolExecutor(a.threads) as pool:
        list(pool.map(one, vins * a.rounds))
    wall = time.perf_counter() - t
    out["concurrent_decode"] = {**stats(lat), "threads": a.threads, "requests": len(lat),
                                "throughput_per_s": round(len(lat) / wall, 1)}
    out["rss_after_concurrency_mb"] = rss_mb()
    import psycopg
    with psycopg.connect(a.astra) as conn:
        out["astra_sizes"] = {name: size for name, size in conn.execute(
            "SELECT relname, pg_size_pretty(pg_total_relation_size(c.oid)) FROM pg_class c "
            "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'astra' AND c.relkind IN ('r','i') "
            "ORDER BY pg_total_relation_size(c.oid) DESC").fetchall()}
        out["astra_database_size"] = conn.execute("SELECT pg_size_pretty(pg_database_size(current_database()))").fetchone()[0]
    with psycopg.connect(a.vpic) as conn:
        out["vpic_database_size"] = conn.execute("SELECT pg_size_pretty(pg_database_size(current_database()))").fetchone()[0]
    Path(a.out).write_text(json.dumps(out, indent=1), encoding="utf-8")
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--vins", required=True)
    p.add_argument("--vin-col", default="VIN")
    p.add_argument("--out", required=True)
    p.add_argument("--threads", type=int, default=8)
    p.add_argument("--rounds", type=int, default=3)
    p.add_argument("--snapshot", default="D:/CarPot/VIN_INTELLIGENCE_DATA/oracle_snapshot.sqlite3")
    p.add_argument("--vpic", default="postgresql://postgres@127.0.0.1:55442/vpic")
    p.add_argument("--astra", default="postgresql://postgres@127.0.0.1:55442/vin_intelligence")
    main(p.parse_args())
