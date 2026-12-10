"""Read-only export of Oracle (td1q2018) vehicle identities for chosen makes into SQLite.

Used for the offline evaluation of the resolver with exactly the rows the Warehouse
catalogue-api serves (makers, models, modifications, attributes). Only SELECT
statements are sent; nothing is written on the Oracle VM.

    python oracle_snapshot.py --ssh "ssh -i KEY user@host" --out oracle_snapshot.sqlite3 \
        --makes VOLVO VW AUDI SKODA PORSCHE DAF
"""
import argparse
import json
import shlex
import sqlite3
import subprocess
import time
from collections import defaultdict


def query(ssh, sql):
    cmd = shlex.split(ssh) + ["sudo -n mysql td1q2018 -B -N"]           # SQL on stdin: no quoting limits
    done = subprocess.run(cmd, input=(sql + ";\n").encode(), capture_output=True, timeout=600)
    if done.returncode:
        raise RuntimeError(done.stderr.decode("utf-8", "replace")[-500:])
    out = done.stdout.decode("utf-8", "replace")
    rows = []
    for line in out.splitlines():
        rows.append([c.replace("\\t", "\t").replace("\\n", "\n").replace("\\\\", "\\") for c in line.split("\t")])
    return rows


def ids(values):
    return ",".join(str(int(v)) for v in values) or "0"


def export(ssh, out, makes):
    started = time.monotonic()
    names = ",".join("'" + m.replace("'", "") + "'" for m in makes)
    makers = query(ssh, f"SELECT DISTINCT id, description FROM manufacturers WHERE upper(description) IN ({names})")
    maker_ids = [int(r[0]) for r in makers]
    models = query(ssh, "SELECT id, description, constructioninterval, manufacturerid, ispassengercar, "
                        f"iscommercialvehicle FROM models WHERE manufacturerid IN ({ids(maker_ids)})")
    model_ids = [int(r[0]) for r in models]
    mods = {"passenger": query(ssh, "SELECT id, description, constructioninterval, modelid FROM passanger_cars "
                                    f"WHERE modelid IN ({ids(model_ids)})"),
            "commercial": query(ssh, "SELECT id, description, constructioninterval, modelid FROM commercial_vehicles "
                                     f"WHERE modelid IN ({ids(model_ids)})")}
    attrs = {"passenger": defaultdict(list), "commercial": defaultdict(list)}
    for kind, table, col in (("passenger", "passanger_car_attributes", "passangercarid"),
                             ("commercial", "commercial_vehicle_attributes", "commercialvehicleid")):
        mod_ids = [int(r[0]) for r in mods[kind]]
        for i in range(0, len(mod_ids), 2000):           # bounded batches, light on the VM
            for car, typ, value in query(ssh, f"SELECT {col}, attributetype, displayvalue FROM {table} "
                                              f"WHERE {col} IN ({ids(mod_ids[i:i + 2000])})"):
                attrs[kind][int(car)].append({"attribute_type": typ, "display_value": value})
    db = sqlite3.connect(out)
    db.executescript("""DROP TABLE IF EXISTS makers; DROP TABLE IF EXISTS models; DROP TABLE IF EXISTS modifications;
        CREATE TABLE makers (kind TEXT, id INTEGER, name TEXT, PRIMARY KEY (kind, id));
        CREATE TABLE models (kind TEXT, id INTEGER, name TEXT, interval TEXT, manufacturer_id INTEGER, PRIMARY KEY (kind, id));
        CREATE TABLE modifications (kind TEXT, id INTEGER, name TEXT, interval TEXT, model_id INTEGER, attributes TEXT,
                                    PRIMARY KEY (kind, id));
        CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT);""")
    used = defaultdict(set)
    model_kind = {}
    for kind in ("passenger", "commercial"):
        for mid, name, interval, model_id in mods[kind]:
            db.execute("INSERT OR REPLACE INTO modifications VALUES (?,?,?,?,?,?)",
                       (kind, int(mid), name, interval, int(model_id), json.dumps(attrs[kind].get(int(mid), []), ensure_ascii=False)))
            used[kind].add(int(model_id))
    for mid, name, interval, maker, passenger, commercial in models:
        for kind in ("passenger", "commercial"):
            if int(mid) in used[kind]:
                db.execute("INSERT OR REPLACE INTO models VALUES (?,?,?,?,?)", (kind, int(mid), name, interval, int(maker)))
                model_kind.setdefault(int(maker), set()).add(kind)
    for mid, name in makers:
        for kind in model_kind.get(int(mid), ()):
            db.execute("INSERT OR REPLACE INTO makers VALUES (?,?,?)", (kind, int(mid), name))
    meta = {"source": "Oracle td1q2018 (read-only)", "makes": makes, "exported_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "makers": len(makers), "models": len(models),
            "modifications": {k: len(v) for k, v in mods.items()}, "seconds": round(time.monotonic() - started, 1)}
    db.execute("INSERT OR REPLACE INTO meta VALUES ('manifest', ?)", (json.dumps(meta),))
    db.commit()
    print(json.dumps(meta, indent=2))


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--ssh", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--makes", nargs="+", required=True)
    a = p.parse_args()
    export(a.ssh, a.out, [m.upper() for m in a.makes])
