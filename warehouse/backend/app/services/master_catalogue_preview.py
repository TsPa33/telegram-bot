"""Read-only adapter for Review 0.45 previews. Never publishes or writes stock."""
from collections import Counter
from app.services.master_catalogue_bridge import crosswalk, digest

def adapt_preview(plan, master, warehouse, expected_identity):
    if plan.get("schema") != "carpot.constructive.preview.v1":
        raise ValueError("unsupported preview schema")
    if plan.get("identity") != expected_identity:
        raise ValueError("vehicle identity mismatch")
    rows = crosswalk(master, warehouse)
    by_id = {r["master_id"]: r for r in rows}
    result = []
    seen = set()
    for section in ("baseline", "position_candidates"):
        for item in plan[section]:
            match = by_id[item["type_id"]]
            if any(item[k] != match[v] for k,v in (("type_code","master_code"),("name","name"),("category","category"),("subcategory","subcategory"))):
                raise ValueError("taxonomy mismatch")
            attrs = item["attributes"]
            if set(attrs) != {"side","longitudinal","vertical"}:
                raise ValueError("invalid attributes")
            for k,allowed in (("side",{"","left","right"}),("longitudinal",{"","front","rear"}),("vertical",{"","upper","lower"})):
                if attrs[k] not in allowed:
                    raise ValueError("invalid position")
            key = digest([expected_identity,section,match["master_id"],attrs])
            if key in seen:
                raise ValueError("duplicate preview position")
            seen.add(key)
            result.append({"id":key,"master_type_id":match["master_id"],
                "warehouse_type_id_candidate":match["warehouse_id"],
                "mapping_status":match["status"],"category":match["category"],
                "subcategory":match["subcategory"],"name":match["name"],
                "attributes":attrs,"section":section,"prd_ids":item["prd_ids"],
                "article_ids":item["article_ids"],
                "context_oem_candidates":item["context_oem_candidates"],
                "fitment_verified":False,"quantity":None,"recommended_price":None,
                "apply_allowed":False,"stock_write_allowed":False})
    return {"schema":"carpot.master.warehouse.preview.v1","identity":expected_identity,
        "read_only":True,"apply_allowed":False,"items":result,
        "counts":dict(Counter(r["mapping_status"] for r in result)),
        "unmapped_prd_ids":plan["unmapped_prd_ids"]}
