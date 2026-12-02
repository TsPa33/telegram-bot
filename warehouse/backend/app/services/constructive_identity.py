"""One constructive identity for a plan row, taken from its own exact source link.

A Master row names its construction function by key, an Oracle row by its PRD product id. Both
resolve to the canonical type of the shared vocabulary (see canonical_rules.MASTER_TYPES and
PRD_TYPES). Nothing here guesses: a row without such a link returns None and the caller falls
back to the name classifier. The type names the function only; fitment, side and OEM are decided
elsewhere from evidence.
"""
from app.services.canonical_rules import MASTER_TYPES, PRD_TYPES


def type_for_row(row):
    snapshot = (getattr(row, 'plan_v3', None) or {}).get('snapshot') or {}
    refs = snapshot.get('source', []) if isinstance(snapshot, dict) else []
    for ref in refs if isinstance(refs, list) else []:
        if isinstance(ref, dict) and ref.get('kind') == 'master_construction':
            return MASTER_TYPES.get(ref.get('master_key'))
    from app.services.unified_catalogue import row_product_id
    product = row_product_id(row)
    return PRD_TYPES.get(product) if product else None
