"""CP-01 Part Recognition Engine 2.0: API, permissions, jobs, idempotency, audit, change batches (PostgreSQL)."""
import uuid

import pytest
from sqlalchemy import text

from app.db import engine
from tests.conftest import signup

P = "/api/v1/platform/recognition"
OFFERS = [
    ("1001", "Стартер Volvo XC60 18-21 T5, T6 Б/В", "31480124"),
    ("1002", "Стартер Volvo XC90 16-22 T6 Б/В", "31480124"),
    ("1003", "Накладка задньої стійки нижня ліва Volvo XC90 16-26 чорна Б/В", "32244274"),
    ("1004", "Петля дверей багажника ліва Volvo XC90 16-26 Б/В", "31440000"),
    ("1005", "Олива трансмісійна Volvo ATF 1л Новий оригінал", "31256774"),
    ("1006", "Щось незрозуміле Volvo XC90", ""),
]


@pytest.fixture
def recog():
    cat = "cp01-test-" + uuid.uuid4().hex[:8]
    with engine().begin() as c:
        for t in ("recognition_results", "recognition_jobs", "recognition_proposals", "recognition_change_batches",
                  "recognition_catalogue_overlay", "recognition_rule_versions", "recognition_decisions", "recognition_metrics",
                  "recognition_oem_registry", "recognition_oem_sources", "recognition_oem_lookups"):
            c.execute(text(f"DELETE FROM {t}"))
        c.execute(text("DELETE FROM market_evidence_offers WHERE catalogue LIKE 'cp01-test-%'"))
        for art, title, oem in OFFERS:
            c.execute(text("""INSERT INTO market_evidence_offers (source, catalogue, article, manufacturer, model_key, year_from, year_to, title, oem,
                              condition, price_uah, observed_at, paths, batch) VALUES ('aleto', :cat, :a, 'VOLVO', 'xc90', 2016, 2026, :t, :o,
                              'б/в', 1000, '2026-12-01', '[]', 'test-batch')"""), dict(cat=cat, a=art, t=title, o=oem))
    yield cat
    with engine().begin() as c:
        c.execute(text("DELETE FROM market_evidence_offers WHERE catalogue = :c"), dict(c=cat))


def admin(client, monkeypatch, email="platform@example.test"):
    user = signup(client, email)
    monkeypatch.setenv("WAREHOUSE_CATALOG_PLATFORM_ADMIN_IDS", user["id"])
    return user


def run_job(client, body):
    r = client.post(P + "/jobs", json=body)
    assert r.status_code == 201, r.text
    job = r.json()
    for _ in range(20):
        r = client.post(f"{P}/jobs/{job['id']}/step")
        assert r.status_code == 200, r.text
        if r.json()["state"] == "completed":
            return r.json()
    raise AssertionError("job did not complete")


def test_workspace_owner_has_no_access(client, recog, monkeypatch):
    monkeypatch.setenv("WAREHOUSE_CATALOG_PLATFORM_ADMIN_IDS", "someone-else")
    signup(client, "owner@example.test")
    assert client.get(P + "/access").json()["permissions"] == []
    for method, path, body in (("get", "/overview", None), ("get", "/results", None), ("get", "/audit", None),
                               ("post", "/jobs", dict(mode="analyse")), ("post", "/recognise", dict(title="Стартер"))):
        r = getattr(client, method)(P + path, **({"json": body} if body else {}))
        assert r.status_code == 403, (path, r.status_code)


def test_viewer_role_reads_but_cannot_run(client, recog, monkeypatch):
    user = signup(client, "viewer@example.test")
    monkeypatch.setenv("WAREHOUSE_CATALOG_PLATFORM_ADMIN_IDS", "")
    monkeypatch.setenv("WAREHOUSE_RECOGNITION_ROLES", f"{user['id']}:recognition_viewer")
    assert client.get(P + "/overview").status_code == 200
    assert client.post(P + "/jobs", json=dict(mode="full", filters=dict(catalogue=recog))).status_code == 403
    assert client.get(P + "/audit").status_code == 403


def test_dry_run_explains_one_offer(client, recog, monkeypatch):
    admin(client, monkeypatch)
    r = client.post(P + "/recognise", json=dict(title="Двері задні ліві Volvo XC90 у зборі", manufacturer="VOLVO", model="XC90"))
    body = r.json()
    assert r.status_code == 200 and body["type"]["name"] == "Двері" and body["attributes"]["position"] == "rear"
    assert body["versions"]["engine"].startswith("carpot.recognition.engine.2") and body["evidence"]["candidates"]


