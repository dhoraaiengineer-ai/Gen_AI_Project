"""Supervisor run status and cancellation (ADR-048).

A run is visible to its owner, and to auditors (``audit:read``) of the same tenant; it can be
cancelled by its owner or an administrator (``admin:manage``). Anyone else gets 404, as if the
run did not exist (no existence leak); another tenant's runs are invisible under RLS anyway.
"""

from __future__ import annotations

from typing import Any

from src.container import Container
from src.core.errors import Conflict, Forbidden, NotFound
from src.data.repositories.runs import WorkflowRunRepository
from src.policies.pdp import Resource
from src.security.audit import AuditEvent
from src.security.auth import Principal, authorize


class RunsPresenter:
    def __init__(self, container: Container) -> None:
        self.container = container
        self.repo = WorkflowRunRepository(container._require_db())

    async def _visible(
        self, principal: Principal, request_id: str, elevated: str
    ) -> dict[str, Any]:
        run = await self.repo.by_request(request_id)
        if run is None:
            raise NotFound("run not found")
        if run["userId"] != principal.user_id:
            resource = Resource("run", run["runId"], principal.tenant_id, {})
            try:
                await authorize(self.container, principal, elevated, resource)
            except Forbidden:
                raise NotFound("run not found") from None
        return run

    async def status(self, principal: Principal, request_id: str) -> dict[str, Any]:
        run = await self._visible(principal, request_id, "audit:read")
        return {k: v for k, v in run.items() if k != "threadId"}

    async def cancel(self, principal: Principal, request_id: str) -> dict[str, Any]:
        run = await self._visible(principal, request_id, "admin:manage")
        if run["status"] != "running":
            raise Conflict(f"the run is {run['status']}, not running")
        control = self.container.run_control()
        await control.request_cancel(principal.tenant_id, run["threadId"])
        await self.repo.mark_cancel_requested(run["threadId"], principal.user_id)
        await self.container.audit.record(
            AuditEvent(
                action="run.cancel",
                decision="allow",
                resource=f"run:{run['runId']}",
                request_id=request_id,
                user_id=principal.user_id,
                user_role=principal.role.value,
            )
        )
        return {"requestId": request_id, "cancelRequested": True}
