-- Document storage, versions, durable ingestion jobs and local embeddings (ADR-046).
--
-- * documents: object location, integrity (sha256, size, MIME), malware-scan status, detected
--   PII kinds, current version; new statuses `queued` and `rejected`.
-- * document_versions: every uploaded version and where its source object lives. Object paths
--   are built from ids only (tenant/<tenant>/documents/<document>/<version>/source) and are
--   locators, never authorization (MT-6).
-- * ingestion_jobs: durable queue. Each job keeps its originating tenant and uploader; the
--   worker re-checks both before touching data (MT-8). `claim_ingestion_job` hands out work
--   across tenants (SECURITY DEFINER, narrowly scoped) with a per-tenant concurrency cap.
-- * Embeddings move to a local model (owner decision D5): vector(384). Existing vectors are
--   cleared and every tenant's knowledge base is marked for re-ingestion (never mix models).

-- ---------------------------------------------------------------- documents
ALTER TABLE public.documents DROP CONSTRAINT ck_documents_status;
ALTER TABLE public.documents
  ADD CONSTRAINT ck_documents_status
    CHECK (status IN ('queued', 'processing', 'ready', 'failed', 'needs_ocr', 'rejected')),
  ADD COLUMN current_version integer NOT NULL DEFAULT 1,
  ADD COLUMN storage_path varchar(300),
  ADD COLUMN mime_type varchar(120),
  ADD COLUMN size_bytes bigint,
  ADD COLUMN sha256 varchar(64),
  ADD COLUMN scan_status varchar(12) NOT NULL DEFAULT 'not_scanned',
  ADD COLUMN pii_kinds jsonb NOT NULL DEFAULT '[]'::jsonb,
  ADD CONSTRAINT ck_documents_scan_status
    CHECK (scan_status IN ('not_scanned', 'clean', 'infected', 'error')),
  ADD CONSTRAINT ck_documents_size_bytes CHECK (size_bytes IS NULL OR size_bytes > 0),
  ADD CONSTRAINT ck_documents_current_version CHECK (current_version >= 1);

-- ---------------------------------------------------------------- versions
CREATE TABLE public.document_versions (
  id uuid NOT NULL DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  document_id uuid NOT NULL,
  version integer NOT NULL,
  storage_path varchar(300) NOT NULL,
  sha256 varchar(64) NOT NULL,
  size_bytes bigint NOT NULL,
  mime_type varchar(120) NOT NULL,
  uploaded_by uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT pk_document_versions PRIMARY KEY (id),
  CONSTRAINT fk_document_versions_tenant_id_tenants
    FOREIGN KEY (tenant_id) REFERENCES public.tenants (id) ON DELETE CASCADE,
  CONSTRAINT fk_document_versions_document_id_documents
    FOREIGN KEY (document_id) REFERENCES public.documents (id) ON DELETE CASCADE,
  CONSTRAINT uq_document_versions_tenant_id_document_id_version
    UNIQUE (tenant_id, document_id, version),
  CONSTRAINT ck_document_versions_version CHECK (version >= 1),
  CONSTRAINT ck_document_versions_size_bytes CHECK (size_bytes > 0)
);
CREATE INDEX ix_document_versions_tenant_id ON public.document_versions (tenant_id);
CREATE INDEX ix_document_versions_document_id ON public.document_versions (document_id);

-- ---------------------------------------------------------------- ingestion jobs
CREATE TABLE public.ingestion_jobs (
  id uuid NOT NULL DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  document_id uuid NOT NULL,
  version integer NOT NULL,
  status varchar(10) NOT NULL DEFAULT 'queued',
  attempts integer NOT NULL DEFAULT 0,
  max_attempts integer NOT NULL DEFAULT 3,
  initiated_by uuid,
  correlation_id varchar(64),
  error varchar(500),
  run_after timestamptz NOT NULL DEFAULT now(),
  locked_at timestamptz,
  locked_by varchar(80),
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT pk_ingestion_jobs PRIMARY KEY (id),
  CONSTRAINT fk_ingestion_jobs_tenant_id_tenants
    FOREIGN KEY (tenant_id) REFERENCES public.tenants (id) ON DELETE CASCADE,
  CONSTRAINT fk_ingestion_jobs_document_id_documents
    FOREIGN KEY (document_id) REFERENCES public.documents (id) ON DELETE CASCADE,
  CONSTRAINT ck_ingestion_jobs_status
    CHECK (status IN ('queued', 'running', 'succeeded', 'failed', 'cancelled')),
  CONSTRAINT ck_ingestion_jobs_attempts CHECK (attempts >= 0 AND max_attempts BETWEEN 1 AND 10)
);
CREATE INDEX ix_ingestion_jobs_tenant_id ON public.ingestion_jobs (tenant_id);
CREATE INDEX ix_ingestion_jobs_document_id ON public.ingestion_jobs (document_id);
CREATE INDEX ix_ingestion_jobs_queue ON public.ingestion_jobs (status, run_after);

