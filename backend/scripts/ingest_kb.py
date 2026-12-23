"""Load a folder into a tenant's knowledge base through the governed pipeline (ADR-046).

    uv run python -m scripts.ingest_kb                         # knowledge/samples → Northwind
    uv run python -m scripts.ingest_kb --tenant contoso

Each file goes through the same path as a browser upload — validation, scan, private Storage,
version, queued job — under a named uploader (default: the tenant's demo admin or PM), then the
worker drains the queue: uploader membership re-checked, integrity verified, PII detected,
chunks embedded with the local model. Unchanged files are skipped. Metadata per file comes from
``knowledge/manifest.json``. Uses Vault credentials when SECRETS_BACKEND=vault.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import uuid
from datetime import date
from pathlib import Path

import psycopg

from src.config.settings import REPO_ROOT, Settings, get_settings
from src.container import Container
from src.core.logging import configure_logging
from src.core.tenancy import DEMO_TENANT_ID, SECOND_TENANT_ID, tenant_scope
from src.db.migrate import libpq_url
from src.rag.types import DocumentMeta
from src.secrets.runtime import VaultSession, open_vault_session

TENANTS = {"northwind": DEMO_TENANT_ID, "contoso": SECOND_TENANT_ID}
DEFAULT_UPLOADER = {"northwind": "admin@northwind.example.com", "contoso": "pm@contoso.example.com"}


def _meta(raw: dict[str, object]) -> DocumentMeta:
    def d(key: str) -> date | None:
        value = raw.get(key)
        return date.fromisoformat(str(value)) if value else None

    return DocumentMeta(
        doc_type=str(raw.get("doc_type", "internal")),
        classification=str(raw.get("classification", "internal")),
        ticker=str(raw["ticker"]) if raw.get("ticker") else None,
        fiscal_period=str(raw["fiscal_period"]) if raw.get("fiscal_period") else None,
        effective_date=d("effective_date"),
        expiry_date=d("expiry_date"),
    )


def _uploader(settings: Settings, email: str, tenant: uuid.UUID) -> uuid.UUID:
    """The uploader's app user id; must be an active member of the tenant (operator lookup)."""
    with psycopg.connect(libpq_url(settings.admin_database_url)) as conn:
        row = conn.execute(
            "SELECT u.id FROM app_users u JOIN tenant_memberships m ON m.user_id = u.id "
            "WHERE u.email = %s AND m.tenant_id = %s AND m.status = 'active' "
            "AND u.status = 'active'",
            (email, tenant),
        ).fetchone()
    if row is None:
        raise SystemExit(f"{email} is not an active member of this tenant (run keycloak_bootstrap)")
    return uuid.UUID(str(row[0]))


async def run(folder: Path, tenant: str, uploader_email: str) -> int:
    files = sorted(p for p in folder.iterdir() if p.is_file())  # noqa: ASYNC240 — CLI startup
    manifest = json.loads((folder.parent / "manifest.json").read_text(encoding="utf-8"))
    settings = get_settings()
    uploader = _uploader(settings, uploader_email, TENANTS[tenant])
    vault: VaultSession | None = None
    if settings.secrets_backend == "vault":
        settings, vault = await open_vault_session(settings)
    container = Container.build(settings, db_credentials=vault.credentials if vault else None)
    submitted: dict[str, str] = {}
    try:
        await container.start_model_registry(background=False)  # approved models only
        with tenant_scope(TENANTS[tenant]):
            for path in files:
                result = await container.intake.submit(
                    path.name, path.read_bytes(), _meta(manifest.get(path.name, {})),
                    uploaded_by=uploader, correlation_id=f"ingest_kb-{uuid.uuid4().hex[:8]}",
                )  # fmt: skip
                submitted[path.name] = result["documentId"]
                print(f"{result['status']:9s} {path.name}")
        processed = await container.ingestion_worker.drain()
        print(f"\nworker processed {processed} job(s)")
        failures = 0
        with tenant_scope(TENANTS[tenant]):
            for name, document_id in submitted.items():
                state = await container.document_repo.status(document_id)
                failures += state["status"] not in ("ready", "needs_ocr")
                pii = ",".join(state["piiKinds"]) or "-"
                print(f"{state['status']:9s} {name:40s} chunks={state['chunks']:3d} "
                      f"v{state['version']} scan={state['scanStatus']} pii={pii}"
                      + (f"  ! {state['error']}" if state["error"] else ""))  # fmt: skip
            version, model = await container.knowledge.repo.kb_state()
        print(f"\nKB version {version} · embedding model {model}")
    finally:
        await container.aclose()
        if vault is not None:
            await vault.aclose()
    return 1 if failures else 0


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder", type=Path, default=REPO_ROOT / "knowledge" / "samples")
    parser.add_argument("--tenant", choices=sorted(TENANTS), default="northwind")
    parser.add_argument("--uploader", help="uploader e-mail (an active member of the tenant)")
    args = parser.parse_args()
    configure_logging()
    code = asyncio.run(
        run(args.folder, args.tenant, args.uploader or DEFAULT_UPLOADER[args.tenant]),
        loop_factory=asyncio.SelectorEventLoop,
    )
    sys.exit(code)


if __name__ == "__main__":
    main()