def test_full_job_is_idempotent_and_touches_no_workspace_data(client, recog, monkeypatch):
    admin(client, monkeypatch)
    with engine().connect() as c:
        before = c.execute(text("SELECT (SELECT count(*) FROM parts), (SELECT count(*) FROM vehicles), (SELECT count(*) FROM canonical_types)")).one()
    body = dict(mode="full", filters=dict(catalogue=recog), idempotency_key="k-" + recog)
    job = run_job(client, body)
    assert job["processed"] == len(OFFERS) and job["errors"] == 0 and job["total"] == len(OFFERS)
    again = client.post(P + "/jobs", json=body).json()
    assert again["created"] is False and again["id"] == job["id"]
    res = client.get(P + "/results", params=dict(catalogue=recog, limit=100)).json()
    assert res["total"] == len(OFFERS)
    by_title = {r["title"]: r for r in res["items"]}
    assert by_title[OFFERS[0][1]]["type_name"] == "Стартер" and by_title[OFFERS[0][1]]["type_status"] == "HIGH_CONFIDENCE"
    assert by_title[OFFERS[3][1]]["type_name"] != "Петля дверей"
    assert by_title[OFFERS[4][1]]["type_status"] == "REJECTED"
    assert by_title[OFFERS[5][1]]["type_status"] == "UNRESOLVED"
    # a second job of the same version re-processes the same rows: still one result per row
    run_job(client, dict(mode="full", filters=dict(catalogue=recog), idempotency_key="k2-" + recog))
    assert client.get(P + "/results", params=dict(catalogue=recog)).json()["total"] == len(OFFERS)
    full = client.get(f"{P}/results/{by_title[OFFERS[2][1]]['id']}").json()
    assert full["result"]["evidence"]["candidates"] and full["result"]["attributes"]["side"] == "left"
    with engine().connect() as c:
        after = c.execute(text("SELECT (SELECT count(*) FROM parts), (SELECT count(*) FROM vehicles), (SELECT count(*) FROM canonical_types)")).one()
    assert tuple(before) == tuple(after)


def test_analyse_mode_stores_nothing(client, recog, monkeypatch):
    admin(client, monkeypatch)
    job = run_job(client, dict(mode="analyse", filters=dict(catalogue=recog)))
    assert job["processed"] == len(OFFERS) and sum(job["report"]["type_status"].values()) == len(OFFERS)
    assert client.get(P + "/results", params=dict(catalogue=recog)).json()["total"] == 0


def test_pause_resume_cancel_retry_and_recover(client, recog, monkeypatch):
    admin(client, monkeypatch)
    job = client.post(P + "/jobs", json=dict(mode="full", filters=dict(catalogue=recog))).json()
    assert client.post(f"{P}/jobs/{job['id']}/pause").json()["state"] == "paused"
    assert client.post(f"{P}/jobs/{job['id']}/step").json()["step_rows"] == 0          # a paused job does no work
    assert client.post(f"{P}/jobs/{job['id']}/pause").status_code == 409
    assert client.post(f"{P}/jobs/{job['id']}/resume").json()["state"] == "queued"
    assert client.post(f"{P}/jobs/{job['id']}/cancel").json()["state"] == "cancelled"
    assert client.post(f"{P}/jobs/{job['id']}/retry").json()["state"] == "queued"
    from datetime import datetime, timedelta, timezone
    from sqlalchemy.orm import Session
    from app.models.recognition import RecognitionJob
    from app.recognition import jobs
    with Session(engine()) as db:
        j = db.get(RecognitionJob, job["id"])
        j.state, j.heartbeat_at = "running", datetime.now(timezone.utc) - timedelta(hours=1)
        j.checkpoint = dict(after=[recog, "1003"])
        db.commit()
        assert jobs.recover(db) == 1
        db.commit()
        assert db.get(RecognitionJob, job["id"]).state == "queued"
    for _ in range(10):
        r = client.post(f"{P}/jobs/{job['id']}/step").json()
        if r["state"] == "completed":
            break
    assert r["state"] == "completed" and r["processed"] == 3           # resumed after the checkpoint: 1004..1006


