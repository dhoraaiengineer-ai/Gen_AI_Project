"""Model governance routes (ADR-047): registry and evaluation evidence, read-only."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query

from src.api.deps import get_container
from src.api.limits import limited
from src.container import Container
from src.presenters.governance import GovernancePresenter
from src.security.auth import Principal

router = APIRouter(prefix="/api/v1/governance", tags=["governance"])

Deps = Annotated[Container, Depends(get_container)]
Reviewer = Annotated[Principal, Depends(limited("governance:read", "read"))]


@router.get("/models")
async def models(principal: Reviewer, container: Deps) -> dict[str, Any]:
    """Registered models (status, purposes, hosting, data ceiling, approval) and prompt versions."""
    return await GovernancePresenter(container).models(principal)


@router.get("/usage")
async def usage(
    principal: Reviewer,
    container: Deps,
    days: Annotated[int, Query(ge=1, le=90)] = 7,
) -> dict[str, Any]:
    """This tenant's LLM calls, tokens and estimated cost by day and model, and its policy."""
    return await GovernancePresenter(container).usage(principal, days=days)


@router.get("/evaluations")
async def evaluations(
    principal: Reviewer,
    container: Deps,
    suite: Annotated[str | None, Query(pattern=r"^[a-z][a-z0-9_-]{1,29}$")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[dict[str, Any]]:
    """This tenant's evaluation runs, newest first, with metrics, verdict and provenance."""
    return await GovernancePresenter(container).evaluations(principal, suite=suite, limit=limit)
