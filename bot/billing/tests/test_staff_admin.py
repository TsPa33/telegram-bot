"""Administrative operations publish rights in a disposable sandbox without charging."""
from hashlib import sha256
import json
from uuid import uuid4

from fastapi.testclient import TestClient

from bot.billing.api import create_app
from bot.billing.tests.conftest import rows
from bot.billing.tests.test_operational import KEY, operational
from bot.billing.tests.test_staff_read import STAFF_KEY
from bot.billing.transport import Transport


def test_administrative_tariff_slots_scope_replay_and_no_payments(operational, monkeypatch):
    core, _, provider, *_ = operational
    core.seed_catalogue()
    workspace, actor = str(uuid4()), str(uuid4())
    bound = core.bind_owner(workspace, "fixture-owner", "warehouse", "warehouse")
    other = core.bind_owner(str(uuid4()), "other-fixture", "warehouse", "warehouse")
    monkeypatch.setenv("BILLING_STAFF_ADMIN_ENABLED", "true")
    monkeypatch.setenv("BILLING_CONTROL_TEST_WORKSPACES", workspace)
    client = TestClient(create_app(db=core.db, profile=provider.profile, provider=provider,
                                   peer_keys={"warehouse": KEY, "control-center": STAFF_KEY}))
    path = "/v1/staff/warehouse/" + bound["binding_id"] + "/administration"

    def call(phase, *, binding=bound["binding_id"], role="Owner", target=workspace, **kw):
        raw = json.dumps({"phase": phase, "request_id": str(uuid4()), **kw}).encode()
        proof = Transport(STAFF_KEY, "control-center", "billing-api", "billing.staff.administration",
                          environment="sandbox").sign({
            "method": "POST", "path": path, "body_sha256": sha256(raw).hexdigest(),
            "binding_id": binding, "workspace_id": target, "actor_id": actor, "role": role,
        })
        return client.post(path, content=raw, headers={"Authorization": "Bearer " + proof})

    assert call("view", role="Support").status_code == 401
    assert call("view", binding=other["binding_id"]).status_code == 401
    assert call("view", target=other["workspace_id"]).status_code == 403
    assert call("view").json()["can_manage"] is True
    for operation, sku in [("assign", "warehouse.standard"), ("slots", "warehouse.slots.5")]:
        preview = call("preview", operation=operation, sku=sku)
        assert preview.status_code == 200, preview.text
        args = dict(operation=operation, sku=sku, preview_id=preview.json()["preview_id"], confirm=True,
                    reason="Synthetic administration", request_id=str(uuid4()))
        confirmed = call("execute", **args)
        assert confirmed.status_code == 200, confirmed.text
        replay = call("execute", **args)
        assert replay.status_code == 200, replay.text
        assert replay.json()["version"] == confirmed.json()["version"]
        assert call("execute", **{**args, "reason": "Another reason"}).status_code == 409
    received = Transport(KEY, "billing-api", "warehouse", "entitlements.write", environment="sandbox").verify(replay.json()["proof"])["payload"]
    assert [(event["kind"], event["vehicle_capacity"]) for event in received["intervals"]] == [("administrative", 10), ("addon", 5)]
    assert len(rows(core.db, "SELECT * FROM billing.staff_grants")) == 2
    for ledger in ("invoices", "settlements", "journal_transactions"):
        assert rows(core.db, "SELECT * FROM billing." + ledger + " WHERE account_id=%s", (bound["account_id"],)) == []
