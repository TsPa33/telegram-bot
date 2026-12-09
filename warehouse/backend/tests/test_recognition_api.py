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
                  "recognition_catalogue_overlay", "recognition_rule_versions", "recognition_decisions", "recognition_metrics"):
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
