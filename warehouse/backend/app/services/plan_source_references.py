"""Read-only article and price evidence for one persisted dismantling position."""
from collections import defaultdict
from types import SimpleNamespace

from app.services import price_guidance, unified_catalogue, vin_resolution_policy
from app.services.auto_oem import position_tags
from app.services.dismantling_plan_v3 import generator_basis
from app.services.dismantling_preview import price_summaries, utcnow
from app.services.master_parts_reconciliation import linked_offers
from app.services.vin_source_directory import maker_key


def _same_vehicle(vehicle, source):
    if maker_key(vehicle.manufacturer) != maker_key(source["manufacturer"]):
        return False
    raw = source["raw"]
    label, *context = source["model"].split("·")
    make = vehicle.manufacturer.strip()
    if label.casefold().startswith(make.casefold() + " "):
        label = label[len(make):].strip()
    if vin_resolution_policy.model_relation(vehicle.model, label) != "compatible":
        return False
    own_model, own_generations, _ = vin_resolution_policy.model_parts(vehicle.model)
    _, other_generations, _ = vin_resolution_policy.model_parts(label)
    if own_generations and other_generations and own_generations.isdisjoint(other_generations):
        return False
    # Listing context can narrow generation. It cannot replace the product link.
    try:
        year_hint = next((int(value.strip()) for value in context if value.strip().isdecimal()), None)
        start, end = raw.get("year_from"), raw.get("year_to")
        if vehicle.year and ((start and vehicle.year < int(start)) or (end and vehicle.year > int(end))):
            return False
        if year_hint and vehicle.year and year_hint != vehicle.year and not other_generations:
            return False
    except (TypeError, ValueError):
        return False
    for field in ("generation", "engine_code", "fuel_type", "transmission", "drive_type"):
        own = vin_resolution_policy.normalized(field, getattr(vehicle, field, None))
        reported = vin_resolution_policy.normalized(field, raw.get(field))
        if own is not None and reported is not None and not vin_resolution_policy.equivalent(field, own, reported):
            return False
    return bool(own_model)


def _same_position(row, product, source):
    expected = position_tags(row.name + " " + (row.position or ""))
    actual = position_tags(source["properties"]["part_name"])
    for axis, field in [({"front", "rear"}, "position"), ({"left", "right"}, "side")]:
        declared = source["placement"].get(field)
        if declared in axis:
            actual.add(declared)
        if actual & axis and actual & axis != expected & axis:
            return False
    # A side or position stated by the offer itself is evidence, just like the one in
    # the catalogue type name. Previously only the type name counted, so every
    # positional row (brake discs, calipers, shock absorbers...) lost all of its
    # exact-OEM prices even when the offer named the same side. A row that needs a
    # side which neither the offer nor the type states still fails.
    type_tags = position_tags((product or {}).get("name_uk") or "")
    for axis in ({"front", "rear"}, {"left", "right"}):
        wanted = expected & axis
        if wanted and not wanted.issubset((actual & axis) or (type_tags & axis)):
            return False
    return True


def _function_proven(vehicle, row, candidate):
    """Shared OEM code: accept the offer only when the stock-card relevance rules prove the same part.

    A code that several products of the plan share cannot identify one of them by itself.
    The same exact-OEM relevance used for stock cards (manufacturer, model, generation,
    configuration, year, function, installation, condition known) decides instead of a
    second, weaker rule. Any remaining difference rejects the offer.
    """
    condition = price_guidance.CONDITIONS.get(
        price_guidance.identity(candidate["properties"].get("condition")), "unknown")
    values = {key: getattr(vehicle, key, None) for key in (
        "manufacturer", "model", "generation", "year", "engine", "fuel_type", "transmission")}
    differences, reason = price_guidance.exact_oem_relevance(
        SimpleNamespace(name=row.name, condition=condition),
        {"values": values, "placement": None, "type_id": None, "provenance": {}}, candidate)
    return reason is None and not differences


def references(db, vehicle, row):
    snapshot = row.plan_v3.get("snapshot", {})
    current = vehicle.dismantling_v3 or {}
    prices = (snapshot.get("reference_prices", []) if current.get("generator_basis") == generator_basis(vehicle)
              and snapshot.get("applicability_status") == "confirmed" else [])
    saved = unified_catalogue.saved_state(vehicle)
    product_id = unified_catalogue.row_product_id(row)
    if not product_id or not saved or not saved.get("article_graph") or unified_catalogue.needs_review(vehicle):
        return {"articles": [], "price_references": prices}
    payload = saved["payload"]
    if current.get("global_selection", {}).get("identity_fingerprint") != generator_basis(vehicle):
        return {"articles": [], "price_references": prices}
    if row.source == "carpot.catalogue.v1" and row.catalog_key != f"car:{payload['car_id']}:product:{product_id}":
        from app.services.plan_item_binding import active_binding
        binding = active_binding(vehicle, row.id) or {}
        if (binding.get("source_modification_id"), binding.get("snapshot_sha")) != (
                payload["car_id"], payload["source_snapshot_sha"]):
            return {"articles": [], "price_references": prices}
    product = next((item for item in payload["categories"] if item["product_id"] == product_id), None)
    if not product or product.get("source_fitment_linked") is not True:
        return {"articles": [], "price_references": prices}
    graph = linked_offers(saved)
    articles = graph[product_id]
    codes_by_product = {
        pid: {price_guidance.oem(code) for article in offers for code in article["oem_numbers"]} - {""}
        for pid, offers in graph.items()
    }
    codes = codes_by_product[product_id].difference(
        *(values for pid, values in codes_by_product.items() if pid != product_id))
    shared_only = not codes
    if shared_only:
        codes = codes_by_product[product_id]
    candidates, truncated = price_guidance.exact_oem_sources(
        db, [SimpleNamespace(oem_number=code) for code in sorted(codes)], vehicle.account_id)
    if truncated:
        return {"articles": articles, "price_references": prices}
    confirmed = defaultdict(list)
    for candidate in candidates:
        code = price_guidance.oem(candidate["properties"].get("oem"))
        if (code in codes and _same_vehicle(vehicle, candidate) and _same_position(row, product, candidate)
                and (not shared_only or _function_proven(vehicle, row, candidate))):
            confirmed[code].append({"kind": candidate["kind"], "offer_id": candidate["offer_id"],
                                    "provider": candidate["provider"], "article": candidate["article"],
                                    "confirmed": True})
    candidates = [{"id": code, "oem": code, "_sources": refs} for code, refs in sorted(confirmed.items())]
    return {"articles": articles, "price_references": price_summaries(
        db, candidates, utcnow(), workspace=vehicle.account_id, confirmed_only=True) or prices}
