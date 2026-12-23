# ADR-046 — Governed document intake, private storage and durable ingestion

**Status:** accepted (Phase 8, 2026-12-22) · **Relates to:** ADR-044, ADR-045, owner decision D5,
`CLAUDE.md` capabilities 7 and 20, MT-6, MT-8 (Phase 8)

## Context

Uploads were parsed and embedded inside the HTTP request, the original file was not kept, the
type came from the file name, nothing scanned for malware or personal data, and embeddings went
to a remote API. `CLAUDE.md` asks for tenant-scoped private storage, validated uploads,
durable background ingestion that re-checks authorization, and classification-aware handling.

## Decision

**Intake** (`src/ingestion/intake.py`, in the request): sanitise the name to a base name; read
the body in 1 MB pieces up to `MAX_UPLOAD_BYTES`; decide the type from the **bytes** (PDF, PNG,
JPEG, DOCX/PPTX/XLSX packages by their parts, UTF-8 text) and require it to match the
extension; scan; check ABAC (nobody assigns a classification they cannot read, ADR-044). Then
store, record and queue:

- Objects live in the **private** bucket `documents` at
  `tenant/<tenant>/documents/<document>/<version>/source`. Paths are built from ids only and
  checked against a strict pattern; they locate objects and never authorize. Only the backend
  holds the Storage key; downloads are 60-second signed URLs given after the clearance check.
- `document_versions` is append-only (SHA-256, size, MIME, uploader). An identical re-upload is
  `unchanged` and stores nothing.
- If recording fails after the object is stored, the object is deleted. An existing object at
  the new path is replaced only when no version row owns it (debris from a crashed attempt);
  otherwise the upload is a `409 Conflict`.

**Durable queue** (`ingestion_jobs`): each job keeps its tenant, uploader and correlation id.
`claim_ingestion_job` (SECURITY DEFINER, executable by `auronexa_app` only) is the single
cross-tenant path. It re-queues jobs stuck running for over 15 minutes, then claims the oldest
due job of an **active** tenant that is below the per-tenant cap (`FOR UPDATE SKIP LOCKED`).

**Worker** (`src/ingestion/worker.py`), always inside the job's own tenant scope:
1. The uploader must still be an active member, otherwise `rejected`.
2. Superseded versions and deleted documents are cancelled.
3. The stored bytes must match the recorded SHA-256 and size.
4. Re-scan the file.
5. Extract text and detect PII. Personal data in a `public` document is `rejected` (re-classify
   it); otherwise the kinds found are recorded.
6. Chunk, embed and index (`index_document` replaces chunks and keeps the document row and
   history).

Transient errors retry after 5 s, 10 s, … up to `max_attempts` (3). Unreadable content fails at
once. Rejections are audited.

**Embeddings are local** (D5): `BAAI/bge-small-en-v1.5` via sentence-transformers, normalised,
with the BGE query instruction. The column is `vector(384)` with HNSW. The migration cleared old
vectors and marked every document for re-ingestion, so models are never mixed.

**Reads**: a document above the caller's clearance answers `404`, the same as a missing one, for
status and download. Delete needs write plus clearance, removes rows and then objects, and
reports `objectsDeleted`.

## Verification

- Unit tests (41): type-from-bytes accept/reject, size limits, names, EICAR, scan policy, path
  pattern; intake ordering, `unchanged`, compensation, debris vs `409`; worker revoked uploader,
  superseded, integrity, PII public vs internal, retry/backoff, final failure.
- Security tests: upload/delete/status/download ABAC (6).
- Integration (6): claim marks running and counts attempts, per-tenant cap without starving
  other tenants, suspended tenants skipped, not-yet-due waits, stale jobs re-queued, execute
  only for `auronexa_app`.
- Live: `scripts.ingest_kb` 12/12 through the pipeline; golden retrieval Recall@5 1.00, MRR 0.96
  (unchanged after the model switch); API lifecycle 15/15 (queue → ready, signed URL bytes match,
  tampered URL refused, clearance and cross-tenant 404s, `unchanged`, EICAR/.exe/fake PDF/21 MB
  rejected, PII in public rejected, delete removes objects and kills the link).

## Consequences and limits

- **No real malware scanner yet.** The scanner only detects the EICAR signature and reports
  `not_scanned` otherwise. Unscanned files are accepted only with `ALLOW_UNSCANNED_DOCUMENTS=true`,
  which settings forbid in staging and production (fail closed there). A ClamAV or Defender
  adapter is needed before any non-local deployment.
- PII detection is the existing regex detector (email, phone, card, national ids). It is not
  semantic.
- **Residual race:** two concurrent uploads of different content to the same document can both
  plan version N. The unique version constraint makes one recording fail, and that request
  deletes its own object. If the loser had replaced "debris" that was in fact the winner's object
  a moment before the winner recorded it, the worker's SHA-256 check rejects the job rather than
  indexing the wrong bytes. The user re-uploads; nothing wrong is ever served.
- The worker runs in the API process (`INGESTION_WORKER_ENABLED`). A separate worker deployment
  is a configuration change, since the queue is in the database.
- The first embedding run downloads the model (~130 MB). Container images should pre-load it.
