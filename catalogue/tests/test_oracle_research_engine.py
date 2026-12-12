"""Unit/integration tests of the research engine with a fake read-only session."""
import pytest

pytest.importorskip("sqlglot")  # full coverage runs in carpot-oracle-research-mcp-2.yml

import hashlib
import json
import os
import re
import time
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient

from oracle_research import catalogue, exports, limits, manifest, oem, plan, sqlengine, study, tools
from oracle_research.db import QueryResult, settings, DatabaseUnavailable, read_only_session


class FakeSession:
    """Answers the builder's fixed SQL shapes for passenger car 1 (maker 120)."""

    def __init__(self):
        self.sql = []

    def query(self, sql, args=None, *, max_rows=200000, timeout_ms=0, select_limit=None, tuples=False):
        self.sql.append((sql, args, select_limit, timeout_ms))
        s = " ".join(sql.split())
        rows, cols = [], []
        if s.startswith("SELECT o.id, o.description"):
            if args[0] != 1:
                return QueryResult([], [], False, 0.1, 0.1)
            rows = [dict(id=1, description="T6 AWD", fulldescription="VOLVO XC90 II T6 AWD", constructioninterval="09.2014 - ",
                         model_id=13084, model_name="XC90 II", manufacturer_id=120, manufacturer_name="VOLVO")]
        elif "FROM passanger_car_pds" in s and "SELECT DISTINCT nodeid, productid" in s:
            rows = [(10, 402), (11, 402), (12, 500), (13, 600)]
        elif "COUNT(DISTINCT supplierid, datasupplierarticlenumber) AS articles, COUNT(DISTINCT supplierid) AS suppliers FROM article_links" in s:
            rows = [(402, 5, 3), (500, 2, 1), (700, 1, 1)]
        elif "GROUP BY l.productid, CAST(o.OENbr AS BINARY)" in s:
            rows = [(402, b"31 262 209", 3, 2), (402, b"31262209", 1, 1), (500, b"30793095", 2, 1), (700, b"30793095", 1, 1)]
        elif "SELECT DISTINCT l.productid, o.OENbr" in s:
            rows = [(402, "31 262 209"), (402, "31262209"), (500, "30793095"), (700, "30793095"), (600, None)]
        elif s.startswith("SELECT DISTINCT productid, supplierid, CAST(datasupplierarticlenumber AS BINARY)"):
            rows = [(402, 1, b"A1"), (402, 2, b"B1"), (500, 1, b"C1"), (700, 3, b"D1")]
        elif "FROM article_oe FORCE INDEX (supplierid) WHERE (supplierid,datasupplierarticlenumber) IN" in s:
            rows = [(1, b"A1", b"31 262 209"), (2, b"B1", b"31262209"), (1, b"C1", b"30793095"), (3, b"D1", b"30793095")]
        elif s.startswith("SELECT id, description, normalizeddescription, assemblygroupdescription"):
            names = {402: ("Комплект гальмівних колодок", "колодки", "Гальмівна система", None),
                     500: ("Диск гальмівний", "диск", "Гальмівна система", None),
                     600: ("Фільтр", "фільтр", "Фільтри", None)}
            rows = [(i, *names[i]) for i in args if i in names]
        else:
            raise AssertionError("unexpected SQL: " + s[:120])
        if rows and not tuples and not isinstance(rows[0], dict):
            raise AssertionError("dict rows expected")
        return QueryResult(cols, rows[:max_rows], len(rows) > max_rows, 0.5, 0.1)

    def scalar(self, sql, args=None, **kw):
        r = self.query(sql, args, max_rows=1, tuples=True, **kw)
        return r.rows[0][0] if r.rows else None


