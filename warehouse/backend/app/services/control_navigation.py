"""Explicit Warehouse-side platform delegation for the CRM navigation link."""
import os
from urllib.parse import urlsplit

from app.config import is_staging


def crm_url(user):
    ids = {value.strip() for value in os.getenv("WAREHOUSE_CRM_ADMIN_IDS", "").split(",")}
    if not is_staging() or user.id not in ids or not user.is_active or user.role != "DIRECTOR":
        return None
    value = os.getenv("WAREHOUSE_CRM_ORIGIN", "")
    url = urlsplit(value)
    if url.scheme != "https" or not url.hostname or url.username or url.password or url.path or url.query or url.fragment:
        return None
    return value + "/control/"
