"""Supervisor run status and cancellation routes (ADR-048)."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, status

from src.api.deps import get_container
from src.api.limits import limited
from src.container import Container
from src.presenters.runs import RunsPresenter
from src.security.auth import Principal

router = APIRouter(prefix="/api/v1/runs", tags=["runs"])

Deps = Annotated[Container, Depends(get_container)]
Runner = Annotated[Principal, Depends(limited("agents:run", "read"))]
RequestId = Annotated[str, Path(pattern=r"^[A-Za-z0-9_\-]{6,64}$")]


@router.get("/{request_id}")
async def run_status(request_id: RequestId, principal: Runner, container: Deps) -> dict[str, Any]:
    """Status, timing and budget use of the caller's run (auditors: any run in the tenant)."""
    return await RunsPresenter(container).status(principal, request_id)


@router.post("/{request_id}/cancel", status_code=status.HTTP_202_ACCEPTED)
async def cancel_run(request_id: RequestId, principal: Runner, container: Deps) -> dict[str, Any]:
    """Request cancellation of a running run (owner or admin); it stops within about a second
    on whichever instance runs it."""
    return await RunsPresenter(container).cancel(principal, request_id)
