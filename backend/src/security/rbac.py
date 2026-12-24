"""Roles and permissions — read from the policy data that OPA uses (ADR-043).

``infrastructure/opa/policies/auronexa/data.json`` is the single source of truth for role →
permission grants. OPA (the policy decision point) evaluates it for every protected route and
tool call. This module loads the *same file* for the uses that are not authorization decisions:
the permission list shown in the UI, the seed of the ``roles``/``permissions`` tables, the
document-classification filter and early intent checks in the supervisor. A grant changes in
one place, and the policy tests (`opa test`) cover it.
"""

from __future__ import annotations

import json
from typing import Any

from src.config.settings import REPO_ROOT
from src.core.domain import Role

POLICY_DATA_FILE = REPO_ROOT / "infrastructure" / "opa" / "policies" / "auronexa" / "data.json"


def load_policy_data() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(POLICY_DATA_FILE.read_text(encoding="utf-8"))
    return data


_DATA = load_policy_data()

POLICY_VERSION: str = _DATA["policy_version"]
PERMISSIONS: dict[str, str] = dict(_DATA["permissions"])

ROLE_DESCRIPTIONS: dict[Role, tuple[int, str]] = {
    Role(name): (int(spec["rank"]), str(spec["description"]))
    for name, spec in _DATA["roles"].items()
}

DEFAULT_ROLE_PERMISSIONS: dict[Role, frozenset[str]] = {
    Role(name): frozenset(spec["permissions"]) for name, spec in _DATA["roles"].items()
}

APPROVER_ROLES = frozenset(Role(r) for r in _DATA["approver_roles"])

# Document classification → permission it requires (None = any role with access to documents).
CLASSIFICATIONS: dict[str, str | None] = {
    name: spec.get("requires") for name, spec in _DATA["classifications"].items()
}

# Document classifications each role may read (mandatory SQL filter before retrieval).
CLASSIFICATION_ACCESS: dict[Role, frozenset[str]] = {
    role: frozenset(c for c, required in CLASSIFICATIONS.items() if required in (None, *perms))
    for role, perms in DEFAULT_ROLE_PERMISSIONS.items()
}


def has_permission(role: Role | str, permission: str) -> bool:
    """Local view of the grants (display and early checks). Authorization decisions go to OPA."""
    try:
        return permission in DEFAULT_ROLE_PERMISSIONS[Role(role)]
    except (ValueError, KeyError):
        return False


def readable_ceiling(role: Role | str) -> str:
    """The most sensitive classification this role may read (its runs' data ceiling)."""
    try:
        allowed = CLASSIFICATION_ACCESS[Role(role)]
    except ValueError:
        return "public"
    order = ("public", "internal", "restricted", "confidential")
    return max(allowed, key=order.index, default="public")


def role_rank(role: Role | str) -> int:
    try:
        return ROLE_DESCRIPTIONS[Role(role)][0]
    except (ValueError, KeyError):
        return 0
