"""Model registry at runtime: only approved models are called (ADR-047, capabilities 8, 17, 19).

``ModelRegistry`` keeps a snapshot of ``model_registry`` and answers ``denial(key, purpose)``:
None when ``provider:model`` is approved for that purpose, otherwise the reason. The snapshot
refreshes every ``refresh_seconds``, so suspending a model (the model kill switch) takes effect
within that window on every process. Until the first load succeeds every model is denied (fail
closed); a failed refresh keeps the last known snapshot and is logged.

``ModelRegistryRepository`` is the operator side (admin connection): register, approve (only with
a passed evaluation run that covered the model), suspend, retire. Every change is written to
``model_registry_history`` in the same transaction.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select

from src.core.data_ceiling import allows, current_ceiling
from src.core.domain import MODEL_PURPOSES, MODEL_STATUSES
from src.core.errors import Conflict, NotFound, ValidationFailed
from src.core.tenancy import DEMO_TENANT_ID, tenant_scope
from src.db.models import EvaluationRun, ModelHistory, ModelRecord
from src.db.session import Database

logger = logging.getLogger(__name__)

APPROVED = "approved"
# Platform evaluations (scripts.evaluate) are recorded in this tenant's evaluation_runs.
EVALUATION_TENANT = DEMO_TENANT_ID


@dataclass(frozen=True)
class ModelEntry:
    provider: str
    model: str
    version: str
    purposes: frozenset[str]
    hosting: str
    max_classification: str
    status: str

    @property
    def key(self) -> str:
        return f"{self.provider}:{self.model}"


def _entry(r: ModelRecord) -> ModelEntry:
    return ModelEntry(
        provider=r.provider,
        model=r.model,
        version=r.version,
        purposes=frozenset(r.purposes or ()),
        hosting=r.hosting,
        max_classification=r.max_classification,
        status=r.status,
    )


class ModelRegistry:
    def __init__(self, db: Database | None, *, refresh_seconds: float = 15.0) -> None:
        self.db = db
        self.refresh_seconds = refresh_seconds
        self._entries: dict[str, list[ModelEntry]] | None = None
        self._task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()

    # ------------------------------------------------------------------ snapshot
    @classmethod
    def static(cls, entries: Iterable[ModelEntry]) -> ModelRegistry:
        """A fixed registry (tests, offline tools); no database."""
        registry = cls(None)
        registry._set(entries)
        return registry

    def _set(self, entries: Iterable[ModelEntry]) -> None:
        snapshot: dict[str, list[ModelEntry]] = {}
        for e in entries:
            snapshot.setdefault(e.key, []).append(e)
        self._entries = snapshot

    def with_candidate(self, key: str, purposes: Iterable[str]) -> ModelRegistry:
        """A copy in which ``key`` counts as approved for ``purposes``: used only by the
        evaluation runner to produce the evidence an approval needs. The candidate must be
        registered (proposed or suspended); retired models cannot be evaluated back in."""
        group = (self._entries or {}).get(key, [])
        if not group:
            raise NotFound(f"model {key} is not registered: register it before evaluating")
        if all(e.status == "retired" for e in group):
            raise Conflict(f"model {key} is retired")
        base = group[0]
        trial = ModelEntry(
            provider=base.provider,
            model=base.model,
            version=base.version,
            purposes=frozenset(purposes),
            hosting=base.hosting,
            max_classification=base.max_classification,
            status=APPROVED,
        )
        others = [e for e in self.entries() if e.key != key]
        return ModelRegistry.static([*others, trial])

    @property
    def loaded(self) -> bool:
        return self._entries is not None

    async def load(self) -> None:
        if self.db is None:
            raise RuntimeError("model registry has no database")
        async with self.db.sessions() as session:  # platform reference data: no tenant scope
            rows = list(await session.scalars(select(ModelRecord)))
        self._set(_entry(r) for r in rows)

    async def ensure_loaded(self) -> None:
        if not self.loaded:
            await self.load()

    def entries(self) -> list[ModelEntry]:
        return [e for group in (self._entries or {}).values() for e in group]

    def approved(self, key: str, purpose: str) -> ModelEntry | None:
        for e in (self._entries or {}).get(key, []):
            if e.status == APPROVED and purpose in e.purposes:
                return e
        return None

    def denial(self, key: str, purpose: str) -> str | None:
        """None when ``key`` may be used for ``purpose``; otherwise why not."""
        if self._entries is None:
            return "the model registry is not loaded"
        group = self._entries.get(key)
        if not group:
            return f"model {key} is not registered"
        entry = self.approved(key, purpose)
        if entry is not None:
            level = current_ceiling()
            if not allows(entry.max_classification, level):  # ADR-049 data ceiling
                return (
                    f"model {key} may receive at most {entry.max_classification} data; "
                    f"this request carries {level}"
                )
            return None
        statuses = sorted({e.status for e in group})
        if APPROVED in statuses:
            return f"model {key} is not approved for {purpose}"
        return f"model {key} is {'/'.join(statuses)}"

    # ------------------------------------------------------------------ refresh loop
    def start(self) -> None:
        if self.db is not None and self._task is None:
            self._stop.clear()
            self._task = asyncio.create_task(self._refresh_forever(), name="model-registry")

    async def _refresh_forever(self) -> None:
        while not self._stop.is_set():
            try:
                await self.load()
            except Exception:
                logger.exception("model registry refresh failed; keeping the last snapshot")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stop.wait(), timeout=self.refresh_seconds)

    async def aclose(self) -> None:
        self._stop.set()
        if self._task is not None:
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None


# ---------------------------------------------------------------------- operator side
def _view(r: ModelRecord) -> dict[str, Any]:
    return {
        "id": str(r.id),
        "key": f"{r.provider}:{r.model}",
        "provider": r.provider,
        "model": r.model,
        "version": r.version,
        "purposes": sorted(r.purposes or ()),
        "hosting": r.hosting,
        "maxClassification": r.max_classification,
        "status": r.status,
        "owner": r.owner,
        "notes": r.notes,
        "evaluationRunId": str(r.evaluation_run_id) if r.evaluation_run_id else None,
        "approvedBy": r.approved_by,
        "approvedAt": r.approved_at,
        "statusReason": r.status_reason,
        "updatedAt": r.updated_at,
    }


class ModelRegistryRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def list_models(self) -> list[dict[str, Any]]:
        stmt = select(ModelRecord).order_by(ModelRecord.provider, ModelRecord.model)
        async with self.db.sessions() as session:
            return [_view(r) for r in await session.scalars(stmt)]

    async def history(self, key: str) -> list[dict[str, Any]]:
        provider, _, model = key.partition(":")
        stmt = (
            select(ModelHistory)
            .join(ModelRecord, ModelRecord.id == ModelHistory.model_id)
            .where(ModelRecord.provider == provider, ModelRecord.model == model)
            .order_by(ModelHistory.created_at)
        )
        async with self.db.sessions() as session:
            return [
                {
                    "from": h.from_status,
                    "to": h.to_status,
                    "actor": h.actor,
                    "reason": h.reason,
                    "evaluationRunId": str(h.evaluation_run_id) if h.evaluation_run_id else None,
                    "at": h.created_at,
                }
                for h in await session.scalars(stmt)
            ]

    async def register(
        self,
        key: str,
        *,
        purposes: list[str],
        hosting: str,
        max_classification: str,
        actor: str,
        version: str = "provider-managed",
        notes: str | None = None,
    ) -> str:
        provider, _, model = key.partition(":")
        if not provider or not model:
            raise ValidationFailed("model key must be provider:model")
        bad: list[str] = sorted(set(purposes) - set(MODEL_PURPOSES))
        if bad or not purposes:
            raise ValidationFailed(f"purposes must be from {MODEL_PURPOSES}")
        record = ModelRecord(
            provider=provider,
            model=model,
            version=version,
            purposes=sorted(set(purposes)),
            hosting=hosting,
            max_classification=max_classification,
            status="proposed",
            notes=notes,
        )
        async with self.db.session() as session:
            session.add(record)
            await session.flush()
            session.add(
                ModelHistory(
                    model_id=record.id,
                    to_status="proposed",
                    actor=actor,
                    reason="registered for evaluation",
                )
            )
        return str(record.id)

    async def _check_evidence(
        self, key: str, run_id: str | None, tenant: str | uuid.UUID
    ) -> uuid.UUID:
        if run_id is None:
            raise ValidationFailed("approval needs a passed evaluation run (--evidence)")
        evidence = uuid.UUID(run_id)
        with tenant_scope(tenant):  # evaluation runs are tenant-scoped evidence
            async with self.db.sessions() as session:
                run = await session.get(EvaluationRun, evidence)
        if run is None or run.status != "passed":
            raise Conflict("the evidence must be a passed evaluation run")
        if key not in (run.models or []):
            raise Conflict(f"evaluation run {evidence} did not evaluate {key}")
        return evidence

    async def set_status(
        self,
        key: str,
        status: str,
        *,
        actor: str,
        reason: str,
        evaluation_run_id: str | None = None,
        evidence_tenant: str | uuid.UUID = EVALUATION_TENANT,
    ) -> dict[str, Any]:
        """Change a model's status. Approval requires a passed evaluation run that covered this
        model (its ``models`` list), read in the tenant that recorded it; nothing else may
        approve a model."""
        if status not in MODEL_STATUSES:
            raise ValidationFailed(f"status must be one of {MODEL_STATUSES}")
        if not reason.strip() or not actor.strip():
            raise ValidationFailed("actor and reason are required")
        evidence: uuid.UUID | None = None
        if status == APPROVED:
            evidence = await self._check_evidence(key, evaluation_run_id, evidence_tenant)
        provider, _, model = key.partition(":")
        async with self.db.session() as session:
            record = await session.scalar(
                select(ModelRecord)
                .where(ModelRecord.provider == provider, ModelRecord.model == model)
                .with_for_update()
            )
            if record is None:
                raise NotFound(f"model {key} is not registered")
            if evidence is not None:
                record.evaluation_run_id = evidence
                record.approved_by = actor[:160]
                record.approved_at = datetime.now(UTC)
            previous = record.status
            record.status = status
            record.status_reason = reason[:300]
            session.add(
                ModelHistory(
                    model_id=record.id,
                    from_status=previous,
                    to_status=status,
                    actor=actor[:160],
                    reason=reason[:300],
                    evaluation_run_id=evidence,
                )
            )
            await session.flush()
            await session.refresh(record)  # server-side updated_at
            return _view(record)
