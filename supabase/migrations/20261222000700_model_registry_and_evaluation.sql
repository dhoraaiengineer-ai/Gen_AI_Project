-- Model/provider registry, approval history and evaluation runs (ADR-047, CLAUDE.md capabilities
-- 8 and 17, MT-13 Phase 9).
--
-- * model_registry: every model the platform may call (chat, embedding, re-ranking, judging),
--   with provider, version, hosting, purposes, the highest data classification it may receive,
--   and a status. Only `approved` models are used at runtime; `suspended` is the model kill
--   switch (capability 19). Platform-level reference data: readable by the application,
--   writable only by operators.
-- * model_registry_history: append-only record of every status change with actor, reason and
--   evaluation evidence (provenance).
-- * evaluation_runs: append-only, tenant-scoped results of evaluation suites with the exact
--   models, prompt versions, dataset hash and code version that produced them.

-- ---------------------------------------------------------------- registry
CREATE TABLE public.model_registry (
  id uuid NOT NULL DEFAULT gen_random_uuid(),
  provider varchar(20) NOT NULL,
  model varchar(120) NOT NULL,
  version varchar(80) NOT NULL DEFAULT 'provider-managed',
  purposes text[] NOT NULL,
  hosting varchar(10) NOT NULL,
  max_classification varchar(12) NOT NULL DEFAULT 'internal',
  status varchar(10) NOT NULL DEFAULT 'proposed',
  owner varchar(160) NOT NULL DEFAULT 'platform-team',
  notes varchar(500),
  evaluation_run_id uuid,
  approved_by varchar(160),
  approved_at timestamptz,
  status_reason varchar(300),
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT pk_model_registry PRIMARY KEY (id),
  CONSTRAINT uq_model_registry_provider_model_version UNIQUE (provider, model, version),
  CONSTRAINT ck_model_registry_provider CHECK (provider ~ '^[a-z][a-z0-9_-]{1,19}$'),
  CONSTRAINT ck_model_registry_hosting CHECK (hosting IN ('local', 'external')),
  CONSTRAINT ck_model_registry_status
    CHECK (status IN ('proposed', 'approved', 'suspended', 'retired')),
  CONSTRAINT ck_model_registry_classification
    CHECK (max_classification IN ('public', 'internal', 'restricted', 'confidential')),
  CONSTRAINT ck_model_registry_purposes
    CHECK (purposes <@ ARRAY['answer', 'agent', 'judge', 'embedding', 'reranker']::text[]
           AND cardinality(purposes) > 0),
  -- An approval always names who approved it and when.
  CONSTRAINT ck_model_registry_approval
    CHECK (status <> 'approved' OR (approved_by IS NOT NULL AND approved_at IS NOT NULL))
);

CREATE TABLE public.model_registry_history (
  id uuid NOT NULL DEFAULT gen_random_uuid(),
  model_id uuid NOT NULL,
  from_status varchar(10),
  to_status varchar(10) NOT NULL,
  actor varchar(160) NOT NULL,
  reason varchar(300) NOT NULL,
  evaluation_run_id uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT pk_model_registry_history PRIMARY KEY (id),
  CONSTRAINT fk_model_registry_history_model_id_model_registry
    FOREIGN KEY (model_id) REFERENCES public.model_registry (id) ON DELETE CASCADE
);
CREATE INDEX ix_model_registry_history_model_id ON public.model_registry_history (model_id);

-- ---------------------------------------------------------------- evaluation runs
CREATE TABLE public.evaluation_runs (
  id uuid NOT NULL DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  suite varchar(30) NOT NULL,
  status varchar(10) NOT NULL,
  metrics jsonb NOT NULL,
  thresholds jsonb NOT NULL DEFAULT '{}'::jsonb,
  failures jsonb NOT NULL DEFAULT '[]'::jsonb,
  models text[] NOT NULL DEFAULT '{}',
  provenance jsonb NOT NULL,
  dataset_sha256 varchar(64),
  code_version varchar(64),
  started_by varchar(160) NOT NULL,
  mlflow_run_id varchar(64),
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT pk_evaluation_runs PRIMARY KEY (id),
  CONSTRAINT fk_evaluation_runs_tenant_id_tenants
    FOREIGN KEY (tenant_id) REFERENCES public.tenants (id) ON DELETE CASCADE,
  CONSTRAINT ck_evaluation_runs_status CHECK (status IN ('passed', 'failed', 'error')),
  CONSTRAINT ck_evaluation_runs_suite CHECK (suite ~ '^[a-z][a-z0-9_-]{1,29}$')
);
CREATE INDEX ix_evaluation_runs_tenant_id ON public.evaluation_runs (tenant_id);
CREATE INDEX ix_evaluation_runs_suite_created ON public.evaluation_runs (suite, created_at DESC);

