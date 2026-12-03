"""Small Oracle-shaped graph for the Warehouse integration tests."""
from app.services.catalogue_format import digest
from test_stage13_vin_resolution import Source


class ContractSource(Source):
    def get(self, path, params):
        response = super().get(path, params)
        if not path.endswith("source-graph") or "plan" not in response:
            return response
        payload = response["plan"]["payload"]
        payload["categories"] = [
            dict(product_id=7, kind="part", name_source="Oil filter", name_uk="Масляний фільтр",
                 category_path=["Обладнання та витратні матеріали", "Технічне обслуговування"],
                 article_count=1, source_fitment_linked=True),
            dict(product_id=999997, kind="part", name_source="Service cap", name_uk="Кришка сервісного отвору",
                 category_path=["Обладнання та витратні матеріали", "Технічне обслуговування"],
                 article_count=1, source_fitment_linked=True),
        ]
        graph = {"items": [[1, "FIX-7", "Fixture", ["FIX-OEM-7"]], [2, "FIX-999997", "Fixture", []]],
                 "product_links": {"7": [0], "999997": [1]}}
        payload.update(kind=params["kind"], article_graph_sha=digest(graph))
        return {**response, "source_scope": "oracle_vehicle_prd_article_oem", "article_graph": graph,
                "counts": {"categories": 1, "positions": 2}, "plan": {"payload": payload, "sha256": digest(payload)}}