@pytest.mark.parametrize("algorithm", catalogue.ALGORITHMS)
def test_catalogue_structure_and_privacy(algorithm):
    cat = catalogue.build(FakeSession(), "passenger", 1, algorithm=algorithm)
    c = cat["counts"]
    assert c["unique_part_types"] == 4          # 402, 500, 600 (PDS) + 700 (links only)
    assert c["types_without_oem"] == 1          # 600 kept although it has no OEM
    assert c["unique_oem_raw"] == 3
    assert c["unique_oem_normalized"] == 2      # "31 262 209" and "31262209" are one normalized OEM
    parts = {p["product_id"]: p for cc in cat["categories"] for p in cc["parts"]}
    assert parts[600]["oem"] == [] and parts[600]["in_vehicle_pds"]
    assert {o["oem"] for o in parts[402]["oem"]} == {"31 262 209", "31262209"}
    assert all(o["normalized"] == "31262209" for o in parts[402]["oem"])
    env = catalogue.envelope(cat, limit=2)
    text = json.dumps(env, ensure_ascii=False)
    for secret in ("A1", "B1", "C1", "D1"):  # supplier article numbers never leave the builder
        assert f'"{secret}"' not in text
    assert env["page"]["truncated"] and env["page"]["next_offset"] == 2
    assert env["provenance"]["fitment_verified"] is False and env["provenance"]["factory_epc"] is False
    assert env["format"] == "Category -> Part -> Product ID -> OEM"
    if algorithm == "evidence_v2":
        assert parts[700]["part_confidence"] == "linkage_only"
        assert parts[402]["part_confidence"] == "source_direct"
        assert parts[600]["part_confidence"] == "pds_only"
        assert {o["confidence"] for o in parts[402]["oem"]} == {"tecdoc_crossref_multi_supplier",
                                                                 "tecdoc_crossref_single_supplier"}


def test_catalogue_not_found_and_bad_kind():
    with pytest.raises(catalogue.CatalogueError):
        catalogue.build(FakeSession(), "passenger", 2)
    with pytest.raises(catalogue.CatalogueError):
        catalogue.build(FakeSession(), "tractor", 1)


def test_oem_normalisation_keeps_original():
    d = oem.describe(["31 262 209", "31-262-209", "0031262209", "a.b", "---"])
    assert d["items"][0]["original"] == "31 262 209" and d["items"][0]["normalized"] == "31262209"
    assert d["format_duplicates"][0]["originals"] == ["31 262 209", "31-262-209"]
    assert d["leading_zero_candidates"][0]["normalized"] == ["0031262209", "31262209"]
    assert oem.normalize("---") is None


PLAN_OK = {"query_block": {"select_id": 1, "cost_info": {"query_cost": "120.5"},
                           "table": {"table_name": "p", "access_type": "ref", "key": "PRIMARY",
                                     "rows_examined_per_scan": 900}}}
PLAN_SCAN = {"query_block": {"select_id": 1, "cost_info": {"query_cost": "9000000"},
                             "table": {"table_name": "article_links", "access_type": "ALL",
                                       "rows_examined_per_scan": 215000000}}}
PLAN_MID = {"query_block": {"select_id": 1, "cost_info": {"query_cost": "3000000"},
                            "table": {"table_name": "articles", "access_type": "ALL",
                                      "rows_examined_per_scan": 5300000}}}


def test_plan_gate():
    rows = {"p": 148_000_000, "article_links": 215_000_000, "articles": 5_300_000}
    assert plan.gate(plan.summarize(json.dumps(PLAN_OK), rows), deep=False)["gate"] == "passed"
    with pytest.raises(plan.PlanRejected) as e:
        plan.gate(plan.summarize(PLAN_SCAN, rows), deep=True)
    assert e.value.code == "large_table_scan"
    with pytest.raises(plan.PlanRejected) as e:
        plan.gate(plan.summarize(PLAN_MID, rows), deep=False)
    assert e.value.code == "requires_deep_mode"
    assert plan.gate(plan.summarize(PLAN_MID, rows), deep=True)["mode"] == "deep"


def test_rate_limit_budget_and_heavy_serialisation():
    clock = [0.0]
    lim = limits.Limiter(clock=lambda: clock[0])
    for _ in range(limits.REQUESTS_PER_MINUTE):
        lim.admit("c")
    with pytest.raises(limits.LimitExceeded):
        lim.admit("c")
    clock[0] += 61
    lim.admit("c")
    for _ in range(limits.DEEP_PER_MINUTE):
        lim.admit("d", deep=True)
    with pytest.raises(limits.LimitExceeded):
        lim.admit("d", deep=True)
    lim.charge("b", limits.DB_SECONDS_PER_HOUR + 1)
    with pytest.raises(limits.LimitExceeded) as e:
        lim.admit("b")
    assert e.value.code == "budget_exhausted"
    with lim.slot(heavy=True):
        assert not lim.heavy.acquire(blocking=False)  # second heavy query must wait