def test_audit_is_append_only_and_records_operations(client, recog, monkeypatch):
    admin(client, monkeypatch)
    job = run_job(client, dict(mode="full", filters=dict(catalogue=recog)))
    events = client.get(P + "/audit", params=dict(job_id=job["id"])).json()["items"]
    ops = {e["operation"] for e in events}
    assert {"job.create", "job.complete"} <= ops and all(e["correlation_id"] for e in events)
    with engine().connect() as c:
        with pytest.raises(Exception):
            with c.begin():
                c.execute(text("UPDATE recognition_audit_events SET status='edited' WHERE job_id=:j"), dict(j=job["id"]))
    with engine().connect() as c:
        with pytest.raises(Exception):
            with c.begin():
                c.execute(text("DELETE FROM recognition_audit_events WHERE job_id=:j"), dict(j=job["id"]))


def test_proposals_batch_apply_and_rollback(client, recog, monkeypatch):
    admin(client, monkeypatch)
    run_job(client, dict(mode="full", filters=dict(catalogue=recog)))
    gen = client.post(P + "/proposals/generate").json()["created"]
    assert gen.get("merge_duplicates", 0) > 0
    props = client.get(P + "/proposals", params=dict(kind="merge_duplicates", limit=2)).json()["items"]
    ids = [p["id"] for p in props]
    for pid in ids:
        assert client.post(f"{P}/proposals/{pid}/approve", json=dict(reason="test")).json()["state"] == "approved"
    batch = client.post(P + "/batches", json=dict(title="CP-01 test batch", proposal_ids=ids)).json()
    assert len(batch["diff"]["add"]) == 2 and batch["state"] == "prepared"
    assert client.post(f"{P}/batches/{batch['id']}/apply", json={}).status_code == 409          # not approved yet
    assert client.post(f"{P}/batches/{batch['id']}/approve", json={}).json()["state"] == "approved"
    applied = client.post(f"{P}/batches/{batch['id']}/apply", json={}).json()
    assert applied["state"] == "applied" and applied["result"]["overlay_rows"] == 2
    with engine().connect() as c:
        assert c.execute(text("SELECT count(*) FROM recognition_catalogue_overlay WHERE batch_id=:b AND active"), dict(b=batch["id"])).scalar() == 2
    rolled = client.post(f"{P}/batches/{batch['id']}/rollback", json={}).json()
    assert rolled["state"] == "rolled_back" and rolled["result"]["reverted"] == 2
    with engine().connect() as c:
        rows = c.execute(text("SELECT count(*), sum(CASE WHEN active THEN 1 ELSE 0 END) FROM recognition_catalogue_overlay WHERE batch_id=:b"),
                         dict(b=batch["id"])).one()
    assert rows[0] == 2 and rows[1] == 0                                                       # kept for history, inactive
    ops = {e["operation"] for e in client.get(P + "/audit", params=dict(batch_id=batch["id"])).json()["items"]}
    assert {"batch.prepare", "batch.approve", "batch.apply", "batch.rollback"} <= ops


def test_unknown_filter_and_mode_are_refused(client, recog, monkeypatch):
    admin(client, monkeypatch)
    assert client.post(P + "/jobs", json=dict(mode="destroy")).status_code == 422
    assert client.post(P + "/jobs", json=dict(mode="full", filters=dict(account_id="x"))).status_code == 422


def test_crm_read_endpoints_and_management_routes(client, recog, monkeypatch):
    """Every CRM subsection has a working route; metrics carry definition / numerator / denominator."""
    admin(client, monkeypatch)
    run_job(client, dict(mode="full", filters=dict(catalogue=recog)))
    ov = client.get(P + "/overview").json()
    assert ov["results"] >= len(OFFERS) and ov["automatic_share"]["denominator"] == ov["results"]
    src = client.get(P + "/sources").json()["sources"]
    assert {s["id"] for s in src} >= {"market_evidence", "oracle", "partsbond", "images"}
    q = client.get(P + "/quality").json()
    assert all({"definition", "numerator", "denominator", "value", "sample", "version_key"} <= set(m) for m in q["metrics"])
    assert client.get(P + "/coverage").json()["coverage"]
    assert client.get(P + "/versions").json()["active"]["engine"].startswith("carpot.recognition.engine.2")
    d = client.get(P + "/dictionaries").json()
    assert d["lexicon"]["rules"] and d["equivalents"]["groups"]
    assert client.get(P + "/conflicts").status_code == 200
    rule = client.post(P + "/rules", json=dict(kind="lexicon", name="lexicon_v1", version="test", sha256="0" * 64,
                                               rationale="test registration of a rule version", tests=["unit_tests"])).json()
    assert client.post(f"{P}/rules/{rule['id']}/disable").json()["enabled"] is False
    assert client.post(P + "/decisions", json=dict(key="VOLVO:31480124", type_name="Стартер", verdict="confirmed")).status_code == 201
    assert client.post(P + "/decisions", json=dict(key="VOLVO:1", type_name="Немає такого типу", verdict="confirmed")).status_code == 422
    csv_r = client.get(P + "/export/results.csv")
    assert csv_r.status_code == 200 and "type_status" in csv_r.text.splitlines()[0]
    ops = {e["operation"] for e in client.get(P + "/audit", params=dict(limit=200)).json()["items"]}
    assert {"rule.register", "rule.disable", "decision.confirmed", "export.results"} <= ops


