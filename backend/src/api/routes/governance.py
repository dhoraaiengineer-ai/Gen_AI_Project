"""Model governance routes (ADR-047): registry and evaluation evidence, read-only."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, Path, Query

from src.api.deps import get_container
from src.api.limits import limited
from src.container import Container
from src.presenters.governance import GovernancePresenter
from src.schemas.views import (
    IncidentActionRequest,
    IncidentRequest,
    IncidentStatusRequest,
    RiskRequest,
)
from src.security.auth import Principal

router = APIRouter(prefix="/api/v1/governance", tags=["governance"])

Deps = Annotated[Container, Depends(get_container)]
Reviewer = Annotated[Principal, Depends(limited("governance:read", "read"))]
Auditor = Annotated[Principal, Depends(limited("audit:read", "read"))]
Admin = Annotated[Principal, Depends(limited("admin:manage", "analyze"))]
IncidentId = Annotated[str, Path(pattern=r"^[0-9a-fA-F\-]{36}$")]
RiskKey = Annotated[str, Path(pattern=r"^[A-Z][A-Z0-9-]{2,39}$")]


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


@router.get("/audit-integrity")
async def audit_integrity(principal: Auditor, container: Deps) -> dict[str, Any]:
    """Recompute this tenant's tamper-evident audit chain: rows checked, intact, first bad row."""
    return await GovernancePresenter(container).audit_integrity(principal)


@router.get("/risks")
async def risks(principal: Reviewer, container: Deps) -> list[dict[str, Any]]:
    """The AI risk register: platform risks and this tenant's own, highest score first."""
    return await GovernancePresenter(container).risks(principal)


@router.put("/risks/{key}")
async def save_risk(
    key: RiskKey, body: Annotated[RiskRequest, Body()], principal: Admin, container: Deps
) -> dict[str, Any]:
    """Create or update one of this tenant's risks (platform risks are operator-managed)."""
    return await GovernancePresenter(container).save_risk(principal, key, body)


@router.get("/incidents")
async def incidents(
    principal: Auditor,
    container: Deps,
    status: Annotated[str | None, Query(pattern=r"^(open|contained|resolved|closed)$")] = None,
) -> list[dict[str, Any]]:
    """Platform incidents and this tenant's own, newest first."""
    return await GovernancePresenter(container).incidents(principal, status)


@router.get("/incidents/{incident_id}")
async def incident(incident_id: IncidentId, principal: Auditor, container: Deps) -> dict[str, Any]:
    """One incident with its response record."""
    return await GovernancePresenter(container).incident(principal, incident_id)


@router.post("/incidents", status_code=201)
async def open_incident(
    body: Annotated[IncidentRequest, Body()], principal: Admin, container: Deps
) -> dict[str, Any]:
    """Open an incident for this tenant."""
    return await GovernancePresenter(container).open_incident(principal, body)


@router.post("/incidents/{incident_id}/status")
async def incident_status(
    incident_id: IncidentId,
    body: Annotated[IncidentStatusRequest, Body()],
    principal: Admin,
    container: Deps,
) -> dict[str, Any]:
    """open → contained → resolved → closed (closing needs the post-incident review)."""
    return await GovernancePresenter(container).incident_status(principal, incident_id, body)


@router.post("/incidents/{incident_id}/actions")
async def incident_action(
    incident_id: IncidentId,
    body: Annotated[IncidentActionRequest, Body()],
    principal: Admin,
    container: Deps,
) -> dict[str, Any]:
    """Record a response action on this tenant's incident."""
    return await GovernancePresenter(container).incident_action(principal, incident_id, body)