ALTER TABLE public.model_registry
  ADD CONSTRAINT fk_model_registry_evaluation_run_id_evaluation_runs
    FOREIGN KEY (evaluation_run_id) REFERENCES public.evaluation_runs (id) ON DELETE SET NULL;
ALTER TABLE public.model_registry_history
  ADD CONSTRAINT fk_model_registry_history_evaluation_run_id_evaluation_runs
    FOREIGN KEY (evaluation_run_id) REFERENCES public.evaluation_runs (id) ON DELETE SET NULL;

-- ---------------------------------------------------------------- RLS and grants
ALTER TABLE public.model_registry ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.model_registry_history ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.evaluation_runs ENABLE ROW LEVEL SECURITY;

-- Registry: platform reference data, read-only for the application.
CREATE POLICY read_all ON public.model_registry FOR SELECT USING (true);
CREATE POLICY read_all ON public.model_registry_history FOR SELECT USING (true);

CREATE POLICY tenant_isolation ON public.evaluation_runs FOR ALL
  USING (tenant_id = public.current_tenant_id())
  WITH CHECK (tenant_id = public.current_tenant_id());
CREATE TRIGGER tenant_id_immutable BEFORE UPDATE OF tenant_id ON public.evaluation_runs
  FOR EACH ROW EXECUTE FUNCTION public.prevent_tenant_change();

DO $$
DECLARE
  t text;
  r text;
BEGIN
  FOREACH t IN ARRAY ARRAY['model_registry', 'model_registry_history', 'evaluation_runs'] LOOP
    FOREACH r IN ARRAY ARRAY['anon', 'authenticated', 'service_role'] LOOP
      IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
        EXECUTE format('REVOKE ALL ON public.%I FROM %I', t, r);
      END IF;
    END LOOP;
  END LOOP;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'auronexa_app') THEN
    REVOKE ALL ON public.model_registry, public.model_registry_history FROM auronexa_app;
    GRANT SELECT ON public.model_registry, public.model_registry_history TO auronexa_app;
    -- Evaluation results are evidence: append-only for the application.
    REVOKE ALL ON public.evaluation_runs FROM auronexa_app;
    GRANT SELECT, INSERT ON public.evaluation_runs TO auronexa_app;
  END IF;
END $$;

-- ---------------------------------------------------------------- baseline registry
-- The models already in use before the registry existed are approved as a baseline (recorded
-- as such, without evaluation evidence) so behaviour does not change. External models keep
-- today's access (confidential) pending review: see the risk noted in ADR-047. Claude models
-- are proposed for Phase 11 and stay unusable until evaluated and approved.
INSERT INTO public.model_registry
  (provider, model, purposes, hosting, max_classification, status, notes, approved_by, approved_at)
VALUES
  ('euri', 'gpt-4.1-mini', '{answer,agent,judge}', 'external', 'confidential', 'approved',
   'Primary answer and agent model.', 'baseline (ADR-047)', now()),
  ('gemini', 'gemini-3.8-flash', '{answer}', 'external', 'confidential', 'approved',
   'Answer fallback. Tool calls fail over the OpenAI-compatible API: not for agents.',
   'baseline (ADR-047)', now()),
  ('groq', 'openai/gpt-oss-120b', '{answer}', 'external', 'confidential', 'approved',
   'Answer fallback. Garbled tool arguments in live checks: not for agents.',
   'baseline (ADR-047)', now()),
  ('groq', 'qwen/qwen3.8-27b', '{agent}', 'external', 'confidential', 'approved',
   'Agent fallback (passed tool round trips).', 'baseline (ADR-047)', now()),
  ('groq', 'openai/gpt-oss-20b', '{agent}', 'external', 'confidential', 'approved',
   'Agent fallback.', 'baseline (ADR-047)', now()),
  ('local', 'BAAI/bge-small-en-v1.5', '{embedding}', 'local', 'confidential', 'approved',
   'Local embeddings (D5): no data leaves the host.', 'baseline (ADR-047)', now()),
  ('local', 'cross-encoder/ms-marco-MiniLM-L-6-v2', '{reranker}', 'local', 'confidential',
   'approved', 'Local cross-encoder re-ranker.', 'baseline (ADR-047)', now());

INSERT INTO public.model_registry (provider, model, purposes, hosting, max_classification, notes)
VALUES
  ('anthropic', 'claude-sonnet-5-5', '{answer,agent,judge}', 'external', 'internal',
   'Phase 11 Anthropic adapter: evaluate before approval.'),
  ('anthropic', 'claude-haiku-5-5', '{answer,agent}', 'external', 'internal',
   'Phase 11 Anthropic adapter: evaluate before approval.');

INSERT INTO public.model_registry_history (model_id, from_status, to_status, actor, reason)
SELECT id, NULL, status, 'migration 20261222000700',
       CASE WHEN status = 'approved' THEN 'baseline: in use before the registry (ADR-047)'
            ELSE 'registered for evaluation' END
  FROM public.model_registry;
