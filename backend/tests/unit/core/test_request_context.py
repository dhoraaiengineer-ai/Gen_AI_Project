"""Trusted request context: immutable, bound only for the request, absent → denied."""

from __future__ import annotations

import dataclasses
import uuid

import pytest

from src.core.errors import Forbidden
from src.core.request_context import (
    RequestContext,
    bound_context,
    current_context,
    require_context,
)

TENANT = uuid.UUID("0b6d0f0e-7a3c-4d7e-9a51-2f9c6d0e1a01")


def _ctx(**overrides: object) -> RequestContext:
    values: dict[str, object] = {
        "tenant_id": TENANT,
        "user_id": "u-1",
        "subject": "sub-1",
        "issuer": "http://127.0.0.1:8180/realms/auronexa",
        "roles": frozenset({"analyst"}),
    } | overrides
    return RequestContext(**values)  # type: ignore[arg-type]


def test_missing_context_is_denied() -> None:
    assert current_context() is None
    with pytest.raises(Forbidden):
        require_context()


def test_context_is_bound_only_inside_the_block() -> None:
    ctx = _ctx()
    with bound_context(ctx):
        assert require_context() is ctx
    assert current_context() is None


def test_context_is_immutable() -> None:
    ctx = _ctx()
    with pytest.raises(dataclasses.FrozenInstanceError):
        ctx.tenant_id = uuid.uuid4()  # type: ignore[misc]


def test_attributes_are_a_read_only_copy() -> None:
    source = {"department": "risk"}
    ctx = _ctx(attributes=source)
    source["department"] = "tampered"
    assert ctx.attributes["department"] == "risk"
    with pytest.raises(TypeError):
        ctx.attributes["department"] = "x"  # type: ignore[index]


@pytest.mark.parametrize(
    "overrides",
    [{"tenant_id": str(TENANT)}, {"user_id": ""}, {"subject": ""}, {"issuer": ""}],
)
def test_incomplete_or_untyped_context_is_rejected(overrides: dict[str, object]) -> None:
    with pytest.raises((TypeError, ValueError)):
        _ctx(**overrides)


def test_has_role() -> None:
    assert _ctx().has_role("analyst") and not _ctx().has_role("admin")


def test_rls_scope_hook_only_touches_the_applications_sessions() -> None:
    """Regression (Phase 6): the hook was on the global Session class and ran set_config on
    MLflow's SQLite sessions in the same process."""
    from sqlalchemy import create_engine, text  # noqa: PLC0415
    from sqlalchemy.orm import Session  # noqa: PLC0415

    import src.db.session  # noqa: F401, PLC0415 - registers the hooks

    engine = create_engine("sqlite://")
    with Session(engine) as session:  # a foreign session in the same process
        assert session.execute(text("SELECT 1")).scalar() == 1
