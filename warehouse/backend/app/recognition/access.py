"""Who may manage the global Recognition Engine. Platform level only.

Workspace roles (Owner, Administrator, Worker of a client) grant nothing here: the engine works on global catalogue
data. Access comes from the existing platform allowlist (WAREHOUSE_CATALOG_PLATFORM_ADMIN_IDS = full access) and an
optional finer grant WAREHOUSE_RECOGNITION_ROLES="<user id>:<role>,<user id>:<role>" for platform staff.
"""
from __future__ import annotations

import os

PERMISSIONS = ("analytics.view", "evidence.view", "audit.view", "dryrun.run", "jobs.run", "rules.manage", "dictionaries.manage",
               "proposals.approve", "changes.apply", "changes.rollback", "reports.export", "sources.manage")
ROLES = {
    "recognition_viewer": {"analytics.view", "evidence.view", "reports.export"},
    "recognition_auditor": {"analytics.view", "evidence.view", "audit.view", "reports.export"},
    "recognition_operator": {"analytics.view", "evidence.view", "dryrun.run", "jobs.run", "reports.export"},
    "recognition_editor": {"analytics.view", "evidence.view", "dryrun.run", "rules.manage", "dictionaries.manage", "reports.export"},
    "recognition_approver": {"analytics.view", "evidence.view", "audit.view", "proposals.approve", "changes.apply", "changes.rollback",
                             "reports.export", "sources.manage"},
}


def platform_ids():
    return {v.strip() for v in os.getenv("WAREHOUSE_CATALOG_PLATFORM_ADMIN_IDS", "").split(",") if v.strip()}


def granted_roles(user_id):
    out = []
    for item in os.getenv("WAREHOUSE_RECOGNITION_ROLES", "").split(","):
        uid, _, role = item.strip().partition(":")
        if uid and uid == str(user_id) and role in ROLES:
            out.append(role)
    return out


def permissions_of(user_id):
    if str(user_id) in platform_ids():
        return set(PERMISSIONS), "platform_admin"
    roles = granted_roles(user_id)
    perms = set().union(*(ROLES[r] for r in roles)) if roles else set()
    return perms, ",".join(roles)


def require(who, permission):
    from fastapi import HTTPException

    perms, role = permissions_of(getattr(who.user, "id", ""))
    if permission not in perms:
        raise HTTPException(403, "Part Recognition Engine доступний лише адміністрації платформи з відповідним дозволом")
    return role