# ----------------------------------------------------------------------------------------------------------- CP-01.7 OEM First
def _dry(client, title, oem):
    r = client.post(P + "/recognise", json=dict(title=title, oem=oem, manufacturer="VOLVO", model="XC90"))
    assert r.status_code == 200, r.text
    return r.json()


def test_oem_registry_decision_reaches_the_engine(client, recog, monkeypatch):
    """An administrator's decision on a number changes the next decision of the engine (OEM First), with history and audit."""
    admin(client, monkeypatch)
    before = _dry(client, "Деталь Volvo XC90 16-26 Б/В", "36010011")
    assert before["type"]["status"] == "UNRESOLVED"
    r = client.post(P + "/oem-registry/VOLVO:36010011/decision",
                    json=dict(verdict="confirmed", type_name="Кронштейн гальмівного супорта", reason="Caliper Support (каталог)"))
    assert r.status_code == 201, r.text
    entry = r.json()["entry"]
    assert entry["status"] == "CONFIRMED" and entry["fitment_verified"] is False
    name = entry["type_name"]
    silent = _dry(client, "Деталь Volvo XC90 16-26 Б/В", "36010011")
    assert silent["type"]["status"] == "HIGH_CONFIDENCE" and silent["type"]["name"] == name
    assert silent["oem"]["status"] == "VERIFIED" and silent["compatibility"]["status"] != "VERIFIED"
    assert silent["versions"]["sources"]["registry"] != before["versions"].get("sources", {}).get("registry")
    other = _dry(client, "Стартер Volvo XC90 16-22 T6 Б/В", "36010011")
    assert other["type"]["status"] == "CONFLICT"
    detail = client.get(P + "/oem-registry/VOLVO:36010011").json()
    assert detail["history"] and detail["evidence"][0]["source"] == "human"
    assert client.get(P + "/oem-registry", params=dict(q="36010011")).json()["total"] == 1
    # rejecting the number takes the type away again
    client.post(P + "/oem-registry/VOLVO:36010011/decision", json=dict(verdict="rejected", reason="помилковий номер"))
    assert _dry(client, "Деталь Volvo XC90 16-26 Б/В", "36010011")["type"]["status"] == "UNRESOLVED"
    ops = {e["operation"] for e in client.get(P + "/audit", params=dict(limit=200)).json()["items"]}
    assert {"oem_registry.confirmed", "oem_registry.rejected", "oem_registry.upsert"} <= ops


def test_disabled_rule_changes_engine_behaviour(client, recog, monkeypatch):
    admin(client, monkeypatch)
    on = _dry(client, "Стартер Volvo XC60 18-21 T5, T6 Б/В", "")
    assert on["type"]["status"] in ("HIGH_CONFIDENCE", "VERIFIED")
    used = [c["rule"] for c in on["type"]["candidates"]]
    names = {"shared_rules"} if any(c["source"] == "shared_rules" for c in on["type"]["candidates"]) else set()
    names |= {u for u in used if u.startswith("lexicon:")}
    if any(c["source"] == "market_classifier" for c in on["type"]["candidates"]):
        names.add("market_classifier")
    for n in names:
        rule = client.post(P + "/rules", json=dict(kind="rule", name=n, version="off", sha256="0" * 64,
                                                   rationale="disable for the behaviour test", tests=["test_recognition_api"])).json()
        assert client.post(f"{P}/rules/{rule['id']}/disable").json()["enabled"] is False
    off = _dry(client, "Стартер Volvo XC60 18-21 T5, T6 Б/В", "")
    assert off["type"]["status"] == "UNRESOLVED" and off["version_key"] != on["version_key"]


