-- LLM Gateway: tenant model policy, budgets and cost attribution (ADR-049, CLAUDE.md capability
-- 10, MT-13 Phase 11).
--
-- * llm_usage: one row per model call (tenant, user, request, model, purpose, tokens, estimated
--   cost, latency, outcome). Append-only for the application; the basis for cost attribution,
--   quota reconciliation and reports. No prompt or completion text is stored (minimization).
-- * tenant_settings.model_policy / limits (existing columns, read-only for the application):
--     model_policy: {"allowed_models": ["provider:model", ...]}   (absent/empty = every approved)
--     limits:       {"llm_daily_tokens": int, "llm_daily_cost_usd": number,
--                    "llm_requests_per_minute": int}               (absent = no limit)

CREATE TABLE public.llm_usage (
  id bigint GENERATED ALWAYS AS IDENTITY,
  tenant_id uuid NOT NULL,
  request_id varchar(64),
  user_id uuid,
  model varchar(160) NOT NULL,
  purpose varchar(12) NOT NULL,
  tokens_in integer NOT NULL DEFAULT 0,
  tokens_out integer NOT NULL DEFAULT 0,
  cost_usd numeric(12, 6) NOT NULL DEFAULT 0,
  latency_ms integer,
  status varchar(20) NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT pk_llm_usage PRIMARY KEY (id),
  CONSTRAINT fk_llm_usage_tenant_id_tenants
    FOREIGN KEY (tenant_id) REFERENCES public.tenants (id) ON DELETE CASCADE,
  CONSTRAINT ck_llm_usage_usage CHECK (tokens_in >= 0 AND tokens_out >= 0 AND cost_usd >= 0),
  CONSTRAINT ck_llm_usage_purpose
    CHECK (purpose IN ('answer', 'agent', 'judge', 'embedding', 'reranker', 'other'))
);
CREATE INDEX ix_llm_usage_tenant_id ON public.llm_usage (tenant_id);
CREATE INDEX ix_llm_usage_tenant_created ON public.llm_usage (tenant_id, created_at);
CREATE INDEX ix_llm_usage_request_id ON public.llm_usage (request_id);

ALTER TABLE public.llm_usage ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON public.llm_usage FOR ALL
  USING (tenant_id = public.current_tenant_id())
  WITH CHECK (tenant_id = public.current_tenant_id());
CREATE TRIGGER tenant_id_immutable BEFORE UPDATE OF tenant_id ON public.llm_usage
  FOR EACH ROW EXECUTE FUNCTION public.prevent_tenant_change();

DO $$
DECLARE
  r text;
BEGIN
  FOREACH r IN ARRAY ARRAY['anon', 'authenticated', 'service_role'] LOOP
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      EXECUTE format('REVOKE ALL ON public.llm_usage FROM %I', r);
    END IF;
  END LOOP;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'auronexa_app') THEN
    REVOKE ALL ON public.llm_usage FROM auronexa_app;
    GRANT SELECT, INSERT ON public.llm_usage TO auronexa_app;  -- cost evidence: append-only
  END IF;
END $$;

-- ---------------------------------------------------------------- demo tenant policies
-- Northwind: the approved EURI/Gemini/Groq chains, generous daily budget.
UPDATE public.tenant_settings SET
  model_policy = model_policy || jsonb_build_object('allowed_models', jsonb_build_array(
    'euri:gpt-4.1-mini', 'gemini:gemini-3.8-flash', 'groq:openai/gpt-oss-120b',
    'groq:qwen/qwen3.8-27b', 'groq:openai/gpt-oss-20b')),
  limits = limits || '{"llm_daily_tokens": 500000, "llm_daily_cost_usd": 5,
                       "llm_requests_per_minute": 120}'::jsonb,
  updated_at = now()
WHERE tenant_id = '0b6d0f0e-7a3c-4d7e-9a51-2f9c6d0e1a01';

-- Contoso: EURI only, smaller budget (shows per-tenant allowlists and quotas).
UPDATE public.tenant_settings SET
  model_policy = model_policy || '{"allowed_models": ["euri:gpt-4.1-mini"]}'::jsonb,
  limits = limits || '{"llm_daily_tokens": 200000, "llm_daily_cost_usd": 2,
                       "llm_requests_per_minute": 60}'::jsonb,
  updated_at = now()
WHERE tenant_id = (SELECT id FROM public.tenants WHERE slug = 'contoso');
