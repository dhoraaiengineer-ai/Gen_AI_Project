-- Agent runtime governance (ADR-048, CLAUDE.md capability 9, MT-13 Phase 9–10).
--
-- * Tenant-isolated checkpoints: every LangGraph checkpoint row carries the tenant whose run
--   wrote it (filled from the connection's trusted scope, never from the graph), and RLS confines
--   reads and writes to that tenant. Until now any application connection could read any paused
--   run; only the runner's tenant check stood in the way.
-- * workflow_runs: one record per supervisor run (who, status, budget use, cancellation), the
--   source of truth for cancelling a run on any API instance and for run observability.

-- ---------------------------------------------------------------- checkpoints
-- Existing rows: paused runs keep their tenant (from their approval); anything else is a
-- finished run's leftover state and is removed (checkpoints are kept only while a run waits).
DO $$
DECLARE
  t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['checkpoints', 'checkpoint_blobs', 'checkpoint_writes'] LOOP
    EXECUTE format('ALTER TABLE public.%I ADD COLUMN tenant_id uuid', t);
    EXECUTE format('UPDATE public.%I c SET tenant_id = a.tenant_id FROM public.approvals a '
                   'WHERE a.thread_id = c.thread_id AND a.status = ''pending''', t);
    EXECUTE format('DELETE FROM public.%I WHERE tenant_id IS NULL', t);
    EXECUTE format('ALTER TABLE public.%I ALTER COLUMN tenant_id '
                   'SET DEFAULT public.current_tenant_id()', t);
    EXECUTE format('ALTER TABLE public.%I ALTER COLUMN tenant_id SET NOT NULL', t);
    EXECUTE format('CREATE INDEX ix_%s_tenant_id ON public.%I (tenant_id)', t, t);
    EXECUTE format('ALTER TABLE public.%I ADD CONSTRAINT fk_%s_tenant_id_tenants '
                   'FOREIGN KEY (tenant_id) REFERENCES public.tenants (id) ON DELETE CASCADE', t, t);
    EXECUTE format('DROP POLICY IF EXISTS app_checkpoints ON public.%I', t);
    EXECUTE format('CREATE POLICY tenant_isolation ON public.%I FOR ALL '
                   'USING (tenant_id = public.current_tenant_id()) '
                   'WITH CHECK (tenant_id = public.current_tenant_id())', t);
    EXECUTE format('CREATE TRIGGER tenant_id_immutable BEFORE UPDATE OF tenant_id ON public.%I '
                   'FOR EACH ROW EXECUTE FUNCTION public.prevent_tenant_change()', t);
  END LOOP;
END $$;

-- The migration ledger is read-only for the application (the runner only checks the version).
DROP POLICY IF EXISTS app_checkpoints ON public.checkpoint_migrations;
CREATE POLICY read_version ON public.checkpoint_migrations FOR SELECT TO auronexa_app USING (true);
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'auronexa_app') THEN
    REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON public.checkpoint_migrations FROM auronexa_app;
  END IF;
END $$;

-- ---------------------------------------------------------------- workflow runs
CREATE TABLE public.workflow_runs (
  id uuid NOT NULL DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  request_id varchar(64) NOT NULL,
  thread_id varchar(80) NOT NULL,
  user_id uuid,
  role varchar(30) NOT NULL,
  status varchar(12) NOT NULL DEFAULT 'running',
  started_at timestamptz NOT NULL DEFAULT now(),
  finished_at timestamptz,
  duration_ms integer,
  tokens_in integer NOT NULL DEFAULT 0,
  tokens_out integer NOT NULL DEFAULT 0,
  cost_usd numeric(12, 6) NOT NULL DEFAULT 0,
  models_used jsonb NOT NULL DEFAULT '[]'::jsonb,
  error varchar(300),
  cancel_requested_at timestamptz,
  cancel_requested_by uuid,
  CONSTRAINT pk_workflow_runs PRIMARY KEY (id),
  CONSTRAINT fk_workflow_runs_tenant_id_tenants
    FOREIGN KEY (tenant_id) REFERENCES public.tenants (id) ON DELETE CASCADE,
  CONSTRAINT uq_workflow_runs_thread_id UNIQUE (thread_id),
  CONSTRAINT ck_workflow_runs_status CHECK (status IN
    ('running', 'completed', 'paused', 'blocked', 'failed', 'timed_out', 'cancelled')),
  CONSTRAINT ck_workflow_runs_usage
    CHECK (tokens_in >= 0 AND tokens_out >= 0 AND cost_usd >= 0)
);
CREATE INDEX ix_workflow_runs_tenant_id ON public.workflow_runs (tenant_id);
CREATE INDEX ix_workflow_runs_request_id ON public.workflow_runs (request_id);
CREATE INDEX ix_workflow_runs_status_started ON public.workflow_runs (status, started_at);

ALTER TABLE public.workflow_runs ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON public.workflow_runs FOR ALL
  USING (tenant_id = public.current_tenant_id())
  WITH CHECK (tenant_id = public.current_tenant_id());
CREATE TRIGGER tenant_id_immutable BEFORE UPDATE OF tenant_id ON public.workflow_runs
  FOR EACH ROW EXECUTE FUNCTION public.prevent_tenant_change();

DO $$
DECLARE
  r text;
BEGIN
  FOREACH r IN ARRAY ARRAY['anon', 'authenticated', 'service_role'] LOOP
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      EXECUTE format('REVOKE ALL ON public.workflow_runs FROM %I', r);
    END IF;
  END LOOP;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'auronexa_app') THEN
    REVOKE ALL ON public.workflow_runs FROM auronexa_app;
    GRANT SELECT, INSERT, UPDATE ON public.workflow_runs TO auronexa_app;  -- no DELETE: evidence
  END IF;
END $$;