def test_rollback_restores_the_value_a_batch_replaced(client, recog, monkeypatch):
    from datetime import datetime, timezone
    admin(client, monkeypatch)
    now = datetime.now(timezone.utc)
    pid = str(uuid.uuid4())
    batches = []
    for name in ("Стартер", "Генератор"):
        # the same entry approved again with another value (a corrected synonym)
        with engine().begin() as c:
            c.execute(text("""INSERT INTO recognition_proposals (id, kind, key, payload, evidence, support, state, created_by, created_at)
                              VALUES (:i, 'synonym', 'synonym:стартер-x', :p, '{}', 2, 'approved', 'test', :n)
                              ON CONFLICT (kind, key) DO UPDATE SET payload = EXCLUDED.payload, state = 'approved', batch_id = NULL"""),
                      dict(i=pid, p='{"phrase": "стартер-x", "type_name": "%s"}' % name, n=now))
        b = client.post(P + "/batches", json=dict(title="oem link", proposal_ids=[pid])).json()
        client.post(f"{P}/batches/{b['id']}/approve", json={})
        assert client.post(f"{P}/batches/{b['id']}/apply", json={}).json()["state"] == "applied"
        batches.append(b["id"])
    with engine().connect() as c:
        active = c.execute(text("SELECT value FROM recognition_catalogue_overlay WHERE key='synonym:стартер-x' AND active")).scalars().all()
    assert len(active) == 1 and active[0]["type_name"] == "Генератор"
    rolled = client.post(f"{P}/batches/{batches[1]}/rollback", json={}).json()
    assert rolled["result"]["restored"] == 1
    with engine().connect() as c:
        active = c.execute(text("SELECT value FROM recognition_catalogue_overlay WHERE key='synonym:стартер-x' AND active")).scalars().all()
    assert len(active) == 1 and active[0]["type_name"] == "Стартер"


def test_oem_sources_terms_block_forbidden_sources(client, recog, monkeypatch):
    admin(client, monkeypatch)
    src = {s["id"]: s for s in client.get(P + "/oem-sources").json()["items"]}
    assert src["fcp_euro"]["automated_allowed"] is False and src["fcp_euro"]["enabled"] is False
    assert client.post(P + "/oem-sources/fcp_euro/enable").status_code == 409
    assert client.post(P + "/oem-sources/oracle_exports/disable").json()["enabled"] is False
    cov = client.get(P + "/oem-coverage").json()
    assert "typed_numbers" in cov and cov["typed_numbers"]["denominator"] == cov["numbers"]
    costs = client.get(P + "/oem-costs").json()
    assert costs["total_cost"] == 0 and costs["paid_requests_made"] == 0
    assert client.get(P + "/oem-queue").status_code == 200


def test_crm_job_uses_sources_and_a_decision_changes_the_next_job(client, recog, monkeypatch):
    """Fixes of CP-01.7 checked end to end on PostgreSQL: the job engine has its sources (collective evidence present), an OEM
    decision reaches the next job (new version key, stored result changed), nothing from the old state is reused."""
    admin(client, monkeypatch)
    first = run_job(client, dict(mode="full", filters=dict(catalogue=recog)))
    assert first["report"].get("sources", {}).get("collective")            # sources were connected to the job engine
    res = client.get(P + "/results", params=dict(version_key=first["version_key"], limit=50)).json()["items"]
    unknown = next(r for r in res if r["source_id"] == "1004")              # «Петля дверей багажника» 31440000
    detail = client.get(f"{P}/results/{unknown['id']}").json()
    assert "collective" in detail["result"]["evidence"]
    client.post(P + "/oem-registry/VOLVO:31440000/decision",
                json=dict(verdict="confirmed", type_name="Петля дверей", reason="тест повного циклу"))
    second = run_job(client, dict(mode="full", filters=dict(catalogue=recog), params=dict(run="after-decision")))
    assert second["version_key"] != first["version_key"]
    res2 = client.get(P + "/results", params=dict(version_key=second["version_key"], limit=50)).json()["items"]
    after = next(r for r in res2 if r["source_id"] == "1004")
    assert after["oem_status"] == "VERIFIED"
    assert after["type_status"] in ("VERIFIED", "HIGH_CONFIDENCE", "CONFLICT") and after["version_key"] == second["version_key"]
