-- Agent registry and kill switch (ADR-042, CLAUDE.md capability 3, MT-7).
--
-- Every agent that may call tools has a governed record: owner, purpose, scope, status, risk
-- level, allowed tools, data access and model policy. Scope is explicit: 'platform' agents
-- (tenant_id NULL) serve every tenant and are reviewed centrally; 'tenant' agents belong to one
-- tenant only. A suspended, revoked or expired agent is denied every tool call (kill switch).
--
-- Tool grants here are intersected with the code allow-list (src/tools/permissions.py): a tool
-- must be allowed by both. Granting a new tool is therefore a reviewed migration plus a code
-- change, never a runtime edit by the agent or the model.

CREATE TABLE public.agents (
  id uuid NOT NULL DEFAULT gen_random_uuid(),
  key varchar(40) NOT NULL,
  tenant_id uuid,
  scope varchar(10) NOT NULL,
  display_name varchar(120) NOT NULL,
  purpose varchar(500) NOT NULL,
  owner varchar(160) NOT NULL,
  status varchar(10) NOT NULL DEFAULT 'active',
  risk_level varchar(10) NOT NULL,
  allowed_tools text[] NOT NULL DEFAULT '{}',
  data_access jsonb NOT NULL DEFAULT '{}'::jsonb,
  model_policy jsonb NOT NULL DEFAULT '{}'::jsonb,
  version varchar(20) NOT NULL DEFAULT '1',
  expires_at timestamptz,
  status_reason varchar(300),
  status_changed_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT pk_agents PRIMARY KEY (id),
  CONSTRAINT fk_agents_tenant_id_tenants
    FOREIGN KEY (tenant_id) REFERENCES public.tenants (id) ON DELETE CASCADE,
  CONSTRAINT ck_agents_key_format CHECK (key ~ '^[a-z][a-z0-9_]{1,39}$'),
  CONSTRAINT ck_agents_scope CHECK (scope IN ('platform', 'tenant')),
  CONSTRAINT ck_agents_scope_tenant CHECK ((scope = 'platform') = (tenant_id IS NULL)),
  CONSTRAINT ck_agents_status CHECK (status IN ('active', 'suspended', 'revoked')),
  CONSTRAINT ck_agents_risk_level CHECK (risk_level IN ('low', 'medium', 'high'))
);
CREATE INDEX ix_agents_tenant_id ON public.agents (tenant_id);
CREATE UNIQUE INDEX uq_agents_platform_key ON public.agents (key) WHERE tenant_id IS NULL;
CREATE UNIQUE INDEX uq_agents_tenant_key ON public.agents (tenant_id, key)
  WHERE tenant_id IS NOT NULL;

ALTER TABLE public.agents ENABLE ROW LEVEL SECURITY;
DO $$
DECLARE
  r text;
BEGIN
  FOREACH r IN ARRAY ARRAY['anon', 'authenticated', 'service_role'] LOOP
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      EXECUTE format('REVOKE ALL ON public.agents FROM %I', r);
    END IF;
  END LOOP;
END $$;

-- Platform rows are readable in any tenant context but writable in none (operators only).
CREATE POLICY tenant_isolation ON public.agents FOR ALL
  USING (tenant_id IS NULL
         OR tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid,
            ((NULLIF(current_setting('request.jwt.claims', true), '')::jsonb
              -> 'app_metadata' ->> 'tenant_id'))::uuid))
  WITH CHECK (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid,
              ((NULLIF(current_setting('request.jwt.claims', true), '')::jsonb
                -> 'app_metadata' ->> 'tenant_id'))::uuid));

CREATE TRIGGER tenant_id_immutable BEFORE UPDATE OF tenant_id ON public.agents
  FOR EACH ROW EXECUTE FUNCTION public.prevent_tenant_change();

-- ---------------------------------------------------------------- platform agents (reviewed)
INSERT INTO public.agents (key, scope, display_name, purpose, owner, risk_level, allowed_tools,
                           data_access, model_policy) VALUES