def test_exports_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setenv("ORACLE_RESEARCH_EXPORT_DIR", str(tmp_path))
    cat = catalogue.build(FakeSession(), "passenger", 1)
    man = exports.create({"catalogue": catalogue.envelope(cat, limit=1000)}, exports.catalogue_csv(cat))
    assert set(man["parts"]) == {"json", "csv"}
    chunk = exports.read(man["export_id"], "csv", 0, 50)
    assert chunk["next_offset"] == 50 and chunk["content"].startswith("category,part_name,product_id")
    full = exports.read(man["export_id"], "json", 0, 200000)
    assert json.loads(full["content"])["catalogue"]["counts"]["unique_part_types"] == 4
    assert "A1" not in exports.read(man["export_id"], "csv", 0, 200000)["content"]
    for part in ("json", "csv"):  # reassembled chunks must be byte-identical to the manifest (CRLF kept)
        got = exports.read(man["export_id"], part, 0, 200000)
        assert got["total_characters"] == man["parts"][part]["characters"]
        assert hashlib.sha256(got["content"].encode("utf-8")).hexdigest() == man["parts"][part]["sha256"]
    with pytest.raises(exports.ExportError):
        exports.read("../../etc/passwd")
    with pytest.raises(exports.ExportError):
        exports.read("0" * 24)


def test_manifest_and_handlers_consistent():
    assert set(tools.HANDLERS) | {"research_limits"} == set(manifest.TOOLS)
    names = {t["name"] for t in manifest.mcp_tools()}
    for required in ("database_overview", "list_tables", "describe_table", "list_indexes", "table_statistics",
                     "sample_table", "find_columns", "execute_readonly_sql", "explain_sql", "benchmark_sql",
                     "compare_queries", "find_relations", "trace_product", "trace_oem", "trace_vehicle",
                     "compare_data_sources", "analyze_linkage_types", "analyze_duplicates", "analyze_null_values",
                     "analyze_oem_conflicts", "catalogue_coverage", "compare_vehicles", "analyze_orphan_records",
                     "manufacturer_coverage", "database_health", "server_metrics", "index_efficiency",
                     "slow_query_analysis", "benchmark_catalogue", "vehicle_parts_catalogue", "engine_parts_catalogue",
                     "axle_parts_catalogue", "full_vehicle_catalogue", "normalize_oem", "export_catalogue",
                     "batch_vehicle_audit"):
        assert required in names
    for t in manifest.mcp_tools():
        assert t["annotations"]["readOnlyHint"] is True and t["annotations"]["destructiveHint"] is False


def test_argument_validation():
    with pytest.raises(manifest.ArgumentError):
        manifest.validate_arguments("execute_readonly_sql", {"sql": "SELECT 1", "evil": 1})
    with pytest.raises(manifest.ArgumentError):
        manifest.validate_arguments("execute_readonly_sql", {"sql": "SELECT 1", "page_size": 5000})
    with pytest.raises(manifest.ArgumentError):
        manifest.validate_arguments("read_export", {"export_id": "../x"})
    with pytest.raises(manifest.ArgumentError):
        manifest.validate_arguments("describe_table", {"table": "prd; DROP"})
    with pytest.raises(manifest.ArgumentError):
        manifest.validate_arguments("vehicle_parts_catalogue", {"kind": "passenger", "id": True})
    manifest.validate_arguments("execute_readonly_sql", {"sql": "SELECT 1", "params": {"a": [1, 2], "b": "x"}})


def test_db_settings_refuse_root_and_remote(monkeypatch):
    base = dict(ORACLE_RESEARCH_MYSQL_HOST="127.0.0.1", ORACLE_RESEARCH_MYSQL_PORT="3306",
                ORACLE_RESEARCH_MYSQL_USER="carpot_research_ro", ORACLE_RESEARCH_MYSQL_PASSWORD="x",
                ORACLE_RESEARCH_MYSQL_DATABASE="td1q2018")
    for k, v in base.items():
        monkeypatch.setenv(k, v)
    assert settings()["user"] == "carpot_research_ro"
    for key, bad in (("ORACLE_RESEARCH_MYSQL_USER", "root"), ("ORACLE_RESEARCH_MYSQL_HOST", "10.0.0.5"),
                     ("ORACLE_RESEARCH_MYSQL_DATABASE", "mysql"), ("ORACLE_RESEARCH_MYSQL_PORT", "0")):
        monkeypatch.setenv(key, bad)
        with pytest.raises(DatabaseUnavailable):
            settings()
        monkeypatch.setenv(key, base[key])


class FakeConn:
    def __init__(self, ro=1):
        self.ro, self.log, self.closed, self.rolled = ro, [], False, False

    def cursor(self, *a):
        conn = self

        class C:
            def __enter__(s):
                return s

            def __exit__(s, *e):
                return False

            def execute(s, sql, args=None):
                conn.log.append(sql)

            def fetchone(s):
                return {"ro": conn.ro, "sro": conn.ro}
        return C()

    def rollback(self):
        self.rolled = True

    def close(self):
        self.closed = True


