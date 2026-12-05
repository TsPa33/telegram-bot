import json
import os
from pathlib import Path
import sys

from app.db import engine
from app.models import Account, Part
from app.models.control_operations import test_workspace
from app.models.entitlements import EntitlementWorkspace
from app.services import auth
from sqlalchemy.orm import Session
from sqlalchemy.engine import make_url
from bot.billing.storage import OperationalDatabase, migrate_all
from bot.billing.global_core import GlobalBilling
from bot.billing.liqpay_provider import ProviderProfile
from bot.billing.api import create_app
import uvicorn

wd = Path(os.environ["CONTROL_CENTER_INTEGRATION_DIR"]).resolve()
if os.getenv("CONTROL_CENTER_BROWSER_TEST") != "1":
    raise RuntimeError("Explicit isolated integration fixture opt-in required")
mode = sys.argv[1]
warehouse_url = make_url(os.environ["WAREHOUSE_DATABASE_URL"])
assert warehouse_url.host == "127.0.0.1" and warehouse_url.database == "warehouse_crm_stage_test"
dsn = os.environ["CARPOT_BILLING_TEST_DSN"]
billing = OperationalDatabase(dsn, environment="sandbox", disposable=True)

if mode == "seed":
    from app.staging import migrate
    migrate()
    migrate_all(OperationalDatabase(dsn, environment="sandbox", role="migrator", disposable=True))
    core = GlobalBilling(billing)
    core.seed_catalogue()
    with Session(engine(), expire_on_commit=False) as db, db.begin():
        password = "synthetic-fixture-access-only"
        digest = auth.hasher.hash(password)
        customer = Account(name="Ізольована інтеграція", email="isolated@example.test", password_hash=digest)
        outsider = Account(name="Інший майданчик", email="outside@example.test", password_hash=digest)
        db.add_all([customer, outsider])
        db.flush()
        employee = Account(name="Тестовий працівник", email="employee@example.test", password_hash=digest,
                           workspace_account_id=customer.id, role="MANAGER", permissions=[])
        db.add(employee)
        db.flush()
        db.execute(test_workspace.insert().values(workspace_id=customer.id, confirmed_by="local fixture"))
        outsider_part = Part(account_id=outsider.id, name="Чужа деталь")
        db.add(outsider_part)
        db.flush()
        link = core.bind_owner(customer.id, customer.id, "warehouse", "warehouse")
        db.add(EntitlementWorkspace(workspace_id=customer.id, billing_account_id=link["account_id"], owner_id=customer.id,
                                    global_binding_id=link["binding_id"], source_environment="sandbox", mode="enforce"))
        (wd / "fixture.json").write_text(json.dumps({
            "workspace_id":customer.id, "name":customer.name, "email":customer.email, "password":password,
            "employee_id":employee.id, "other_id":outsider.id, "other_email":outsider.email, "other_part":outsider_part.id,
            "binding_id":link["binding_id"], "billing_account_id":link["account_id"],
        }))
    sys.exit()

info=json.loads((wd / "fixture.json").read_text())
tls={"ssl_certfile":str(wd / "cert.pem"),"ssl_keyfile":str(wd / "key.pem")}
if mode == "warehouse":
    from fastapi.responses import FileResponse
    from starlette.staticfiles import StaticFiles
    os.environ["WAREHOUSE_CRM_ADMIN_IDS"] = info["workspace_id"]
    from app.main import app
    root = Path(os.environ["WAREHOUSE_INTEGRATION_STATIC_DIR"]).resolve()
    app.mount("/assets", StaticFiles(directory=root/"assets"))
    @app.get("/{rest:path}")
    def spa(rest):
        return FileResponse(root/"index.html")
    uvicorn.run(app, host="127.0.0.1", port=5441, access_log=False, **tls)
elif mode == "billing":
    os.environ["BILLING_CONTROL_TEST_WORKSPACES"] = info["workspace_id"]
    profile = ProviderProfile("sandbox", "sandbox_public_synthetic", "sandbox_private_synthetic",
                              "https://example.test/result", "https://example.test/callback")
    app = create_app(billing, profile, peer_keys={"warehouse":os.environ["WAREHOUSE_BILLING_SERVICE_KEY"].encode(),
                                                  "control-center":os.environ["CONTROL_CENTER_BILLING_KEY"].encode()})
    uvicorn.run(app, host="127.0.0.1", port=5442, access_log=False, **tls)
