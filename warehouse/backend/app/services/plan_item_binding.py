"""Versioned source bindings in the existing, vehicle-locked catalogue state."""

from dataclasses import asdict, dataclass

KEY = 'catalogue_item_bindings'


@dataclass(frozen=True)
class PlanItemBinding:
    source_modification_id: int
    product_id: int
    snapshot_sha: str | None
    manufacturer_id: int
    article_count: int

    @classmethod
    def from_product(cls, payload, product):
        count = product.get('article_count')
        if count is None:
            count = len(product.get('articles', []))
        # Legacy raw envelopes predate a separately pinned source SHA.
        return cls(payload['car_id'], product['product_id'], payload.get('source_snapshot_sha'),
                   payload['manufacturer_id'], count)


def active_binding(vehicle, row_id):
    history = (vehicle.dismantling_v3 or {}).get(KEY, {}).get(row_id)
    return history[-1] if history else None


def recoverable_bindings(vehicle, rows):
    """Project missing legacy bindings from an intact saved plan, without writes."""
    from collections import Counter
    from app.services.unified_catalogue import checked_plan, saved_state, needs_review, CatalogueUnavailable

    saved = saved_state(vehicle)
    if not saved or needs_review(vehicle):
        return {}
    try:
        payload = checked_plan(saved)
    except CatalogueUnavailable:
        return {}
    products = {f"car:{payload['car_id']}:product:{item['product_id']}":item
                for item in payload['categories'] if item.get('kind') in ('review','part')}
    legacy = [row for row in rows if row.source=='carpot.catalogue.v1'
              and row.vehicle_id==vehicle.id and row.account_id==vehicle.account_id]
    counts = Counter(row.catalog_key for row in legacy)
    existing = (vehicle.dismantling_v3 or {}).get(KEY, {})
    return {row.id:asdict(PlanItemBinding.from_product(payload,products[row.catalog_key]))
            for row in legacy if row.catalog_key in products and counts[row.catalog_key]==1
            and row.id not in existing and not row.part_id and not row.received_at}


def update_bindings(vehicle, existing_rows, rows_by_product, previous, payload):
    state = vehicle.dismantling_v3 or {}
    bindings = dict(state.get(KEY, {}))
    if previous:
        old_products = {p['product_id']: p for p in previous['categories']}
        for row in existing_rows:
            history = bindings.get(row.id)
            if history:
                if history[-1] is None:
                    continue
                binding = dict(history[-1])
            else:
                product_key = row.catalog_key.rsplit(':', 1)[-1]
                product = old_products.get(int(product_key)) if product_key.isdigit() else None
                if not product or row.catalog_key != f"car:{previous['car_id']}:product:{product['product_id']}":
                    continue
                binding = asdict(PlanItemBinding.from_product(previous, product))
            ref = state.get('volvo_oem_references', {}).get(row.id)
            if ref and (ref.get('source_modification_id'), ref.get('product_id'), ref.get('snapshot_sha')) == (
                binding['source_modification_id'], binding['product_id'], binding['snapshot_sha']
            ):
                binding['oem_evidence'] = ref
            bindings[row.id] = [*(history or [])[:-1], binding]

    active = {
        rows_by_product[p['product_id']].id: asdict(PlanItemBinding.from_product(payload, p))
        for p in payload['categories'] if p['product_id'] in rows_by_product
    }
    for row_id in bindings.keys() | active.keys():
        history = bindings.get(row_id, [])
        target = active.get(row_id)
        current = history[-1] if history else None
        same_binding = current is target or (
            current is not None and target is not None
            and all(current.get(key) == value for key, value in target.items())
        )
        if not same_binding:
            bindings[row_id] = [*history, target]
    return bindings


def record_evidence(bindings, row_id, offers, reference):
    history = bindings.get(row_id)
    if not history or history[-1] is None:
        return False
    binding = history[-1]
    keys = {(offer['supplier_id'], offer['article_nr']) for offer in offers}
    if len(keys) != binding['article_count']:
        return False
    current = {**binding, 'supplier_articles': [
        dict(supplier_id=supplier_id, article_number=number) for supplier_id, number in sorted(keys)
    ]}
    if reference:
        current['oem_evidence'] = reference
    if current == binding:
        return False
    bindings[row_id] = [*history[:-1], current]
    return True