-- ---------------------------------------------------------------- RLS, grants, immutability
ALTER TABLE public.document_versions ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.ingestion_jobs ENABLE ROW LEVEL SECURITY;
DO $$
DECLARE
  t text;
  r text;
BEGIN
  FOREACH t IN ARRAY ARRAY['document_versions', 'ingestion_jobs'] LOOP
    EXECUTE format('CREATE POLICY tenant_isolation ON public.%I FOR ALL '
                   'USING (tenant_id = public.current_tenant_id()) '
                   'WITH CHECK (tenant_id = public.current_tenant_id())', t);
    EXECUTE format('CREATE TRIGGER tenant_id_immutable BEFORE UPDATE OF tenant_id ON public.%I '
                   'FOR EACH ROW EXECUTE FUNCTION public.prevent_tenant_change()', t);
    FOREACH r IN ARRAY ARRAY['anon', 'authenticated', 'service_role'] LOOP
      IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
        EXECUTE format('REVOKE ALL ON public.%I FROM %I', t, r);
      END IF;
    END LOOP;
  END LOOP;
END $$;
-- Version history is append-only for the application.
REVOKE UPDATE ON public.document_versions FROM auronexa_app;

-- ---------------------------------------------------------------- job claiming
-- The worker serves every tenant, so it cannot see the queue under a tenant scope. This
-- function is the one narrow cross-tenant path: it re-queues stale running jobs, then claims
-- the oldest due job whose tenant is active and below the per-tenant concurrency cap, marks it
-- running and returns only that job. It reads and writes nothing else.
CREATE FUNCTION public.claim_ingestion_job(p_worker text, p_per_tenant integer DEFAULT 2)
RETURNS TABLE (job_id uuid, tenant_id uuid, document_id uuid, version integer,
               initiated_by uuid, attempts integer, max_attempts integer, correlation_id text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
BEGIN
  UPDATE public.ingestion_jobs j
     SET status = 'queued', locked_at = NULL, locked_by = NULL, updated_at = now()
   WHERE j.status = 'running' AND j.locked_at < now() - interval '15 minutes';

  RETURN QUERY
  WITH next AS (
    SELECT j.id
      FROM public.ingestion_jobs j
      JOIN public.tenants t ON t.id = j.tenant_id AND t.status = 'active'
     WHERE j.status = 'queued' AND j.run_after <= now()
       AND (SELECT count(*) FROM public.ingestion_jobs r
             WHERE r.tenant_id = j.tenant_id AND r.status = 'running') < p_per_tenant
     ORDER BY j.run_after, j.created_at
     LIMIT 1
     FOR UPDATE OF j SKIP LOCKED
  )
  UPDATE public.ingestion_jobs j
     SET status = 'running', attempts = j.attempts + 1, locked_at = now(),
         locked_by = left(p_worker, 80), updated_at = now()
    FROM next
   WHERE j.id = next.id
  RETURNING j.id, j.tenant_id, j.document_id, j.version, j.initiated_by, j.attempts,
            j.max_attempts, j.correlation_id::text;
END $$;
REVOKE ALL ON FUNCTION public.claim_ingestion_job(text, integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.claim_ingestion_job(text, integer) TO auronexa_app;

-- ---------------------------------------------------------------- local embeddings (384)
DROP INDEX IF EXISTS public.ix_document_chunks_embedding;
UPDATE public.document_chunks SET embedding = NULL;
ALTER TABLE public.document_chunks ALTER COLUMN embedding TYPE vector(384);
CREATE INDEX ix_document_chunks_embedding ON public.document_chunks
  USING hnsw (embedding vector_cosine_ops) WITH (m = 16, ef_construction = 64);
UPDATE public.documents SET status = 'queued', error = 'embedding model changed: re-ingest'
 WHERE status = 'ready';
UPDATE public.kb_state SET embedding_dimensions = 384, version = version + 1;
