"""Reproducible stratified sampling + repeated catalogue benchmark study.

Usage on the research host (read-only):
    python -m oracle_research.study --config study.json --out DIR

Config keys (all optional except manufacturers/periods):
    kind: passenger|commercial            manufacturers: ["VOLKSWAGEN", ...]
    periods: [[2000,2004],[2005,2009],[2010,2018]]
    per_cell: 1                           repeats: 10
    method: hash|lowest_id                seed: "carpot-orm2-20261211"
    min_pds_rows: 1  min_link_rows: 1     distinct_models: true
    algorithm: evidence_v2                max_candidates_per_cell: 400
The same code scales to 15, 50, 100 or 1000 modifications by changing the config.
Correlation results are associations only; they do not establish causation.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import os
import random
import re
import statistics
import sys
import time

from . import catalogue, knowledge, quality, relations
from .db import QueryFailed, Session, read_only_session
from .sqlengine import stats

_YEAR = re.compile(r"(\d{2})\.(\d{4})")
DEFAULTS = dict(kind="passenger", periods=[[2000, 2004], [2005, 2009], [2010, 2018]], per_cell=1, repeats=10,
                method="hash", seed="carpot-orm2-20261211", min_pds_rows=1, min_link_rows=1, distinct_models=True,
                algorithm="evidence_v2", max_candidates_per_cell=400, max_objects=1000)


def start_year(interval):
    m = _YEAR.search(interval or "")
    return int(m.group(2)) if m else None


def resolve_manufacturer(session: Session, name: str, kind: str):
    flag = "ispassengercar" if kind == "passenger" else "iscommercialvehicle"
    rows = session.query(f"SELECT DISTINCT id, description FROM manufacturers WHERE {flag}='True' "
                         "AND description=%s ORDER BY id", (name,), tuples=True).rows
    return [dict(id=r[0], name=r[1]) for r in rows]


def explicit_objects(session: Session, cfg: dict) -> dict:
    """Regression mode: a fixed list of {kind, id, label} instead of sampling."""
    selected = []
    for item in cfg["objects"]:
        ident = catalogue.identity(session, item["kind"], int(item["id"]))
        selected.append(dict(id=ident["id"], kind=item["kind"], label=item.get("label"),
                             manufacturer=ident["manufacturer_name"], model_id=ident["model_id"],
                             model=ident["model_name"], description=ident["description"],
                             interval=ident["construction_interval"], year=start_year(ident["construction_interval"]),
                             period=[0, 0]))
    return dict(config=cfg, selected=selected, cells=[], exclusions=[],
                algorithm="explicit regression list (no sampling)")


def select_sample(session: Session, config: dict) -> dict:
    cfg = dict(DEFAULTS, **config)
    if cfg.get("objects"):
        return explicit_objects(session, cfg)
    kind = cfg["kind"]
    src = knowledge.SOURCES[kind]
    flag = "ispassengercar" if kind == "passenger" else "iscommercialvehicle"
    selected, exclusions, cells = [], [], []
    for maker_name in cfg["manufacturers"]:
        makers = resolve_manufacturer(session, maker_name, kind)
        if not makers:
            exclusions.append(dict(manufacturer=maker_name, reason="manufacturer_not_found_exact_name"))
            continue
        maker = makers[0]
        if len(makers) > 1:
            exclusions.append(dict(manufacturer=maker_name, reason="multiple_exact_ids_lowest_used",
                                   ids=[m["id"] for m in makers]))
        models = {r[0]: (r[1], r[2]) for r in session.query(
            f"SELECT DISTINCT id, description, constructioninterval FROM models FORCE INDEX (manufacturerid) "
            f"WHERE manufacturerid=%s AND {flag}='True'", (maker["id"],), tuples=True).rows}
        mods = []
        ids = sorted(models)
        for start in range(0, len(ids), 300):
            b = ids[start:start + 300]
            mods += session.query(f"SELECT id, modelid, description, constructioninterval FROM {src['object_table']} "
                                  f"FORCE INDEX (modelid) WHERE modelid IN ({','.join(['%s'] * len(b))})",
                                  tuple(b), tuples=True).rows
        used_models = set()
        for lo, hi in cfg["periods"]:
            cell = dict(manufacturer=maker_name, manufacturer_id=maker["id"], period=[lo, hi], candidates=0,
                        picked=[])
            pool = []
            for mid, model_id, desc, interval in mods:
                year = start_year(interval) or start_year(models.get(model_id, (None, None))[1])
                if year is None:
                    continue
                if lo <= year <= hi:
                    pool.append((mid, model_id, desc, interval, year))
            cell["candidates"] = len(pool)
            if cfg["method"] == "hash":
                pool.sort(key=lambda m: hashlib.sha256(f"{cfg['seed']}:{m[0]}".encode()).hexdigest())
            elif cfg["method"] == "lowest_id":
                pool.sort(key=lambda m: m[0])
            else:
                raise ValueError("method must be hash or lowest_id")
            for mid, model_id, desc, interval, year in pool[:cfg["max_candidates_per_cell"]]:
                if len(cell["picked"]) >= cfg["per_cell"]:
                    break
                base = dict(id=mid, manufacturer=maker_name, model_id=model_id,
                            model=models.get(model_id, (None,))[0], description=desc, interval=interval, year=year)
                if cfg["distinct_models"] and model_id in used_models:
                    exclusions.append(dict(base, reason="model_already_sampled_for_manufacturer"))
                    continue
                pds = session.scalar(f"SELECT COUNT(*) FROM (SELECT 1 FROM {src['pds']} FORCE INDEX (PRIMARY) "
                                     f"WHERE {src['pds_key']}=%s LIMIT {int(cfg['min_pds_rows'])}) x", (mid,))
                if pds < cfg["min_pds_rows"]:
                    exclusions.append(dict(base, reason="no_pds_rows"))
                    continue
                links = session.scalar("SELECT COUNT(*) FROM (SELECT 1 FROM article_links FORCE INDEX (linkageid) "
                                       f"WHERE linkageid=%s AND linkagetypeid=%s LIMIT {int(cfg['min_link_rows'])}) x",
                                       (mid, src["linkage_type"]))
                if links < cfg["min_link_rows"]:
                    exclusions.append(dict(base, reason="no_article_links"))
                    continue
                used_models.add(model_id)
                cell["picked"].append(mid)
                selected.append(dict(base, period=[lo, hi], kind=kind))
            if len(cell["picked"]) < cfg["per_cell"]:
                exclusions.append(dict(manufacturer=maker_name, period=[lo, hi], reason="cell_underfilled",
                                       picked=len(cell["picked"])))
            cells.append(cell)
        if len(selected) > cfg["max_objects"]:
            raise ValueError("max_objects exceeded")
    return dict(config=cfg, selected=selected, cells=cells, exclusions=exclusions,
                algorithm=("candidates = modifications of the manufacturer's models (kind flag) whose construction "
                           "start year (modification interval, else model interval) is inside the period; "
                           f"order = {cfg['method']} with seed '{cfg['seed']}'; take the first candidates that have "
                           "PDS rows and article links; one modification per model per manufacturer; "
                           "catalogue size is NOT a selection criterion"))


# ---------------------------------------------------------------- statistics
def _rank(values):
    order = sorted(range(len(values)), key=lambda i: values[i])
    ranks = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        for k in range(i, j + 1):
            ranks[order[k]] = (i + j) / 2 + 1
        i = j + 1
    return ranks


def _pearson(x, y):
    mx, my = statistics.fmean(x), statistics.fmean(y)
    sx = math.sqrt(sum((a - mx) ** 2 for a in x))
    sy = math.sqrt(sum((b - my) ** 2 for b in y))
    return sum((a - mx) * (b - my) for a, b in zip(x, y)) / (sx * sy) if sx and sy else None


def spearman(x, y, permutations=5000, seed=1):
    if len(x) < 4:
        return dict(rho=None, p_permutation=None, n=len(x))
    rx, ry = _rank(x), _rank(y)
    rho = _pearson(rx, ry)
    if rho is None:
        return dict(rho=None, p_permutation=None, n=len(x))
    rng = random.Random(seed)
    hits = 0
    perm = list(ry)
    for _ in range(permutations):
        rng.shuffle(perm)
        r = _pearson(rx, perm)
        if r is not None and abs(r) >= abs(rho) - 1e-12:
            hits += 1
    return dict(rho=round(rho, 4), p_permutation=round((hits + 1) / (permutations + 1), 4), n=len(x))


def kruskal(groups: dict):
    labels, values = [], []
    for g, vs in groups.items():
        for v in vs:
            labels.append(g)
            values.append(v)
    n = len(values)
    k = len(groups)
    if k < 2 or n <= k:
        return dict(H=None, df=k - 1, p=None)
    ranks = _rank(values)
    h = 0.0
    for g in groups:
        rs = [r for r, lab in zip(ranks, labels) if lab == g]
        h += len(rs) * (statistics.fmean(rs) - (n + 1) / 2) ** 2
    h *= 12 / (n * (n + 1))
    df = k - 1
    p = None
    if df % 2 == 0:  # exact chi-square survival for even df
        x = h / 2
        p = math.exp(-x) * sum(x ** i / math.factorial(i) for i in range(df // 2))
    return dict(H=round(h, 4), df=df, p_chi2_approx=round(p, 4) if p is not None else None,
                note="chi-square approximation is weak for groups of size 3")


def ols(x, y):
    mx, my = statistics.fmean(x), statistics.fmean(y)
    sxx = sum((a - mx) ** 2 for a in x)
    if not sxx:
        return dict(slope=None, intercept=None, r2=None)
    slope = sum((a - mx) * (b - my) for a, b in zip(x, y)) / sxx
    intercept = my - slope * mx
    ss_res = sum((b - (intercept + slope * a)) ** 2 for a, b in zip(x, y))
    ss_tot = sum((b - my) ** 2 for b in y)
    return dict(slope=round(slope, 6), intercept=round(intercept, 3), r2=round(1 - ss_res / ss_tot, 4) if ss_tot else None)


# ---------------------------------------------------------------- study run
def _deep(session, kind, oid):
    out = {}
    for name, fn in (("data_sources", lambda: relations.compare_data_sources(session, kind, oid)),
                     ("trace", lambda: relations.trace_vehicle(session, kind, oid)),
                     ("orphans", lambda: quality.analyze_orphan_records(session, kind, oid))):
        try:
            out[name] = fn()
        except QueryFailed as error:
            out[name] = dict(status="unavailable", reason=f"{error.code} (MySQL {error.mysql_errno})")
    return out


def run_study(config: dict, out_dir: str) -> dict:
    os.makedirs(out_dir, exist_ok=False)
    os.makedirs(os.path.join(out_dir, "catalogues"))
    started = time.time()
    with read_only_session() as session:
        sample = select_sample(session, config)
        cfg = sample["config"]
        _write(os.path.join(out_dir, "sample.json"), sample)
        objects = sample["selected"]
        runs = []
        per = {o["id"]: [] for o in objects}
        last = {}
        for r in range(cfg["repeats"]):
            for o in objects:  # interleaved to spread cache warm-up
                t = time.perf_counter()
                cat = catalogue.build(session, o["kind"], o["id"], algorithm=cfg["algorithm"])
                env = catalogue.envelope(cat, limit=10 ** 6)
                t_json = time.perf_counter()
                text = json.dumps(env, ensure_ascii=False, separators=(",", ":"))
                json_ms = round((time.perf_counter() - t_json) * 1000, 3)
                wall = round((time.perf_counter() - t) * 1000, 3)
                row = dict(cycle=len(runs) + 1, repeat=r + 1, id=o["id"], manufacturer=o["manufacturer"],
                           year=o["year"], wall_ms=wall, json_ms=json_ms, json_bytes=len(text.encode("utf-8")),
                           **{k: v for k, v in cat["timings"].items()})
                runs.append(row)
                per[o["id"]].append(row)
                if o["id"] in last and last[o["id"]] != cat["counts"]:
                    row["counts_changed"] = True
                last[o["id"]] = cat["counts"]
                if r == 0:
                    _write(os.path.join(out_dir, "catalogues", f"{o['kind']}_{o['id']}.json"), env)
        _csv(os.path.join(out_dir, "runs.csv"), runs)
        table = []
        for o in objects:
            c = last[o["id"]]
            rs = per[o["id"]]
            deep = _deep(session, o["kind"], o["id"])
            dup = quality.analyze_duplicates(session, o["kind"], o["id"])
            conf = quality.analyze_oem_conflicts(session, o["kind"], o["id"])
            _write(os.path.join(out_dir, "catalogues", f"{o['kind']}_{o['id']}_analysis.json"),
                   dict(object=o, duplicates=dup, conflicts=conf, **deep))
            ds = deep.get("data_sources", {})
            table.append(dict(
                id=o["id"], manufacturer=o["manufacturer"], model=o["model"], description=o["description"],
                interval=o["interval"], year=o["year"], period=f"{o['period'][0]}-{o['period'][1]}",
                part_types=c["unique_part_types"], types_with_oem=c["types_with_oem"],
                types_without_oem=c["types_without_oem"], coverage_percent=c["type_oem_coverage_percent"],
                categories=c["categories"], category_nodes=c["category_nodes"], pds_rows=c["pds_rows"],
                oem_rows=c["oem_rows"], unique_oem_raw=c["unique_oem_raw"],
                unique_oem_normalized=c["unique_oem_normalized"],
                oem_format_duplicate_groups=dup["oem_format_duplicates"]["count"],
                oem_multi_type_conflicts=conf["one_oem_many_part_types"]["count"],
                pds_only_types=len(ds["part_types"]["pds_only"]) if "part_types" in ds else None,
                links_only_types=len(ds["part_types"]["links_only"]) if "part_types" in ds else None,
                part_oem_pairs=c["part_oem_pairs"],
                **{f"wall_{k}": v for k, v in stats(x["wall_ms"] for x in rs).items() if k != "n"},
                sql_median_ms=stats(x["sql_ms"] for x in rs)["median"],
                parts_sql_median_ms=stats(x["parts_sql_ms"] for x in rs)["median"],
                oem_sql_median_ms=stats(x["oem_sql_ms"] for x in rs)["median"],
                names_sql_median_ms=stats(x["names_sql_ms"] for x in rs)["median"],
                normalize_median_ms=stats(x["normalize_ms"] for x in rs)["median"],
                group_median_ms=stats(x["group_ms"] for x in rs)["median"],
                json_median_ms=stats(x["json_ms"] for x in rs)["median"],
                json_bytes=rs[0]["json_bytes"], counts_stable=not any(x.get("counts_changed") for x in rs)))
        analysis = analyse(table)
    summary = dict(config=cfg, objects=len(objects), cycles=len(runs), duration_s=round(time.time() - started, 1),
                   analysis=analysis, read_only=True, cache_policy="MySQL caches were not flushed",
                   scope="in-process research engine timing (SQL + Python) on the Oracle host")
    _write(os.path.join(out_dir, "summary.json"), summary)
    _write(os.path.join(out_dir, "comparison.json"), table)
    _csv(os.path.join(out_dir, "comparison.csv"), table)
    _csv(os.path.join(out_dir, "runs.csv"), runs)
    return summary


def analyse(table):
    if len(table) < 2:
        return {}
    col = lambda k: [float(t[k]) if t[k] is not None else 0.0 for t in table]
    by_maker, by_period = {}, {}
    for t in table:
        by_maker.setdefault(t["manufacturer"], []).append(t["part_types"])
        by_period.setdefault(t["period"], []).append(t["part_types"])
    cov_maker, cov_period = {}, {}
    for t in table:
        cov_maker.setdefault(t["manufacturer"], []).append(t["coverage_percent"] or 0)
        cov_period.setdefault(t["period"], []).append(t["coverage_percent"] or 0)
    stage_share = {}
    for k in ("parts_sql_median_ms", "oem_sql_median_ms", "names_sql_median_ms", "normalize_median_ms",
              "group_median_ms", "json_median_ms"):
        stage_share[k] = round(100 * sum(col(k)) / sum(col("wall_median")), 2) if sum(col("wall_median")) else None
    return dict(
        n=len(table),
        fill_vs_year=dict(part_types=spearman(col("year"), col("part_types")),
                          coverage=spearman(col("year"), col("coverage_percent")),
                          oem_normalized=spearman(col("year"), col("unique_oem_normalized"))),
        fill_by_manufacturer=dict(part_types_medians={k: statistics.median(v) for k, v in by_maker.items()},
                                  part_types_kruskal=kruskal(by_maker),
                                  coverage_medians={k: statistics.median(v) for k, v in cov_maker.items()},
                                  coverage_kruskal=kruskal(cov_maker)),
        fill_by_period=dict(part_types_medians={k: statistics.median(v) for k, v in by_period.items()},
                            part_types_kruskal=kruskal(by_period),
                            coverage_medians={k: statistics.median(v) for k, v in cov_period.items()}),
        speed_vs_part_types=dict(spearman=spearman(col("part_types"), col("wall_median")),
                                 ols_ms_per_type=ols(col("part_types"), col("wall_median"))),
        speed_vs_oem=dict(spearman=spearman(col("unique_oem_raw"), col("wall_median")),
                          ols_ms_per_oem=ols(col("unique_oem_raw"), col("wall_median"))),
        speed_vs_internal_links=dict(spearman=spearman(col("oem_rows"), col("wall_median")),
                                     ols_ms_per_row=ols(col("oem_rows"), col("wall_median"))),
        stage_share_of_wall_percent=stage_share,
        caution="n is small; Spearman p-values are permutation-based; associations are not causal")


def _write(path, data):
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=1, default=str)


def _csv(path, rows):
    if not rows:
        return
    keys = []
    for r in rows:
        for k in r:
            if k not in keys:
                keys.append(k)
    with open(path, "w", encoding="utf-8-sig", newline="") as handle:
        w = csv.DictWriter(handle, fieldnames=keys)
        w.writeheader()
        for r in rows:
            w.writerow(r)


def main(argv=None):
    ap = argparse.ArgumentParser(description="CarPot Oracle research study (read-only)")
    ap.add_argument("--config", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--sample-only", action="store_true")
    a = ap.parse_args(argv)
    with open(a.config, encoding="utf-8") as handle:
        config = json.load(handle)
    if a.sample_only:
        with read_only_session() as session:
            print(json.dumps(select_sample(session, config), ensure_ascii=False, indent=1, default=str))
        return 0
    summary = run_study(config, a.out)
    print(json.dumps(dict(objects=summary["objects"], cycles=summary["cycles"], duration_s=summary["duration_s"]),
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
