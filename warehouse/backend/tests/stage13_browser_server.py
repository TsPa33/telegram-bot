"""Stage 13 browser fixture backed by the real Warehouse routes and a disposable DB."""
import os
from urllib.parse import urlsplit

database = urlsplit(os.getenv("WAREHOUSE_DATABASE_URL", ""))
if (os.getenv("WAREHOUSE_E2E") != "1" or os.getenv("WAREHOUSE_ENV") != "local"
        or database.hostname != "127.0.0.1" or not database.path.endswith("_test")):
    raise RuntimeError("Stage 13 browser fixtures require local disposable PostgreSQL")

from app.main import app
from app.services import unified_catalogue, vin_lookup
from app.services.catalogue_format import digest
from test_stage13_vin_resolution import Source, decoded


class BrowserSource(Source):
    def get(self, path, params):
        response = super().get(path, params)
        if not path.endswith("source-graph") or "plan" not in response:
            return response
        payload = response["plan"]["payload"]
        first, second = payload["categories"]
        first.update(name_uk="Тестовий двигун", category_path=["Двигун", "Двигун у зборі", "Тестовий двигун"])
        second.update(name_uk="Тестовий стартер", category_path=["Електрика", "Стартери", "Тестовий стартер"],
                      article_count=1, source_fitment_linked=True)
        graph = {"items": [[1, "FIX-41", "Fixture", ["FIX-OEM-41"]], [2, "FIX-42", "Fixture", []]],
                 "product_links": {"41": [0], "42": [1]}}
        payload.update(kind=params["kind"], article_graph_sha=digest(graph))
        return {**response, "source_scope": "oracle_vehicle_prd_article_oem", "article_graph": graph,
                "counts": {"categories": 0, "positions": 2}, "plan": {"payload": payload, "sha256": digest(payload)}}


if os.getenv("WAREHOUSE_DATA_ENGINE_ENABLED") == "true":
    from catalogue_contract_source import ContractSource
    source = ContractSource()
else:
    source = BrowserSource()
vin_lookup.lookup = lambda vin, *, public_only: decoded(vin)
unified_catalogue.CatalogueAdapter.get = lambda self, path, params: source.get(path, params)
