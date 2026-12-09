"""Identity of one paid request: one answer is bought once and never again. The rows live in ``app.services.partsbond_epc``."""
import hashlib
import json

from app.partsbond import PROVIDER
from app.partsbond.transport import METHODS, request_params

KINDS = {"vin": "vehicle", "group": "tree", "structure": "tree", "part": "node", "oem_search": "oem", "oem_info": "oem",
         "oem_replace": "oem", "oem_vehicles": "oem"}
KEY_SCHEMA = 1


def cache_key(method, params, *, integration="api"):
    """Everything that can change the answer and nothing that cannot (credentials are not part of it).

    The same key is used by the offline pilot archive, so answers saved there are found here without a new request."""
    clean = request_params(method, params)
    identity = dict(provider=PROVIDER, integration=integration, endpoint=METHODS[method][0], brand=clean.get("brandCode", ""),
                    vehicle=clean.get("mcid") or clean.get("vin") or "", params=clean, schema=KEY_SCHEMA)
    return hashlib.sha256(json.dumps(identity, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