def test_session_is_read_only_and_always_rolled_back():
    conn = FakeConn()
    with read_only_session(connect=lambda: conn):
        pass
    assert conn.log[:2] == ["SET SESSION TRANSACTION READ ONLY", "START TRANSACTION READ ONLY"]
    assert conn.rolled and conn.closed
    bad = FakeConn(ro=0)
    with pytest.raises(DatabaseUnavailable):
        with read_only_session(connect=lambda: bad):
            pass
    assert bad.rolled and bad.closed


def test_stats_and_study_statistics():
    s = sqlengine.stats([10, 12, 11, 13, 50])
    assert s["min"] == 10 and s["max"] == 50 and s["median"] == 12 and s["n"] == 5
    r = study.spearman([1, 2, 3, 4, 5, 6], [2, 4, 6, 8, 10, 12], permutations=500)
    assert r["rho"] == 1.0 and r["p_permutation"] < 0.05
    k = study.kruskal({"a": [1, 2, 3], "b": [4, 5, 6], "c": [7, 8, 9]})
    assert k["H"] > 7 and k["df"] == 2 and k["p_chi2_approx"] < 0.05
    assert study.ols([1, 2, 3], [2, 4, 6])["slope"] == 2
    assert study.start_year("02.2003 - 08.2005") == 2003 and study.start_year("") is None


# ------------------------------------------------------------- service
@pytest.fixture
def client(monkeypatch, tmp_path):
    from oracle_research import service
    monkeypatch.setenv("ORACLE_RESEARCH_KEY", "k" * 40)
    monkeypatch.setenv("ORACLE_RESEARCH_AUDIT_LOG", str(tmp_path / "audit.jsonl"))
    tools.LIMITER = limits.Limiter()

    @contextmanager
    def fake_session():
        yield FakeSession()
    monkeypatch.setattr(service, "read_only_session", fake_session)
    return TestClient(service.app), tmp_path


def test_service_auth_and_tools(client):
    c, tmp = client
    assert c.get("/health").json()["database_checked"] is False
    assert c.post("/research/v1/tools/normalize_oem", json={"arguments": {"values": ["1"]}}).status_code == 401
    assert c.post("/research/v1/tools/normalize_oem", headers={"X-Research-Key": "wrong" * 10},
                  json={"arguments": {"values": ["1"]}}).status_code == 401
    h = {"X-Research-Key": "k" * 40, "X-Research-Caller": "tester"}
    r = c.post("/research/v1/tools/normalize_oem", headers=h, json={"arguments": {"values": ["31 262 209"]}})
    assert r.status_code == 200 and r.json()["result"]["items"][0]["normalized"] == "31262209"
    r = c.post("/research/v1/tools/vehicle_parts_catalogue", headers=h,
               json={"arguments": {"kind": "passenger", "id": 1, "limit": 10}})
    assert r.status_code == 200 and r.json()["result"]["counts"]["unique_part_types"] == 4
    r = c.post("/research/v1/tools/vehicle_parts_catalogue", headers=h,
               json={"arguments": {"kind": "passenger", "id": 2}})
    assert r.status_code == 404
    r = c.post("/research/v1/tools/execute_readonly_sql", headers=h, json={"arguments": {"sql": "DROP TABLE prd"}})
    assert r.status_code == 422 and r.json()["error"] == "sql_rejected"
    r = c.post("/research/v1/tools/no_such_tool", headers=h, json={"arguments": {}})
    assert r.status_code == 422
    r = c.post("/research/v1/tools/normalize_oem", headers=h, content=b"x" * 70000)
    assert r.status_code == 413
    log = [json.loads(line) for line in (tmp / "audit.jsonl").read_text(encoding="utf-8").splitlines()]
    assert any(e["status"] == "sql_rejected" and e["sql_sha256"] for e in log)
    assert all("k" * 40 not in json.dumps(e) for e in log)
    assert all(e["caller"] != "tester" for e in log)  # caller is hashed


def test_plan_gate_allows_bounded_early_exit_only():
    rows = {"article_links": 215_000_000}
    assert plan.gate(plan.summarize(PLAN_SCAN, rows), deep=False, early_exit_limit=1)["gate"] == "passed"
    with pytest.raises(plan.PlanRejected):
        plan.gate(plan.summarize(PLAN_SCAN, rows), deep=False, early_exit_limit=None)