('supervisor', 'platform', 'Supervisor / Router',
 'Classifies the request, plans stages and delegates to specialist agents over A2A. Calls no tools.',
 'platform-team', 'medium', '{}',
 '{"reads": []}', '{"chain": "answer"}'),
('portfolio', 'platform', 'Portfolio agent',
 'Portfolio holdings, allocation, performance and DRAFT rebalance proposals (never executed).',
 'platform-team', 'high',
 '{get_portfolio,get_holdings,get_trades,list_portfolios,calculate_returns,calculate_portfolio_risk,calculate_sharpe_ratio,calculate_drawdown,calculate_allocation,calculate_diversification,optimize_portfolio,propose_rebalance,get_portfolio_summary,get_stock_price,get_benchmark}',
 '{"reads": ["portfolios", "holdings", "trades", "market_data"]}', '{"chain": "agent"}'),
('market', 'platform', 'Market agent',
 'Market prices, history, financials, news and technical indicators.',
 'platform-team', 'low',
 '{get_stock_price,get_historical_prices,get_company_financials,get_market_news,get_technical_indicators,get_market_summary,get_benchmark,search_instruments,search_news}',
 '{"reads": ["instruments", "market_data", "financial_statements", "news"]}', '{"chain": "agent"}'),
('risk', 'platform', 'Risk agent',
 'Deterministic risk analytics (VaR, volatility, drawdown, limits, stress) and ML risk scores.',
 'platform-team', 'medium',
 '{calculate_var,calculate_cvar,calculate_volatility,calculate_sharpe_ratio,calculate_max_drawdown,calculate_beta,calculate_risk_score,detect_anomaly,calculate_concentration_risk,check_policy_limits,stress_test,explain_risk_change,get_portfolio,get_holdings,get_trades,list_portfolios,calculate_portfolio_risk,predict_risk,get_portfolio_summary}',
 '{"reads": ["portfolios", "holdings", "market_data", "risk_limits"]}', '{"chain": "agent"}'),
('fraud', 'platform', 'Fraud agent',
 'Fraud probability and anomaly review of payment transactions (PII masked).',
 'platform-team', 'medium',
 '{get_customer_profile,get_transactions,get_account_balance,get_transaction_history,predict_fraud,detect_anomaly,search_documents}',
 '{"reads": ["customers", "accounts", "transactions"], "pii": "masked"}', '{"chain": "agent"}'),
('research', 'platform', 'Knowledge retrieval / research agent',
 'Grounded answers from authorized documents with citations; ratios and valuation.',
 'platform-team', 'low',
 '{search_documents,answer_from_documents,search_financial_reports,search_news,vector_search,hybrid_search,rerank_documents,get_ratios,valuation_dcf,get_company_financials,get_stock_price}',
 '{"reads": ["documents", "document_chunks", "financial_statements"]}', '{"chain": "agent"}'),
('prediction', 'platform', 'Prediction agent',
 'ML forecasts of market trend, risk and financial metrics with intervals (never guaranteed).',
 'platform-team', 'low',
 '{predict_risk,predict_market_trend,predict_financial_metric,get_historical_prices}',
 '{"reads": ["market_data", "ml_predictions"]}', '{"chain": "agent"}'),
('compliance', 'platform', 'Compliance agent',
 'Checks portfolios against policy limits and documents; flags approvals. Read-only.',
 'platform-team', 'medium',
 '{check_policy_limits,calculate_concentration_risk,get_holdings,get_portfolio,search_documents}',
 '{"reads": ["portfolios", "holdings", "risk_limits", "documents"]}', '{"chain": "agent"}'),
('report', 'platform', 'Response synthesis / report agent',
 'Builds the deterministic report from validated agent results. Calls no tools.',
 'platform-team', 'low', '{}',
 '{"reads": []}', '{"chain": "answer"}');
